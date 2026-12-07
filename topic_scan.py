"""Topic scan (templates/shorts-method.md, v11): every famous name in an episode -> the public's question -> the
TOP 3 Short scripts (cut-and-join lines with source times, hook + 5 options, retell, b-roll per line, 12-rule
self-check), then the method's final gate in code. One Gemini call (text only), a second only to fix gate fails.

    python topic_scan.py "<campaign>" [<youtube url or captions .md> ...] [--top 3] [--avoid "<topic already clipped>"]

No arguments = every previews/captions/*.md (fetched first from resource-materials/videos.txt when there are none).
Saves previews/topics/<stamp>.md + .json. The campaign card wins: only_sources, banned items, length.
Every script line is then matched word by word to a quick local Whisper of the source (the clean local copy in
resource-materials when there is one; its offset to the YouTube captions is found by matching words, never a fixed
number): each script gets exact word-level pieces (cut words left out) + the ready context_clip.py command.

    python topic_scan.py "<campaign>" --align previews/topics/<stamp>.json [--pick 2]   # again, after a line edit
"""
import argparse
import difflib
import json
import re
import sys
import time
from pathlib import Path

import find_moments as fm
import progress

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
EDGE_S = (0.10, 0.12)  # air kept before the first / after the last word of a piece (never into a cut word)

ROOT = Path(__file__).resolve().parent
METHOD = ROOT / "templates" / "shorts-method.md"
MAX_WORDS = 65
SETUP_RE = re.compile(r"^\s*(so+,? |um+|uh+|okay|ok,? |well,? |yeah,? |you know|a lot of people|there'?s a funny|speaking of|"
                      r"this reminds me|back in|when i was|i remember|funny story|let me tell you|basically)", re.I)
REASON_RE = re.compile(r"\b(because|the reason|that'?s why|which is why|turns out|the answer)\b", re.I)
TITLE_MAX = 100  # YouTube title = "hook emoji @tags #hashtags" (the card's title_must_have)
OPTIONAL = ("really", "actually", "just", "very", "secret", "simple", "exactly", "truly", "weird", "little", "crazy",
            "insane", "huge")  # hook words dropped first when the title is too long (never a tag, never the name)
FILLER = set("um uh like you know so and yeah mhm okay ok well i mean right".split())
STOP = set("the a an and or but of to in on at for with is are was were be been it its this that these those he she they "
           "his her their them you your we our i me my not no so as by from what why how who when did does do just like "
           "about into than then there here have has had will would could should can".split())

LINE = {"type": "object", "properties": {
    "speaker": {"type": "string", "description": "who says it (name or role)"},
    "text": {"type": "string", "description": "the words EXACTLY as in the transcript (fillers cut), no paraphrase"},
    "source_start_s": {"type": "number"}, "source_end_s": {"type": "number"},
    "broll_idea": {"type": "string", "description": "one picture that shows exactly this line (person, brand, product, place, scene)"}},
    "required": ["speaker", "text", "source_start_s", "source_end_s", "broll_idea"]}
SCRIPT = {"type": "object", "properties": {
    "rank": {"type": "integer"},
    "source_url": {"type": "string", "description": "the link of the transcript these lines come from (one video per Short)"}, "name": {"type": "string", "description": "the famous name/brand the Short is about"},
    "angle": {"type": "string"}, "public_question": {"type": "string"},
    "image_vs_reality": {"type": "boolean"},
    "hook": {"type": "string", "description": "= title: the shock or question plainly, never the answer, one emoji at the end"},
    "hook_options": {"type": "array", "items": {"type": "string"}, "description": "5 hook options"},
    "lines": {"type": "array", "items": LINE},
    "retell": {"type": "string", "description": "a stranger retells the clip in one sentence"},
    "why_top": {"type": "string"},
    "self_check": {"type": "array", "items": {"type": "object", "properties": {
        "rule": {"type": "integer"}, "passed": {"type": "boolean"}, "note": {"type": "string"}},
        "required": ["rule", "passed", "note"]}, "description": "the 12 rules of section F, after rewriting until all pass"}},
    "required": ["rank", "source_url", "name", "angle", "public_question", "image_vs_reality", "hook", "hook_options", "lines",
                 "retell", "why_top", "self_check"]}
SCHEMA = {"type": "object", "properties": {
    "names": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "kind": {"type": "string", "description": "person / brand / show / company / news"},
        "times": {"type": "array", "items": {"type": "string"}, "description": "mm:ss of each mention"},
        "public_question": {"type": "string"}, "curiosity": {"type": "integer", "description": "1-10 public curiosity x fame"}},
        "required": ["name", "kind", "times", "public_question", "curiosity"]}},
    "image_vs_reality": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "time": {"type": "string"}, "summary": {"type": "string"}},
        "required": ["name", "time", "summary"]}},
    "scripts": {"type": "array", "items": SCRIPT}},
    "required": ["names", "image_vs_reality", "scripts"]}
FIX_SCHEMA = {"type": "object", "properties": {"scripts": {"type": "array", "items": SCRIPT}}, "required": ["scripts"]}

PROMPT = """You write YouTube Shorts scripts from a podcast transcript, following THE METHOD below exactly.

THE METHOD:
{method}

CAMPAIGN RULES (they win over the method; never break them):
{rules}
{card}
ALREADY MADE (never repeat these moments or angles):
{made}

THE TRANSCRIPT(S): each line is [seconds | mm:ss] text. Auto-captions: no speaker names, so tell speakers apart by
what they say ({creator}).
{transcripts}

Do sections A, A2, B, C, C2, D, E and F of the method. Return:
- names: EVERY famous name, brand, show, company or news story mentioned (even once), with mm:ss, the public's
  question about it and a curiosity score (1-10), most curious first.
- image_vs_reality: every passage contrasting a famous person's public image with who they really are.
- scripts: the TOP {top} Shorts, ranked by public curiosity and fame. Each line's text is copied word for word from the
  transcript (cut fillers and words freely, never add or change words) with its real source_start_s/source_end_s
  (seconds, from the transcript times); lines in their real order. Line 1 SAYS the famous name. MAX {max_words}
  words in all lines together (count them), and at least {min_s:g} s spoken (about {min_words} words: add a real
  setup line of the same answer BEFORE the answer when short). The answer is said once, as the last line. hook_options = 5 hooks, each
  max {hook_max} characters with its emoji (the YouTube title = hook + "{tags}", max 100 characters).
  self_check = all 12 rules of section F, each passed after you rewrote the script until it passes."""

