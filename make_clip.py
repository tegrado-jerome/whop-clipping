"""One command = one whole T15 clip, end to end, the same way every time (no hand-tuning between the steps).

    python make_clip.py "<campaign>" <topics json> --pick N [--hook "<chosen hook>"] [--title "<title>"] [--dry]
                        [--redo cut|brief|broll|plan|checks|build|qa] [--quick-brief]

Steps (each logged start/done in progress.txt, each skipped when it is already done for this pick + hook):
  align   topic_scan --align when the pick has no exact word cut yet
  cut     the pick's context_clip command (skipped when the clip exists with the same pieces)
  brief   edit_template brief (the word check runs once here: CHECK WORD lines); b-roll runs at the same time
  broll   broll_finder for the pick (one run; the library cache is reused; an earlier run for this pick is reused)
  plan    the T15 plan from the brief's draft (templates/standard-plan-T15.json look) + this clip: hook colours, photo
          card of the name, b-roll on its words, sound grammar, punch-ins, logo, title/description from the card
  checks  prebuild --autofix, the photo card placed beside/below the face, then --check-only: stops on anything a
          human must decide (printed as HUMAN items), never guesses
  build   one build (--no-open, --no-listen; low CPU, build slots)
  qa      auto checks, the joins heard again in the final (two ears), sync table, framing/look on the final, an
          every-frame scan (one-frame shots, frozen picture, faces after camera changes, flashes, hook dropout),
          strip.py --sound sheets, campaign.py check
  report  previews/clips/<name>_report.md (+ retro.py --no-save)

--dry = plan and checks only (nothing built). Never uploads, posts or opens a video.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import find_moments as fm
import music_presets
import plan_schema
import progress
import tools_lock

ROOT = Path(__file__).resolve().parent
PY = [sys.executable, "-X", "utf8"]
ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
STEPS = ["align", "cut", "brief", "broll", "plan", "checks", "build", "qa", "report"]
STOP = set("a an the to of and or but so i you he she it we they me my your is are was be am been that this these those "
           "in on at for with as do did does not just like um uh yeah oh okay ok its it's im i'm that's thats you're "
           "we're there's what's he's she's they're them their his her our us there then than what when how why who "
           "which very really actually can can't could would should will just also all any some one ever here let "
           "le la les un une des du de d' au aux ce cet cette ces mon ma mes ton ta tes son sa ses notre nos leur "
           "et ou mais donc car ni que qui quoi dont où est sont ont fait dans sur sous par pour avec sans pas plus "
           "el los las una unos unas del al con por para sin pero como que quien donde esta estan son".split())
SFX = {"pop": "sfx/videoeditingsfx/ui/pop_sound.mp3", "snap": "sfx/videoeditingsfx/camera-fx/camera_1.mp3",
       "back": ["sfx/videoeditingsfx/whoosh-transitions/simple_whoosh_2.mp3",
                "sfx/videoeditingsfx/whoosh-transitions/simple_whoosh_1.mp3"],
       "hit": "sfx/videoeditingsfx/impacts/deep_hit_2.mp3", "soft": "sfx/videoeditingsfx/impacts/deep_hit_3.mp3",
       "thud": "sfx/videoeditingsfx/cinematic/cinematic_heavy_hit.mp3"}
STILL = (".jpg", ".jpeg", ".png", ".webp")
NOT_FAILS = ("CHECK BY EAR", "ACCEPT SMALLER FACE", "LENGTH CHECK")  # listed for a human, never a stop
CARD = {"dur": 2.4, "size": 0.46, "gap": 0.015}
QUOTED = r"'(.{8,}?)'(?=[\s;),.+]|$)"  # a quoted rule text (an inner apostrophe like Ghekiere's stays in)


def key(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def strip_emoji(text):
    return re.sub(r"[^\w\s'?!.,:;&$%/-]", "", text).strip()


# ---------- running the tools ----------

class Run:
    def __init__(self, campaign, name, state_file):
        self.campaign, self.name, self.file = campaign, name, state_file
        self.state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {"steps": {}}
        self.logs = state_file.parent / f"{name}_logs"
        self.logs.mkdir(parents=True, exist_ok=True)

    _lock = threading.Lock()

    def save(self):
        with self._lock:
            self._write()

    def _write(self):
        tools_lock.atomic_write(self.file, json.dumps(self.state, indent=1, ensure_ascii=False))

    def done(self, step):
        return self.state["steps"].get(step, {}).get("done", False)

    def step(self, step, fn):
        """fn() -> dict of outputs; the step's start/done go to progress.txt and its time to the state."""
        if self.done(step):
            fm.say(f"[{step}] done before, skipped")
            return self.state["steps"][step]
        t0 = time.time()
        progress.log(self.campaign, f"make_clip {self.name} {step} start")
        fm.say(f"[{step}] ...")
        try:
            out = fn() or {}
        except BaseException:
            progress.log(self.campaign, f"make_clip {self.name} {step} failed ({time.time() - t0:.0f} s)")
            raise
        took = round(time.time() - t0, 1)
        progress.log(self.campaign, f"make_clip {self.name} {step} done ({took:.0f} s)")
        self.state["steps"][step] = {**out, "done": out.get("done", True), "took_s": took, "at": time.strftime("%m-%d %H:%M:%S")}
        self.save()
        fm.say(f"[{step}] {'done' if self.state['steps'][step]['done'] else 'STOPPED'} in {took:.0f} s")
        return self.state["steps"][step]

    def tool(self, label, *args, timeout=None):
        """A project tool as a child process; its whole output saved in <name>_logs/<label>.log. (code, text)."""
        log = self.logs / f"{label}.log"
        with log.open("wb") as output:
            r = subprocess.run([*PY, *map(str, args)], stdout=output, stderr=subprocess.STDOUT,
                               env=ENV, cwd=ROOT, timeout=timeout)
        text = log.read_text(encoding="utf-8", errors="replace")
        return r.returncode, text


def grab(pattern, text, default=None):
    m = re.findall(pattern, text, re.M)
    return m[-1].strip() if m else default


# ---------- the clip's words and timeline (the tools' own maths) ----------

def clip_words(campaign, clip, plan=None):
    import reference_analysis as ra
    import word_check as wc
    words = raw = ra.transcribe(clip, wc.load_hints(campaign))
    for r in (plan or {}).get("word_replace", []):
        words = sorted([w for w in words if not r["start"] <= w["s"] < r["end"]] + [dict(w, p=1.0) for w in r["words"]],
                       key=lambda w: w["s"])
    c = {"path": Path(clip), "words": words, "raw_words": raw, "dur": fm.probe_duration(clip)}
    wc.apply(c, (plan or {}).get("word_fixes", []))
    return c


def layout():
    return json.loads((ROOT / "templates" / "layouts.json").read_text(encoding="utf-8"))["T15"]


def timeline(plan, c):
    import prebuild
    return prebuild.timeline(plan, c["words"], layout(), c["dur"])


def line_ranges(script, cut):
    """Clip-file [start, end] of every script line: its source pieces placed on the cut clip (30 fps parts)."""
    offs, pos = [], 0.0
    for a, b in cut["pieces"]:
        offs.append(pos)
        pos += round((b - a) * 30) / 30

    def to_clip(t):
        for (a, b), o in zip(cut["pieces"], offs):
            if a - 0.06 <= t <= b + 0.06:
                return o + min(max(t, a), b) - a
        return None

    out = []
    for ln in script["lines"]:
        ps = ln.get("cut_pieces") or []
        a, b = (to_clip(ps[0][0]), to_clip(ps[-1][1])) if ps else (None, None)
        out.append((a if a is not None else 0.0, b if b is not None else pos))
    return out


def content(words):
    return [w for w in words if key(w["w"]) and key(w["w"]) not in STOP and len(key(w["w"])) > 2]


# ---------- the plan ----------

def split_hook(hook):
    """Two lines (' / ' between them), broken at the word nearest the middle, the first line the longer one."""
    if " / " in hook:
        return hook
    words = hook.split()
    best = min(range(1, len(words)), key=lambda i: (abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))),
                                                     len(" ".join(words[:i])) < len(" ".join(words[i:]))), default=None)
    return hook if best is None else " ".join(words[:best]) + " / " + " ".join(words[best:])


