"""T15 pre-build checks (instant, before a --plan build; like SOUND CHECK). Each returns problem lines, [] = OK.
Every line says the exact fix (the plan value from -> to, in clip-file seconds = the plan's own time base, with
the edit time next to it), so one check run shows everything and one --autofix applies the mechanical ones.

B-ROLL CHECK   30-50% b-roll, pieces 1.2-1.9 s, first at 2-5 s, b-roll until the last line's first word (+ J-cut)
TITLE CHECK    the plan's title + missing required tags, max 100 characters (every template)
HOOK EMOJI     (every template) each hook emoji has a glyph in the editor's emoji font (no empty box)
LENGTH CHECK   spoken length as the build cuts it (clip end included): T15 11-21 s, the card's range wins
TIMING CHECK   every b-roll in/out, card, zoom and sound within 1 frame of a word start (sfx_on_peak on)
SOUND CLASH    two sounds on one beat (the build drops one = NOT READY): which one goes
DENSITY CHECK  cuts / zooms per 10 s within +-20% of the locked T15 reference (layouts.json), sounds 7-11 per 10 s
SAFE ZONE      (every template) cards, tags, counters, labels: outside the bottom 25% / right 12% / top 10%, text big
               enough; text INSIDE photo cards and b-roll pictures (OCR) at their placed position too
JOIN LISTEN    every join of the edit (pause cuts, cut_outs, context_clip scene joins) rendered (3 s around it) and
               heard by two ears (Gemini + OpenAI), one sound per request: an extra or cut word BOTH ears hear = a fail;
               one ear only = CHECK BY EAR (the exact second; listen yourself, not a fail)
SHOT CHECK     camera changes re-detected in the clip (ffmpeg scene score, like the editor): a reframe switch that no
               longer sits on one (a context_clip re-cut moved it) snaps onto it; a crop showing the other person
FRAMING CHECK  per speaker shot after the reframe (face detection): face 29-36% of the band height, eyes ~1/3 down,
               headroom, centred, nobody else in frame; --autofix sets the shot's reframe
FRAME GAP      (every template) the clip has one frame every 1/30 s (a missing slot = picture ahead of the sound)
QUALITY CHECK  upscale per shot (crop size vs the band): over 1.35x = soft; the source's own resolution
LOOK CHECK     per speaker shot (middle 60% of the band, signalstats) after the plan's adjust: only a too-dark (Y < 45),
               grey or flat shot is lifted; never darkened or desaturated (owner 11-30: the camera's own look)

    python prebuild.py "<campaign>" <clip.mp4> --plan <plan.json> [--autofix] [--skip-join-listen]
        all checks, every fix value; --autofix applies the safe ones (snap times to word starts, clamp into the
        safe zone, b-roll pieces to 1.2-1.9 s, drop a clashing sound) and rewrites the plan (a .bak copy is kept)
    python prebuild.py reference     measures the reference plan's density into layouts.json (T15)
"""
import difflib
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import edit_from_reference as ed
import find_moments as fm
import plan_schema

ROOT = Path(__file__).resolve().parent
FRAME = 1 / ed.FPS
TOL = FRAME + 0.004  # "within 1 frame"
J_CUT_S = 0.25  # the b-roll may hold this long into the last line (the reference J-cuts 0.19 s)
MAX_SNAP_S = 0.35  # --autofix moves a time onto a word start only this far (more = a choice, not a fix)
SAFE = {"top": 0.10, "bottom": 0.75, "right": 0.88, "left": 0.0}
MIN_TEXT_H = 0.021  # main text line: ~0.022 of the frame height (the reference's headline is 0.0215)
MIN_SMALL_H = 0.012  # small lines (outlet, role, source)
TEXT_EVENTS = ("news_card", "name_tag", "counter", "label", "text_popup")
TIMED = ("cutaway_video", "photo_card", "news_card", "name_tag", "counter", "zoom_punch", "zoom_smooth", "shake", "label",
         "text_popup")
LISTEN_MIN_S = 3.0  # every Gemini/OpenAI listen hears at least 3 s (2 s windows came back as nonsense)
SCENE_SCORE = 0.3  # ffmpeg scene score of a camera change (the editor's own cut-away shot finder uses 0.3)
SNAP_SHOT_S = 1.0  # a reframe switch this near a camera change belongs to it
MAX_UPSCALE = ed.MAX_UPSCALE  # crop size vs the output band: above it the picture goes soft
FACE_H = (0.29, 0.36)  # face box height / band height (Epiphany; the approved T15 reference is 0.36)
EYES_AT = (0.22, 0.40)  # eye line down the band (~1/3; the approved reference is 0.25)
EYES_AIM = 0.30
LOOK_TARGET = {"y": (55, 64), "sat": (8, 18), "ylow": 22, "yhigh": 124, "u": (123, 124), "v": (134, 145)}
LOOK_TOL = 0.05  # off by more than 5% = fix
CAPTION_HALF_H = 0.035  # half the caption line's height (frame-height fraction)
LOOK_DARK = 45  # Y under this = a too-dark shot (the only brightness fix)
BACKCHANNEL = {"mhm", "mm", "hmm", "mmhmm", "uh", "um", "uhuh", "yeah", "yep", "right", "okay", "ok", "wow", "oh"}


def timeline(plan, words, layout, dur=None):
    """The plan as the build will place it: kept spans, length, events with timeline times, sound beats."""
    plan = {**(layout.get("plan_defaults") or {}), **plan}
    a, b = max(0.0, plan["trim_start"]), plan["trim_end"]
    if dur:  # the build cuts at the clip's real end (a trim_end past it counted air that is not there)
        a, b = min(a, dur - 1), max(min(a, dur - 1) + 1, min(b, dur))
    spans = ed.keep_spans(words, a, b, ed.pause_limit(plan, layout.get("cut_pauses_over_s", 1.2)), plan.get("cut_out", []),
                          plan.get("keep_pauses", []))
    spans = [(round(s * ed.FPS) / ed.FPS, round(e * ed.FPS) / ed.FPS) for s, e in spans if round(e * ed.FPS) > round(s * ed.FPS)]
    length = sum(e - s for s, e in spans)
    events = ed.event_times(plan, words, spans, length)
    for e in events:  # a cut-away never runs onto the next one (the build clips it the same way)
        if e["type"] == "cutaway_video":
            nxt = [o["t"] for o in events if o["type"] == "cutaway_video" and o["t"] > e["t"] + 0.05]
            e["dur"] = min([e["dur"]] + ([min(nxt) - e["t"]] if nxt else []))
    beats = []
    for c in ed.all_cues(plan, plan.get("events", []), words):
        t = ed.sync_time(c, words, spans)
        if t is not None and t <= length + 0.5:
            beats.append(dict(c, t=t))
    kept = [dict(w, t=ed.to_timeline(w["s"], spans)) for w in words
            if ed.to_timeline((w["s"] + w["e"]) / 2, spans) is not None and ed.to_timeline(w["s"], spans) is not None]
    return plan, spans, length, events, beats, kept


def at(t, spans):
    """'9.41 s edit = 10.05 s clip': both time bases (the plan's times are clip-file seconds)."""
    return f"{t:.2f} s edit = {ed.from_timeline(t, spans):.2f} s clip"


def last_line_start(kept):
    """Edit time where the last line (its last clause: after the last , . ? ! or a pause over 0.3 s) starts."""
    start = kept[0]["t"]
    marks = any(re.search(r"[,.?!;:]$", w["w"]) for w in kept[:-1])
    gap = 0.3 if marks else 0.12  # no punctuation from Whisper: the short breath before a clause marks it
    for w, nxt in zip(kept, kept[1:]):
        if re.search(r"[,.?!;:]$", w["w"]) or nxt["t"] - (w["t"] + w["e"] - w["s"]) > gap:
            start = nxt["t"]
    return start


def piece_flaws(f):
    """Seconds into a b-roll video where its own picture cuts (camera change) or flashes (a frame far brighter than
    both neighbours, or a jump up and back within 3 frames); [] for a still. Cached with the camera changes."""
    f = Path(f)
    if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") or not f.is_file():
        return []
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-vf", f"fps={ed.FPS},scale=54:96", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    lum = np.frombuffer(raw, np.uint8).reshape(-1, 96 * 54).mean(axis=1) if raw else np.zeros(0)
    flash = [i / ed.FPS for i in range(1, len(lum) - 1)
             if lum[i] - lum[i - 1] > FLASH_Y and any(abs(lum[j] - lum[i - 1]) < FLASH_Y / 2 for j in range(i + 1, min(len(lum), i + 4)))]
    return sorted(set(shot_changes(f)) | {round(t, 3) for t in flash})


FLASH_Y = 25  # a brightness jump (0-255) up and back within 3 frames = a flash
MIN_PIECE_H = 1080  # owner 11-30: every b-roll piece very HD (16:9 1920x1080 or more; a photo 1080 px tall)
CARD_MIN_H = 700  # the card shows at ~46% of the width (~500 px): a 700 px photo/logo is sharp there
BLUR_VAR = 15  # Laplacian variance of a 960 px wide frame: the blurry whiteboard/code pieces measured 2-5, sharp 25+