FIX_PROMPT = """These Shorts scripts failed the method's final gate (section G, checked by code). Rewrite ONLY to fix
the listed problems, still following THE METHOD and copying every line word for word from the transcript with its
real source times. Return all {n} scripts in the same order. Every hook and hook option max {hook_max} characters
with its emoji (title = hook + "{tags}", max 100).

THE METHOD:
{method}

GATE PROBLEMS:
{problems}

SCRIPTS:
{scripts}

THE TRANSCRIPT(S):
{transcripts}"""


def mmss(t):
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def read_md(f):
    """A captions .md (find_moments --captions): (title, url, [(seconds, text)])."""
    lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    title = lines[0].lstrip("# ").strip() if lines else f.stem
    url = next((ln.strip() for ln in lines[:4] if ln.startswith("http")), "")
    rows = []
    for ln in lines:
        m = re.match(r"\s*(\d+(?:\.\d+)?)\s{2,}(.+)", ln)
        if m:
            rows.append((float(m.group(1)), m.group(2).strip()))
    return title, url, rows


def transcripts(campaign, specs, t0):
    out_dir = campaign / "previews" / "captions"
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for s in specs:
        if s.startswith("http"):
            files.append(fm.caption_file(s, out_dir) or fm.fail(f"No captions for {s}"))
        elif Path(s).suffix.lower() in VIDEO_EXT and Path(s).is_file():
            import gemini_watch
            gemini_watch.cached_local_transcript(s, campaign=campaign.name)
            files.append(out_dir / f"{Path(s).stem}.md")
        else:
            p = Path(s) if Path(s).is_absolute() else (campaign / s if (campaign / s).is_file() else Path.cwd() / s)
            files.append(p if p.is_file() else fm.fail(f"No such captions file: {s}"))
    if not files:
        files = sorted(out_dir.glob("*.md")) or fm.captions(campaign, t0)
    return [(f, *read_md(f)) for f in files]


def allowed(docs, card):
    """The campaign card's only_sources: keep the transcripts whose title or link names one of them."""
    only = [s.lower() for s in (card or {}).get("only_sources", [])]
    if not only:
        return docs, []
    keep = [d for d in docs if any(o in (d[1] + " " + d[2]).lower() for o in only)]
    if not keep:
        return docs, [f"only_sources {only}: no transcript title/link matches; check by hand that this is the allowed episode"]
    return keep, [f"skipped (not in only_sources): {d[1]}" for d in docs if d not in keep]


def already_made(campaign):
    f = campaign / "status.md"
    rows = [ln for ln in f.read_text(encoding="utf-8").splitlines() if ln.startswith("| 1")] if f.is_file() else []
    return [ln.split("|")[3].strip() for ln in rows if re.search(r"\| (final|final edit|build|uploaded|submitted|live) \|", ln)]


def words(text):
    return re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", text.lower())


def found_in(line, rows):
    """How much of the line is in the transcript near its source times, word for word (0-1)."""
    a, b = line["source_start_s"] - 8, line["source_end_s"] + 8
    near = words(" ".join(t for s, t in rows if a <= s <= b))
    mine = words(line["text"])
    if not mine:
        return 0.0
    hit = sum(m.size for m in difflib.SequenceMatcher(None, mine, near, autojunk=False).get_matching_blocks())
    return hit / len(mine)


def secs(t):
    parts = [float(x) for x in t.split(":")]
    return sum(x * 60 ** k for k, x in enumerate(reversed(parts)))


def no_clip(campaign, rules):
    """Do-not-clip ranges from the rules ("- Ep 2: 21:06-22:29 (...)", "Webinar: nothing from 40:47 on"), per video id,
    the episode number matched to its link in resource-materials/footage-links.md. {video id: [(a, b)]}."""
    links = campaign / "resource-materials" / "footage-links.md"
    links = links.read_text(encoding="utf-8", errors="replace") if links.is_file() else ""
    ids = {}
    for ln in links.splitlines():
        m = re.search(r"(?:youtu\.be/|v=)([\w-]{11})", ln)
        ep = re.search(r"\bEp\.?\s*(\d+)|\b(webinar)", ln, re.I)
        if m and ep:
            ids.setdefault((ep.group(1) or "webinar").lower(), m.group(1))
    out = {}
    for ln in rules.splitlines():
        m = re.match(r"\s*-?\s*(?:Ep\.?\s*(\d+)|(Webinar))[^:]*:\s*(.+)", ln, re.I)
        if not m or (m.group(1) or "webinar").lower() not in ids:
            continue
        rest, vid = m.group(3), ids[(m.group(1) or "webinar").lower()]
        T = r"\d{1,2}(?::\d{2}){1,2}"
        for a, b in re.findall(rf"({T})\s*-\s*({T}|end)", rest):
            out.setdefault(vid, []).append((secs(a), 1e9 if b == "end" else secs(b)))
        for a in re.findall(rf"from ({T}) on", rest):
            out.setdefault(vid, []).append((secs(a), 1e9))
    return out


def title_of(hook, card):
    return " ".join([hook.strip()] + list((card or {}).get("title_must_have", [])))


def hook_max(card):
    """Characters a hook may have (its emoji included) so hook + the card's title tags fit in 100."""
    return TITLE_MAX - fm.studio_len(title_of("", card))


def fit_hook(hook, card):
    """The hook with OPTIONAL words dropped (first one found, again and again) until its title fits in 100."""
    parts = hook.split()
    while fm.studio_len(title_of(" ".join(parts), card)) > TITLE_MAX:
        k = next((i for i, w in enumerate(parts[:-1]) if re.sub(r"\W", "", w.lower()) in OPTIONAL), None)
        if k is None:
            break
        parts.pop(k)
        if k == 0 and parts:
            parts[0] = parts[0][:1].upper() + parts[0][1:]
    return " ".join(parts)


def fit_hooks(s, card):
    """Trims the hook and its options to fit the title; [(hook, title characters)] per option, the hook first."""
    s["hook"] = fit_hook(s["hook"], card)
    s["hook_options"] = [fit_hook(h, card) for h in s.get("hook_options", [])]
    s["title_chars"] = [[h, fm.studio_len(title_of(h, card))] for h in [s["hook"]] + [h for h in s["hook_options"] if h != s["hook"]]]
    return s["title_chars"]