def fit_card(path):
    """A wide image (a logo) padded onto a white square so the square card shows all of it, never cropped text."""
    from PIL import Image
    src = Path(path)
    try:
        im = Image.open(src)
    except OSError:
        return path
    w, h = im.size
    if w <= h * 1.3:
        return path
    out = src.with_name(src.stem + "_card.png")
    if not out.is_file():
        side = round(w * 1.08)
        sq = Image.new("RGB", (side, side), "white")
        sq.paste(im.convert("RGBA"), ((side - w) // 2, (side - h) // 2), im.convert("RGBA"))
        sq.save(out)
    return out.as_posix()


def hook_colours(hook, name):
    names = {key(x) for x in (name or "").split() if key(x)} | {key(x) + "'s" for x in (name or "").split() if key(x)}
    toks = [strip_emoji(t) for t in hook.replace(" / ", " ").split()]
    blue = [t for t in toks if key(t) in names]
    if not blue:
        # Universal dual-color hook fallback: highlight proper nouns / star names (mid-sentence capitalized words) in cyan/blue
        blue = [t for i, t in enumerate(toks) if i > 0 and t and t[0].isupper() and key(t) not in STOP][:2]
    blue_keys = {key(t) for t in blue}
    red = [t for t in toks if key(t) and key(t) not in STOP and key(t) not in blue_keys][-2:]
    return red, blue


def find_word(words, sync, a, b, after=0.0):
    """The word `sync` inside clip-file [a, b] (and not before `after`), else the nearest content word there."""
    inside = [w for w in words if a - 0.05 <= w["s"] <= b and w["s"] >= after]
    hit = [w for w in inside if key(w["w"]) == key(sync)]
    if hit:
        return hit[0]
    import difflib
    best = max(inside, key=lambda w: difflib.SequenceMatcher(None, key(w["w"]), key(sync)).ratio(), default=None)
    return best if best and difflib.SequenceMatcher(None, key(best["w"]), key(sync)).ratio() > 0.6 else None


def card_photo(script, broll):
    import broll_finder as bf
    name = script["name"]
    own = [p for p in broll.get("pieces", []) if p.get("kind") == "photo" and bf.slug(p.get("entity", "")) == bf.slug(name)]
    lib = bf.LIBRARY / bf.slug(name) / "index.json"
    if lib.is_file():
        own += [p for p in json.loads(lib.read_text(encoding="utf-8")).get("pieces", []) if p.get("kind") == "photo"]
    own = [p for p in own if Path(p["file"]).is_file()]
    if own:
        return max(own, key=lambda p: (p.get("fit", 0), p.get("width", 0)))
    return commons_photo(name)


def commons_photo(name):
    """A Wikimedia Commons photo of the name (its file title names them), saved into the b-roll library for the card;
    None when there is none. Not watched by Gemini: the report asks a human to look at it."""
    import broll_finder as bf
    from PIL import Image
    want = [x for x in bf.slug(name).split("-") if len(x) > 2]
    hits = [h for h in bf.commons(name) if all(x in bf.slug(h["title"]) for x in want) and (h.get("h") or 0) >= 600]
    if not hits:
        return None
    h = hits[0]
    folder = bf.LIBRARY / bf.slug(name) / f"card_{time.strftime('%H%M%S')}"
    f = folder / "photo.jpg"  # fetch makes its own new folder
    try:
        bf.fetch(h["url"], f)
        with Image.open(f) as im:
            im.verify()
    except Exception:
        return None
    piece = {"id": f"{bf.slug(name)}/{folder.name}", "file": f.as_posix(), "kind": "photo", "shows": f"{name} ({h['title']})",
             "source_url": h.get("page"), "width": h.get("w"), "height": h.get("h"), "fit": 5, "logo_or_watermark": False,
             "added": time.strftime("%Y-%m-%d %H:%M"), "card_only": True}
    idx = bf.LIBRARY / bf.slug(name) / "index.json"
    data = json.loads(idx.read_text(encoding="utf-8")) if idx.is_file() else {"entity": name, "pieces": []}
    data["pieces"].append(piece)
    idx.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return dict(piece, unchecked=True)


def credit_line(rules, title):
    """The required credit for this episode, read from the card rule that says 'Credit ...': the quoted default, or
    the alternative whose label (Ep 7, webinar) matches the source title."""
    rule = next((r for r in rules if re.match(r"\s*credit", r, re.I)), "")
    quotes = re.findall(QUOTED, rule)
    if not quotes:
        return None
    for label, text in re.findall(r"(Ep\s*\d+|webinar)\s*:\s*" + QUOTED, rule, re.I):
        n = re.search(r"\d+", label)
        if (n and re.search(rf"\bEp(isode)?\s*0?{n.group()}\b", title, re.I)) or (not n and label.lower() in title.lower()):
            return text
    return quotes[0]


def texts_for(card, hook, script, title_override, source_title):
    must_t = card.get("title_must_have", [])
    if title_override:
        title = title_override
    else:
        suffix = " ".join(must_t).strip()
        if suffix and len(hook) + 1 + len(suffix) > 100:
            budget = max(0, 100 - len(suffix) - 1)
            # Keep as many whole hook words as fit <= 100 chars (never cut a required campaign tag)
            trimmed = []
            for w in hook.split():
                if len(" ".join(trimmed + [w])) <= budget:
                    trimmed.append(w)
                else:
                    break
            # Avoid awkward 1-word chopped titles like "Hunter Blade Runner..."
            if len(trimmed) >= 2:
                title = (" ".join(trimmed) + " " + suffix).strip()
            else:
                title = suffix[:100]
        else:
            title = " ".join([hook] + must_t).strip()
    rules = card.get("extra_rules", [])
    required = next((q for r in rules if re.search(r"caption must be exactly", r, re.I)
                     for q in re.findall(QUOTED, r)), None)
    credit = credit_line(rules, source_title)
    tags = card.get("description_must_have", [])
    lines = [" ".join([hook] + [t for t in tags if t.startswith("@")])]
    if required:
        lines.append(required)
    if credit:
        lines.append(f"{credit}: {script.get('source_url', '')}".rstrip(": "))
    lines.append(" ".join(t for t in tags if t.startswith("#")))
    return title, "\n".join(x for x in lines if x)


def card_preset(card):
    """Read declarative edit_preset flags from card.json (with top-level shorthand fallbacks)."""
    ep = dict((card or {}).get("edit_preset") or {})
    return {
        "no_broll": bool(ep.get("no_broll", (card or {}).get("no_broll", False))),
        "require_broll": bool(ep.get("require_broll", (card or {}).get("require_broll", False))),
        "no_photo_card": bool(ep.get("no_photo_card", (card or {}).get("no_photo_card", False))),
        "default_music": str(ep.get("default_music", (card or {}).get("default_music", "")) or "").strip(),
        "music_start_s": float(ep.get("music_start_s", (card or {}).get("music_start_s", 0.0)) or 0.0),
        "no_music": bool(ep.get("no_music", (card or {}).get("no_music", False))),
        "movie_mode": bool(ep.get("movie_mode", (card or {}).get("movie_mode", False))),
    }


def clip_pacing(words, dur):
    """Measure clip speech density (words/sec) so the editor adapts to ANY niche with zero hardcoded genre rules.
    - < 0.6 w/s : 'visual'    (barber, gaming, montage, silent action -> hook only, no stray captions/zooms)
    - < 1.8 w/s : 'cinematic' (movies, dramatic acting, slow emotional -> 3-word captions below chin, 1.8s pause cap, no podcast zooms/SFX)
    - >= 1.8 w/s: 'fast_talk' (podcasts, interviews, rants, comedy -> 1-word synced captions, tight pauses, subtle zooms + SFX)
    """
    wps = round(len(words or []) / max(1.0, float(dur or 1.0)), 2)
    if wps < 0.6:
        return "visual", wps
    if wps < 1.8:
        return "cinematic", wps
    return "fast_talk", wps


def make_plan(campaign, card, script, cut, broll, draft, c, hook, title_override, source_title):
    """The T15 plan, all choices by fixed rules (notes say every one)."""
    plan = json.loads(json.dumps(draft))
    preset = card_preset(card)
    plan["broll_optional"] = not preset["require_broll"]
    words, notes = c["words"], []
    rng = line_ranges(script, cut)
    plan["hook_text"] = split_hook(hook)
    plan["hook_highlight_words"], plan["hook_highlight_words2"] = hook_colours(hook, script["name"])
    keys = []
    for k, (a, b) in enumerate(rng):
        cw = content([w for w in words if a - 0.05 <= w["s"] <= b + 0.05])
        if cw:
            keys.append(cw[-1] if k == len(rng) - 1 else max(cw, key=lambda w: len(key(w["w"]))))
    if not keys and words:
        # Direct --clip mode has no script lines; auto-pick 4 spaced punchy content words so POLISH CHECK never fails.
        pool = sorted(content(words), key=lambda w: (-len(key(w["w"])), w["s"]))
        picked = []
        for w in pool:
            if len(picked) >= 4:
                break
            if all(abs(w["s"] - p["s"]) >= 1.8 for p in picked):
                picked.append(w)
        keys = sorted(picked, key=lambda w: w["s"])
    plan["highlight_words"] = list(dict.fromkeys(strip_emoji(w["w"]).strip(".,?!") for w in keys))
    first = words[0]["s"] if words else 0.0
    events, sfx = [], []
    photo = None if preset["no_photo_card"] else card_photo(script, broll)
    if photo:
        events.append({"type": "photo_card", "time": round(first, 2), "sync_word": "", "position": "on",
                       "duration_s": CARD["dur"], "content": "", "source_time": -1, "screen_x": 0, "screen_y": 0.22,
                       "size": CARD["size"], "color": "#ff0000", "border": 0.018, "pop_s": 0.067, "file": fit_card(photo["file"]),
                       "sfx_file": SFX["pop"], "sfx_max_s": 0.5, "copies": f"photo card: {photo.get('shows', script['name'])}"})
        if photo.get("unchecked") or photo.get("card_only"):
            notes.append(f"LOOK: the photo card is a Wikimedia photo nobody watched yet: {photo['file']} ({photo['shows']})")
    elif preset["no_photo_card"]:
        notes.append("photo card skipped (card.json edit_preset.no_photo_card)")
    else:
        notes.append(f"no photo card: no photo of {script['name']} in the b-roll, the library or Wikimedia")
    card_end = first + CARD["dur"] if photo else 2.0
    import edit_from_reference as ed
    import prebuild
    _, spans0, _, _, _, kept0 = timeline(dict(plan, events=[], sfx=[]), c)
    last_clause = prebuild.last_line_start(kept0) if kept0 else 1e9  # edit time: on the speaker from here (B-ROLL CHECK)
    edit_t = lambda t: ed.to_timeline(t, spans0)
    taken = []
    fits = lambda w: w is not None and edit_t(w["s"]) is not None and w["s"] >= card_end         and edit_t(w["s"]) + 1.2 <= last_clause + prebuild.J_CUT_S and all(abs(w["s"] - t) >= 1.25 for t in taken)
    broll_events = [] if preset["no_broll"] else sorted((broll or {}).get("events", []), key=lambda e: e.get("line", 1))
    if preset["no_broll"]:
        notes.append("Using the source footage for the full clip.")
    for e in broll_events:
        if photo and Path(e["file"]).as_posix() == Path(photo["file"]).as_posix():
            notes.append(f"b-roll {Path(e['file']).name} left out: it is the photo card")
            continue
        k = int(e.get("line", 1)) - 1
        a, b = rng[min(max(k, 0), len(rng) - 1)]
        w = find_word(words, e["sync_word"], a, b)
        if not fits(w):  # its word is under the card, too near the last piece or too late: the nearest content word
            pool = [x for x in content([x for x in words if a - 0.05 <= x["s"] <= b]) if fits(x)]
            w = min(pool, key=lambda x: abs(x["s"] - (w["s"] if w else a)), default=None)
            if not w:
                notes.append(f"b-roll on '{e['sync_word']}' left out (no word of its line where 1.2 s fits before the last clause)")
                continue
            notes.append(f"b-roll for '{e['sync_word']}' moved onto '{w['w']}' (same line)")
        taken.append(w["s"])
        ev = dict(e, time=round(w["s"], 2), sync_word=w["w"], sfx_out=SFX["back"][len(taken) % 2])
        ev.pop("line", None)
        if Path(e["file"]).suffix.lower() in STILL:  # a still: camera snap in, one quick step punch
            ev.update(sfx_file=SFX["snap"], punches=[round(ev["duration_s"] * 0.45, 2)], punch_scale=1.08)
        events.append(ev)
    cuts = sorted((e["time"], e["time"] + e["duration_s"]) for e in events if e["type"] == "cutaway_video")
    on_speaker = lambda t: t >= card_end and not any(x - 0.35 <= t <= y + 0.35 for x, y in cuts)
    mid = [w for w in content([x for x in words if x["s"] < (ed.from_timeline(last_clause, spans0) or 1e9) - 0.05])
           if on_speaker(w["s"])]
    picks = []
    if mid:
        max_mid = 2 if not cuts else 1  # no-broll clips need extra punch-ins for visual rhythm
        for w in sorted(mid, key=lambda x: -len(key(x["w"]))):
            if len(picks) >= max_mid:
                break
            if all(abs(w["s"] - p["s"]) >= 2.2 for p in picks):
                picks.append(w)
        picks.sort(key=lambda x: x["s"])
    end_clause = next((w for w in words if edit_t(w["s"]) is not None and abs(edit_t(w["s"]) - last_clause) < 0.02), None)
    pacing, wps = ("cinematic", round(len(words) / max(1.0, float(c.get("dur") or 1.0)), 2)) if preset["movie_mode"] else clip_pacing(words, c.get("dur"))
    # Universal 0.0s hook: auto-trim leading dead silence on ANY spoken clip (> 0.6s before first word)
    if words and words[0]["s"] > 0.6 and float(plan.get("trim_start") or 0.0) == 0.0:
        plan["trim_start"] = round(max(0.0, words[0]["s"] - 0.20), 2)
        notes.append(f"0.0s hook auto-trim: skipped {plan['trim_start']}s of leading dead silence")

    if pacing == "visual":
        # Pure visual / low-speech clip (barber, gaming, action): clean hook, uncut visual/audio flow, no stray captions or podcast zooms
        plan["movie_mode"] = True
        plan["captions_off"] = True
        plan["events"], plan["sfx"] = [], []
        plan["no_auto_zoom"] = True
        plan["cut_pauses_over_s"] = None
        notes.append(f"adaptive pacing=visual ({wps} w/s): hook-only, uncut audio/visuals, no podcast zooms/SFX")
    elif pacing == "cinematic":
        # Slow emotional / cinematic / trailer pacing: keep dramatic & musical beats uncut (null = no pause slicing), 3-word captions below chin, no podcast zooms/SFX
        plan["movie_mode"] = True
        plan["events"], plan["sfx"] = [], []
        plan["no_auto_zoom"] = True
        plan["cut_pauses_over_s"] = None
        plan["caption_y"] = 0.14
        notes.append(f"adaptive pacing=cinematic ({wps} w/s): 3-word captions below chin, uncut trailer/scene audio, no podcast zooms/SFX")
    else:
        for w in picks + ([end_clause] if end_clause else []):  # 1 punch on a key word, 1 on the last clause (to the end)
            nxt = [x for x, _ in cuts if x > w["s"]]
            last = w is end_clause
            dur = round(9.0 if last else min(0.8, (min(nxt) - w["s"] - 0.05) if nxt else 0.8), 2)
            events.append({"type": "zoom_punch", "time": round(w["s"], 2), "sync_word": w["w"], "position": "on",
                           "duration_s": dur, "content": "1.08", "source_time": -1, "screen_x": 0, "screen_y": 0, "sfx_file": "",
                           "copies": f"punch-in on {'the last clause' if last else 'the key word'} '{w['w']}'"})
            if not last:
                sfx.append({"time": round(w["s"], 2), "file": SFX["hit"], "sync_word": w["w"], "position": "on", "max_s": 0.5,
                            "loudness": "soft", "why": f"the punch-in on the key word '{w['w']}'"})
        if keys:  # the thud on the last line's key word (the payoff) — skip if another SFX already sits on this beat
            w = keys[-1]
            t_thud = round(w["s"], 2)
            if not any(abs(s["time"] - t_thud) < 0.35 for s in sfx):
                sfx.append({"time": t_thud, "file": SFX["thud"], "sync_word": w["w"], "position": "on", "max_s": 0.8,
                            "loudness": "medium", "why": f"the payoff lands on '{w['w']}' (thud on the last line's key word)"})
        keys = keys + sorted(mid, key=lambda w: -len(key(w["w"])))  # more candidates for the density tuner
        plan["events"], plan["sfx"] = events, sfx
        plan["caption_y"] = 0.14  # below chin, above YT Shorts bottom UI (avoids FRAMING CHECK face overlap)
        raw_dur = float(c.get("dur") or 0.0)
        if 0 < raw_dur <= 14.5:
            plan["cut_pauses_over_s"] = 0.50  # cut thinking pauses (>0.5s) while keeping natural rhythm
        if not plan["broll_optional"]:
            tune_density(plan, c, keys, notes)
        elif len(plan["sfx"]) < 3:
            # Even with B-roll off, keep crisp viral audio rhythm (at least 3 intentional hits on key words)
            for w in keys:
                if len(plan["sfx"]) >= 3:
                    break
                tw = round(w["s"], 2)
                if all(abs(s["time"] - tw) >= 1.5 for s in plan["sfx"]):
                    plan["sfx"].append({"time": tw, "file": SFX["soft"], "sync_word": w["w"], "position": "on",
                                        "max_s": 0.5, "loudness": "soft", "why": f"rhythm hit on key word '{w['w']}'"})
        notes.append(f"adaptive pacing=fast_talk ({wps} w/s): 1-word synced captions below chin, subtle zooms + SFX")
    if any("logo" in x.lower() for x in card.get("on_screen_must_have", [])):
        brand_dir = campaign / "brand"
        logo_candidates = (
            sorted(brand_dir.glob("*logo*white*.png")) if brand_dir.is_dir() else []
        ) + (
            sorted(brand_dir.glob("*logo*.png")) if brand_dir.is_dir() else []
        ) + [campaign / "resource-materials" / "brand-assets" / "logo.png"]
        logo = next((p for p in logo_candidates if p.is_file()), None)
        if logo is not None:
            plan["logo_badge"] = {"file": logo.as_posix(), "left": 0.04, "top": 0.205, "width": 0.26, "shadow": True}
            notes.append(f"brand logo auto-placed: {logo.name} (white/crisp + shadow)")
        else:
            notes.append("HUMAN: the card wants a logo on screen but no brand/logo*.png or resource-materials/brand-assets/logo.png found")
    plan["title"], plan["caption"] = texts_for(card, hook, script, title_override, source_title)
    if preset["no_music"]:
        plan["no_music"] = True
        plan.pop("preview_song", None)
        plan["music_file"] = None
        notes.append("music disabled (card.json edit_preset.no_music)")
    elif preset["default_music"]:
        raw_start = (card.get("edit_preset") or {}).get("music_start_s", (card or {}).get("music_start_s"))
        resolved = music_presets.resolve_music(preset["default_music"], start_s=float(raw_start) if raw_start is not None else None)
        ps = plan.setdefault("preview_song", {})
        ps["file"] = resolved["file"]
        ps["start_s"] = resolved["start_s"]
        ps["vs_voice_db"] = resolved["vs_voice_db"]
        ps["loop"] = True
        ps["duck"] = False
        ps.pop("hush", None)
        plan["in_app_song"] = resolved["in_app_song"]
        notes.append(f"music preset applied: {ps['file']} (start={ps['start_s']}s)")
    else:
        plan["in_app_song"] = card.get("in_app_song") or plan.get("in_app_song") or "Memory Reboot (Slowed) - added in the YouTube app"
    if plan.get("preview_song"):
        plan["preview_song"].pop("hush", None)  # owner 11-30: the music never dips
    if pacing in ("cinematic", "visual"):
        plan.update(denoise=False, vivid_colour=0, sharpen=1.0, caption_on_word=False, words_per_caption=3)
    else:
        plan.update(denoise=False, vivid_colour=0, sharpen=1.0, caption_on_word=True, words_per_caption=1)  # clean look + 1-word synced captions
    for r in plan.get("reframe") or []:
        r.pop("sharpen", None)
        r["adjust"] = {}
    plan["skipped_for_rules"] = ["no news card / counter / name tag: no verified facts supplied"] + \
        [n for n in notes if n.startswith("no photo")]
    plan["make_clip_notes"] = notes
    return plan


def tune_density(plan, c, keys, notes):
    """Sounds and zooms per 10 s into the T15 range with the fixed grammar: more = a soft hit on a line's key word on
    the speaker, a step punch inside a b-roll piece, then the one shake on the payoff; fewer = drop step punches."""
    import prebuild
    lay = layout()
    ref, (s_lo, s_hi) = lay["density_per_10s"], lay["sfx_per_10s"]
    z_lo, z_hi = ref["zooms"] * 0.8, ref["zooms"] * 1.2
    for _ in range(8):
        full, spans, length, events, beats, kept = timeline(plan, c)
        d = prebuild.density(events, beats, length)
        if d["sounds"] < s_lo:
            busy = [b["t"] for b in beats] + [e["t"] + e["dur"] for e in events if e.get("sfx_out")]
            at = lambda w: prebuild.ed.to_timeline(w["s"], spans)
            free = [w for w in keys if at(w) is not None and all(abs(at(w) - t) > 0.4 for t in busy)]
            if not free:
                notes.append(f"sounds {d['sounds']:.1f} per 10 s: no free key word left for a soft hit")
                break
            w = free[0]
            plan["sfx"].append({"time": round(w["s"], 2), "file": SFX["soft"], "sync_word": w["w"], "position": "on",
                                "max_s": 0.5, "loudness": "soft", "why": f"the line's key word '{w['w']}': a soft low hit"})
            continue
        cutaways = [e for e in plan["events"] if e["type"] == "cutaway_video" and not e.get("punches")]
        if d["zooms"] < z_lo and cutaways:
            e = max(cutaways, key=lambda e: e["duration_s"])
            e.update(punches=[round(e["duration_s"] * 0.5, 2)], punch_scale=1.08)
            continue
        if d["zooms"] < z_lo and not any(e["type"] == "shake" for e in plan["events"]) and keys:
            w = keys[-1]
            plan["events"].append({"type": "shake", "time": round(w["s"], 2), "sync_word": w["w"], "position": "on",
                                   "duration_s": 0.1, "content": "", "source_time": -1, "screen_x": 0, "screen_y": 0,
                                   "copies": "the one small shake, on the payoff hit"})
            continue
        stepped = [e for e in plan["events"] if e["type"] == "cutaway_video" and e.get("punches")]
        if d["zooms"] > z_hi and stepped:
            stepped[-1].pop("punches")
            continue
        if d["sounds"] > s_hi and len(plan["sfx"]) > 1:
            soft = [x for x in plan["sfx"] if x["file"] == SFX["soft"]]
            if soft:
                plan["sfx"].remove(soft[-1])
                continue
        break


def place_card(plan, c):
    """The photo card like Epiphany's: centred, just under the caption line (and under the chin), as big as the band
    allows up to CARD size; never on the face or a caption."""
    import edit_from_reference as ed
    import prebuild
    card = next((e for e in plan["events"] if e["type"] == "photo_card"), None)
    if not card:
        return None
    band = layout()["band"]
    full = {**(layout().get("plan_defaults") or {}), **plan}
    info = prebuild.ed_probe(c["path"])
    if not info:
        return "card: clip size unknown, default place kept"
    iw, ih = info
    inside, guess = [], ""
    with tempfile.TemporaryDirectory() as tmp:
        for dt in (0.3, 0.8, 1.3, 1.8, 2.2):  # a head turned away is not found: the next moments of the card
            t = card["time"] + dt
            refr = next((r for r in plan.get("reframe") or [] if r["start"] <= t < r["end"]), {})
            w = prebuild.window(refr, full, iw, ih, band)
            found = prebuild.faces(prebuild.frame_png(c["path"], t, tmp))
            inside = [f for f in found if w["x0"] <= f[0] + f[2] / 2 <= w["x0"] + w["w"]]
            if inside:
                break
    if inside:
        _, fy, _, fh_ = max(inside, key=lambda f: f[2])
    else:  # no face found: where the framing puts it (centred, eyes 1/3 down, Epiphany size)
        fh_ = sum(prebuild.FACE_H) / 2 * w["h"]
        fy = w["y0"] + prebuild.EYES_AIM * w["h"] - 0.38 * fh_
        guess = " (no face found: placed by the standard framing)"
    top_b = 0.5 + band["center_y"] - band["height"] / 2
    y1 = top_b + (fy + fh_ - w["y0"]) / w["h"] * band["height"]
    hw = ed.W / ed.H  # card height (frame-height fraction) per unit of size (frame-width fraction)
    cap_hi = 0.5 + layout().get("caption_y", 0.055) + 0.035  # the caption line: the card never covers it
    top = max(y1, cap_hi) + CARD["gap"]  # Epiphany: centred, just under the caption, never on the face
    bottom = top_b + band["height"]
    size = min(CARD["size"], (bottom - top) / hw)
    if size < 0.25:
        return "card: no room under the caption, default place kept"
    cy = top + size * hw / 2
    card.update(size=round(size, 3), screen_x=0, screen_y=round(cy - 0.5, 3))
    where = "centred under the caption"
    return f"card {size:.0%} of the width, {where}, bottom edge at {cy + size * hw / 2:.0%} of the height{guess}"


def broll_sheet(plan, out):
    """Every picture the edit cuts to (card photo + b-roll), 3 frames each, one row per piece, for a human look:
    Gemini's 'shows' can be wrong (Elon v1: 'engineers at a workshop table' was hands typing)."""
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for k, e in enumerate(e for e in plan["events"] if e["type"] in ("cutaway_video", "photo_card") and e.get("file")):
            row = Path(tmp) / f"r{k}.png"
            f = e["file"]
            if Path(f).suffix.lower() in STILL:
                vf = ["-i", f, "-vf", "scale=-2:240,pad=1280:240:0:0", "-frames:v", "1"]
            else:
                dur = float(e.get("duration_s") or 1.6)
                vf = ["-i", f, "-vf", f"fps={3 / dur:.3f},scale=-2:240,tile=3x1,pad=1280:240:0:0", "-frames:v", "1"]
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", *vf, str(row)])
            if r.returncode == 0 and row.is_file():
                rows.append(row)
        if not rows:
            return None
        cmd = ["ffmpeg", "-v", "error", "-y"] + [x for r in rows for x in ("-i", str(r))]
        cmd += ["-filter_complex", "".join(f"[{i}]" for i in range(len(rows))) + f"vstack={len(rows)}" if len(rows) > 1 else "null",
                str(out)]
        subprocess.run(cmd, check=True)
    return out


ROUND_FALLBACKS = ["\U0001F525", "\U0001F92F", "\U0001F633", "\U0001F92B", "\U0001F4B0"]  # 🔥 🤯 😳 🤫 💰


def emoji_fix(hook):
    """A hook emoji that does not render or draws narrow (reads as a small box) is swapped for the first
    round fallback that passes the same glyph test - a mechanical fix, not a judgement. Returns (hook, note)."""
    emo = re.sub(r"[\w\s'?!.,:;&$%/-]", "", hook)
    if not emo:
        return hook, ""
    problems = emoji_check(hook)
    if not problems:
        return hook, ""
    for e in ROUND_FALLBACKS:
        if not emoji_check(hook.replace(emo, e, 1)):
            note = (f"HOOK EMOJI auto-swapped {emo} -> {e} ({problems[0].split(':')[0]}: the glyph draws narrow or empty "
                    f"in the hook font). Tell the owner with the pick; they can pick another.")
            return hook.replace(emo, e, 1), note
    return hook, f"HOOK: {problems[0]}"


def emoji_check(hook):
    """The hook's emoji as the build draws it (emoji_align): an empty glyph or a narrow one (📱 reads as a small box)."""
    import emoji_align
    from PIL import Image
    emo = re.sub(r"[\w\s'?!.,:;&$%/-]", "", hook)
    if not emo:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        png = emoji_align.sticker(emo[:2], "#000000", 16, tmp)
        img = Image.open(png)
        box = img.getchannel("A").point(lambda v: 255 if v > 200 else 0).getbbox()
    if not box:
        return [f"the hook emoji {emo} does not render (no glyph): pick another emoji"]
    w, h = box[2] - box[0], box[3] - box[1]
    if w / h < 0.8:
        return [f"the hook emoji {emo} draws narrow ({w}x{h} px, reads as a small box at letter height): pick a round one "
                "(e.g. 🤯 😳 🤫 🔥 💰)"]
    return []


# ---------- checks ----------

def parse_checks(text):
    """{group: [lines]} from a prebuild / --check-only run (groups with no lines = OK)."""
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^\s{2}([A-Z][A-Z \-]+?)(?: clip \d+)?: ?(.*)$", line)
        if m and not line.startswith("    "):
            cur = m.group(1).strip()
            out.setdefault(cur, [])
            rest = m.group(2).strip()
            if rest and rest != "OK" and not rest.startswith("(not a fail"):
                out[cur].append(rest)
            continue
        if cur and line.startswith("    ") and line.strip():
            out[cur].append(line.strip())
        elif not line.startswith(" "):
            cur = None
    return out


def human_note(group, line):
    if "close-up camera" in line or "close camera" in line or "accept the smaller face" in line:
        return f"{group}: {line}  -> use the close camera, or accept it"
    if "4K" in line or "sharper copy" in line:
        return f"{group}: {line}  -> ask the owner for a 4K file"
    return f"{group}: {line}"


# ---------- QA on the final ----------

def frame_scan(mp4, plan, c):
    """Every frame of the final: cuts (YDIF on the picture band, captions and logo masked), two cuts within 2 frames =
    a one-frame shot, a frozen picture (0.5 s with no change, stills excepted), the speaker's face on the 3 frames
    after each camera change, flashes (up and back within 3 frames), the hook bar vanishing for a frame."""
    import numpy as np
    import edit_from_reference as ed
    import prebuild
    w_, h_ = 270, 480
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-vf", f"fps={ed.FPS},scale={w_}:{h_}", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, h_, w_).astype(np.float32)
    band = ed.picture_band(layout()["band"], plan)
    top = 0.5 + band["center_y"] - band["height"] / 2
    y0, y1 = int(top * h_) + 2, int((top + band["height"]) * h_) - 2
    mask = np.ones((y1 - y0, w_), bool)
    cap = 0.5 + plan.get("caption_y", layout().get("caption_y", 0.055))
    mask[max(0, int((cap - 0.06) * h_) - y0):int((cap + 0.07) * h_) - y0] = False  # the captions
    mask[:int(0.09 * h_), :int(0.3 * w_)] = False  # the corner logo
    pic = fr[:, y0:y1][:, mask]
    ydif = np.r_[0, np.abs(np.diff(pic, axis=0)).mean(axis=1)]
    lum = pic.mean(axis=1)
    fps = ed.FPS
    full, spans, length, events, beats, kept = timeline(plan, c)
    shakes = [e["t"] + x for e in events for x in (e.get("shake") or [])] + [e["t"] for e in events if e["type"] == "shake"]
    stills = [(e["t"], e["t"] + e["dur"]) for e in events if e["type"] == "cutaway_video" and Path(e.get("file", "")).suffix.lower() in STILL]
    cutaways = [(e["t"], e["t"] + e["dur"]) for e in events if e["type"] == "cutaway_video"]
    near = lambda t, xs, d: any(abs(t - x) <= d for x in xs)
    cuts = []
    for i in range(1, len(ydif)):
        loc = np.median(ydif[max(1, i - 15):i + 15])
        if ydif[i] > max(9.0, 4 * loc) and not near(i / fps, shakes, 0.15):
            cuts.append(i)
    res = {"cuts": [round(i / fps, 3) for i in cuts], "fails": [], "notes": []}
    for a, b in zip(cuts, cuts[1:]):
        if b - a <= 2:
            res["fails"].append(f"one-frame shot at {a / fps:.2f} s ({b - a} frame(s) between two cuts)")
    run = 0
    for i in range(1, len(ydif) + 1):
        still = i < len(ydif) and ydif[i] < 0.12
        if still:
            run += 1
            continue
        if run >= fps // 2:
            a, b = (i - run) / fps, i / fps
            if not any(x - 0.1 <= a and b <= y + 0.1 for x, y in stills) and b < length - 0.2:
                res["fails"].append(f"frozen picture {a:.2f}-{b:.2f} s")
        run = 0
    for i in range(1, len(lum) - 1):
        back = [j for j in range(i + 1, min(len(lum), i + 4)) if abs(lum[j] - lum[i - 1]) < 8]
        if lum[i] - lum[i - 1] > 25 and back:
            res["fails"].append(f"flash at {i / fps:.2f} s (+{lum[i] - lum[i - 1]:.0f} brightness, back in {back[0] - i} frame(s))")
    hook = fr[:, int(0.10 * h_):int(top * h_) - 2].mean(axis=(1, 2))
    for i in range(1, len(hook) - 1):
        if hook[i] < 0.6 * min(hook[i - 1], hook[i + 1]) and min(hook[i - 1], hook[i + 1]) > 5:
            res["fails"].append(f"hook bar drops out at {i / fps:.2f} s (hookfix.py)")
    with tempfile.TemporaryDirectory() as tmp:
        # camera changes = the source's own camera changes and every return from a b-roll piece (not punch-ins)
        cams = [x for x in (ed.to_timeline(t, spans) for t in prebuild.shot_changes(c["path"])) if x is not None]
        cams += [y for x, y in cutaways if y < length - 0.1]
        for i in cuts:
            t = i / fps
            if any(x - 0.05 <= t < y for x, y in cutaways) or t > length - 0.1 or not near(t, cams, 2.5 / fps):
                continue
            seen = []
            for k in (1, 2, 3):
                png = Path(tmp) / f"c{i}_{k}.png"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{(i + k) / fps + 0.001:.3f}", "-i", str(mp4),
                                "-frames:v", "1", "-vf", f"crop={ed.W}:{int(band['height'] * ed.H)}:0:{int(top * ed.H)}", str(png)])
                if png.is_file():
                    seen.append(any_face(png))
            if seen and not any(n for n, _ in seen):
                res["fails"].append(f"no face on the 3 frames after the camera change at {t:.2f} s (wrong shot or crop?)")
            elif any(two for _, two in seen):
                res["fails"].append(f"two faces after the camera change at {t:.2f} s (the other person in the crop)")
    import context_clip
    res["fails"] += [f"frame gap at {t:.2f} s (a missing frame slot)" for t in context_clip.frame_gaps(mp4)]
    res["notes"].append(f"{len(ydif)} frames scanned, {len(cuts)} cuts found")
    return res