def piece_quality(f, min_h=MIN_PIECE_H):
    """Problem words for a b-roll piece: not HD, or blurry/soft-focus (owner 11-30: never blurred or censored)."""
    import cv2
    f = Path(f)
    if not f.is_file():
        return []
    if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
        frames = [cv2.imread(str(f))]
    else:
        cap, frames = cv2.VideoCapture(str(f)), []
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        for k in (n // 4, n // 2, 3 * n // 4):
            cap.set(cv2.CAP_PROP_POS_FRAMES, k)
            ok, fr = cap.read()
            if ok:
                frames.append(fr)
    frames = [x for x in frames if x is not None]
    if not frames:
        return []
    h, w = frames[0].shape[:2]
    out = [] if min(h, w) >= min_h else [f"not HD ({w}x{h}, need {min_h}p+)"]
    sharp = max(cv2.Laplacian(cv2.cvtColor(cv2.resize(x, (960, round(960 * x.shape[0] / x.shape[1]))),
                                           cv2.COLOR_BGR2GRAY), cv2.CV_64F).var() for x in frames)
    if sharp < BLUR_VAR:
        out.append(f"blurry (sharpness {sharp:.0f}, need {BLUR_VAR}+)")
    return out


def piece_scan(events, rng, spans=(), fixes=None):
    """Every b-roll piece scanned for a cut or a flash inside the part the edit shows: past 1.2 s = trimmed before it
    (max_dur_s); earlier = the piece can't be used."""
    out = []
    for e in events:
        if e["type"] != "cutaway_video" or not e.get("file"):
            continue
        bad = [x for x in piece_flaws(e["file"]) if 1 / ed.FPS < x < e["dur"] - 1e-3]
        if not bad:
            continue
        x = bad[0]
        if x - 1 / ed.FPS >= rng[0]:
            new = round(x - 1 / ed.FPS, 3)
            out.append(f"b-roll at {at(e['t'], spans)} ({Path(e['file']).name}) cuts or flashes inside at {x:.2f} s: "
                       f"duration_s {e.get('duration_s')} -> {new:.2f} (max_dur_s {new})")
            if fixes is not None and e.get("_i") is not None:
                fixes += [("event", e["_i"], "max_dur_s", new), ("event", e["_i"], "duration_s", round(new, 2))]
        else:
            out.append(f"b-roll at {at(e['t'], spans)} ({Path(e['file']).name}) cuts or flashes inside at {x:.2f} s "
                       f"(under {rng[0]} s): REJECT this piece (pick another or drop the event)")
    return out


def broll_check(events, length, kept, rules, spans=()):
    out = []
    for line in ed.broll_check(events, length, rules):
        if "ends on b-roll" in line:  # replaced by the last-line rule below (b-roll may run until the last line)
            continue
        if line.startswith("WARN") or line.startswith("no b-roll"):
            out.append(line.replace("WARN ", ""))
    for e in events:
        if e["type"] in ("cutaway_video", "photo_card") and e.get("file"):
            bad = piece_quality(e["file"], CARD_MIN_H if e["type"] == "photo_card" else MIN_PIECE_H)
            if bad:
                out.append(f"{e['type'].replace('_', ' ')} at {at(e['t'], spans)} ({Path(e['file']).parent.name}/"
                           f"{Path(e['file']).name}) is {' and '.join(bad)}: pick a sharp HD piece")
    cuts = sorted((e["t"], e["t"] + e["dur"]) for e in events if e["type"] == "cutaway_video")
    if cuts and kept:
        start = last_line_start(kept)
        if cuts[-1][1] > start + J_CUT_S:
            keep = round(start + J_CUT_S - cuts[-1][0], 2)
            out.append(f"b-roll runs to {cuts[-1][1]:.2f} s, {cuts[-1][1] - start:.2f} s into the last line ('{tail_text(kept, start)}' "
                       f"from {at(start, spans)}): the last line is on the speaker: last b-roll duration_s "
                       f"{cuts[-1][1] - cuts[-1][0]:.2f} -> {keep:.2f}" + ("" if keep >= 1.2 else " (under 1.2 s: start it earlier)"))
    return out


def tail_text(kept, start):
    return " ".join(w["w"] for w in kept if w["t"] >= start - 0.01)[:60]


def nearest(t, kept):
    return min(kept, key=lambda w: abs(w["t"] - t), default=None)


def near_word(t, starts):
    return min((abs(t - s) for s in starts), default=9.0)


def end_target(e, kept, length, cut_starts, rng=(1.2, 1.9)):
    """The word start a cut-away should end on: inside its 1.2-1.9 s, nearest its planned end."""
    end = e["t"] + e["dur"]
    rng = (rng[0], min(rng[1], float(e.get("max_dur_s") or rng[1])))  # a piece with a cut/flash inside ends before it
    ok = [w for w in kept if rng[0] - 0.005 <= w["t"] - e["t"] <= rng[1] + 0.005]
    ok += [{"t": x, "w": "(next b-roll)"} for x in cut_starts if rng[0] - 0.005 <= x - e["t"] <= rng[1] + 0.005]
    return min(ok, key=lambda w: abs(w["t"] - end), default=None)


def timing_check(plan, events, beats, kept, length, spans=(), rng=(1.2, 1.9), fixes=None):
    """Each edit and sound on a word start (+-1 frame). A wordless beat (an on-screen hit) is marked "visual": true.
    fixes (a list) collects the safe changes: (kind, plan index, field, new value)."""
    out = [] if plan.get("sfx_on_peak") else ["sfx_on_peak is off: sounds must peak on their frame (set sfx_on_peak: true)"]
    if fixes is not None and not plan.get("sfx_on_peak"):
        fixes.append(("plan", None, "sfx_on_peak", True))
    starts = [w["t"] for w in kept]
    cut_starts = [e["t"] for e in events if e["type"] == "cutaway_video"]
    for e in events:
        if e.get("visual") or e["type"] not in TIMED:
            continue
        t = e["t"]
        if t > 0.05 and near_word(t, starts) > TOL:
            w = nearest(t, kept)
            out.append(f"{e['type']} at {at(t, spans)} is {near_word(t, starts) * ed.FPS:.1f} frames off a word start: "
                       f"time {e.get('time')} -> {w['s']:.2f} (word '{w['w']}' at {w['t']:.2f} s edit)")
            if fixes is not None and abs(w["t"] - t) <= MAX_SNAP_S and e.get("_i") is not None:
                fixes.append(("event", e["_i"], "time", round(w["s"], 2)))
                fixes.append(("event", e["_i"], "sync_word", w["w"]))
            t = w["t"]
        end = t + e["dur"]
        key = re.sub(r"\W", "", str(e.get("end_word") or "")).lower()
        hit = [w for w in kept if key and re.sub(r"\W", "", w["w"]).lower() == key and w["t"] > t + 0.5]
        if e["type"] == "cutaway_video" and hit:  # the return to the speaker set by its word: duration follows any re-cut
            w = min(hit, key=lambda w: w["t"])
            if abs(w["t"] - end) > TOL:
                out.append(f"b-roll at {at(t, spans)} returns on end_word '{e['end_word']}' at {w['t']:.2f} s edit: "
                           f"duration_s {e.get('duration_s')} -> {w['t'] - t:.2f}")
                if fixes is not None and e.get("_i") is not None:
                    fixes.append(("event", e["_i"], "duration_s", round(w["t"] - t, 2)))
            continue
        if e["type"] == "cutaway_video" and not any(abs(end - x) <= 2 * FRAME for x in cut_starts) and end < length - 0.1 \
                and near_word(end, starts) > TOL:
            tgt = end_target(dict(e, t=t), kept, length, cut_starts, rng)
            fix = f": duration_s {e.get('duration_s')} -> {tgt['t'] - t:.2f} (ends on '{tgt['w']}' at {tgt['t']:.2f} s edit)" \
                if tgt else ": no word start 1.2-1.9 s after its start, move it"
            out.append(f"cut back from the b-roll at {at(end, spans)} is {near_word(end, starts) * ed.FPS:.1f} frames off a word start{fix}")
            if fixes is not None and tgt and e.get("_i") is not None:
                fixes.append(("event", e["_i"], "duration_s", round(tgt["t"] - t, 2)))
    for c in beats:
        if c.get("visual") or c.get("position") == "after" or c.get("layer") or c["t"] < 0.1:
            continue
        if near_word(c["t"], starts) > TOL:
            w = nearest(c["t"], kept)
            own = c.get("_i") is not None
            out.append(f"sound {Path(c['file']).name} at {at(c['t'], spans)} is {near_word(c['t'], starts) * ed.FPS:.1f} frames "
                       f"off a word start: " + (f"sfx time {c.get('time')} -> {w['s']:.2f} (word '{w['w']}')" if own else
                                                "follows its event (fix the event above)") +
                       " (or mark it \"visual\": true when it is an on-screen hit)")
            if fixes is not None and own and abs(w["t"] - c["t"]) <= MAX_SNAP_S:
                fixes.append(("sfx", c["_i"], "time", round(w["s"], 2)))
                fixes.append(("sfx", c["_i"], "sync_word", w["w"]))
    return out


def clash_check(plan, events, beats, length, spans=(), fixes=None, words=()):
    """The build keeps the first sound on a beat (0.25 s; 0.06 s for the same file) and drops the next: say which."""
    back = [{"t": e["t"] + e["dur"], "file": e["sfx_out"], "_back": e.get("_i")} for e in events
            if e.get("sfx_out") and e["t"] + e["dur"] < length - 0.3]
    chosen, out = [], []
    placed = {c.get("_i") for c in beats}
    for i, c in enumerate(plan.get("sfx", [])):
        if i in placed or c.get("layer"):
            continue
        t = ed.sync_time(ed.beat_word(c, words), words, spans) if words else None
        if t is not None and t <= length + 0.5:
            out.append(f"sound {Path(c['file']).name} (sfx {i + 1}) at {at(t, spans)} is on the same beat as another sound "
                       "(the word's own sound wins): the build drops it: remove this sfx")
            if fixes is not None:
                fixes.append(("sfx", i, "_drop", True))
    for c in beats + back:
        if c.get("layer"):
            continue
        hit = next((o for o in chosen if abs(o["t"] - c["t"]) < (0.06 if o["file"] == c["file"] else 0.25)), None)
        if not hit:
            chosen.append(c)
            continue
        out.append(f"sound {Path(c['file']).name} at {at(c['t'], spans)} lands on the same beat as {Path(hit['file']).name} "
                   f"at {hit['t']:.2f} s: the build drops it: " + ("remove this sfx" if c.get("_i") is not None else
                   "remove the event's sfx_out" if c.get("_back") is not None else "move or drop one of them"))
        if fixes is not None and c.get("_i") is not None:
            fixes.append(("sfx", c["_i"], "_drop", True))
        elif fixes is not None and c.get("_back") is not None:
            fixes.append(("event", c["_back"], "sfx_out", None))
    return out


def density(events, beats, length):
    """Per 10 s of the edit: picture cuts (b-roll in and out), zooms (punches, shakes) and sounds."""
    cuts = sorted((e["t"], e["t"] + e["dur"]) for e in events if e["type"] == "cutaway_video")
    edges = {round(x, 2) for a, b in cuts for x in (a, b) if 0.05 < x < length - 0.05}
    zooms = sum(1 for e in events if e["type"] in ("zoom_punch", "zoom_smooth", "shake"))
    zooms += sum(len([p for p in e.get("punches") or [] if p < e["dur"]]) + len(e.get("shake") or [])
                 for e in events if e["type"] == "cutaway_video")
    sounds = len({round(c["t"], 1) for c in beats}) + sum(1 for e in events if e.get("sfx_out"))
    per = 10 / max(length, 1)
    return {"cuts": round(len(edges) * per, 2), "zooms": round(zooms * per, 2), "sounds": round(sounds * per, 2)}


def density_check(events, beats, length, ref, sfx_range=None, tol=0.2):
    """Cuts and zooms within +-20% of the reference; sounds inside the template's sfx_per_10s (T15: 7-11)."""
    have = density(events, beats, length)
    rng = {k: (v * (1 - tol), v * (1 + tol)) for k, v in ref.items()}
    if sfx_range:
        rng["sounds"] = tuple(sfx_range)
    out = []
    for k, (lo, hi) in rng.items():
        if lo <= have[k] <= hi:
            continue
        n_now = have[k] * length / 10
        need = (lo if have[k] < lo else hi) * length / 10
        what = {"cuts": "b-roll in/out edges", "zooms": "zoom punches", "sounds": "sounds"}[k]
        out.append(f"{k} {have[k]:.1f} per 10 s, keep {lo:.1f}-{hi:.1f} (T15 reference {ref.get(k, 0):.1f}): "
                   f"{'add' if have[k] < lo else 'remove'} about {max(1, round(abs(need - n_now) + 0.49))} {what}")
    return out


def title_check(plan, card):
    """The YouTube title as it will be typed: the plan's title plus any required tag it lacks, max 100 characters."""
    title = (plan.get("title") or "").strip()
    if not title:
        return ["no title in the plan (hook emoji @tag #hashtags)"]
    missing = [t for t in (card or {}).get("title_must_have", []) if t.lower() not in title.lower()]
    full = " ".join([title] + missing)
    n = fm.studio_len(full)
    out = [f"title lacks {' '.join(missing)} (added it is {n} characters in Studio)"] if missing else []
    if n > 100:
        out.append(f"title is {n} characters in Studio with its tags (max 100): cut {n - 100} characters of hook words, never a tag")
    return out


def emoji_draw(emoji):
    """The emoji as the editor's sticker draws it (same font and size), as raw pixels."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGBA", (160, 160))
    ImageDraw.Draw(img).text((80, 80), emoji, font=ImageFont.truetype(ed.ea.EMOJI_FONT, 109), embedded_color=True,
                             anchor="mm")
    return img.tobytes()


def hook_emoji_check(plan):
    """Each hook emoji has a glyph in the editor's emoji font (a missing one draws the font's empty box)."""
    box = emoji_draw("\U0010fffd")  # a private code point no font has: the font's own empty box
    font = Path(ed.ea.EMOJI_FONT).name
    out = []
    for e in ed.EMOJI_RE.findall(plan.get("hook_text") or "")[:2]:
        e = e.split("‍")[0].replace("️", "")  # as the editor draws it: one plain emoji
        if e and emoji_draw(e) == box:
            out.append(f"HOOK EMOJI: {e} has no glyph in {font}; use another emoji")
    return out


def frozen_frame_check(clip_path, spans, events=()):
    """Fail if the source clip has a frozen still run (>=0.35 s) inside kept spans not covered by a cutaway."""
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(clip_path), "-vf", "freezedetect=n=0.002:d=0.35", "-an", "-f", "null", "-"],
            capture_output=True, text=True, errors="replace", timeout=30,
        )
    except Exception:
        return []
    freezes, start = [], None
    for line in res.stderr.splitlines():
        m1 = re.search(r"freeze_start:\s*([0-9.]+)", line)
        if m1:
            start = float(m1.group(1))
        m2 = re.search(r"freeze_end:\s*([0-9.]+)", line)
        if m2 and start is not None:
            freezes.append((start, float(m2.group(1))))
            start = None
    if start is not None:
        freezes.append((start, max((b for _, b in spans), default=start + 0.5)))
    cuts = [(e["t"], e["t"] + e["dur"]) for e in events if e.get("type") == "cutaway_video"]
    out = []
    for fs, fe in freezes:
        for a, b in spans:
            os_, oe = max(fs, a), min(fe, b)
            if oe - os_ >= 0.35:
                tl_s = ed.to_timeline(os_, spans)
                tl_e = ed.to_timeline(oe, spans)
                covered = any(cs <= tl_s + 0.1 and ce >= tl_e - 0.1 for cs, ce in cuts)
                if not covered:
                    out.append(f"frozen frame at {os_:.2f}-{oe:.2f} s clip ({oe - os_:.2f} s still): never freeze frames — re-cut from original source or cover with moving B-roll")
    return out


def polish_check(plan):
    """Hard quality gate for spoken T15 clips: block deep-fried filters and bare unstyled drafts."""
    out = []
    sharpen = float(plan.get("sharpen") or 0)
    vivid = float(plan.get("vivid_colour") or 0)
    if sharpen > 1.5:
        out.append(f"heavy filter: sharpen={sharpen:g} (max 1.5; use sharpen=1.0 via plan_edit.py --clean-look)")
    if vivid > 0:
        out.append(f"heavy filter: vivid_colour={vivid:g} (must be 0; run plan_edit.py --clean-look)")
    for i, r in enumerate(plan.get("reframe") or []):
        rs = float(r.get("sharpen") or 0)
        if rs > 1.5:
            out.append(f"heavy filter: reframe[{i}] sharpen={rs:g} (max 1.5; remove per-shot sharpen override)")
    hook = (plan.get("hook_text") or "").strip()
    if not hook:
        out.append("bare draft: hook_text is empty")
    elif not ed.EMOJI_RE.search(hook):
        out.append("bare draft: hook_text has no emoji (add one fitting emoji)")
    if not (plan.get("hook_highlight_words") or []):
        out.append("bare draft: hook_highlight_words is empty (highlight 1-3 key hook words)")
    if not (plan.get("highlight_words") or []) and not plan.get("captions_off"):
        out.append("bare draft: highlight_words is empty (add 3-5 red caption highlight words)")
    if not (plan.get("events") or []) and not plan.get("movie_mode"):
        out.append("bare draft: events is [] (add 2-4 zoom_punch / card / cutaway events)")
    return out


def length_check(length, layout, card, words=(), plan=None):
    """Spoken length (as the build cuts it): the template's range (T15 11-21 s), the card's own minimum wins."""
    lo, hi = layout.get("length_s") or (0, 1e9)
    if card and card.get("length_s"):
        lo, hi = max(lo, card["length_s"][0]), min(hi, card["length_s"][1])
    if lo - 0.05 <= length <= hi + 0.05:
        return []
    fix = f"{lo - length:.2f} s short: keep_pauses on a beat, or trim_end later" if length < lo else \
        f"{length - hi:.2f} s too long: cut_out words or trim_end earlier"
    return [f"{length:.2f} s spoken, keep {lo:g}-{hi:g} s ({fix})"]


def text_box(e, folder, n, caption_size):
    """(width, height, main text height, small text height) as frame fractions, from the real card picture."""
    from PIL import Image
    kind = e["type"]
    if kind == "text_popup":
        size = float(e.get("text_size") or min(0.075, caption_size * 1.5))
        return min(0.9, len(e.get("content", "")) * size * 0.55 * ed.H / ed.W), size * 1.3, size, size
    if kind == "label":
        look = e.get("label_look")
        png = ed.label_png(folder, e["content"] or "?", n, look)
        main, small = ((look.get("line_px") or [100])[0], (look.get("line_px") or [100])[-1]) if look else (92, 64)
    else:
        card = dict(e, value=f"{e.get('prefix', '')}{float(e.get('to', 0)):.{int(e.get('decimals', 1))}f}{e.get('suffix', '')}") \
            if kind == "counter" else e
        png = ed.info_card_png(folder, card, n)
        main, small = {"news_card": (54, 40), "name_tag": (58, 38), "counter": (120, 30)}[kind]
    w, h = Image.open(png).size
    if kind != "label":  # the white card itself, without its soft shadow
        w, h = w - 48, h - 48
    width = ed.label_scale(png, e) if kind == "label" else float(e.get("size") or (0.6 if kind == "counter" else 0.76))
    k = width * ed.W / (w + (48 if kind != "label" else 0))  # picture px -> frame px
    return width, h * k / ed.H, main * k / ed.H, small * k / ed.H


def clamp_y(y, h):
    """A box centre (frame fraction) moved inside the safe band, or None when it is taller than the band."""
    lo, hi = SAFE["top"] + h / 2, SAFE["bottom"] - h / 2
    return None if lo > hi else round(min(max(y, lo), hi), 3)


_OCR = []


def ocr_boxes(img_path, frame_at=None):
    """Text boxes in a picture (or a video frame at frame_at s) as fractions of the picture: [(text, x0, y0, x1, y1)].
    Cached per file + time."""
    cache_f = ROOT / ".cache" / "ocr-boxes.json"
    cache = json.loads(cache_f.read_text(encoding="utf-8")) if cache_f.is_file() else {}
    p = Path(img_path)
    key = f"{p.resolve().as_posix()}|{p.stat().st_mtime_ns}|{frame_at}"
    if key in cache:
        return cache[key]
    from PIL import Image
    import numpy as np
    with tempfile.TemporaryDirectory() as tmp:
        if frame_at is not None:
            png = Path(tmp) / "f.png"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{frame_at:.2f}", "-i", str(p), "-frames:v", "1", str(png)],
                           check=True)
            p = png
        img = Image.open(p).convert("RGB")
        img.thumbnail((1280, 1280))
        if not _OCR:
            import easyocr
            _OCR.append(easyocr.Reader(["en"], gpu=False, verbose=False))
        w, h = img.size
        res = _OCR[0].readtext(np.array(img))
    boxes = [(txt, min(x for x, _ in b) / w, min(y for _, y in b) / h, max(x for x, _ in b) / w, max(y for _, y in b) / h)
             for b, txt, conf in res if conf > 0.4 and len(txt.strip()) >= 3]
    cache[key] = boxes
    cache_f.parent.mkdir(parents=True, exist_ok=True)
    cache_f.write_text(json.dumps(cache), encoding="utf-8")
    return boxes


def picture_text_check(events, band, spans=(), fixes=None):
    """Text printed INSIDE a photo card or a b-roll picture, where it lands on the phone: never in the bottom 25%
    (CR rejects it; the Jobs keynote slide 'Apple reinvents the phone' sat at 79-83%)."""
    out = []
    for e in events:
        f = Path(e.get("file") or "")
        if e["type"] not in ("photo_card", "cutaway_video") or not f.is_file():
            continue
        video = f.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp")
        if e["type"] == "photo_card":
            from PIL import Image
            side = float(e.get("size") or 0.55) * ed.W  # the card: the photo cropped square (centring 0.5, 0.3) in a border
            line = side * float(e.get("border") or 22 / 900)
            iw, ih = Image.open(f).size
            k = max((side - 2 * line) / iw, (side - 2 * line) / ih)
            ox, oy = (iw * k - (side - 2 * line)) * 0.5, (ih * k - (side - 2 * line)) * 0.3
            cx, cy = (0.5 + float(e.get("screen_x", 0.0))) * ed.W, (0.5 + float(e.get("screen_y", 0.24))) * ed.H
            to = lambda bx, by: ((cx - side / 2 + line + bx * iw * k - ox) / ed.W, (cy - side / 2 + line + by * ih * k - oy) / ed.H)
            vis = (cy - side / 2 + line) / ed.H, (cy + side / 2 - line) / ed.H
        else:
            info = ed_probe(f)
            if not info:
                continue
            iw, ih = info
            bh = band["height"] * ed.H
            k = max(bh / ih, ed.W / iw)  # the band framing: cover the band, crop the sides on subject_x
            shift = max(-(iw * k - ed.W) / 2, min((iw * k - ed.W) / 2, (0.5 - float(e.get("subject_x", 0.5))) * iw * k))
            x0, y0 = ed.W / 2 + shift - iw * k / 2, (0.5 + band["center_y"]) * ed.H - ih * k / 2
            to = lambda bx, by: ((x0 + bx * iw * k) / ed.W, (y0 + by * ih * k) / ed.H)
            top = 0.5 + band["center_y"] - band["height"] / 2
            vis = top, top + band["height"]
        try:
            boxes = ocr_boxes(f, 0.5 if video else None)
        except Exception as ex:
            out.append(f"{e['type']} at {at(e['t'], spans)}: text in the picture not read ({str(ex)[:60]})")
            continue
        low = []
        for txt, bx0, by0, bx1, by1 in boxes:
            (fx0, fy0), (fx1, fy1) = to(bx0, by0), to(bx1, by1)
            if fx1 < 0 or fx0 > 1 or fy1 < vis[0] or fy0 > vis[1]:
                continue  # cropped away or under the black bars
            if min(fy1, vis[1]) > SAFE["bottom"] or fx1 > SAFE["right"] + 0.02:
                low.append((txt, fy0, min(fy1, vis[1])))
        if not low:
            continue
        words = "; ".join(f"'{t}' at {a:.0%}-{b:.0%} height" for t, a, b in low[:3])
        if e["type"] == "photo_card":
            up = max(b for _, _, b in low) - SAFE["bottom"] + 0.01
            y_old = float(e.get("screen_y", 0.24))
            y_new = round(y_old - up, 3)
            card_top = 0.5 + y_new - float(e.get("size") or 0.55) * ed.W / ed.H / 2
            ok = card_top >= SAFE["top"]
            out.append(f"photo_card at {at(e['t'], spans)} shows text in the bottom 25% ({words}): screen_y {y_old} -> {y_new}"
                       + ("" if ok else " (then its top reaches the top 10%: use a smaller size or another photo)"))
            if fixes is not None and ok and e.get("_i") is not None:
                fixes.append(("event", e["_i"], "screen_y", y_new))
        else:
            out.append(f"b-roll at {at(e['t'], spans)} ({f.name}) has text in the bottom 25% or right 12% ({words}): "
                       "pick another piece (or one without printed text)")
    return out


def ed_probe(f):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of",
                        "csv=p=0", str(f)], capture_output=True, text=True).stdout.strip().splitlines()[0:1]
    r = r[0].strip().split(",") if r else []  # ffprobe can print the size twice (side data): the first line
    return (int(r[0]), int(r[1])) if len(r) >= 2 and r[0].isdigit() and r[1].isdigit() else None


def safe_check(events, caption_size, spans=(), fixes=None):
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for n, e in enumerate(e for e in events if e["type"] in TEXT_EVENTS):
            w, h, main, small = text_box(e, Path(tmp), n, caption_size)
            dy = -0.12 if e["type"] != "label" else 0.05
            x = 0.5 + float(e.get("screen_x", 0.0))
            y = 0.5 + float(e.get("screen_y", dy))
            box = {"left": x - w / 2, "right": x + w / 2, "top": y - h / 2, "bottom": y + h / 2}
            where = f"{e['type']} at {at(e['t'], spans)}"
            ny = clamp_y(y, h)
            fix_y = f": screen_y {e.get('screen_y', dy)} -> {ny - 0.5:.3f}" if ny is not None and abs(ny - y) > 1e-4 else ""
            if box["top"] < SAFE["top"]:
                out.append(f"{where} reaches the top 10% (top edge at {box['top']:.0%} of the height){fix_y}")
            if box["bottom"] > SAFE["bottom"]:
                out.append(f"{where} reaches the bottom 25% (bottom edge at {box['bottom']:.0%}){fix_y or ': too tall, smaller size'}")
            if fixes is not None and fix_y and e.get("_i") is not None:
                fixes.append(("event", e["_i"], "screen_y", round(ny - 0.5, 3)))
            nx = min(x, SAFE["right"] - w / 2)
            if box["right"] > SAFE["right"]:
                out.append(f"{where} reaches the right 12% (right edge at {box['right']:.0%} of the width): "
                           f"screen_x {e.get('screen_x', 0.0)} -> {nx - 0.5:.3f}")
                if fixes is not None and nx - w / 2 >= 0 and e.get("_i") is not None:
                    fixes.append(("event", e["_i"], "screen_x", round(nx - 0.5, 3)))
            if box["left"] < SAFE["left"]:
                out.append(f"{where} goes past the left edge")
            size = float(e.get("size") or e.get("text_size") or 0) or None
            if main < MIN_TEXT_H:
                out.append(f"{where}: main text {main:.4f} of the height, under {MIN_TEXT_H}" +
                           (f": size {size} -> {size * MIN_TEXT_H / main:.2f}" if size else " (make size bigger)"))
            elif small < MIN_SMALL_H:
                out.append(f"{where}: small text {small:.4f} of the height, under {MIN_SMALL_H}" +
                           (f": size {size} -> {size * MIN_SMALL_H / small:.2f}" if size else " (make size bigger)"))
    return out


# ---- camera shots: switches, framing, quality, look (clip-file seconds, like the plan's reframe) ----

def shot_changes(clip_path):
    """Clip-file times of the real camera changes (ffmpeg scene score over 0.3), cached per file."""
    p = Path(clip_path)
    cache_f = ROOT / ".cache" / "shot-changes.json"
    cache = json.loads(cache_f.read_text(encoding="utf-8")) if cache_f.is_file() else {}
    key = f"{p.resolve().as_posix()}|{p.stat().st_mtime_ns}|{SCENE_SCORE}"
    if key not in cache:
        log = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(p), "-an", "-vf", f"select='gt(scene,{SCENE_SCORE})',showinfo",
                              "-f", "null", "-"], capture_output=True, text=True, errors="replace").stderr
        cache[key] = [round(round(float(t) * ed.FPS) / ed.FPS, 3) for t in re.findall(r"pts_time:([\d.]+)", log)]
        cache_f.parent.mkdir(parents=True, exist_ok=True)
        cache_f.write_text(json.dumps(cache), encoding="utf-8")
    return cache[key]


def visible_runs(a, b, spans, cutaways):
    """The parts of clip-file [a, b] the viewer sees on the speaker: kept by the cuts and not under a b-roll."""
    runs, x = [], a
    while x < b - 1e-6:
        t = ed.to_timeline(x, spans)
        if t is not None and not any(c0 - 1e-3 <= t < c1 for c0, c1 in cutaways):
            if runs and abs(runs[-1][1] - x) < FRAME / 2:
                runs[-1][1] = x + FRAME
            else:
                runs.append([x, x + FRAME])
        x += FRAME
    return [(r0, min(r1, b)) for r0, r1 in runs]


def window(refr, plan, iw, ih, band):
    """What of the clip picture (px) the band shows for this framing, as the editor places it, and the upscale k
    (output px per clip px)."""
    fw = min(ed.W, ed.H * iw / ih)
    fh = fw * ih / iw
    base = max(1.0, band["height"] * ed.H / fh)
    k = base * float(refr.get("scale", 1.0)) * fw / iw
    ww, wh = min(iw, ed.W / k), min(ih, band["height"] * ed.H / k)
    sx = float(refr.get("subject_x", plan.get("subject_x", 0.5)))
    cx = min(max(sx * iw, ww / 2), iw - ww / 2)
    cy = min(max(ih / 2 - float(refr.get("offset_y", 0.0)) * ed.H / k, wh / 2), ih - wh / 2)
    return {"x0": cx - ww / 2, "y0": cy - wh / 2, "w": ww, "h": wh, "k": k, "base": base, "fw": fw}


_FACES = []


def faces(png):
    """Face boxes (x, y, w, h) in px of the picture, biggest first (OpenCV frontal faces, like reframe.py)."""
    import cv2
    if not hasattr(cv2, "CascadeClassifier"):
        return []
    if not _FACES:
        _FACES.append(cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml"))
    img = cv2.imread(str(png))
    k = 640 / img.shape[1]
    grey = cv2.cvtColor(cv2.resize(img, (640, round(img.shape[0] * k))), cv2.COLOR_BGR2GRAY)
    found = _FACES[0].detectMultiScale(grey, 1.1, 6, minSize=(round(grey.shape[0] * 0.08),) * 2)
    return [tuple(float(v) / k for v in f) for f in sorted(found, key=lambda f: -f[2])]


def region_stats(png, x0, y0, w, h):
    """signalstats of the middle 60% of a picture region (how the Epiphany speaker look was measured)."""
    out = subprocess.run(["ffmpeg", "-v", "info", "-i", str(png), "-vf", f"crop={int(w * 0.6)}:{int(h * 0.6)}:"
                          f"{int(x0 + w * 0.2)}:{int(y0 + h * 0.2)},signalstats,metadata=print", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace").stderr
    get = lambda k: float(re.search(rf"signalstats\.{k}=([\d.]+)", out).group(1))
    return {"y": get("YAVG"), "sat": get("SATAVG"), "ylow": get("YLOW"), "yhigh": get("YHIGH"), "u": get("UAVG"), "v": get("VAVG")}


# What our picture chain (vivid 12, vignette, sharpen) does to a speaker shot: raw clip window vs the final's band,
# middle 60% (calibrated 2026-11-29 on the Jobs v2 and the Prime reference). Approximate: the final's own measure wins.
LOOK_CHAIN = {"y": 0.5, "sat": 1.17, "u": 0.0, "v": 2.0, "range": 1.1}
BRIGHT_PER = 0.7  # Y per brightness point (the editor's auto_adjust)


def after_adjust(st, adj):
    """The shot's measured look as the final will show it, with its adjust {brightness, contrast, saturation}."""
    adj = adj or {}
    b, c, sa = (float(adj.get(k, 0)) for k in ("brightness", "contrast", "saturation"))
    y = st["y"] + LOOK_CHAIN["y"] + BRIGHT_PER * b
    g = (1 + c / 100) * LOOK_CHAIN["range"]
    return {"y": y, "sat": st["sat"] * LOOK_CHAIN["sat"] * (1 + sa / 100), "ylow": y + (st["ylow"] - st["y"]) * g,
            "yhigh": y + (st["yhigh"] - st["y"]) * g, "u": st["u"] + LOOK_CHAIN["u"], "v": st["v"] + LOOK_CHAIN["v"]}