def shorten_hooks(scripts, card, gem, t0):
    """Hooks still over the title limit after fit_hook: one short Gemini text call rewrites only those to fit
    (same meaning, emoji kept); a rewrite that still does not fit keeps the old hook (the gate lists it)."""
    n = hook_max(card)
    long_ = sorted({h for s in scripts for h in [s["hook"]] + s.get("hook_options", []) if len(h) > n})
    if not long_:
        return
    schema = {"type": "object", "properties": {"hooks": {"type": "array", "items": {"type": "string"}}}, "required": ["hooks"]}
    try:
        new = fm.ask(gem or fm.client(), [{"type": "text", "text": f"Shorten each YouTube Shorts hook below to at most {n} characters "
                            "(its emoji included), keeping its meaning, the famous name and the emoji right after the last "
                            "word (no space). Plain words people know. Return them in the same order.\n" +
                            "\n".join(long_)}], schema, "Gemini shortens hooks to fit the title", t0)["hooks"]
    except Exception as e:
        fm.say(f"  hook shortening failed ({str(e)[:80]}): the gate lists the long hooks")
        return
    to = {a: b.strip() for a, b in zip(long_, new) if b.strip() and len(b.strip()) <= n}
    for s in scripts:
        s["hook"] = to.get(s["hook"], s["hook"])
        s["hook_options"] = [to.get(h, h) for h in s.get("hook_options", [])]


def gate(s, rows, card, made, banned_ranges=None):
    """Section G in code: line 1 (setup? famous name said?), word count, answer last and once, real lines in
    order, the hook not giving the answer away, the title (hook + tags) in 100 characters, banned items,
    already-made moments. Problem lines, [] = PASS. (The spoken length is checked after the word alignment.)"""
    out, lines = [], s["lines"]
    if not lines:
        return ["no lines"]
    for k, (h, n) in enumerate(fit_hooks(s, card)):
        if n > TITLE_MAX:
            out.append(f"{'hook' if k == 0 else 'hook option'} '{h}': title {n} characters with the tags (max "
                       f"{TITLE_MAX}): write it in {hook_max(card)} characters or fewer (emoji included), never drop a tag")
    n = sum(len(words(ln["text"])) for ln in lines)
    s["word_count"] = n
    if n > MAX_WORDS:
        out.append(f"{n} words (max {MAX_WORDS}): cut a line or words inside lines")
    first = lines[0]["text"]
    if SETUP_RE.search(first):
        out.append(f"line 1 looks like setup/filler ('{first[:50]}'): run the DELETE TEST, start on the name + action")
    name_bits = [w for w in words(s["name"]) if len(w) > 2 and w not in STOP]
    if name_bits and not any(w in words(first) for w in name_bits):
        out.append(f"line 1 does not SAY '{s['name']}' (not 'he/she/it'): start on a line that names them")
    for k, ln in enumerate(lines[1:-1], 2):
        if REASON_RE.search(ln["text"]):
            out.append(f"line {k} gives a reason before the last line ('{REASON_RE.search(ln['text']).group(0)}'): "
                       "the answer comes once, as the last line")
    last = set(words(lines[-1]["text"])) - set(words(" ".join(ln["text"] for ln in lines[:-1]))) - STOP - set(name_bits)
    give = [w for w in last if len(w) > 3 and w in words(s["hook"])]
    if give:
        out.append(f"the hook gives the answer away ({', '.join(give)} from the last line): hook = the question/setup")
    for k, (x, y) in enumerate(zip(lines, lines[1:]), 2):
        if y["source_start_s"] < x["source_start_s"] - 0.5:
            out.append(f"line {k} comes before line {k - 1} in the episode: keep the real order")
    for k, ln in enumerate(lines, 1):
        f = found_in(ln, rows)
        ln["found"] = round(f, 2)
        if f < 0.7:
            out.append(f"line {k} is only {f:.0%} word for word in the transcript near {mmss(ln['source_start_s'])}: "
                       "copy the real words and times")
    vid = re.search(r"(?:youtu\.be/|v=)([\w-]{11})", s.get("source_url", ""))
    for k, ln in enumerate(lines, 1):  # the rules' times are the clean files; the YouTube copy runs up to ~40 s later
        for a, b in (banned_ranges or {}).get(vid.group(1) if vid else "", []):
            if ln["source_start_s"] < b + 40 and ln["source_end_s"] > a:
                out.append(f"line {k} ({mmss(ln['source_start_s'])}) is near a do-not-clip range {mmss(a)}-"
                           f"{'end' if b > 1e8 else mmss(b)} (rules times + YouTube offset): check the rules, pick other lines")
    if len({ln["speaker"].lower() for ln in lines}) > 2:
        out.append("more than 2 speakers")
    if len(s.get("hook_options", [])) < 5:
        out.append("fewer than 5 hook options")
    text = " ".join([s["hook"]] + [ln["text"] + " " + ln["broll_idea"] for ln in lines]).lower()
    for b in (card or {}).get("banned", []):
        keys = [w for w in words(b) if len(w) > 4 and w not in STOP]
        if any(re.search(rf"\b{re.escape(k)}", text) for k in keys):
            out.append(f"check banned item by hand: '{b}'")
    for m in made:
        mk = {w for w in words(m) if len(w) > 4 and w not in STOP and w not in name_bits}
        if len(mk & set(words(s["hook"] + " " + s["angle"]))) >= 2:
            out.append(f"looks like a clip already made: '{m[:70]}'")
    return out


def source_for(campaign, url, title):
    """The clean local copy of a YouTube episode in resource-materials (its 'Ep N' line in footage-links.md, or the
    closest file name to the title), else the YouTube link itself."""
    vids = [p for p in fm.files_in(campaign / "resource-materials") if p.suffix.lower() in VIDEO_EXT]
    vid = re.search(r"(?:youtu\.be/|v=)([\w-]{11})", url or "")
    links = campaign / "resource-materials" / "footage-links.md"
    for ln in links.read_text(encoding="utf-8", errors="replace").splitlines() if links.is_file() and vid else []:
        ep = re.search(r"\bEp\.?\s*(\d+)", ln, re.I)
        if vid.group(1) in ln and ep:
            hit = [p for p in vids if re.search(rf"\b(?:ep|episode)\.?\s*0*{ep.group(1)}\b", p.stem, re.I)]
            if len(hit) == 1:
                return hit[0]
    best = max(vids, key=lambda p: difflib.SequenceMatcher(None, p.stem.lower(), title.lower()).ratio(), default=None)
    if best and difflib.SequenceMatcher(None, best.stem.lower(), title.lower()).ratio() > 0.6:
        return best
    return url


