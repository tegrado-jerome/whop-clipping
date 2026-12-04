"""Captions that say what is really said: two separate listens must agree before a word changes.

1. First listen: Gemini watches the clip with Whisper's words and corrects what it misheard, from the scene.
2. Second listen, only on doubtful spots (words Gemini changed, words Whisper was unsure of): each spot's ~3 s of
   sound heard by OpenAI's transcriber (other ears, ~2 s for all), or by Gemini when there is no OpenAI key.
3. Both listens agree -> the fix is applied. They disagree -> nothing is guessed; the spot is listed for the owner.
4. Confirmed fixes are remembered per campaign (<campaign>/word-hints.json) and fed to Whisper as hint words.
"""
import difflib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import find_moments as fm

UNSURE = 0.5  # Whisper word confidence below this gets a second listen
PAD = 1.5  # seconds of sound kept around a doubtful spot (>= 3 s heard: 2 s listens came back as nonsense)
OPENAI_EARS = os.environ.get("OPENAI_EARS", "gpt-transcribe")  # the second listen (other ears than Gemini)

FIX_SCHEMA = {"type": "object", "properties": {"fixes": {"type": "array", "items": {"type": "object", "properties": {
    "start": {"type": "number", "description": "s of the first wrong word, exactly as in the transcript"},
    "heard": {"type": "string", "description": "the wrong words, exactly as in the transcript"},
    "said": {"type": "string", "description": "what is really said there, same number of words"}},
    "required": ["start", "heard", "said"]}}}, "required": ["fixes"]}

FIX_PROMPT = """The transcript above was made by a speech-to-text model; it mishears words that sound alike (short replies,
names, slang, numbers). Watch and LISTEN to the clip and read the scene: list every word or phrase the transcript got
wrong, with what is really said (same number of words, so each word keeps its timing). Only real mistakes you can
hear; leave everything else alone. No fixes = an empty list."""

SPOT_SCHEMA = {"type": "object", "properties": {"spots": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "integer"},
    "said": {"type": "string", "description": "exactly what is said in place of the [bracketed] words, same word count"}},
    "required": ["id", "said"]}}}, "required": ["spots"]}

SPOT_PROMPT = """Each numbered SOUND is a few seconds from a video; under it are the words around it, with the words in
doubt in [brackets]. Listen closely and think about what makes sense in that conversation. For each one, write exactly
what is said in place of the bracketed words (same number of words)."""


def norm(text):
    return " ".join(re.sub(r"[^\w']", " ", text.lower()).split())


def same(a, b):
    """Two answers that are the same words, or nearly ("you sure" / "you're sure"), agree."""
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio() >= 0.8


def hints_file(campaign):
    return Path(campaign) / "word-hints.json"


def load_hints(campaign):
    """Words this campaign's creator says that a transcriber gets wrong (names, slang), for Whisper's hint list."""
    f = hints_file(campaign)
    return json.loads(f.read_text(encoding="utf-8")).get("words", []) if f.is_file() else []


def remember(campaign, words):
    f = hints_file(campaign)
    data = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {"words": []}
    for w in words:
        if w and w.lower() not in {x.lower() for x in data["words"]}:
            data["words"].append(w)
    f.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def _at(words, start):
    k = min(range(len(words)), key=lambda k: abs(words[k]["s"] - start))
    return k if abs(words[k]["s"] - start) <= 0.3 else None


def check(gem, campaign, clip, video, t0):
    """Two listens, cached next to the clip so the brief and any later run share one listen. The key is the source
    video + the span + the words (not the file's date): a clip cut again from the same moment is never re-heard."""
    path = Path(clip["path"])
    span = [str(clip.get("source") or path.name), round(float(clip.get("offset") or 0.0), 1), round(float(clip.get("dur") or 0.0), 1)]
    key = hashlib.sha1(json.dumps([span, [[w["w"], round(w["s"], 2)] for w in clip["words"]]]).encode()).hexdigest()
    cache = path.parent / "wordcheck" / f"{path.stem}.json"
    if cache.is_file():
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("key") == key:
            fm.say(f"  Word check reused for {path.name} (already listened)")
            return saved["fixes"], saved["doubts"]
    fixes, doubts = _check(gem, clip, video, t0)
    cache.parent.mkdir(exist_ok=True)
    cache.write_text(json.dumps({"key": key, "fixes": fixes, "doubts": doubts}, ensure_ascii=False), encoding="utf-8")
    return fixes, doubts