def look_fix(st, adj):
    """(problem words, new adjust or None): only a too-dark, grey or flat shot (never pushed darker or greyer)."""
    t, now = LOOK_TARGET, after_adjust(st, adj)
    bad, new = [], dict(adj or {})
    if now["y"] < LOOK_DARK:  # owner 11-30: keep the camera's own look; only a too-dark shot is lifted, never darkened
        bad.append(f"too dark: brightness {now['y']:.0f} (lift to {LOOK_DARK}+)")
        new["brightness"] = round((LOOK_DARK + 5 - st["y"] - LOOK_CHAIN["y"]) / BRIGHT_PER, 1)
    if now["sat"] < min(5.5, t["sat"][0] * (1 - LOOK_TOL)) and st["sat"] >= 0.05:
        bad.append(f"grey: saturation {now['sat']:.1f} (min 5.5)")
        new["saturation"] = round(min(60.0, (5.5 / max(0.05, st["sat"] * LOOK_CHAIN["sat"]) - 1) * 100), 1)
    want = t["yhigh"] - t["ylow"]
    if now["yhigh"] - now["ylow"] < want * 0.6:  # a washed-out shot only: slight contrast at most (owner 11-30)
        bad.append(f"flat range {now['ylow']:.0f}-{now['yhigh']:.0f} ({t['ylow']}-{t['yhigh']})")
        new["contrast"] = round(min(10.0, (want / max(1.0, (st["yhigh"] - st["ylow"]) * LOOK_CHAIN["range"]) - 1) * 100), 1)
    fixable = any(new.get(k) != (adj or {}).get(k) for k in ("brightness", "saturation", "contrast"))
    return bad, (new if fixable else None)