def pcm(inp, a, d, rate=16000):
    import subprocess
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, a):.2f}", "-t", f"{d:.2f}", "-i", str(inp), "-ac", "1",
                          "-ar", str(rate), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def stream_url(url, cache):
    import subprocess
    if url not in cache:
        r = subprocess.run(["yt-dlp", "--no-playlist", "-g", "-f", "ba/b", url], capture_output=True, text=True)
        cache[url] = r.stdout.split()[0] if r.stdout.split() else None
    return cache[url]


def offset_of(local, url, t, cache):
    """Seconds to add to a YouTube caption time to land in the local file, by matching the sound itself (20 s of the
    YouTube audio against 85 s of the local file, FFT cross-correlation, ~15 s), saved per file + video."""
    import numpy as np
    f = ROOT / ".cache" / "source-offsets.json"
    saved = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    vid = re.search(r"(?:youtu\.be/|v=)([\w-]{11})", url)
    key = f"{Path(local).name}|{vid.group(1) if vid else url}"
    if key in saved:
        return saved[key]
    s = stream_url(url, cache)
    if not s:
        return None
    y = pcm(s, t - 2, 20, 8000)
    a = max(0.0, t - 60)
    x = pcm(local, a, 85, 8000)
    if len(y) < 8000 * 5 or len(x) <= len(y):
        return None
    n = 1 << int(np.ceil(np.log2(len(x) + len(y))))
    c = np.abs(np.fft.irfft(np.fft.rfft(x, n) * np.conj(np.fft.rfft(y, n)), n)[:len(x) - len(y)])
    k = int(np.argmax(c))
    if c[k] < 20 * c.mean():  # no clear match: the words decide (wide Whisper window)
        return None
    saved[key] = round(a + k / 8000 - max(0.0, t - 2), 2)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return saved[key]


def hear(src, a, b, hints, cache):
    """Whisper words (source seconds) of [a, b] of a local file or a YouTube link, and the 16 kHz sound itself."""
    import reference_analysis as ra
    a = max(0.0, round(a, 1))
    x = pcm(stream_url(str(src), cache) if str(src).startswith("http") else src, a, b - a)
    return [dict(w, s=round(w["s"] + a, 2), e=round(w["e"] + a, 2)) for w in ra.transcribe_audio(x, hints)], x, a


def quiet_point(x, a0, lo, hi):
    """The quietest 10 ms inside [lo, hi] (source seconds; x starts at a0): where a cut never takes a sound in half."""
    import numpy as np
    i, j = int((lo - a0) * 16000), int((hi - a0) * 16000)
    if j - i < 320 or i < 0 or j > len(x):
        return None
    env = np.sqrt(np.convolve(x[i:j].astype(np.float64) ** 2, np.ones(160) / 160, mode="valid"))
    return round(lo + (int(np.argmin(env)) + 80) / 16000, 3)


def loud(x, a0, t):
    """The 20 ms around a cut point still carry voice (over 25% of the window's speech level): a half word there."""
    import numpy as np
    i = int((t - a0) * 16000)
    if i < 160 or i + 160 > len(x):
        return False
    speech = np.sqrt(np.mean(x[np.abs(x) > 0.02] ** 2)) if np.any(np.abs(x) > 0.02) else 0.0
    return bool(speech and np.sqrt(np.mean(x[i - 160:i + 160] ** 2)) > 0.25 * speech)


def match_line(line, heard, x, a0):
    """The heard words that ARE this line, as pieces: words said but not in the line (fillers the script cut) split
    it; a line word heard differently (a mishear) stays. Each edge sits on the quietest point between the kept word
    and its neighbour. (pieces [(a, b, text)], kept words, missing line words, coverage, tight joins)."""
    mine, keys = words(line), [" ".join(words(w["w"])) for w in heard]
    ops = difflib.SequenceMatcher(None, mine, keys, autojunk=False).get_opcodes()
    eq = [o for o in ops if o[0] == "equal"]
    if not eq:
        return [], [], mine, 0.0, []
    first, last = eq[0][3], eq[-1][4]
    keep, missing = set(), []
    for op, i1, i2, j1, j2 in ops:
        if op == "equal" or (op == "replace" and j2 - j1 <= i2 - i1 + 1):
            keep.update(j for j in range(j1, j2) if first <= j < last)
        if op == "delete" or (op == "replace" and j2 - j1 > i2 - i1 + 1):
            missing += mine[i1:i2]
    runs = []
    for j in sorted(keep):
        if runs and j == runs[-1][-1] + 1:
            runs[-1].append(j)
        else:
            runs.append([j])
    pieces, tight = [], []
    for r in runs:
        w0, w1 = heard[r[0]], heard[r[-1]]
        before = heard[r[0] - 1]["e"] if r[0] > 0 else w0["s"] - 0.3
        after = heard[r[-1] + 1]["s"] if r[-1] < len(heard) - 1 else w1["e"] + 0.3
        lo, hi = max(before + 0.01, w0["s"] - 0.15), w0["s"] - 0.01
        a = quiet_point(x, a0, lo, hi) if hi - lo > 0.03 else None
        lo2, hi2 = w1["e"] + 0.01, min(after - 0.01, w1["e"] + 0.15)
        b = quiet_point(x, a0, lo2, hi2) if hi2 - lo2 > 0.03 else None
        if r[0] > 0 and a is not None and loud(x, a0, a):
            tight.append(f"start {a:.2f} cuts into sound ('{heard[r[0] - 1]['w']}|{w0['w']}' run together)")
        if r[-1] < len(heard) - 1 and b is not None and loud(x, a0, b):
            tight.append(f"end {b:.2f} cuts into sound ('{w1['w']}|{heard[r[-1] + 1]['w']}' run together)")
        pieces.append((round(a if a is not None else max(before, w0["s"] - EDGE_S[0]), 2),
                       round(b if b is not None else min(after, w1["e"] + EDGE_S[1]), 2),
                       " ".join(heard[j]["w"] for j in r)))
    hit = sum(o[2] - o[1] for o in eq)
    return pieces, [heard[j] for j in sorted(keep)], missing, hit / max(1, len(mine)), tight