def _check(gem, clip, video, t0):
    """Two listens; returns (fixes both agree on, doubts for the owner). Fixes are {start, heard, said}."""
    words = clip["words"]
    first = fm.ask(gem, [{"type": "text", "text": f"Transcript words (s/e = seconds into this file): {json.dumps(words)}"},
                         video, {"type": "text", "text": FIX_PROMPT}], FIX_SCHEMA, "Gemini listens to the words", t0)["fixes"]
    spots = []  # (first word index, word count, Gemini's first answer or None)
    for f in first:
        k = _at(words, f["start"])
        if k is not None and len(f["said"].split()) == len(f["heard"].split()):
            spots.append((k, len(f["heard"].split()), f["said"]))
    taken = {k + j for k, n, _ in spots for j in range(n)}
    for k, w in enumerate(words):  # words Whisper itself was unsure of
        if w.get("p", 1) < UNSURE and k not in taken and re.search(r"\w", w["w"]):
            spots.append((k, 1, None))
            taken.add(k)
    if not spots:
        return [], []
    if gem is None:  # no API keys: no second listen, Whisper's words stay as they are
        return [], []
    second = gemini_listen(gem, clip, words, spots, t0)
    return judge(words, spots, second)



def gemini_listen(gem, clip, words, spots, t0):
    """Second listen by Gemini (when no OpenAI key): each spot's sound, all in one call."""
    parts, uploaded = [], []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            for i, (k, n, _) in enumerate(spots):
                a, b = max(0.0, words[k]["s"] - PAD), words[k + n - 1]["e"] + PAD
                snip = Path(tmp) / f"spot{i}.mp3"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", str(clip["path"]),
                                "-vn", "-ac", "1", "-b:a", "128k", str(snip)], check=True)
                f = fm.upload(gem, snip, "audio/mpeg")
                uploaded.append(f)
                around = " ".join(f"[{x['w']}]" if k <= j < k + n else x["w"] for j, x in enumerate(words)
                                  if a - 2 <= x["s"] <= b + 2)
                parts += [{"type": "text", "text": f"SOUND {i}:"}, {"type": "audio", "uri": f.uri, "mime_type": "audio/mpeg"},
                          {"type": "text", "text": f"words: {around}"}]
            parts.append({"type": "text", "text": SPOT_PROMPT})
            second = {s["id"]: s["said"] for s in fm.ask(gem, parts, SPOT_SCHEMA, "Gemini re-listens to doubtful words",
                                                         t0)["spots"]}
        finally:
            for f in uploaded:
                try:
                    gem.files.delete(name=f.name)
                except Exception:
                    pass
    return second


def judge(words, spots, second):
    """Both listens agree = a fix; they disagree = a doubt for the owner; second agrees with Whisper = no change."""
    fixes, doubts = [], []
    for i, (k, n, said1) in enumerate(spots):
        heard = " ".join(words[k + j]["w"] for j in range(n))
        said2 = second.get(i, "")
        if said1 is None:  # Whisper unsure, first listen kept it: a change needs the second listen to differ
            if said2 and not same(said2, heard):
                doubts.append({"start": words[k]["s"], "heard": heard, "options": [heard, said2]})
        elif same(said2, said1):
            fixes.append({"start": words[k]["s"], "heard": heard, "said": said1})
        elif not same(said2, heard):
            doubts.append({"start": words[k]["s"], "heard": heard, "options": [said1, said2]})
        # the second listen agrees with Whisper: the first listen's change is dropped
    return fixes, doubts


def apply(clip, fixes):
    """Put the said words in place of the misheard ones (each keeps its timing); returns the fixes applied."""
    done = []
    for f in fixes:
        said, heard = f["said"].split(), f["heard"].split()
        k = _at(clip["words"], f["start"])
        if k is None or not said or not heard:
            continue
        old = clip["words"][k:k + len(heard)]
        if len(said) == len(old):
            for w, word in zip(old, said):
                w["w"] = word
        else:  # a different word count ("a make her" -> "AmEx card"): the said words share the heard words' time
            a, b = old[0]["s"], old[-1]["e"]
            step = (b - a) / len(said)
            clip["words"][k:k + len(old)] = [dict(old[0], w=word, s=round(a + j * step, 2), e=round(a + (j + 1) * step, 2))
                                             for j, word in enumerate(said)]
        done.append(f"{f['heard']} -> {f['said']}")
    for w in clip["words"]:
        clean = censor(w["w"])
        if clean != w["w"]:
            done.append(f"{w['w']} -> {clean} (censored)")
            w["w"] = clean
    return done


SWEARS = re.compile(r"(motherf|f)(u)(ck)|(sh)(i)(t)|(b)(i)(tch)|(c)(u)(nt)|(d)(i)(ck)|(p)(u)(ssy)|(n)(i)(gg)", re.I)


def censor(word):
    """Captions show swears the common way: the first vowel becomes * (f*ck, f*cking, sh*t)."""
    return SWEARS.sub(lambda m: next(g for g in m.groups() if g) + "*" +
                      [g for g in m.groups() if g][2], word)