def frame_fix(face, plan, iw, ih, band):
    """The reframe {scale, subject_x, offset_y} that puts this face at Epiphany's size and eye line, centred, never
    past MAX_UPSCALE. Returns (fields, held back by the upscale limit)."""
    fx, fy, fw_, fh_ = face
    w0 = window({}, plan, iw, ih, band)
    want_k = band["height"] * ed.H * sum(FACE_H) / 2 / fh_
    k1 = w0["base"] * w0["fw"] / iw  # the upscale at scale 1
    scale = max(1.0, min(want_k, MAX_UPSCALE) / k1)
    k = k1 * scale
    wh = band["height"] * ed.H / k
    cy = min(max(fy + 0.38 * fh_ + wh * (0.5 - EYES_AIM), wh / 2), ih - wh / 2)
    return {"scale": round(scale, 3), "subject_x": round((fx + fw_ / 2) / iw, 3),
            "offset_y": round((ih / 2 - cy) * k / ed.H, 3)}, want_k > MAX_UPSCALE + 1e-3 and want_k > k1


def frame_png(clip_path, t, tmp):
    png = Path(tmp) / f"f{t:.3f}.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(clip_path), "-frames:v", "1", str(png)], check=True)
    return png


def source_note(clip_path, iw, ih):
    """The footage's own resolution (context_clip's source, else the clip): is a sharper copy there?"""
    side = Path(clip_path).with_suffix(".json")
    src = None
    try:
        src = json.loads(side.read_text(encoding="utf-8")).get("source") if side.is_file() else None
    except ValueError:
        pass
    if src and str(src).startswith("http"):
        return f"the source is a YouTube link (context_clip fetches its best quality; the clip is {iw}x{ih})"
    f = (Path(src) if Path(src).is_absolute() else ROOT / src) if src else Path(clip_path)
    size = ed_probe(f) if f.is_file() else None
    if not size:
        return f"clip {iw}x{ih} (source size unknown)"
    if min(size) <= 1080:
        return f"the source file is only {size[0]}x{size[1]} ({f.name}): no sharper copy here (ask the owner for a 4K file)"
    return f"the source is {size[0]}x{size[1]}" + (f", the clip only {iw}x{ih}: re-cut it from the source" if min(size) > min(iw, ih) else "")