def align_script(campaign, s, docs, hints, cache):
    """Exact word-level source pieces for one script + the context_clip.py command (s['cut'])."""
    vid = re.search(r"(?:youtu\.be/|v=)([\w-]{11})", s.get("source_url", ""))
    doc = next((d for d in docs if vid and vid.group(1) in d[2]), None)
    url = doc[2] if doc else s.get("source_url", "")
    src = s.get("verified_source") or source_for(campaign, url, doc[1] if doc else s.get("name", ""))
    local = not str(src).startswith("http")
    off = (offset_of(src, url, s["lines"][0]["source_start_s"], cache)
           if url.startswith("http") and not s.get("verified_source") else 0.0) if local else 0.0
    notes, pieces, said = [], [], []
    for k, ln in enumerate(s["lines"], 1):
        a, b = (ln["source_start_s"] - 45, ln["source_end_s"] + 15) if off is None else \
            (ln["source_start_s"] + off - 3, ln["source_end_s"] + off + 3)
        heard, x, a0 = hear(src, a, b, hints, cache)
        got, kept, missing, cover, tight = match_line(ln["text"], heard, x, a0)
        if kept and off is None:
            off = round(kept[0]["s"] - ln["source_start_s"], 2)
        ln.update(cut_pieces=[list(p[:2]) for p in got], heard=" ".join(w["w"] for w in kept), found_words=round(cover, 2))
        if cover < 0.8:
            notes.append(f"line {k}: only {cover:.0%} of its words heard in the source ({' '.join(missing[:8])}): check by ear")
        elif missing:
            notes.append(f"line {k}: not heard: {' '.join(missing)}")
        notes += [f"line {k}: {t}: listen to that edge" for t in tight]
        ln["_pieces"], ln["_heard"] = got, heard
        pieces += got
        said += kept
    merged = []
    for p in sorted(pieces):  # touching pieces (a line that runs straight into the next) are one piece
        if merged and p[0] <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], p[1]), merged[-1][2] + " " + p[2])
        else:
            merged.append(p)
    name = re.sub(r"[^a-z0-9]+", "_", s["name"].lower()).strip("_")[:20] or "clip"
    name = f"{name}_r{s['rank']}"
    where = Path(src).as_posix() if local else str(src)
    cmd = f'python context_clip.py "{campaign.name}" "{where}" {name} ' + " ".join(f"{x:.2f}-{y:.2f}" for x, y, _ in merged)
    spoken = 0.0  # first word start to last word end in each piece (the air at its edges left out)
    for x, y, _ in merged:
        inside = [w for w in said if x - 0.01 <= (w["s"] + w["e"]) / 2 <= y + 0.01]
        spoken += max(w["e"] for w in inside) - min(w["s"] for w in inside) if inside else 0.0
    s["cut"] = {"source": where, "offset_s": off, "pieces": [list(p[:2]) for p in merged],
                "piece_text": [p[2] for p in merged], "length_s": round(sum(y - x for x, y, _ in merged), 2),
                "spoken_s": round(spoken, 2),
                "clip": f"previews/ctx_{name}.mp4", "command": cmd, "notes": notes}
    return s["cut"]


def listen_pieces(scripts, cache, t0):
    """A neutral Gemini listen of every line as it will be cut (its pieces joined, as the viewer hears it; one sound
    per request, all at once): a word the line should not have (a doubled 'the the', a half 'l-' of a cut word, a
    'Mhm' from the other voice heard as 'and')."""
    import prebuild
    jobs = []
    for s in scripts:
        src = s["cut"]["source"]
        for k, ln in enumerate(s["lines"], 1):
            if ln.get("_pieces"):
                jobs.append((s, k, ln, stream_url(src, cache) if src.startswith("http") else src))
    if not jobs:
        return
    padded = []  # a short line is heard with the words around it (>= 3 s: 2 s listens came back as nonsense)
    for s, k, ln, src in jobs:
        parts, pre, post = prebuild.pad_parts([p[:2] for p in ln["_pieces"]])
        a0, b0 = ln["_pieces"][0][0], ln["_pieces"][-1][1]
        around = ln.get("_heard") or []
        lead = [w["w"] for w in around if a0 - pre <= (w["s"] + w["e"]) / 2 < a0]
        tail = [w["w"] for w in around if b0 < (w["s"] + w["e"]) / 2 <= b0 + post]
        padded.append((parts, words(" ".join(lead)), words(" ".join(tail))))
    heard = prebuild.neutral_listen([(j[3], p[0]) for j, p in zip(jobs, padded)], t0)
    for (s, k, ln, _), (_, lead, tail), (said, said2) in zip(jobs, padded, heard):
        want = lead + words(" ".join(p[2] for p in ln["_pieces"])) + tail
        if said is None and said2 is None:
            s["cut"]["notes"].append(f"line {k}: not heard (Gemini and OpenAI errors), listen by ear")
            continue
        fail, check = prebuild.two_ears(want, said, said2)
        say = lambda kind, w, i: (f"'{w}' cut" if kind == "cut" else f"'{w}' after '{want[i - 1]}'" if i else f"'{w}' at the start")
        if fail:
            s["cut"]["notes"].append(f"line {k}: both ears hear " + ", ".join(say(*x) for x in fail) +
                                     f" (Gemini: '{said}'; OpenAI: '{said2}'): change the line's words (drop the word that is "
                                     "really the other voice / the doubled one), then --align again")
        for x, ear in check:
            src_t = ln["_pieces"][0][0]
            s["cut"]["notes"].append(f"line {k}: CHECK BY EAR: {ear} alone hears {say(*x)} (line from {src_t:.2f} s source; "
                                     f"Gemini: '{said}'; OpenAI: '{said2}'): listen, not a fail")


def spoken_range(card):
    """Spoken length allowed: T15's range (11-21 s, Epiphany hits run 10-21 s), the card's own minimum when higher."""
    lay = json.loads((ROOT / "templates" / "layouts.json").read_text(encoding="utf-8"))["T15"]
    lo, hi = lay.get("length_s") or (0, 1e9)
    return max(lo, ((card or {}).get("length_s") or [0])[0]), hi


def min_spoken(card):
    return spoken_range(card)[0]