_CASCADES = []


def any_face(png):
    """(faces found, two big faces): frontal faces, else a profile either way (a head turned to the host)."""
    import cv2
    import prebuild
    found = prebuild.faces(png)
    if found:
        return len(found), len([f for f in found if f[2] >= 0.5 * found[0][2]]) > 1
    if not hasattr(cv2, "CascadeClassifier"):
        return 0, False
    if not _CASCADES:
        _CASCADES.append(cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml"))
    img = cv2.cvtColor(cv2.imread(str(png)), cv2.COLOR_BGR2GRAY)
    img = cv2.resize(img, (640, round(img.shape[0] * 640 / img.shape[1])))
    n = sum(len(_CASCADES[0].detectMultiScale(g, 1.1, 5, minSize=(round(img.shape[0] * 0.08),) * 2))
            for g in (img, cv2.flip(img, 1)))
    return n, False


def final_shots(mp4, plan, c):
    """Framing and look re-measured on the final: the middle frame of every speaker stretch."""
    import edit_from_reference as ed
    import prebuild
    full, spans, length, events, beats, kept = timeline(plan, c)
    cut = sorted({0.0, length, *[x for e in events if e["type"] in ("cutaway_video", "photo_card") for x in (e["t"], e["t"] + e["dur"])]})
    cutaways = [(e["t"], e["t"] + e["dur"]) for e in events if e["type"] in ("cutaway_video", "photo_card")]  # the card covers the chest
    band = ed.picture_band(layout()["band"], plan)
    top, bh = (0.5 + band["center_y"] - band["height"] / 2) * ed.H, band["height"] * ed.H
    t_ = prebuild.LOOK_TARGET
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for a, b in zip(cut, cut[1:]):
            m = (a + b) / 2
            if b - a < 0.3 or any(x <= m < y for x, y in cutaways):
                continue
            png = Path(tmp) / f"s{m:.2f}.png"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{m:.3f}", "-i", str(mp4), "-frames:v", "1", str(png)], check=True)
            found = [f for f in prebuild.faces(png) if top <= f[1] <= top + bh]
            st = prebuild.region_stats(png, 0, top, ed.W, bh)
            row = f"{a:.2f}-{b:.2f} s: "
            if found:
                fx, fy, fw_, fh_ = found[0]
                row += (f"face {fh_ / bh:.0%} of the band (29-36%), eyes {(fy + 0.38 * fh_ - top) / bh:.0%} down, "
                        f"{(fx + fw_ / 2) / ed.W - 0.5:+.0%} off centre; ")
            else:
                row += "no frontal face found (turned head?); "
            look = [f"{k} {st[k]:.0f} ({lo}-{hi})" for k, (lo, hi) in (("y", t_["y"]), ("sat", t_["sat"]))
                    if not lo * 0.95 <= st[k] <= hi * 1.05]
            row += "look OK" if not look else "look off: " + ", ".join(look)
            out.append(row)
    return out


def sequence_table(plan, c):
    """time | line | on screen | sound, one row per stretch between picture changes (edit seconds)."""
    import edit_from_reference as ed
    full, spans, length, events, beats, kept = timeline(plan, c)
    marks = sorted({0.0, length, *[x for e in events if e["type"] in ("cutaway_video", "photo_card")
                                   for x in (e["t"], min(length, e["t"] + e["dur"]))]})
    rows = ["| time (edit s) | line | on screen | sound |", "|---|---|---|---|"]
    for a, b in zip(marks, marks[1:]):
        if b - a < 0.05:
            continue
        said = " ".join(w["w"] for w in kept if a <= w["t"] < b)
        shown = [("photo card" if e["type"] == "photo_card" else "b-roll: " + re.sub(r"^b-roll: ", "", e.get("copies", "")))
                 for e in events if e["type"] in ("cutaway_video", "photo_card") and e["t"] <= a + 0.01 < e["t"] + e["dur"]]
        moves = [f"{e['type'].replace('_', ' ')} on '{e.get('sync_word', '')}'" for e in events
                 if e["type"] in ("zoom_punch", "shake") and a <= e["t"] < b]
        snd = [f"{c_['t']:.2f} {Path(c_['file']).stem}" for c_ in beats if a <= c_["t"] < b] + \
              [f"{e['t'] + e['dur']:.2f} {Path(e['sfx_out']).stem} (back)" for e in events
               if e.get("sfx_out") and a <= e["t"] + e["dur"] < b]
        rows.append(f"| {a:.2f}-{b:.2f} | {said} | {'; '.join(shown + moves) or 'speaker'} | {', '.join(snd)} |")
    sync = ["| sound (edit s) | file | nearest word | off by |", "|---|---|---|---|"]
    for b_ in sorted(beats, key=lambda x: x["t"]):
        w = min(kept, key=lambda w: abs(w["t"] - b_["t"]), default=None)
        if w:
            sync.append(f"| {b_['t']:.2f} | {Path(b_['file']).name} | {w['w']} ({w['t']:.2f}) | {(b_['t'] - w['t']) * ed.FPS:+.1f} frames |")
    return rows, sync


# ---------- main ----------

def main():
    campaign = fm.find_campaign(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else None
    if campaign is None:
        return build_clip()
    with tools_lock.exclusive(ROOT / ".cache" / "workflow" / campaign.name / "edit.lock", wait=True):
        tools_lock.held(campaign, "make_clip", build_clip)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cut_input(script):
    cut = script.get("cut") or {}
    source = cut.get("source") or script.get("verified_source") or script.get("source_url")
    path = Path(source or "")
    stat = path.stat() if path.is_file() else None
    return [source, stat.st_size if stat else None, stat.st_mtime_ns if stat else None, cut.get("pieces")]


def build_clip():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("campaign")
    ap.add_argument("topics", nargs="?", help="previews/topics/<stamp>.json")
    ap.add_argument("--pick", type=int, help="the script's rank")
    ap.add_argument("--clip", help="raw clip mp4 to edit directly (skips align/cut/brief)")
    ap.add_argument("--hook", help="the owner's hook (default: the pick's own)")
    ap.add_argument("--title", help="the exact YouTube title (default: hook + the card's title tags)")
    ap.add_argument("--dry", action="store_true", help="plan + checks only, nothing built")
    ap.add_argument("--redo", choices=STEPS, help="redo this step and every step after it")
    ap.add_argument("--quick-brief", action="store_true", help="brief without the word check (no CHECK WORD lines)")
    ap.add_argument("--accept", action="append", default=[], metavar="CHECK",
                    help="a check group the owner accepts (e.g. 'LENGTH CHECK'): listed in the report, not a stop")
    ap.add_argument("--broll", action="store_true", help="opt into external footage and photo cards")
    ap.add_argument("--music", help="viral music preset name (e.g. memory-reboot, runway) or audio path")
    ap.add_argument("--music-start", type=float, help="override music start_s (default: preset's viral drop)")
    ap.add_argument("--movie", action="store_true", help="cinematic movie/TV mode (auto-trim 0.0s silence, no podcast zooms/SFX, 3-word captions)")
    ap.add_argument("--lang", default="auto", help="Whisper language: 'auto', 'en' (small.en), or ISO code like 'fr' (small)")
    ap.add_argument("--job", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.job and not re.fullmatch(r"[a-f0-9]{16}", a.job):
        ap.error("invalid job ID")
    T0 = time.time()
    campaign = fm.find_campaign(a.campaign)
    if a.clip:
        clip_path = Path(a.clip) if Path(a.clip).is_absolute() else (campaign / a.clip if (campaign / a.clip).is_file() else ROOT / a.clip)
        clip_path.is_file() or fm.fail(f"clip not found: {a.clip}")
        topics = clip_path
        data = {}
        script = {"name": clip_path.stem, "rank": 1, "hook": a.hook or clip_path.stem, "lines": [], "gate": [], "cut": {"clip": str(clip_path), "pieces": [], "source": str(clip_path)}}
        hook = (a.hook or script["hook"]).strip()
        hook, emoji_note = emoji_fix(hook)
        name = re.sub(r'[^a-z0-9]+', '_', clip_path.stem.lower()).strip('_')[:24] or 'clip'
    else:
        a.topics or fm.fail("topics is required unless --clip is given")
        a.pick is not None or fm.fail("--pick is required unless --clip is given")
        topics = Path(a.topics) if Path(a.topics).is_absolute() else (campaign / a.topics if (campaign / a.topics).is_file()
                                                                        else ROOT / a.topics)
        data = json.loads(topics.read_text(encoding="utf-8"))
        idx = next((i for i, s in enumerate(data["scripts"]) if s.get("rank") == a.pick), None)
        idx is not None or fm.fail(f"no script with rank {a.pick} in {topics.name}")
        script = data["scripts"][idx]
        short = [g for g in script.get("gate", []) if g.startswith("TOO SHORT")]
        if short and "TOO SHORT" not in {x.upper() for x in a.accept}:
            fm.fail(f"pick #{a.pick} is not offered as-is: {short[0]} (or --accept \"TOO SHORT\" after the owner decides)")
        hook = (a.hook or script["hook"]).strip()
        hook, emoji_note = emoji_fix(hook)
        name = f"{re.sub(r'[^a-z0-9]+', '_', script['name'].lower()).strip('_')[:20] or 'clip'}_r{script['rank']}"  # = topic_scan's
    if a.job:
        name += f"_{a.job}"
    out_dir = campaign / "previews" / "clips"
    out_dir.mkdir(parents=True, exist_ok=True)
    R = Run(campaign, name, out_dir / f"{name}_state.json")
    if a.clip:
        R.state["steps"].setdefault("align", {"done": True})
        R.state["steps"].setdefault("cut", {"raw": str(clip_path), "cut_input": str(clip_path)})
    import campaign as card_tool
    card = card_tool.load_card(campaign) or fm.fail("no campaign card")
    # Auto-switch Whisper to multilingual 'small' for non-English campaigns/hooks (never mangle French/Spanish with small.en)
    card_blob = json.dumps(card, ensure_ascii=False).lower()
    is_non_en = (a.lang not in ("auto", "en")) or any(
        k in card_blob for k in ("french", "français", "spanish", "español", "german", "italian", "portuguese")
    ) or any(ord(ch) > 127 and ch.isalpha() for ch in hook)
    if is_non_en and not os.environ.get("WHISPER_MODEL"):
        os.environ["WHISPER_MODEL"] = "small"
        ENV["WHISPER_MODEL"] = "small"
    preset = card_preset(card)
    if preset["no_broll"] and preset["require_broll"]:
        fm.fail("STOP: the approved campaign card both requires and prohibits B-roll. Check the rule.")
    is_movie = a.movie or preset["movie_mode"]
    wants_broll = not preset["no_broll"] and not is_movie and (a.broll or preset["require_broll"])
    ep_override = {**(card.get("edit_preset") or {}), "no_broll": not wants_broll,
                   "no_photo_card": preset["no_photo_card"] or not wants_broll,
                   "movie_mode": is_movie}
    if a.music:
        resolved_m = music_presets.resolve_music(a.music, start_s=a.music_start)
        ep_override["default_music"] = resolved_m["file"]
        ep_override["music_start_s"] = resolved_m["start_s"]
        ep_override["no_music"] = False
    job_card = dict(card, edit_preset=ep_override)
    plan_file = out_dir / f"plan_{name}.json"
    stage = a.redo
    card_digest = hashlib.sha256(json.dumps(card, sort_keys=True).encode()).hexdigest()
    if R.state.get("topics") not in (None, str(topics)) or (
            R.done("cut") and R.state.get("cut_input") != cut_input(script)):
        stage = "align"
    elif R.state.get("broll_enabled") != wants_broll and R.state["steps"]:
        stage = "broll"
    elif R.state.get("hook") not in (None, hook) or R.state.get("title") != a.title or R.state.get("card_digest") not in (None, card_digest):
        stage = stage or "plan"
    elif R.state.get("accept", []) != a.accept or (plan_file.is_file() and R.state.get("plan_digest") != digest(plan_file)):
        stage = stage or "checks"
    if stage:
        for step in STEPS[STEPS.index(stage):]:
            R.state["steps"].pop(step, None)
    elif R.done("report") and not a.dry:
        upload = Path(R.state["steps"]["build"]["upload"])
        if upload.is_file():
            fm.say(f'Review card already built: {R.state["steps"]["report"]["report"]}')
            return
        for step in ("build", "qa", "report"):
            R.state["steps"].pop(step, None)
    if a.dry:
        for s in STEPS[STEPS.index("build"):]:
            R.state["steps"].pop(s, None)
    hook = hook.replace("\\r\\n", " ").replace("\\n", " ").replace("\\r", " ").strip()
    if a.title:
        a.title = a.title.replace("\\r\\n", " ").replace("\\n", " ").replace("\\r", " ").strip()
    R.state.update(hook=hook, title=a.title, accept=a.accept, topics=str(topics), pick=a.pick, started=R.state.get("started") or time.strftime("%m-%d %H:%M"),
                   broll_enabled=wants_broll, card_digest=card_digest)
    if not a.dry and a.redo not in ("qa", "report"):
        R.state["runs"] = R.state.get("runs", 0) + 1
        if R.state["runs"] > 4:  # owner 2026-11-29: fix everything in ONE plan edit, max 2 renders, then the owner
            fm.fail("LOOP CAP: this pick already needed 4 make_clip runs. STOP iterating - hand the report to the "
                    "owner and say what is left. More runs only burn usage (measured 12-05: x13 runs, v22 builds).")
    R.save()
    fm.say(f"make_clip {campaign.name}: pick #{a.pick} {script['name']} -> {name}\n  hook: {hook}")
    src_title = next((d.get("title", "") for d in data.get("sources", []) if script.get("source_url", "")[-11:] in d.get("url", "")), "")
    human = [emoji_note] if emoji_note else []

    def line_cut_pieces():
        """The pieces the LINES say (the truth after a hand line edit); [] when the lines carry none."""
        return [list(map(float, p)) for ln in (script.get("lines") or []) for p in (ln.get("cut_pieces") or [])]

    def align():
        if a.clip:
            return {"done": True}
        if (script.get("cut") or {}).get("pieces") and a.redo != "align":
            return {"skipped": "the pick already has its exact word cut"}
        code, text = R.tool("align", "topic_scan.py", campaign.name, "--align", topics, "--pick", a.pick)
        data.update(json.loads(topics.read_text(encoding="utf-8")))
        script.update(data["scripts"][idx])
        cut = script.get("cut") or {}
        if code or not cut.get("pieces"):
            fm.fail(f"align failed: {cut.get('error') or text[-400:]}")
        return {"notes": cut.get("notes", [])}

    R.step("align", align)
    cut = script["cut"]
    R.state["cut_input"] = cut_input(script)
    context_name = name if a.job else Path(cut["clip"]).stem.removeprefix("ctx_")
    clip = clip_path if a.clip else (campaign / "previews" / f"ctx_{context_name}.mp4")

    def do_cut():
        if a.clip:
            return {"raw": str(clip_path), "clip": str(clip_path)}
        side = clip.with_suffix(".json")
        expected = (line_cut_pieces() if a.redo == "cut" else []) or [list(map(float, p)) for p in cut["pieces"]]
        info = json.loads(side.read_text(encoding="utf-8")) if side.is_file() else {}
        same = stage != "align" and info.get("source") == cut["source"] and [list(map(float, p)) for p in info.get("scenes", [])] == expected
        import context_clip
        if clip.is_file() and same and not context_clip.frame_gaps(clip):
            return {"clip": str(clip), "skipped": "clip exists with the same pieces"}
        code, text = R.tool("cut", "context_clip.py", campaign.name, cut["source"], context_name,
                            *[f"{a}-{b}" for a, b in expected], "--no-snap")
        if code or not clip.is_file():
            fm.fail(f"context_clip failed: {text[-400:]}")
        return {"clip": str(clip), "sheet": grab(r"Scenes sheet[^:]*: (.+)$", text)}

    def do_brief():
        args = ["edit_template.py", campaign.name, "brief", clip, "--brief-template", "T15"]
        if a.quick_brief or os.environ.get("WHOP_GEMINI_EDIT") != "1":
            args.append("--quick")
        code, text = R.tool("brief", *args)
        plan = grab(r"Draft plan \(fill in, then build with --plan\): (.+\.json)", text)
        if code or not plan:
            fm.fail(f"brief failed: {text[-400:]}")
        d = json.loads(Path(plan).read_text(encoding="utf-8"))["clips"][0]
        doubts = [f"CHECK WORD at {x['start']:.1f}s: '{x['heard']}' = " + " / ".join(x["options"]) for x in d.get("word_doubts", [])]
        return {"draft": plan, "brief": grab(r"^Brief: (.+\.md)$", text), "check_words": doubts}

    pieces_wanted = max(4, round(0.3 * (cut.get("length_s") or 15))) + 1  # one may become the card  # T15 cut density (~5.5 edges per 10 s)

    def do_broll():
        if not wants_broll:
            return {"broll": None, "skipped": "B-roll was not requested"}
        try:
            code, text = R.tool("broll", "broll_finder.py", campaign.name, topics, "--pick", idx + 1,
                                "--pieces", min(pieces_wanted, 3), "--rounds", 1, "--max-downloads", 5, timeout=120)
        except subprocess.TimeoutExpired:
            return {"broll": None, "skipped": "B-roll search reached its 120-second budget"}
        file = grab(r"^Saved (.+\.json) \(", text)
        return {"broll": file if not code else None, "skipped": None if file and not code else "B-roll search returned no usable footage"}

    with ThreadPoolExecutor(1) as pool:  # b-roll (Gemini + downloads) runs while the clip is cut and briefed
        job = pool.submit(R.step, "broll", do_broll)
        R.step("cut", do_cut)
        R.step("brief", do_brief)
        job.result()
    human += R.state["steps"]["brief"].get("check_words", [])
    human += [f"CUT NOTE (topic_scan): {n}" for n in cut.get("notes", [])]
    broll_step = R.state["steps"]["broll"]
    if wants_broll and broll_step.get("skipped"):
        human.append(broll_step["skipped"])
    if preset["require_broll"] and not broll_step.get("broll"):
        fm.fail("STOP: this campaign requires B-roll. Supply approved footage before building.")
    c = clip_words(campaign, clip)

    def do_plan():
        draft = json.loads(Path(R.state["steps"]["brief"]["draft"]).read_text(encoding="utf-8"))
        broll_path = R.state["steps"]["broll"].get("broll")
        broll = json.loads(Path(broll_path).read_text(encoding="utf-8")) if broll_path else {"events": [], "pieces": []}
        plan = make_plan(campaign, job_card, script, cut, broll, draft["clips"][0], c, hook, a.title, src_title)
        tools_lock.atomic_write(plan_file, json.dumps({"template": "T15", "style": "S8", "look": False, "version": 1,
                                         "clips": [plan]}, indent=2, ensure_ascii=False))
        return {"plan": str(plan_file), "notes": plan["make_clip_notes"], "emoji": emoji_check(hook)}

    R.step("plan", do_plan)
    human += [f"HOOK: {x}" for x in R.state["steps"]["plan"].get("emoji", [])]
    human += [n for n in R.state["steps"]["plan"].get("notes", []) if n.startswith(("HUMAN", "LOOK"))]

    def load_plan():
        text = plan_file.read_text(encoding="utf-8")
        return plan_schema.validate_or_die(json.loads(text), plan_file, text)  # a hand edit is checked HERE

    def save_plan(saved):
        v = plan_schema.bump(saved)
        tools_lock.atomic_write(plan_file, json.dumps(saved, indent=2, ensure_ascii=False))
        fm.say(f"plan v{v} saved: {plan_file.name}")  # readback: every save is visible, a dropped edit too

    def do_checks():
        log = []
        for f in R.logs.glob("check_only*.log"):  # this run's checks only
            f.unlink()
        saved = load_plan()
        p0 = saved["clips"][0]
        cw = clip_words(campaign, clip, p0)
        if any(e["type"] == "photo_card" for e in p0["events"]):
            log.append(place_card(p0, cw) or "no photo card")
        before = json.loads(plan_file.read_text(encoding="utf-8"))
        if before != saved:
            save_plan(saved)
        fix_code, fix_text = R.tool("autofix", "prebuild.py", campaign.name, clip, "--plan", plan_file,
                                    "--autofix", "--skip-join-listen")
        if fix_code not in (0, 1) or "Pre-build " not in fix_text:
            fm.fail(f"Mechanical check failed: {fix_text[-500:]}")
        saved = load_plan()
        reframes = saved["clips"][0].get("reframe") or []
        if any("adjust" in reframe for reframe in reframes):
            for reframe in reframes:
                reframe.pop("adjust", None)
            save_plan(saved)
        code, text = R.tool("check_only", "edit_template.py", campaign.name, "T15", clip, "--plan", plan_file,
                            "--check-only")
        if code or "Check only:" not in text:
            fm.fail(f"Pre-build check failed: {text[-500:]}")
        groups = parse_checks(text)
        if "ALL CHECKS OK" not in text and not any(groups.values()):
            fm.fail(f"Pre-build check returned an unrecognized failure: {text[-500:]}")
        if preset["require_broll"] and not any(e["type"] == "cutaway_video" for e in load_plan()["clips"][0]["events"]):
            groups["REQUIRED FOOTAGE"] = ["Campaign requires usable B-roll in the final cut."]
        advisory = set(NOT_FAILS) | accepted
        saved_plan = load_plan()
        if not saved_plan.get("look", True):
            advisory.add("LOOK CHECK")
        if saved_plan["clips"][0].get("broll_optional"):
            advisory |= {"FRAMING CHECK", "LOOK CHECK"}
        advisory.discard("REQUIRED FOOTAGE")
        fails = {g: v for g, v in groups.items() if v and g not in advisory}
        info = {g: v for g, v in groups.items() if v and g in advisory
                and not (g == "LOOK CHECK" and not saved_plan.get("look", True))}
        ok = not fails  # only accepted groups left: build (their lines stay human items in the report)
        sheet = broll_sheet(load_plan()["clips"][0], out_dir / f"{name}_broll_sheet.png")
        return {"done": ok, "ok": ok, "fails": fails, "info": info, "log": log,
                "broll_sheet": str(sheet) if sheet else None,
                "pieces": [f"{e.get('sync_word')}: {e.get('copies', '')[:120]} ({e['file']})" for e in load_plan()["clips"][0]["events"]
                           if e["type"] in ("cutaway_video", "photo_card") and e.get("file")]}

    accepted = {x.upper() for x in a.accept}
    chk = R.step("checks", do_checks)
    R.state["checks_last"] = chk
    R.state["plan_digest"] = digest(plan_file)
    R.save()
    if chk.get("broll_sheet"):
        human.append(f"LOOK at every picture the edit cuts to (does each show what its word says?): {chk['broll_sheet']}")
    for g, v in chk.get("info", {}).items():
        human += [human_note(g, x) for x in v]
    if not chk.get("ok"):
        for g, v in chk.get("fails", {}).items():
            human += [human_note(g, x) for x in v]
        R.state["steps"].pop("checks", None)  # re-checked on the next run (after the human fix in the plan)
        R.save()
        R.state["report_path"] = str(write_report(R, campaign, name, script, hook, clip, plan_file, human, stopped=True))
        R.save()
        fm.fail("checks need a human: fix the plan (or the hook/title), then run the same command again")
    if a.dry:
        write_report(R, campaign, name, script, hook, clip, plan_file, human, stopped=False)
        fm.say("--dry: checks OK, nothing built")
        return

    def do_build():
        if R.state.get("builds", 0) >= 2:  # owner 2026-11-29 HARD: max 2 renders per clip, then the owner
            fm.fail("MAX RENDERS (2) reached for this clip: the owner takes it from here. Do NOT rebuild or "
                    "hand-edit the plan again - collect what is wrong and tell the owner.")
        R.state["builds"] = R.state.get("builds", 0) + 1
        # The same renderer's check-only pass already validated this exact plan.
        if R.state["plan_digest"] != digest(plan_file):
            fm.fail("STOP: the plan changed after verification. Re-run the checks.")
        R.save()
        code, text = R.tool(f"build{R.state['builds']}", "edit_template.py", campaign.name, "T15", clip, "--plan", plan_file,
                            "--no-open", "--no-listen", "--skip-prebuild")
        mp4 = grab(r"^Clip 1: (.+\.mp4)$", text)
        if code or not mp4:
            fm.fail(f"build failed: {text[-800:]}")
        # The renderer saves the plan it used. Resume from that saved version.
        R.state["plan_digest"] = digest(plan_file)
        auto = re.findall(r"^\s{4}(.+)$", text.split("AUTO CHECK problems")[1], re.M)[:20] if "AUTO CHECK problems" in text else []
        return {"mp4": mp4, "upload": grab(r"post this one: (.+\.mp4)", text) or mp4,
                "preview": grab(r"Review copy with the in-app song \(NOT for upload\): (.+\.mp4)", text),
                "auto_checks": "OK" if "Auto checks: OK" in text else auto,
                "not_ready": [ln.strip() for ln in text.splitlines() if "NOT READY" in ln or "SOUND DROPPED" in ln],
                "left_out": [ln.strip()[10:] for ln in text.splitlines() if ln.strip().startswith("Left out:")]}

    b = R.step("build", do_build)

    def do_qa():
        import prebuild
        saved = load_plan()
        p = saved["clips"][0]
        cw = clip_words(campaign, clip, p)
        full, spans, length, events, beats, kept = timeline(p, cw)
        try:
            bad, by_ear = prebuild.join_listen(fm.client(), clip, full, spans, kept, T0, final=b["mp4"])
        except Exception as e:
            bad, by_ear = [f"not heard ({str(e)[:100]})"], []
        scan = frame_scan(b["mp4"], p, cw)
        shots = final_shots(b["mp4"], p, cw)
        code, text = R.tool("strip", "strip.py", b["mp4"], "--sound")
        sheets = re.findall(r"(\S+_strip_\d+\.png)", text)
        title, desc = p["title"], p["caption"]
        code, ctext = R.tool("campaign_check", "campaign.py", "check", campaign.name, b["upload"], "--title", title,
                             "--description", desc, "--qa")
        fails = re.findall(r"^\s+FAIL: (.+)$", ctext, re.M)
        allowed = [f for f in fails if "LIVE Content Rewards" in f or "VPN off" in f or "IP lookup" in f]
        return {"join_final": bad, "join_by_ear": by_ear, "frames": scan, "final_shots": shots, "sheets": sheets,
                "campaign_check": [f for f in fails if f not in allowed], "campaign_check_allowed": allowed,
                "campaign_pass": "PRECHECK PASS" in ctext}

    R.step("qa", do_qa)
    qa = R.state["steps"]["qa"]
    human += [f"JOIN (final): {x}" for x in qa["join_final"]] + [f"CHECK BY EAR (final): {x}" for x in qa["join_by_ear"]]
    human += [f"FRAME SCAN: {x}" for x in qa["frames"]["fails"]]
    human += [f"CAMPAIGN CHECK: {x}" for x in qa["campaign_check"]]
    if b["auto_checks"] != "OK":
        human += [f"AUTO CHECK: {x}" for x in b["auto_checks"]]
    human += [f"BUILD: {x}" for x in b["not_ready"]]
    human += [f"BUILD {x}" for x in b.get("left_out", []) if x.startswith("BLINK")]
    R.step("report", lambda: {"report": str(write_report(R, campaign, name, script, hook, clip, plan_file, human, stopped=False))})
    fm.say(f"\n=== OWNER REVIEW CARD ({name}) ===")
    fm.say(f"  Preview MP4:   {b.get('preview') or b['upload']}")
    fm.say(f"  Upload MP4:    {b['upload']}")
    if R.state.get("checks_last", {}).get("broll_sheet"):
        fm.say(f"  B-roll sheet:  {R.state['checks_last']['broll_sheet']}")
    fm.say(f"  Report:        {R.state['steps']['report']['report']}")
    fm.say(f"  Tweak command: python plan_edit.py \"{plan_file.as_posix()}\" --show")
    fm.say(f"  Human items:   {len(human)} ({'NONE - ready for owner review' if not human else 'see below'})")
    fm.say(f"  Total time:    {fm.elapsed(T0)}")
    for h in human:
        fm.say(f"  HUMAN: {h}")


def write_report(R, campaign, name, script, hook, clip, plan_file, human, stopped):
    st = R.state["steps"]
    out = R.file.parent / f"{name}_report.md"
    lines = [f"# {name}: {script['name']} (pick #{script['rank']})", "", f"Hook: {hook}", f"Clip: {clip}", f"Plan: {plan_file}"]
    lines += ["", f"Source: {script.get('source_url', '')}", "## Source evidence"]
    for line in script.get("lines", []):
        start = line.get("source_start_s", 0)
        heard = line.get("heard")
        quote = f'Whisper match: ?{heard}?' if heard else "Word match unavailable"
        speaker = line.get("speaker") or "unknown"
        lines.append(f"- {start:.1f}s | ?{line['text']}? | {quote} | speaker suggestion: {speaker} (unverified)")
    lines.append("")
    b = st.get("build") or {}
    if b:
        lines += [f"Upload file (no music, CTA): {b.get('upload')}", f"Owner preview (in-app song mixed): {b.get('preview')}",
                  f"Build MP4 (before the CTA): {b.get('mp4')}", f"Builds: {R.state.get('builds', 0)}"]
    lines += ["", "## Status", "STOPPED before the build: the items below need a human" if stopped else
              ("Built, QA done" if b else "Checks OK (dry run, nothing built)"), ""]
    lines += ["## Human items", *([f"- {h}" for h in human] or ["- none"]), ""]
    if plan_file.is_file():
        saved = json.loads(plan_file.read_text(encoding="utf-8"))
        p = saved["clips"][0]
        lines += [f"Title: {p['title']}", "", "Description:", "```", p["caption"], "```", ""]
        try:
            rows, sync = sequence_table(p, clip_words(campaign, clip, p))
            lines += ["## Text sequence", *rows, "", "## Sync table (each sound vs the nearest word start)", *sync, ""]
        except Exception as e:
            lines += [f"(sequence table failed: {e})", ""]
        lines += ["## Plan notes", *[f"- {n}" for n in p.get("make_clip_notes", [])], ""]
    ch = st.get("checks") or R.state.get("checks_last") or {}
    if ch or stopped:
        lines += ["## Pictures the edit cuts to (look at each)", f"Sheet: {ch.get('broll_sheet')}",
                  *[f"- {x}" for x in ch.get("pieces", [])], ""]
        lines += ["## Pre-build checks", *[f"- {x}" for x in ch.get("log", [])]]
        last = sorted(R.logs.glob("check_only*.log"))
        if last:
            lines += ["```", *[ln for ln in last[-1].read_text(encoding="utf-8").splitlines()
                               if re.match(r"^\s{2,}\S", ln) or "Check only" in ln], "```"]
        lines.append("")
    if b:
        lines += ["## Build", f"- auto checks: {b.get('auto_checks')}", *[f"- {x}" for x in b.get("not_ready", [])],
                  *[f"- left out: {x}" for x in b.get("left_out", [])], ""]
    qa = st.get("qa") or {}
    if qa:
        fr = qa["frames"]
        lines += ["## QA on the final",
                  f"- joins heard again in the final (two ears): {'OK' if not qa['join_final'] else '; '.join(qa['join_final'])}",
                  *[f"- check by ear: {x}" for x in qa["join_by_ear"]],
                  f"- every-frame scan: {'OK' if not fr['fails'] else ''} ({'; '.join(fr['notes'])}; cuts at {fr['cuts']})",
                  *[f"  - FAIL {x}" for x in fr["fails"]],
                  "- framing + look on the final:", *[f"  - {x}" for x in qa["final_shots"]],
                  "- strip sheets (picture + sound): " + ", ".join(qa["sheets"]),
                  f"- campaign.py check: {'PASS' if qa['campaign_pass'] else 'FAIL'}",
                  *[f"  - FAIL {x}" for x in qa["campaign_check"]],
                  *[f"  - allowed now (live page / VPN, checked before upload): {x}" for x in qa["campaign_check_allowed"]], ""]
    lines += ["## Time per step", "| step | took | when |", "|---|---|---|",
              *[f"| {k} | {v.get('took_s', 0):.0f} s | {v.get('at', '')} |" for k, v in st.items()],
              f"| total | {sum(v.get('took_s', 0) for v in st.values()):.0f} s | |", ""]
    count = sum(len(re.findall(r"^Hosted Gemini request ", path.read_text(encoding="utf-8", errors="replace"), re.M))
                for path in R.logs.glob("*.log"))
    lines += [f"Edit Gemini calls in saved tool logs: {count}", f"Build attempts: {R.state.get('runs', 0)}", ""]
    code, text = R.tool("retro", "retro.py", campaign.name, "--no-save", "--since", R.state.get("started", time.strftime("%m-%d %H:%M")))
    lines += ["## Retro (retro.py --no-save)", "```", text.strip(), "```"]
    tools_lock.atomic_write(out, "\n".join(lines) + "\n")
    fm.say(f"Report: {out}")
    return out


if __name__ == "__main__":
    main()