def set_framing(plan, a, b, fields):
    """Give clip-file [a, b] its own reframe with these fields (an overlapping reframe keeps its parts outside)."""
    out, base = [], None
    for r in plan.get("reframe") or []:
        if r["end"] <= a + 0.02 or r["start"] >= b - 0.02:
            out.append(r)
            continue
        base = base or r
        if r["start"] < a - 0.02:
            out.append(dict(r, end=round(a, 2)))
        if r["end"] > b + 0.02:
            out.append(dict(r, start=round(b, 2)))
    new = {k: v for k, v in (base or {}).items() if k not in ("start", "end")}
    new.update(fields, start=round(a, 3), end=round(b, 3))
    plan["reframe"] = sorted(out + [new], key=lambda r: r["start"])


def montage_check(plan):
    """A beat montage's shots: they fill trim_start-trim_end to the frame, lie inside the source, never slow down,
    and each was framed by eye ("checked")."""
    m, out = plan["montage"], []
    src = Path(m.get("source", ""))
    if not src.is_file():
        return [f"montage source not found: {src}"]
    total = fm.probe_duration(src) or 0
    fill = sum(float(s["dur"]) for s in m["shots"])
    if abs(fill - (plan["trim_end"] - plan["trim_start"])) > 1.5 / ed.FPS:
        out.append(f"shots add up to {fill:.3f} s, trim is {plan['trim_end'] - plan['trim_start']:.3f} s")
    for i, s in enumerate(m["shots"]):
        if not 0 <= s["src"] and s["src"] + float(s["dur"]) * max(1.0, float(s.get("speed", 1))) <= total:
            out.append(f"shot {i} at {s['src']} s is outside the source")
        if float(s.get("speed", 1)) < 1:
            out.append(f"shot {i}: speed {s['speed']} is slow-mo (speed-ups only)")
        if s.get("fx_in") not in (None, "", "whip", "zoom_blur"):
            out.append(f"shot {i}: unknown fx_in {s['fx_in']!r} (whip, zoom_blur)")
        if not s.get("checked"):
            out.append(f"shot {i} at {s['src']} s: framing not looked at (set \"checked\": true after looking)")
    return out


def shots_check(plan, clip_path, spans, events, band, dur, fixes=None):
    """{SHOT CHECK, FRAMING CHECK, QUALITY CHECK, LOOK CHECK}: problem lines per speaker shot the viewer sees."""
    res = {"SHOT CHECK": [], "FRAMING CHECK": [], "QUALITY CHECK": [], "LOOK CHECK": [], ACCEPT: []}
    cuts = shot_changes(clip_path)
    cutaways = [(e["t"], e["t"] + e["dur"]) for e in events if e["type"] == "cutaway_video"]
    refs = plan.get("reframe") or []
    done = set()
    for r in refs:  # 1) every reframe switch on a real camera change
        if r.get("checked"):  # a shot framed and looked at by eye (e.g. a music video's soft cut the scene score misses)
            continue
        for field in ("start", "end"):
            t = float(r[field])
            if t <= 0.05 or t >= dur - 0.05 or round(t, 2) in done:
                continue
            done.add(round(t, 2))
            near = min(cuts, key=lambda c: abs(c - t), default=None)
            if near is not None and abs(near - t) <= FRAME / 2:  # on the camera change's own frame
                continue
            if near is not None and abs(near - t) <= SNAP_SHOT_S:
                if not visible_runs(min(t, near), max(t, near), spans, cutaways):
                    continue  # the stale part is cut or under b-roll: nobody sees it
                res["SHOT CHECK"].append(f"reframe switch at {t:.2f} s clip is {abs(near - t):.2f} s off the camera change at "
                                         f"{near:.3f} s (the clip was re-cut?): for {abs(near - t):.2f} s the other shot gets "
                                         f"this crop: reframe {field} {t} -> {near:.3f}")
                if fixes is not None:
                    fixes += [("reframe", j, g, round(near, 3)) for j, o in enumerate(refs) for g in ("start", "end")
                              if abs(float(o[g]) - t) < 0.02]
            else:
                where = "none" if near is None else f"{near:.2f} s"
                res["SHOT CHECK"].append(f"reframe switch at {t:.2f} s clip sits on no camera change (nearest {where}): "
                                         "a crop jump inside one shot: move it onto the change or join the two")
                if fixes is not None:
                    left_i = next((j for j, o in enumerate(refs) if abs(float(o["end"]) - t) < 0.02), None)
                    right_i = next((j for j, o in enumerate(refs) if abs(float(o["start"]) - t) < 0.02), None)
                    if left_i is not None and right_i is not None and left_i != right_i:
                        fixes.append(("reframe_merge", (left_i, right_i), "merge", round(t, 3)))
    if res["SHOT CHECK"] and fixes is not None:
        return res  # the shots are measured once the switches sit right (next autofix round)
    info = ed_probe(clip_path)
    if not info:
        return res
    iw, ih = info
    bounds = sorted({0.0, dur, *[c for c in cuts if 0 < c < dur],
                     *[float(r[f]) for r in refs for f in ("start", "end") if 0 < float(r[f]) < dur]})
    ref_plan = json.loads((ROOT / "templates" / "standard-plan-T15.json").read_text(encoding="utf-8"))["clips"][0]
    ref_adj = [r["adjust"] for r in ref_plan.get("reframe", []) if r.get("adjust")]
    with tempfile.TemporaryDirectory() as tmp:
        for a, b in zip(bounds, bounds[1:]):
            runs = visible_runs(a, b, spans, cutaways)
            if b - a < 2 * FRAME or sum(y - x for x, y in runs) < 2 * FRAME:  # even a 0.15 s wrong crop shows
                continue
            r0, r1 = max(runs, key=lambda r: r[1] - r[0])
            t = (r0 + r1) / 2
            refr = next((r for r in refs if r["start"] <= (a + b) / 2 < r["end"]), None) or {}
            if refr.get("checked"):
                continue
            b_fix = max(b, float(refr.get("end", b))) if b >= dur - 1e-3 else b  # the last shot keeps its reframe to its end
            w = window(refr, plan, iw, ih, band)
            where = f"shot {a:.2f}-{b:.2f} s clip (seen at {at(ed.to_timeline(t, spans), spans)})"
            png = frame_png(clip_path, t, tmp)
            found = faces(png)
            right = w["x0"] + w["w"]
            inside = [f for f in found if w["x0"] - 0.02 * w["w"] <= f[0] and f[0] + f[2] <= right + 0.02 * w["w"]]
            main = min(inside, key=lambda f: abs(f[0] + f[2] / 2 - (w["x0"] + w["w"] / 2)), default=None)
            overlap = lambda f, x0, x1: min(f[0] + f[2], x1) - max(f[0], x0) > 0.25 * f[2]
            others = [f for f in found if f is not main and f[2] >= 0.5 * (main or f)[2] and overlap(f, w["x0"], right)]
            pick, line = None, None
            if found and main is None:  # 2) framing
                pick = min(found, key=lambda f: abs(f[0] + f[2] / 2 - (w["x0"] + w["w"] / 2)))
                xs = ", ".join(f"x {(f[0] + f[2] / 2) / iw:.2f}" for f in found)
                line = (f"{where}: the crop ({w['x0'] / iw:.2f}-{right / iw:.2f} of the width) shows no whole face (faces at "
                        f"{xs})" + ("; the other person shows" if others else ""))
            elif main:
                fx, fy, fw_, fh_ = main
                bad = []
                if not FACE_H[0] - 0.005 <= fh_ / w["h"] <= FACE_H[1] + 0.005:
                    bad.append(f"face {fh_ / w['h']:.0%} of the band (keep {FACE_H[0]:.0%}-{FACE_H[1]:.0%})")
                eyes = (fy + 0.38 * fh_ - w["y0"]) / w["h"]
                if not EYES_AT[0] <= eyes <= EYES_AT[1]:
                    bad.append(f"eyes {eyes:.0%} down (keep ~1/3)")
                if fy - 0.25 * fh_ < w["y0"]:
                    bad.append("head touches the band's top edge")
                off_c = (fx + fw_ / 2 - w["x0"] - w["w"] / 2) / w["w"]
                if abs(off_c) > 0.08:
                    bad.append(f"face {off_c:+.0%} off centre")
                if others:
                    bad.append("the other person is in frame")
                if bad:
                    pick, line = main, f"{where}: " + "; ".join(bad)
                top_b = 0.5 + band["center_y"] - band["height"] / 2
                chin = top_b + (fy + fh_ - w["y0"]) / w["h"] * band["height"]
                cap_y = float(plan.get("caption_y", 0.055))
                if 0.5 + cap_y - CAPTION_HALF_H < chin:  # owner 11-30: captions never over the talker's face
                    res["FRAMING CHECK"].append(f"{where}: the captions cover the face (chin at {chin:.0%} of the height, "
                                                f"caption top at {0.5 + cap_y - CAPTION_HALF_H:.0%}): caption_y {cap_y} -> "
                                                f"{chin - 0.5 + CAPTION_HALF_H + 0.01:.3f}")
            if pick:
                fields, capped = frame_fix(pick, plan, iw, ih, band)
                nw = window(fields, plan, iw, ih, band)
                still = [f for f in found if f is not pick and overlap(f, nw["x0"], nw["x0"] + nw["w"])]
                only_size = capped and not still and len(bad if main else [1, 1]) == 1 and "of the band" in line
                res[ACCEPT if only_size else "FRAMING CHECK"].append(
                    line + f": reframe {a:.2f}-{b:.2f} s -> {fields}" +
                    (f" (the face stays smaller than Epiphany's: more zoom passes {MAX_UPSCALE}x: use the close-up camera"
                     " or accept the smaller face)" if capped else "") +
                    (" (the other person stays in frame at any crop: use another shot)" if still else ""))
                if fixes is not None:
                    fixes.append(("frame", (a, b_fix), "reframe", fields))
            if w["k"] > MAX_UPSCALE + 0.005:  # 3) quality
                cap = MAX_UPSCALE / (w["base"] * w["fw"] / iw)
                res["QUALITY CHECK"].append(
                    f"{where}: upscaled {w['k']:.2f}x (crop {w['w']:.0f}x{w['h']:.0f} px of the clip -> band {ed.W}x"
                    f"{band['height'] * ed.H:.0f}; keep <= {MAX_UPSCALE}x): " +
                    (f"reframe scale {refr.get('scale', 1.0)} -> {cap:.2f} (wider crop)" if cap >= 1 else "even the widest crop is too soft")
                    + ", or the other camera's shot of the speaker")
            st = region_stats(png, w["x0"], w["y0"], w["w"], w["h"])  # 4) look
            bad, new = look_fix(st, refr.get("adjust"))
            if bad:
                copied = bool(refr.get("adjust")) and refr.get("adjust") in ref_adj
                res["LOOK CHECK"].append(f"{where}: " + "; ".join(bad) + (" (adjust copied from the reference plan: every shot "
                                         "is measured on its own)" if copied else "") +
                                         (f": adjust {refr.get('adjust')} -> {new}" if new else ""))
                if new and fixes is not None:
                    fixes.append(("frame", (a, b_fix), "adjust", {"adjust": new}))
    if res["QUALITY CHECK"]:
        res["QUALITY CHECK"].append(source_note(clip_path, iw, ih))
    return res