def answer_units(s, rows):
    """The caption words from line 1 to the last line, each with its estimated caption time and whether a new
    speaker starts on it ('>>')."""
    a, b = s["lines"][0]["source_start_s"] - 2, s["lines"][-1]["source_end_s"] + 5
    rows = [r for r in rows if a <= r[0] <= b]
    units = []
    for i, (t, text) in enumerate(rows):
        t1 = rows[i + 1][0] if i + 1 < len(rows) else t + 2.0
        new_speaker = text.lstrip().startswith(">>")
        raw = text.replace(">>", " ").split()
        for k, tok in enumerate(raw):
            for n, w in enumerate(words(tok)):
                units.append({"w": w, "t": t + (t1 - t) * k / max(1, len(raw)), "row_end": t1,
                              "raw": tok if n == 0 else "", "speaker": new_speaker and k == 0 and n == 0})
    return units


def extensions(s, rows):
    """Real words of the same answer the script cut BETWEEN two of its lines (2+ real words, same speaker): the
    setup/build before the payoff. Never words after the last line (the answer stays the last line).
    [(line index it joins, text, new source_end_s, estimated seconds)] in script order."""
    units = answer_units(s, rows)
    mine = [(k, w) for k, ln in enumerate(s["lines"]) for w in words(ln["text"])]
    sm = difflib.SequenceMatcher(None, [w for _, w in mine], [u["w"] for u in units], autojunk=False)
    at = {}
    for i, j, n in sm.get_matching_blocks():
        for d in range(n):
            at.setdefault(mine[i + d][0], []).append(j + d)
    if len(at) < len(s["lines"]):
        return []
    out = []
    for k in range(len(s["lines"]) - 1):
        gap = units[max(at[k]) + 1:min(at[k + 1])]
        real = [u for u in gap if u["w"] not in FILLER]
        if len(real) >= 2 and not any(u["speaker"] for u in gap) and gap[-1]["t"] - gap[0]["t"] < 8:
            out.append((k, " ".join(u["raw"] for u in gap if u["raw"]),
                        max(s["lines"][k]["source_end_s"], gap[-1]["row_end"] + 1.0), units[min(at[k + 1])]["t"] - gap[0]["t"]))
    return out


def extend_short(campaign, s, docs, hints, cache, card, regate):
    """The script spoken under the minimum: the real words it cut between its lines (before the payoff) are put
    back and the cut is aligned again, then the FULL gate runs again (<=65 words, answer once as the last line,
    line 1 names them...). A new gate problem, still short or over the maximum = everything put back as it was
    and a TOO SHORT gate line (the pick is not offered as-is)."""
    import copy
    lo, hi = spoken_range(card)
    s["gate"] = [g for g in s.get("gate", []) if not g.startswith("TOO SHORT")]
    if s["cut"]["spoken_s"] >= lo - 0.05:
        return
    was = s["cut"]["spoken_s"]
    before = copy.deepcopy({k: s[k] for k in ("lines", "cut", "gate", "hook", "hook_options") if k in s})
    old_gate = set(before["gate"])
    todo = extensions(s, rows_of(docs, s))
    added = []
    for _ in range(3):
        short = lo - s["cut"]["spoken_s"]
        if short <= 0 or not todo:
            break
        est = 0.0
        while todo and est < short + 0.3:
            k, more, end, secs = todo.pop(0)
            ln = s["lines"][k]
            ln["text"] = (ln["text"].rstrip().rstrip(".") if more[:1].islower() else ln["text"].rstrip()) + " " + more
            ln["source_end_s"] = round(end, 1)
            ln["extended"] = (ln.get("extended", "") + " + " + more).strip(" +")
            added.append(f"line {k + 1} + '{more}'")
            est += secs
        align_script(campaign, s, docs, hints, cache)
    why = []
    if added:
        new_gate = regate(s)
        why = [g for g in new_gate if g not in old_gate and not g.startswith("check banned")]
        if s["cut"]["spoken_s"] < lo - 0.05:
            why.append(f"still {s['cut']['spoken_s']:.2f} s")
        if s["cut"]["spoken_s"] > hi + 0.05:
            why.append(f"{s['cut']['spoken_s']:.2f} s is over {hi:g} s")
        if not why:
            s["gate"] = new_gate
            s["cut"]["notes"].insert(0, f"LENGTH: {was:.2f} s spoken was short: put back the real words cut between its "
                                        f"lines ({'; '.join(added)}): now {s['cut']['spoken_s']:.2f} s, {s['word_count']} "
                                        "words, gate run again; read the lines again")
            return
        s.update(copy.deepcopy(before))
    s["gate"].append(f"TOO SHORT: {was:.2f} s spoken (min {lo:g} s for T15/the card)" +
                     (f"; putting back the words cut between its lines broke the gate ({'; '.join(why)[:200]})" if added else "") +
                     ": pick another moment or add a real setup line by hand (then --align), not offered as-is")


def align_all(campaign, scripts, docs, t0):
    import campaign as card_tool
    import word_check as wc
    hints, cache = wc.load_hints(campaign), {}
    card = card_tool.load_card(campaign)
    rules = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                      if p.suffix.lower() in fm.TEXT_EXT)
    ranges = no_clip(campaign, rules)
    regate = lambda s: gate(s, rows_of(docs, s), card, [], ranges)  # already-made was checked by the scan
    for s in scripts:
        try:
            align_script(campaign, s, docs, hints, cache)
            extend_short(campaign, s, docs, hints, cache, card, regate)
        except Exception as e:  # a missing file or tool never loses the scan
            s["cut"] = {"error": str(e)[:200]}
    try:
        listen_pieces([s for s in scripts if s["cut"].get("pieces")], cache, t0)
    except Exception as e:
        for s in scripts:
            s["cut"].setdefault("notes", []).append(f"piece listen failed ({str(e)[:100]}): listen by ear")
    for s in scripts:
        for ln in s["lines"]:
            ln.pop("_pieces", None)
            ln.pop("_heard", None)
        cut = s["cut"]
        if cut.get("error"):
            fm.say(f"  #{s['rank']} exact cut failed: {cut['error']} (cut by the script's caption times, then check)")
            continue
        fm.say(f"  #{s['rank']} exact cut ({cut['length_s']:.1f} s, offset {cut['offset_s']} s, {fm.elapsed(t0)}): {cut['command']}")
        for n in cut["notes"]:
            fm.say(f"     {n}")


def transcript_text(docs):
    return "\n\n".join(f"# {title} ({url})\n" + "\n".join(f"[{s:.1f} | {mmss(s)}] {t}" for s, t in rows)
                       for f, title, url, rows in docs)


def verified_windows(path, docs):
    watch = json.loads(Path(path).read_text(encoding="utf-8"))
    source = Path(watch["source"])
    stat = source.stat()
    if (stat.st_size, stat.st_mtime_ns) != (watch["size"], watch["mtime_ns"]):
        fm.fail("STOP: the scanned source changed. Run the video scan again.")
    moments = [m for m in watch["moments"] if m.get("verified") is True]
    ranges = [(max(0, m["real_start_s"] - 14), m["real_end_s"] + 14) for m in moments]
    docs = [(f, title, url, [row for row in rows if any(a <= row[0] <= b for a, b in ranges)])
            for f, title, url, rows in docs if url == watch["url"]
            or (source_id(url) and source_id(url) == source_id(watch["url"]))]
    return watch, docs, moments, ranges


def source_id(url):
    match = re.search(r"(?:youtu\.be/|v=|/shorts/)([\w-]{11})", url or "")
    return match.group(1) if match else None


def inside_moment(script, url, ranges):
    source = script.get("source_url")
    lines = script.get("lines", [])
    return (source == url or (source_id(source) and source_id(source) == source_id(url))) and bool(lines) and any(
        all(a <= line["source_start_s"] <= line["source_end_s"] <= b for line in lines) for a, b in ranges)


def rows_of(docs, s):
    """The transcript rows of the script's own video (all rows when its link matches none)."""
    m = re.search(r"(?:youtu\.be/|v=)([\w-]{11})", s.get("source_url", ""))
    return next((d[3] for d in docs if m and m.group(1) in d[2]), [r for d in docs for r in d[3]])


def show(s, card):
    cut = s.get("cut") or {}
    fm.say(f"\n#{s['rank']} {s['name']} ({s.get('word_count')} words, {cut.get('spoken_s', '?')} s spoken): {s['hook']}")
    for h in [s["hook"]] + [h for h in s.get("hook_options", []) if h != s["hook"]]:
        n = fm.studio_len(title_of(h, card))
        fm.say(f"   title {n} chars{' (TOO LONG)' if n > TITLE_MAX else ''}: {h}")
    for ln in s["lines"]:
        fm.say(f"   {mmss(ln['source_start_s'])} {ln['text']}")
    fm.say("   gate: " + ("PASS" if not s["gate"] else " | ".join(s["gate"])))