LISTEN_SCHEMA = {"type": "object", "properties": {"words": {"type": "string"}}, "required": ["words"]}
LISTEN_PROMPT = """This SOUND is a short part of a podcast. Transcribe EVERY word you hear, in order, including quiet
background words, a second voice, half words, a word said twice, and short words like "I know", "yeah", "mhm",
"right". Do not guess from context and do not fix grammar: only what is audible. Nothing heard = empty string."""
LISTEN_CACHE = ROOT / ".cache" / "join-listen"


def pad_parts(parts, min_s=LISTEN_MIN_S, end=None):
    """The parts with the first one started earlier and the last one ended later until they last min_s together
    (a listen under 3 s comes back as nonsense). Returns (parts, seconds added before, seconds added after)."""
    parts = [list(x) for x in parts]
    need = min_s - sum(b - a for a, b in parts)
    if need <= 0 or not parts:
        return [tuple(x) for x in parts], 0.0, 0.0
    before = min(parts[0][0], need / 2)
    after = need - before if end is None else min(need - before, max(0.0, end - parts[-1][1]))
    before = min(parts[0][0], need - after)
    parts[0][0] -= before
    parts[-1][1] += after
    return [tuple(x) for x in parts], before, after


def openai_hear(mp3):
    """OpenAI is off (no API keys, owner 2026-12-03): no second ear."""
    return None

EAR1 = "Whisper"  # the one ear that is left (Gemini and OpenAI are off)
_WHISPER = []


def whisper_hear(mp3):
    """Everything local Whisper hears in this sound, neutral (no vad, no hints, no previous text), cached per sound."""
    hit = LISTEN_CACHE / f"{hashlib.sha1(mp3.read_bytes()).hexdigest()}.w1.txt"
    if hit.is_file():
        return hit.read_text(encoding="utf-8")
    from faster_whisper import WhisperModel
    if not _WHISPER:
        _WHISPER.append(WhisperModel("small.en", device="cpu", compute_type="int8"))
    import numpy as np  # raw samples: faster_whisper's own file decoder breaks on this PC's av version
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp3), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    segs, _ = _WHISPER[0].transcribe(audio, language="en", vad_filter=False, condition_on_previous_text=False,
                                     beam_size=5, temperature=0.0)
    said = " ".join(sg.text.strip() for sg in segs).strip()
    hit.write_text(said, encoding="utf-8")
    return said