def write_md(path, res, docs, notes, stamp, card=None):
    out = [f"# Topic scan {stamp}", "", "Sources: " + "; ".join(f"{t} ({u})" for _, t, u, _ in docs), ""]
    out += [f"- NOTE: {n}" for n in notes] + ([""] if notes else [])
    for s in res["scripts"]:
        out += [f"## #{s['rank']} {s['name']}: {s['angle']}", f"Source: {s.get('source_url', '')}",
                f"Question: {s['public_question']}",
                f"**Hook:** {s['hook']} (title {fm.studio_len(title_of(s['hook'], card))} characters with the tags, max 100)",
                "Hook options (title length):", *[f"{k}. {h} ({fm.studio_len(title_of(h, card))} chars)"
                                                  for k, h in enumerate(s["hook_options"], 1)],
                "", f"Lines ({s.get('word_count', '?')} words, {(s.get('cut') or {}).get('spoken_s', '?')} s spoken):"]
        out += [f"{k}. [{mmss(ln['source_start_s'])}-{mmss(ln['source_end_s'])} = {ln['source_start_s']:.1f}-"
                f"{ln['source_end_s']:.1f} s] {ln['speaker']}: \"{ln['text']}\"  (b-roll: {ln['broll_idea']})"
                for k, ln in enumerate(s["lines"], 1)]
        out += ["", f"Retell: {s['retell']}", f"Why top: {s['why_top']}",
                "Self-check: " + " ".join(f"{c['rule']}{'ok' if c['passed'] else 'FAIL'}" for c in sorted(s["self_check"], key=lambda c: c["rule"])),
                "Final gate (code): " + ("PASS" if not s["gate"] else ""), *[f"- {g}" for g in s["gate"]]]
        cut = s.get("cut") or {}
        if cut.get("command"):
            out += [f"Exact cut ({cut['length_s']:.1f} s, word times from the source, offset {cut['offset_s']} s): "
                    f"`{cut['command']}`", *[f"- {n}" for n in cut["notes"]]]
        elif cut.get("error"):
            out.append(f"Exact cut failed: {cut['error']}")
        out.append("")
    out += ["## Every name (most curious first)"]
    out += [f"- {n['name']} ({n['kind']}, {', '.join(n['times'][:4])}) {n['curiosity']}/10: {n['public_question']}"
            for n in sorted(res["names"], key=lambda n: -n["curiosity"])]
    out += ["", "## Image vs reality passages"] + [f"- {x['name']} {x['time']}: {x['summary']}" for x in res["image_vs_reality"]]
    path.write_text("\n".join(out), encoding="utf-8")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("campaign")
    ap.add_argument("sources", nargs="*", help="YouTube links or captions .md files (default: previews/captions/*.md)")
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--avoid", action="append", default=[], help="a topic/moment others already clipped (repeat)")
    ap.add_argument("--align", metavar="TOPIC_JSON", help="only redo the exact word cut of a saved scan (after a line edit)")
    ap.add_argument("--pick", type=int, help="with --align: only this script")
    ap.add_argument("--moments", action="append", help="verified video scan JSON from gemini_watch.py")
    args = ap.parse_args()
    t0 = time.time()
    campaign = fm.find_campaign(args.campaign)
    if args.align:
        f = Path(args.align) if Path(args.align).is_absolute() else (campaign / args.align if (campaign / args.align).is_file()
                                                                      else Path.cwd() / args.align)
        res = json.loads(f.read_text(encoding="utf-8"))
        docs = [(Path(d["file"]), *read_md(Path(d["file"]))) for d in res["sources"] if Path(d["file"]).is_file()]
        progress.log(campaign, "topic align start")
        import campaign as card_tool
        card = card_tool.load_card(campaign)
        rules = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                          if p.suffix.lower() in fm.TEXT_EXT)
        todo = [s for s in res["scripts"] if not args.pick or s["rank"] == args.pick]
        for s in todo:
            fit_hooks(s, card)
        for s in todo:  # the gate again (title fit); already-made was checked by the scan (this pick may be built now)
            s["gate"] = gate(s, rows_of(docs, s), card, [], no_clip(campaign, rules))
        align_all(campaign, todo, docs, t0)
        for s in todo:
            show(s, card)
        from tools_lock import atomic_write
        atomic_write(f, json.dumps(res, indent=2, ensure_ascii=False))
        write_md(f.with_suffix(".md"), res, docs, res.get("notes", []), res.get("stamp", ""), card)
        progress.log(campaign, f"topic align done ({fm.elapsed(t0)})")
        fm.say(f"Saved {f} (+ .md). Done in {fm.elapsed(t0)}")
        return
    progress.log(campaign, "topic scan: transcripts", 1, 3)
    import campaign as card_tool
    card = card_tool.load_card(campaign)
    docs, notes = allowed(transcripts(campaign, args.sources, t0), card)
    if not card:
        notes.append("no card.json: banned items and sources come only from campaign-rules/ (Gemini read them)")
    rules = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                      if p.suffix.lower() in fm.TEXT_EXT)
    creator = (campaign / "creator.md").read_text(encoding="utf-8") if (campaign / "creator.md").is_file() else "host + guest"
    made = already_made(campaign) + args.avoid
    method = METHOD.read_text(encoding="utf-8")
    taste_path = ROOT / "my-taste.md"
    if taste_path.is_file():
        method += "\n\nOWNER TASTE & ANTI-JAIL RULES (prioritize 11-14s high-comment moments):\n" + "\n".join(
            taste_path.read_text(encoding="utf-8", errors="replace").splitlines()[:40]
        )
    if args.moments:
        watched = [verified_windows(path, docs) for path in args.moments]
        docs = [doc for _, limited, _, _ in watched for doc in limited if doc[3]]
        if not docs:
            fm.fail("STOP: no verified video moments overlap the source captions.")
        evidence = [{"source_url": watch["url"], "moments": moments} for watch, _, moments, _ in watched if moments]
        method += ("\nDevelop scripts ONLY around these verified video moments. Keep each script together in one "
                   "provided caption window and preserve its exact source URL. Moments: "
                   + json.dumps(evidence, ensure_ascii=False))
    text = transcript_text(docs)
    fm.say(f"Topic scan {campaign.name}: {len(docs)} transcript(s), {sum(len(d[3]) for d in docs)} lines")
    gem = fm.client(enabled=True)
    progress.log(campaign, "topic scan: Gemini reads the episode", 2, 3)
    res = fm.ask(gem, [{"type": "text", "text": PROMPT.format(
        method=method, rules=rules or "none", made="\n".join(made) or "nothing yet", creator=creator.strip()[:600],
        card=("CAMPAIGN CARD: banned: " + "; ".join(card.get("banned", [])) + "; extra rules: " + "; ".join(card.get("extra_rules", []))
              if card else ""), transcripts=text, top=args.top, max_words=MAX_WORDS, min_s=min_spoken(card),
        min_words=round(min_spoken(card) * 2.6), hook_max=hook_max(card), tags=title_of("", card).strip())}], SCHEMA, "Gemini scans the topics", t0)
    ranges = no_clip(campaign, rules)
    if ranges:
        notes.append("do-not-clip ranges read from the rules: " + "; ".join(
            f"{v}: " + ", ".join(f"{mmss(a)}-{'end' if b > 1e8 else mmss(b)}" for a, b in r) for v, r in ranges.items()))
    rows_for = lambda s: rows_of(docs, s)
    if args.moments:
        verified = []
        for script in res["scripts"]:
            match = next((watch for watch, _, _, windows in watched
                          if inside_moment(script, watch["url"], windows)), None)
            if match:
                verified.append(dict(script, verified_source=match["source"]))
        res["scripts"] = verified
    res["scripts"] = res["scripts"][:args.top]
    for s in res["scripts"]:
        fit_hooks(s, card)
    if not args.moments:
        shorten_hooks(res["scripts"], card, gem, t0)
    for s in res["scripts"]:
        s["gate"] = gate(s, rows_for(s), card, made, ranges)
    bad = [s for s in res["scripts"] if any(not g.startswith("check banned") for g in s["gate"])]
    if bad and not args.moments:  # the legacy transcript-only mode can ask for a rewrite
        progress.log(campaign, "topic scan: Gemini fixes gate fails", 3, 3)
        fixed = fm.ask(gem, [{"type": "text", "text": FIX_PROMPT.format(
            method=method, n=len(bad), transcripts=text, hook_max=hook_max(card), tags=title_of("", card).strip(),
            problems="\n".join(f"Script #{s['rank']}: " + "; ".join(s["gate"]) for s in bad),
            scripts=json.dumps([{k: v for k, v in s.items() if k != "gate"} for s in bad], ensure_ascii=False))}],
            FIX_SCHEMA, "Gemini fixes the gate problems", t0)["scripts"]
        for old, new in zip(bad, fixed):
            new["gate"] = gate(new, rows_for(new), card, made, ranges)
            if len(new["gate"]) <= len(old["gate"]):
                res["scripts"][res["scripts"].index(old)] = dict(new, rank=old["rank"])
        shorten_hooks(res["scripts"], card, gem, t0)  # a rewritten hook over the title limit
        for s in res["scripts"]:
            s["gate"] = gate(s, rows_for(s), card, made, ranges)
    progress.log(campaign, "topic scan: exact word cuts (local Whisper)", 3, 3)
    if args.moments:
        res["scripts"] = [s for s in res["scripts"] if not any(not g.startswith("check banned") for g in s["gate"])]
        if not res["scripts"]:
            fm.fail("STOP: none of the verified moments passed the script gates. Review the saved video scan.")
        res["model_requests"] = {"video_scan": sum(watch.get("requests", 0) for watch, _, _, _ in watched), "topic_scan": 1}
    align_all(campaign, res["scripts"], docs, t0)
    out = campaign / "previews" / "topics"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    res.update(stamp=stamp, sources=[{"file": str(f), "title": t, "url": u} for f, t, u, _ in docs], notes=notes)
    (out / f"{stamp}.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    write_md(out / f"{stamp}.md", res, docs, notes, stamp, card)
    for s in res["scripts"]:
        show(s, card)
    progress.log(campaign, f"topic scan done ({fm.elapsed(t0)})")
    fm.say(f"\nSaved {out / (stamp + '.md')} (+ .json for broll_finder)\nDone in {fm.elapsed(t0)}")


if __name__ == "__main__":
    import tools_lock  # tool code is not changed while this runs
    tools_lock.held(sys.argv[1] if len(sys.argv) > 1 else "?", "topic_scan", main)