def local_listen(items):
    """neutral_listen without keys: [(whisper text, None)] per item (render the parts like the Gemini path does)."""
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for k, (inp, parts) in enumerate(items):
            mp3 = Path(tmp) / f"s{k}.mp3"
            cmd = ["ffmpeg", "-v", "error", "-y"]
            for a, b in parts:
                cmd += ["-ss", f"{max(0.0, a):.3f}", "-t", f"{b - a:.3f}", "-i", str(inp)]
            cmd += ["-filter_complex", "".join(f"[{i}:a]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1[o]",
                    "-map", "[o]", "-ac", "1", "-ar", "16000", str(mp3)]
            try:
                subprocess.run(cmd, check=True)
                out.append((whisper_hear(mp3), None))
            except Exception:
                out.append((None, None))
    return out


def neutral_listen(items, t0, gem=None):
    """items = [(input file or url, [(a, b), ...])]: each one rendered (its parts joined, at least 3 s: the caller
    pads with pad_parts) and heard on its own by Gemini (one sound per request: batched sounds came back with
    identical text) and by OpenAI's ears, all at once, cached per sound.
    Returns (Gemini text, OpenAI text) per item (None = that ear did not hear it)."""
    gem = gem or fm.client()
    LISTEN_CACHE.mkdir(parents=True, exist_ok=True)
    if gem is None:  # no API keys (owner 2026-12-03): the one ear is local Whisper; its findings are CHECK BY EAR, never a fail
        return local_listen(items)

    def one(k, inp, parts, tmp):
        mp3 = Path(tmp) / f"s{k}.mp3"
        cmd = ["ffmpeg", "-v", "error", "-y"]
        for a, b in parts:
            cmd += ["-ss", f"{max(0.0, a):.3f}", "-t", f"{b - a:.3f}", "-i", str(inp)]
        cmd += ["-filter_complex", "".join(f"[{i}:a]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1[o]",
                "-map", "[o]", "-ac", "1", "-b:a", "128k", str(mp3)]
        subprocess.run(cmd, check=True)
        return gemini_hear(k, mp3), openai_hear(mp3)

    def gemini_hear(k, mp3):
        hit = LISTEN_CACHE / f"{hashlib.sha1(mp3.read_bytes()).hexdigest()}.v2.txt"
        if hit.is_file():
            return hit.read_text(encoding="utf-8")
        f = None
        try:
            f = fm.upload(gem, mp3, "audio/mpeg")
            said = fm.ask(gem, [{"type": "audio", "uri": f.uri, "mime_type": "audio/mpeg"}, {"type": "text", "text": LISTEN_PROMPT}],
                          LISTEN_SCHEMA, f"neutral listen {k + 1}/{len(items)}", t0)["words"]
        except Exception:
            return None
        finally:
            if f is not None:
                try:
                    gem.files.delete(name=f.name)
                except Exception:
                    pass
        hit.write_text(said, encoding="utf-8")
        return said

    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(6) as pool:
        return list(pool.map(lambda kv: one(kv[0], *kv[1], tmp), enumerate(items)))


def norm(text):
    return [x for x in re.sub(r"[^a-z0-9' ]", " ", text.lower()).split() if x]


def extra_words(mine, theirs):
    """Heard words with no expected word in their place [(word, index in mine)]: inserts, a doubled word, and a
    backchannel ('mhm', 'yeah') heard where another word was expected. A misheard word is a swap, not an extra."""
    out = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, mine, theirs, autojunk=False).get_opcodes():
        if op == "replace" and (difflib.SequenceMatcher(None, "".join(mine[a1:a2]).replace("'", ""),
                                                        "".join(theirs[b1:b2]).replace("'", "")).ratio() > 0.6
                                or a1 == 0 or a2 == len(mine)):
            continue  # one word heard as two ('wasn't' -> 'wants a'), or a word the window's edge cut in half
        if op == "insert" or (op == "replace" and b2 - b1 > a2 - a1):
            out += [(w, a1) for w in theirs[b1 + (a2 - a1 if op == "replace" else 0):b2]
                    if not any(difflib.SequenceMatcher(None, w, m).ratio() > 0.7 for m in mine[max(0, a1 - 1):a2 + 1])
                    or w in mine[max(0, a1 - 1):a1 + 1]]  # 'the the': the same word again right there
        elif op == "replace":
            out += [(w, a1) for w, m in zip(theirs[b1:b2], mine[a1:a2]) if w.replace("-", "") in BACKCHANNEL and m not in BACKCHANNEL]
    return out


def missing_words(mine, theirs):
    """Expected words neither heard nor heard as something else [(word, index in mine)] (a word cut away at a
    join); the window's first and last word are skipped (the edge of the sound cuts them)."""
    out = []
    for op, a1, a2, b1, b2 in difflib.SequenceMatcher(None, mine, theirs, autojunk=False).get_opcodes():
        if op == "delete":  # nothing heard in its place (a replace = a misheard fast word: 'he had a' -> 'yeah the')
            out += [(mine[i], i) for i in range(a1, a2) if 0 < i < len(mine) - 1]
    return out


def two_ears(mine, gemini, openai, near=lambda i: True):
    """(fail, check): extra or cut words both ears hear at the same place = fail; one ear only = check by ear (a fast
    word misheard by one ear, Gemini's 'he had' -> 'yeah'). near(i) keeps the cut words that matter (at the join).
    Each item = (kind, word, index in mine)."""
    found = {}
    for ear, text in (("gemini", gemini), ("openai", openai)):
        if text is None:
            continue
        theirs = norm(text)
        found[ear] = [("extra", w, i) for w, i in extra_words(mine, theirs) if 0 < i < len(mine)] + \
                     [("cut", w, i) for w, i in missing_words(mine, theirs) if near(i)]
    g, o = found.get("gemini", []), found.get("openai", [])
    same = lambda x, y: x[0] == y[0] and abs(x[2] - y[2]) <= 1 and (x[0] == "cut" or x[1] == y[1] or
                                                                     difflib.SequenceMatcher(None, x[1], y[1]).ratio() > 0.6)
    fail = [x for x in g if any(same(x, y) for y in o)]
    check = [(x, ear) for ear, lst in ((EAR1, g), ("OpenAI", o)) for x in lst
             if not any(same(x, f) for f in fail)]
    return fail, check


def scene_joins(clip_path):
    """Clip-file times where context_clip.py joined two source pieces (its ctx_<name>.json), [] for other clips."""
    side = Path(clip_path).with_suffix(".json")
    try:
        return json.loads(side.read_text(encoding="utf-8")).get("joins_s", []) if side.is_file() else []
    except ValueError:
        return []


def join_listen(gem, clip_path, plan, spans, kept, t0, final=None):
    """Every join of the edit (each kept-span boundary: pause cuts and cut_outs, plus the context_clip scene joins
    inside the clip file), rendered as the edit plays it (+-1 s), heard by Gemini one at a time: extra words = problems.
    final = the built MP4: the same joins heard in it (edit time), after the build."""
    joins, pos = [], 0.0
    for (s, e), _ in zip(spans, spans[1:]):
        pos += e - s
        joins.append(("cut", pos))
    for j in scene_joins(clip_path):
        t = ed.to_timeline(j, spans)
        if t is not None:
            joins.append(("scene join", t))
    joins = sorted(joins, key=lambda x: x[1])
    joins = [x for k, x in enumerate(joins) if not k or x[1] - joins[k - 1][1] > 0.5]
    if not joins:
        return [], []
    items, expect, length = [], [], sum(e - s for s, e in spans)
    for kind, j in joins:
        a = max(0.0, min(j - LISTEN_MIN_S / 2, length - LISTEN_MIN_S))  # 3 s around the join (2 s gave nonsense)
        b = min(length, a + LISTEN_MIN_S)
        parts, t = [], 0.0  # the edit's own audio around the join: the kept spans it crosses
        for s, e in spans:
            lo, hi = max(a, t), min(b, t + e - s)
            if hi > lo:
                parts.append((s + lo - t, s + hi - t))
            t += e - s
        items.append((final, [(a, b)]) if final else (clip_path, parts))
        expect.append([w for w in kept if w["t"] < b and w["t"] + (w["e"] - w["s"]) > a])
    heard = neutral_listen(items, t0, gem)
    out, by_ear = [], []
    for (kind, j), exp, (said, said2) in zip(joins, expect, heard):
        if said is None and said2 is None:
            out.append(f"{kind} at {at(j, spans)}: not heard (the local listen failed): listen by ear")
            continue
        mine, when = [], []  # each heard-able token with its word's edit time
        for w in exp:
            for x in norm(w["w"]):
                mine.append(x)
                when.append(w["t"])
        fail, check = two_ears(mine, said, said2, near=lambda i: abs(when[i] - j) < 0.6)
        sec = lambda i: when[min(i, len(when) - 1)] if when else j
        for (kind_w, w, i), ear in check:
            t = sec(i) if kind_w == "cut" else (sec(i - 1) if i else sec(0))
            by_ear.append(f"{at(t, spans)} ({kind} at {j:.2f} s edit): {ear} alone hears '{w}' "
                          + ("missing" if kind_w == "cut" else "extra") + f" ({EAR1}: '{said}'): listen there")
        if not fail:
            continue
        src = ed.from_timeline(j, spans)
        before = [w for w in kept if w["t"] <= j - 0.01]
        after = [w for w in kept if w["t"] >= j - 0.01]
        gap = (f"{before[-1]['e'] + 0.02:.2f}", f"{after[0]['s'] - 0.02:.2f}") if before and after else None
        extra = [w for k, w, _ in fail if k == "extra"]
        cut = [w for k, w, _ in fail if k == "cut"]
        out.append(f"{kind} at {at(j, spans)}: both ears hear " + " and ".join(
            ([f"extra word(s) '{' '.join(extra)}'"] if extra else []) + ([f"word(s) cut '{' '.join(cut)}'"] if cut else []))
            + f" (expected: '{' '.join(mine)}'; Gemini: '{said}'; OpenAI: '{said2}'): near {src:.2f} s clip" +
            (f": cut_out {{start: {gap[0]}, end: {gap[1]}}} if a stray sound sits between '{before[-1]['w']}' and "
             f"'{after[0]['w']}', else move that word's edge" if extra and gap else ": move the cut's edge so the word is whole" if cut else ""))
    return out, by_ear


ADVISORY = "CHECK BY EAR"  # one ear only: listen yourself; not a fail
ACCEPT = "ACCEPT SMALLER FACE"  # a wide shot whose face can't reach Epiphany's size within the upscale cap: the owner
# accepts it (or sends the close camera); not a fail
NOT_FAILS = (ADVISORY, ACCEPT)


def problems(res):
    """The failing lines (CHECK BY EAR / ACCEPT SMALLER FACE lines are for a human, not a fail)."""
    return sum(len(v) for k, v in res.items() if k not in NOT_FAILS)


def tag(plan):
    """Mark each plan event / sound with its index, so a check's fix lands on the right plan item."""
    for i, e in enumerate(plan.get("events", [])):
        e["_i"] = i
    for i, c in enumerate(plan.get("sfx", [])):
        c["_i"] = i


def untag(plan):
    for x in plan.get("events", []) + plan.get("sfx", []):
        x.pop("_i", None)


def run(plan, clip, layout, gem=None, t0=0.0, listen=True, card=None, caption_size=0.043, fixes=None):
    """The pre-build checks for one clip: {check name: [problem lines]}. Every template: SAFE ZONE, TITLE, LENGTH
    (the card's range); the standard edit (a layout with broll_check, T15) adds B-ROLL, TIMING, SOUND CLASH, DENSITY,
    JOIN LISTEN. fixes (a list) collects the safe mechanical fixes for apply_fixes."""
    layout = dict(layout, band=ed.picture_band(layout.get("band"), plan))
    tag(plan)
    try:
        full, spans, length, events, beats, kept = timeline(plan, clip["words"], layout,
                                                            clip.get("dur") or fm.probe_duration(clip["path"]))
        t15 = bool(layout.get("broll_check"))
        song = bool(full.get("song_only"))  # a music video cut: no b-roll, sounds or joins; framing still checked
        import context_clip
        res = {"SAFE ZONE": safe_check(events, caption_size, spans, fixes), "TITLE CHECK": title_check(full, card),
               "HOOK EMOJI": hook_emoji_check(full),
               "FRAME GAP": [f"frame gap at {t:.2f} s clip: a frame slot is missing (the picture runs ahead of the sound "
                             "after it): re-cut the clip with context_clip.py" for t in context_clip.frame_gaps(clip["path"])],
               "FROZEN FRAME": frozen_frame_check(clip["path"], spans, events)}
        if layout.get("band"):
            res["SAFE ZONE"] += picture_text_check(events, layout["band"], spans, fixes)
        if t15 or card:
            res["LENGTH CHECK"] = length_check(length, layout if t15 and not song else {}, card)
        if full.get("montage"):
            res["MONTAGE CHECK"] = montage_check(full)
        elif t15 and song and layout.get("band"):
            try:
                res.update(shots_check(full, clip["path"], spans, events, layout["band"],
                                       clip.get("dur") or fm.probe_duration(clip["path"]), fixes))
            except Exception as e:
                res["SHOT CHECK"] = [f"shots not measured ({str(e)[:100]})"]
        if not t15 or song:
            return res, {"length_s": round(length, 2), **density(events, beats, length)}
        if not full.get("montage"):
            res["POLISH CHECK"] = polish_check(full)
        preset = (card or {}).get("edit_preset") or {}
        required = preset.get("require_broll", (card or {}).get("require_broll"))
        optional = full.get("broll_optional") is True and not required
        rules = layout["broll_check"]
        rng = tuple(rules.get("piece", [1.2, 1.9]))
        if optional:
            rules = dict(rules, share=[0, rules.get("share", [0, 0.5])[1]])
        res["B-ROLL CHECK"] = [line for line in broll_check(events, length, kept, rules, spans)
                               if not (optional and line.startswith("no b-roll"))]
        res["B-ROLL CHECK"] += piece_scan(events, rng, spans, fixes)
        for e in events:  # pieces outside 1.2-1.9 s: the exact duration that also ends on a word start
            hi = min(rng[1], float(e.get("max_dur_s") or rng[1]))
            if e["type"] == "cutaway_video" and not rng[0] <= e["dur"] <= hi + 0.005:
                cut_starts = [o["t"] for o in events if o["type"] == "cutaway_video"]
                tgt = end_target(e, kept, length, cut_starts, rng)
                new = round(tgt["t"] - e["t"], 2) if tgt else round(min(max(e["dur"], rng[0]), rng[1]), 2)
                res["B-ROLL CHECK"].append(f"b-roll at {at(e['t'], spans)} is {e['dur']:.2f} s: duration_s "
                                           f"{e.get('duration_s')} -> {new}" + (f" (ends on '{tgt['w']}')" if tgt else ""))
                if fixes is not None and e.get("_i") is not None:
                    fixes.append(("event", e["_i"], "duration_s", new))
        last = last_line_start(kept) if kept else length
        cuts = [e for e in events if e["type"] == "cutaway_video"]
        if cuts and fixes is not None and cuts[-1]["t"] + cuts[-1]["dur"] > last + J_CUT_S and cuts[-1].get("_i") is not None \
                and last + J_CUT_S - cuts[-1]["t"] >= rng[0]:
            fixes.append(("event", cuts[-1]["_i"], "duration_s", round(last + J_CUT_S - cuts[-1]["t"], 2)))
        res["TIMING CHECK"] = timing_check(full, events, beats, kept, length, spans, rng, fixes)
        res["SOUND CLASH"] = clash_check(full, events, beats, length, spans, fixes, clip["words"])
        if layout.get("density_per_10s") and not optional:
            res["DENSITY CHECK"] = density_check(events, beats, length, layout["density_per_10s"], layout.get("sfx_per_10s"))
        if clip.get("raw_words") is not None:  # a hand-set word Whisper never heard: often the other voice ('Mhm' set as 'And')
            res["JOIN LISTEN"] = [
                f"hand-set word '{w['w']}' at {w['s']:.2f} s clip (word_replace): Whisper heard nothing there: listen to it "
                "(the other voice?) and cut it, or mark that word_replace \"checked\": true"
                for r in plan.get("word_replace", []) if not r.get("checked") for w in r["words"]
                if not any(o["s"] < w["e"] and o["e"] > w["s"] for o in clip["raw_words"])]
        if layout.get("band"):
            try:
                res.update(shots_check(full, clip["path"], spans, events, layout["band"],
                                       clip.get("dur") or fm.probe_duration(clip["path"]), fixes))
            except Exception as e:  # a missing tool never hides the other checks
                res["SHOT CHECK"] = [f"shots not measured ({str(e)[:100]})"]
        if listen and gem is not None:
            try:
                bad, by_ear = join_listen(gem, clip["path"], full, spans, kept, t0)
                res["JOIN LISTEN"] = res.get("JOIN LISTEN", []) + bad
                res[ADVISORY] = by_ear
            except Exception as e:  # a Gemini outage is said, not hidden
                res["JOIN LISTEN"] = [f"not heard (Gemini error: {str(e)[:100]}): rerun, or --skip-join-listen"]
        return res, {"length_s": round(length, 2), **density(events, beats, length)}
    finally:
        untag(plan)


def apply_fixes(plan, fixes):
    """The collected safe fixes on the plan (in place); the last fix of a field wins. Returns the change lines."""
    done, seen = [], {}
    for kind, i, field, value in fixes:
        seen[(kind, i, field)] = value
    drop = []
    merge_refs = []
    for (kind, i, field), value in seen.items():
        if kind == "reframe_merge":
            merge_refs.append((i, value))
            continue
        if kind == "reframe":
            r = plan["reframe"][i]
            if r.get(field) != value:
                done.append(f"reframe {i + 1}: {field} {r.get(field)} -> {value} (on the camera change)")
                r[field] = value
            continue
        if kind == "frame":  # one shot's own reframe (framing or look): its fields set on clip-file [a, b]
            a, b = i
            old = next((r for r in plan.get("reframe") or [] if r["start"] <= (a + b) / 2 < r["end"]), {})
            if any(old.get(k) != v for k, v in value.items()):
                set_framing(plan, a, b, value)
                done.append(f"shot {a:.2f}-{b:.2f} s: " + ", ".join(f"{k} {old.get(k)} -> {v}" for k, v in value.items()))
            continue
        if kind == "plan":
            done.append(f"{field}: {plan.get(field)} -> {value}")
            plan[field] = value
            continue
        item = plan["events" if kind == "event" else "sfx"][i]
        if field == "_drop":
            drop.append(i)
            done.append(f"sfx {i + 1} ({Path(item['file']).name} at {item.get('time')}) removed (same beat as another sound)")
            continue
        if value is None:
            if field in item:
                done.append(f"{kind} {i + 1} ({item.get('type', Path(item.get('file', '')).name)}): {field} removed")
                item.pop(field)
            continue
        if item.get(field) != value:
            done.append(f"{kind} {i + 1} ({item.get('type', Path(item.get('file', '')).name)}): {field} {item.get(field)} -> {value}")
            item[field] = value
    for i in sorted(drop, reverse=True):
        plan["sfx"].pop(i)
    if merge_refs and plan.get("reframe"):
        refs = plan["reframe"]
        merged_away = set()
        for (li, ri), t_val in sorted(merge_refs, key=lambda x: -x[0][1]):
            if li in merged_away or ri in merged_away or li >= len(refs) or ri >= len(refs):
                continue
            refs[li]["end"] = refs[ri]["end"]
            merged_away.add(ri)
            done.append(f"reframe {li + 1}+{ri + 1}: merged across non-cut switch at {t_val:.2f} s")
        if merged_away:
            plan["reframe"] = [r for idx, r in enumerate(refs) if idx not in merged_away]
    return done


def cli():
    """python prebuild.py "<campaign>" <clip> --plan <plan> [--autofix] [--skip-join-listen]: the same checks the
    build runs, every fix value printed; --autofix applies the safe ones, rewrites the plan and checks again."""
    import argparse
    import campaign as card_tool
    import progress
    import reference_analysis as ra
    import word_check as wc
    ap = argparse.ArgumentParser(description="T15 pre-build checks with exact fixes")
    ap.add_argument("campaign")
    ap.add_argument("clip")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--template", default="T15")
    ap.add_argument("--autofix", action="store_true")
    ap.add_argument("--skip-join-listen", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    campaign = fm.find_campaign(a.campaign)
    progress.log(campaign, "pre-build checks start")
    layouts = json.loads((ROOT / "templates" / "layouts.json").read_text(encoding="utf-8"))
    layout = layouts[a.template.upper()]
    styles = json.loads((ROOT / "templates" / "text-styles.json").read_text(encoding="utf-8"))
    caption_size = (styles.get(layout.get("style", "S8")) or {}).get("caption_size", 0.043)
    card = card_tool.load_card(campaign)
    clip_path = Path(a.clip) if Path(a.clip).is_absolute() else (campaign / a.clip if (campaign / a.clip).is_file() else Path.cwd() / a.clip)
    plan_path = Path(a.plan)
    plan_text = plan_path.read_text(encoding="utf-8")
    saved = plan_schema.validate_or_die(json.loads(plan_text), plan_path, plan_text)  # unknown key = a clear FAIL here, never a silent no-op
    plan = saved["clips"][0]
    loop_f = ROOT / ".cache" / "prebuild-runs.json"  # owner 2026-12-05: rerunning an UNCHANGED plan cannot change the result
    h = hashlib.md5(plan_text.encode("utf-8", "replace")).hexdigest()
    try:
        runs = json.loads(loop_f.read_text(encoding="utf-8"))
    except Exception:
        runs = {}
    entry = runs.get(str(plan_path.resolve()), {})
    n = entry.get("n", 0) + 1 if entry.get("h") == h else 1
    runs[str(plan_path.resolve())] = {"h": h, "n": n, "t": time.strftime("%m-%d %H:%M")}
    loop_f.parent.mkdir(parents=True, exist_ok=True)
    loop_f.write_text(json.dumps(runs, indent=1), encoding="utf-8")
    if n >= 6:
        fm.say(f"LOOP WARNING: prebuild has run {n}x on this unchanged plan (cap 12)")
    if n > 12:
        fm.fail("LOOP CAP: prebuild ran 12 times on this UNCHANGED plan. Rerunning it cannot change the result - "
                "either the plan needs a real edit, or the finding needs the owner. STOP and report.")
    words = raw = ra.transcribe(clip_path, wc.load_hints(campaign))
    for r in plan.get("word_replace", []):
        words = sorted([w for w in words if not r["start"] <= w["s"] < r["end"]] + [dict(w, p=1.0) for w in r["words"]],
                       key=lambda w: w["s"])
    clip = {"path": clip_path, "words": words, "raw_words": raw, "dur": fm.probe_duration(clip_path)}
    wc.apply(clip, plan.get("word_fixes", []))
    gem = None if a.skip_join_listen or not layout.get("broll_check") else fm.client()
    if a.autofix:  # apply, re-check, until nothing mechanical is left (a snapped start can move its end too)
        original, changes = plan_path.read_text(encoding="utf-8"), []
        for _ in range(5):
            fixes = []
            run(plan, clip, layout, None, t0, card=card, caption_size=caption_size, fixes=fixes)
            switches = [f for f in fixes if f[0] == "reframe"]  # shots are measured on the right switches
            moves = [f for f in fixes if f[2] != "_drop" and f[3] is not None]
            done = apply_fixes(plan, switches or moves or fixes)  # sounds are dropped only once the moves are done
            if not done:
                break
            changes += done
        if changes:
            bak = plan_path.with_suffix(".bak.json")
            bak.write_text(original, encoding="utf-8")
            v = plan_schema.bump(saved)
            plan_path.write_text(json.dumps(saved, indent=2, ensure_ascii=False), encoding="utf-8")
            fm.say(f"AUTOFIX ({len(changes)} changes, plan v{v} rewritten, old one kept as {bak.name}):")
            for c in changes:
                fm.say(f"  {c}")
        else:
            fm.say("AUTOFIX: nothing mechanical to fix")
    res, numbers = run(plan, clip, layout, gem, t0, card=card, caption_size=caption_size)
    fm.say(f"Pre-build {clip_path.name}: {numbers['length_s']:.2f} s, per 10 s: {numbers['cuts']} cuts, {numbers['zooms']} zooms, "
           f"{numbers['sounds']} sounds")
    for name, lines in res.items():
        fm.say(f"  {name}: " + ("OK" if not lines else "(not a fail: listen at these seconds yourself)" if name == ADVISORY
                                else "(not a fail: the owner accepts it or sends the close camera)" if name == ACCEPT else ""))
        for line in lines:
            fm.say(f"    {line}")
    bad = problems(res)
    progress.log(campaign, f"pre-build checks done: {bad} problem(s) ({fm.elapsed(t0)})")
    fm.say("\n" + ("ALL CHECKS OK, ready to build" if not bad else f"{bad} problem(s): fix them in the plan "
                   "(the values above), then run this once more") + f"  ({fm.elapsed(t0)})")
    sys.exit(1 if bad else 0)


def reference():
    """Measure the locked T15 reference plan (Prime v41) into layouts.json: the DENSITY CHECK's targets."""
    import reference_analysis as ra
    import word_check as wc
    lay_file = ROOT / "templates" / "layouts.json"
    layouts = json.loads(lay_file.read_text(encoding="utf-8"))
    plan = json.loads((ROOT / "templates" / "standard-plan-T15.json").read_text(encoding="utf-8"))["clips"][0]
    campaign = ROOT / "zz-epiphany-test"
    src = campaign / "previews" / "ctx_prime_4k.mp4"
    clip = {"path": src, "words": ra.transcribe(src, wc.load_hints(campaign))}
    for r in plan.get("word_replace", []):
        clip["words"] = sorted([w for w in clip["words"] if not r["start"] <= w["s"] < r["end"]] + r["words"], key=lambda w: w["s"])
    res, numbers = run(plan, clip, layouts["T15"], listen=False)
    for k, v in res.items():
        print(k, "OK" if not v else "")
        for line in v:
            print("   ", line)
    print("reference:", numbers)
    layouts["T15"]["density_per_10s"] = {k: numbers[k] for k in ("cuts", "zooms", "sounds")}
    lay_file.write_text(json.dumps(layouts, indent=2, ensure_ascii=False), encoding="utf-8")
    print("saved to layouts.json T15 density_per_10s")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.argv[1:] == ["reference"]:
        reference()
    elif len(sys.argv) > 2:
        import tools_lock  # tool code is not changed while the checks run
        tools_lock.held(sys.argv[1], "prebuild " + Path(sys.argv[2]).name, cli)
    else:
        sys.exit(__doc__)
