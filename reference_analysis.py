"""Read every edit in a short-form video: code and tools measure it, Gemini names it, code checks Gemini.

    python reference_analysis.py <video.mp4 or YouTube link> [--out <folder>] [--measure-only]

measure()  - exact facts: picture band, cuts, zoom punches, flashes (with colour), pop-ups (frame maths); hook and
             caption place, font size, colours, words at a time (EasyOCR); sound effects with their level against
             the voice and the music level (sound split into voice / music / effects with Bandit, sound_split.py).
read()     - Gemini fills a fixed checklist and logs every edit (one picture pass, one sound pass); every claim is
             fact-checked on stills, every sound must line up with a measured hit, measured moments Gemini missed
             are labelled, and the recipe is written from the checked log only.
The result is cached as timeline.json next to the video, so a reference is read once.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

import find_moments as fm
import sound_split

FPS = 10  # analysis frame rate
GW, GH = 72, 128  # analysis frame size (9:16)
EDIT_TYPES = {
    "cut": "hard cut to another shot or angle",
    "zoom_punch": "instant punch-in or punch-out on the same shot",
    "zoom_smooth": "slow push-in or pull-out",
    "shake": "camera shake or impact jolt",
    "flash": "short white/black/colour flash or colour tint over the picture",
    "cutaway_image": "a still picture shown instead of / over the speaker (product, place, screenshot)",
    "cutaway_video": "other footage shown instead of the speaker (b-roll)",
    "logo_popup": "a brand or company logo popping up",
    "emoji_popup": "an emoji or sticker popping up",
    "text_popup": "big text or a graphic card apart from the captions (number, label)",
    "transition": "a styled transition between shots (whip, glitch, slide, zoom blur)",
    "speed_change": "slow motion or speed ramp",
    "sound_effect": "a sound effect (whoosh, pop, hit, ding, meme sound)",
}
TIMELINE_FILE = "timeline.json"


# ---------- measuring ----------

def frames(video, fps=FPS, size=(GW, GH)):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                          f"fps={fps},scale={size[0]}:{size[1]}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, size[1], size[0], 3).astype(np.float32)


def find_band(f):
    """Rows of the moving picture: pixels that change over time. Black bars and a hook that stays put do not.
    Returns (top, bottom) as fractions of the frame height."""
    gray = f.mean(3)
    mad = np.median(np.abs(gray - np.median(gray, 0)), 0).mean(1)  # robust to a few odd frames (a white card)
    moving = mad > max(4.0, 0.25 * np.percentile(mad, 90))
    black = np.median((gray < 30).mean(2), 0) > 0.97  # rows that are black nearly all the time
    best, best_len, run = (0, len(moving)), 0, None
    for y, m in enumerate(list(moving) + [False]):
        if m and run is None:
            run = y
        elif not m and run is not None:
            if y - run > best_len:
                best, best_len = (run, y), y - run
            run = None
    a, b = best
    while a > 0 and not black[a - 1]:  # a dark, still part of the picture still belongs to it
        a -= 1
    while b < len(black) and not black[b]:
        b += 1
    best = (a, b)
    top, bottom = best[0] / len(moving), best[1] / len(moving)
    return (0.0, 1.0) if bottom - top > 0.9 else (round(top, 3), round(bottom, 3))


def same_shot_scale(video, t, band):
    """Scale between the frame before and after a change at `t`, when both show the same shot (feature match),
    else None (a real cut). 1.15 = punched in 15%."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    shots = []
    for at in (t - 0.12, t + 0.08):
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0, at) * 1000)
        ok, img = cap.read()
        if not ok:
            return None
        h, w = img.shape[:2]
        img = img[int(band[0] * h):int(band[1] * h)]
        h = img.shape[0]
        shots.append(cv2.cvtColor(cv2.resize(img, (360, round(360 * h / w))), cv2.COLOR_BGR2GRAY))
    cap.release()
    orb = cv2.ORB_create(1000)
    (k1, d1), (k2, d2) = (orb.detectAndCompute(s, None) for s in shots)
    if d1 is None or d2 is None or len(k1) < 20 or len(k2) < 20:
        return None
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d1, d2)
    if len(matches) < 20:
        return None
    src = np.float32([k1[m.queryIdx].pt for m in matches])
    dst = np.float32([k2[m.trainIdx].pt for m in matches])
    tf, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4)
    if tf is None or inl.sum() < max(25, 0.25 * len(matches)):
        return None
    pts = src[inl.ravel() == 1]
    if np.ptp(pts[:, 1]) < 0.4 * shots[0].shape[0]:  # matched only a caption line, not the picture
        return None
    return float(np.hypot(tf[0, 0], tf[1, 0]))


def same_scene(a, b):
    """True when two frames share their colours (same set and light), as a punch-in or a jump cut does."""
    ha, hb = (np.histogramdd(x.reshape(-1, 3), bins=(6, 6, 6), range=[(0, 256)] * 3)[0].ravel() for x in (a, b))
    return float(np.minimum(ha / ha.sum(), hb / hb.sum()).sum()) > 0.8


def picture_events(video, f, band):
    """Cuts, zoom punches, flashes and pop-ups inside the picture band, with exact times."""
    top, bottom = int(band[0] * GH), max(int(band[0] * GH) + 4, int(band[1] * GH))
    pic = f[:, top:bottom]
    gray = pic.mean(3)
    n = len(gray)
    events = []
    diff = np.abs(np.diff(gray, axis=0)).mean((1, 2))  # frame-to-frame change
    calm = np.median(diff) + 1e-3
    color = pic.mean((1, 2))  # mean RGB per frame
    # Flash / tint: the colour jumps away and comes back within 0.4 s (a cut changes it and stays).
    for i in range(8, n - 10):
        before, after = np.median(color[i - 8:i - 1], 0), np.median(color[i + 4:i + 10], 0)
        d_before, d_after = np.linalg.norm(color[i] - before), np.linalg.norm(color[i] - after)
        if min(d_before, d_after) > 28 and np.linalg.norm(before - after) < 0.5 * min(d_before, d_after) and                 not (events and i - events[-1]["_i"] <= 6):
            tint = color[i] - before
            name = "white" if tint.min() > 15 else "black" if tint.max() < -15 else                 ["red", "green", "blue"][int(np.argmax(tint))]
            events.append({"type": "flash", "t": round(i / FPS, 2), "what": f"{name} flash/tint", "_i": i})
    flash_frames = {e["_i"] + k for e in events for k in range(-1, 5)}
    # Cuts and zoom punches: the whole picture changes at once.
    for i in np.where(diff > max(18, 6 * calm))[0]:
        if i + 1 in flash_frames or (events and events[-1]["type"] in ("cut", "zoom_punch") and i - events[-1]["_i"] < 3):
            continue
        scale = same_shot_scale(video, (i + 1) / FPS, band)
        if scale is not None and abs(scale - 1) < 0.04:
            continue  # same framing: movement, not an edit
        if scale is None and same_scene(pic[i], pic[i + 1]):
            kind, what = "zoom_punch", "same scene, new framing (punch-in/out or jump cut)"
        elif scale is None:
            kind, what = "cut", "new shot"
        else:
            kind, what = "zoom_punch", f"punch {'in' if scale > 1 else 'out'} x{scale:.2f}"
        events.append({"type": kind, "t": round((i + 1) / FPS, 2), "what": what, "_i": i})
    # Pop-ups: a few cells change at once while the rest stay still. Cells that change all the time are captions.
    rows, cols = 8, 6
    ch, cw = gray.shape[1] // rows, gray.shape[2] // cols
    grid = gray[:, :ch * rows, :cw * cols].reshape(n, rows, ch, cols, cw).mean((2, 4))
    busy = (np.abs(np.diff(grid, axis=0)) > 22).mean(0) > 0.04  # cells that change in >4% of frames: captions
    near_cut = {e["_i"] + k for e in events for k in range(-4, 5)}
    for i in range(6, n - 7):  # an item that scales in over a few frames, then stays
        rise = np.abs(grid[i + 3] - grid[i - 3]) > 20
        settled = (np.abs(grid[i + 6] - grid[i + 3]) < 10) & (np.abs(grid[i - 3] - grid[i - 6]) < 10)
        hit = rise & settled & ~busy
        k = hit.sum()
        if 1 <= k <= rows * cols * 0.35 and i not in near_cut and i not in flash_frames:
            if events and events[-1]["type"] == "popup" and i - events[-1]["_i"] < 8:
                continue
            ys, xs = np.where(hit)
            where = f"{['top', 'middle', 'bottom'][min(2, int(ys.mean() / rows * 3))]}-" \
                    f"{['left', 'centre', 'right'][min(2, int(xs.mean() / cols * 3))]}"
            events.append({"type": "popup", "t": round((i + 1) / FPS, 2), "what": f"something appears/changes {where}",
                           "_i": i})
    for e in events:
        e.pop("_i")
    return sorted(events, key=lambda e: e["t"])


def audio_hits(video, words):
    """Sharp sound onsets (pops, hits, whooshes) with how far above their surroundings they jump. Hits that fall
    inside a spoken word are marked, as they are often just speech."""
    sr = 16000
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         capture_output=True).stdout
    x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
    if len(x) < sr:
        return []
    hop, win = 160, 1024
    idx = np.arange(0, len(x) - win, hop)
    spec = np.abs(np.fft.rfft(x[idx[:, None] + np.arange(win)] * np.hanning(win), axis=1))
    flux = np.maximum(0, np.diff(np.log1p(spec), axis=0)).sum(1)
    k = 50  # 0.5 s neighbourhood
    hits = []
    for i in range(k, len(flux) - k):
        local = np.median(flux[i - k:i + k])
        if flux[i] == flux[i - 5:i + 6].max() and flux[i] > 3.0 * local and flux[i] > np.percentile(flux, 90):
            t = round((i + 1) * hop / sr, 2)
            in_word = any(w["s"] + 0.04 < t < w["e"] - 0.04 for w in words)
            hits.append({"type": "sound_hit", "t": t, "strength": round(float(flux[i] / local), 1), "in_word": in_word})
    hits.sort(key=lambda h: -h["strength"])
    return sorted(hits[:30], key=lambda h: h["t"])


def _db(x):
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9)) if len(x) else -90.0


def stem_sounds(stems):
    """Sound effects and music level from the split tracks: every hit in music+effects (the voice removed), with
    how loud it is against the voice around it. Returns (hits, levels)."""
    import soundfile as sf
    fs = 44100
    speech = sf.read(str(stems["speech"]))[0].mean(1)
    music = sf.read(str(stems["music"]))[0].mean(1)
    effects = sf.read(str(stems["effects"]))[0].mean(1)
    rest = music + effects
    hop, win = 441, 2048
    idx = np.arange(0, len(rest) - win, hop)
    spec = np.abs(np.fft.rfft(rest[idx[:, None] + np.arange(win)] * np.hanning(win), axis=1))
    flux = np.maximum(0, np.diff(np.log1p(spec * 10), axis=0)).sum(1)
    env = np.array([_db(effects[i:i + 2205]) for i in range(0, len(effects) - 2205, 2205)])  # 50 ms steps
    found = []
    k = 50
    for i in range(k, len(flux) - k):  # sharp onsets in everything but the voice
        local = np.median(flux[i - k:i + k])
        if flux[i] == flux[i - 8:i + 9].max() and flux[i] > 2.5 * local and flux[i] > np.percentile(flux, 85):
            found.append(((i + 1) * hop / fs, float(flux[i] / local)))
    base = np.median(env)
    for i in range(2, len(env) - 2):  # loud moments on the effects track alone
        if env[i] == env[i - 2:i + 3].max() and env[i] > base + 30:
            found.append((i * 0.05, float((env[i] - base) / 10)))
    hits = []
    for t, strength in sorted(found):
        if hits and t - hits[-1]["t"] < 0.25:
            hits[-1]["strength"] = round(max(hits[-1]["strength"], strength), 1)
            continue
        a = int(t * fs)
        bed = np.mean(np.square(rest[max(0, a - int(0.5 * fs)):max(1, a - int(0.05 * fs))]))  # music under it
        hit = np.mean(np.square(rest[a:a + int(0.3 * fs)]))
        sound = 10 * np.log10(max(hit - bed, hit * 0.1) + 1e-12)  # the effect alone, without the music bed
        vs = sound - _db(speech[max(0, a - int(0.3 * fs)):a + int(0.6 * fs)])
        hits.append({"type": "sound_hit", "t": round(t, 2), "strength": round(strength, 1), "in_word": False,
                     "vs_voice_db": round(float(vs), 1)})
    talk = speech[np.abs(speech) > 0.01]
    levels = {"sfx_vs_voice_db": round(float(np.median([h["vs_voice_db"] for h in hits])), 1) if hits else None,
              "music_vs_voice_db": round(_db(music[np.abs(speech) > 0.01]) - _db(talk), 1) if len(talk) else None,
              "separated": True}
    return hits, levels


def music_under_voice(video):
    log = subprocess.run(["ffmpeg", "-i", str(video), "-af", "silencedetect=n=-45dB:d=0.25", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace").stderr
    return log.count("silence_start") == 0


def transcribe(path, hints=()):
    """Words with start/end times and Whisper's confidence (p); `hints` = words this creator says (names, slang)."""
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    return transcribe_audio(np.frombuffer(pcm, np.int16).astype(np.float32) / 32768, hints)


def transcribe_audio(audio, hints=(), align=True):
    """transcribe() for 16 kHz mono float samples; align=False keeps Whisper's own word times.
    Saved per sound in .cache/whisper/: the same audio is never heard twice (a rebuild skips ~70 s).
    The key holds this file's time too, so a change to the listening code hears it fresh."""
    import hashlib
    model = os.environ.get("WHISPER_MODEL", "small.en")
    key = hashlib.sha1(np.ascontiguousarray(audio, np.float32).tobytes())
    key.update(json.dumps([sorted(hints), model, align, Path(__file__).stat().st_mtime]).encode())
    cache = Path(__file__).parent / ".cache" / "whisper" / f"{key.hexdigest()}.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    words = _transcribe_audio(audio, hints, align, model)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(words), encoding="utf-8")
    return words


def _transcribe_audio(audio, hints, align, model):
    from faster_whisper import WhisperModel
    global _whisper, _whisper_models
    if "_whisper_models" not in globals():
        _whisper_models = {}
    if model not in _whisper_models:
        threads = min(12, max(4, os.cpu_count() or 4))
        _whisper_models[model] = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
    _whisper = _whisper_models[model]
    segments, info = _whisper.transcribe(audio, word_timestamps=True, vad_filter=True, beam_size=2,
                                         hotwords=" ".join(hints) if hints else None)
    detected_lang = getattr(info, "language", "en") or "en"
    words = []
    for w in (w for seg in segments for w in seg.words):
        text = w.word.strip()
        if words and re.match(r"^(,\d|%)", text) and re.search(r"\d$", words[-1]["w"]):  # "20" ",000" -> "20,000" (one caption)
            words[-1].update(w=words[-1]["w"] + text, e=round(w.end, 2))
            continue
        if words and re.match(r"^[.:]\d", text) and re.search(r"\d$", words[-1]["w"]):  # "5" ".30." -> "5:30."
            words[-1].update(w=words[-1]["w"] + ":" + text[1:], e=round(w.end, 2))
            continue
        if words and re.match(r"^-\w", text):  # "two" "-time" -> "two-time"
            words[-1].update(w=words[-1]["w"] + text, e=round(w.end, 2))
            continue
        if words and re.match(r"^['’]\w", text):  # "l" "'évolution" -> "l'évolution", "we" "'re" -> "we're"
            words[-1].update(w=words[-1]["w"] + text, e=round(w.end, 2))
            continue
        if words and words[-1]["w"].endswith(("'", "’")) and re.match(r"^\w", text):  # "d'" "accord" -> "d'accord"
            words[-1].update(w=words[-1]["w"] + text, e=round(w.end, 2))
            continue
        if re.fullmatch(r"[-–—]+", text):  # a lone dash (cut-off speech) is not a word
            continue
        words.append({"w": text, "s": round(w.start, 2), "e": round(w.end, 2), "p": round(w.probability, 2)})
    added = relisten_gaps(audio, words, hints)  # kept out of the aligner: a quiet second voice pulls it off the words
    use_align = align and (detected_lang == "en" or model.endswith(".en"))
    words = align_words(audio, words) if use_align else words
    key = lambda t: re.sub(r"[^\w']", "", t.lower())
    # A re-heard word that is already there once the words sit on the voice is the same word again: not added twice.
    added = [w for w in added if not any(key(o["w"]) == key(w["w"]) and abs((o["s"] + o["e"]) / 2 - (w["s"] + w["e"]) / 2) < 1.0
                                         for o in words)]
    return sorted(words + added, key=lambda w: w["s"])


def relisten_gaps(audio, words, hints=(), rate=16000):
    """Whisper on a whole clip skips short, quiet lines (another person's "I'm good"); on a second or so around them
    it hears them. Each gap between words that still has voice in it is heard twice on its own (0.5 s and 1 s
    around it); a word is added only when both listens hear it there and it isn't already in the transcript."""
    frame = rate // 50  # 20 ms
    rms = np.sqrt(np.convolve(audio.astype(np.float64) ** 2, np.ones(frame) / frame, "same"))
    spoken = np.concatenate([rms[int(w["s"] * rate):int(w["e"] * rate)] for w in words] or [rms])
    loud = 0.25 * float(np.median(spoken)) if spoken.size else 0.0  # a quiet voice is well under the main voice
    key = lambda t: re.sub(r"[^a-z0-9']", "", t.lower())
    end = len(audio) / rate
    edges = [0.0] + [t for w in words for t in (w["s"], w["e"])] + [end]
    added = []
    for a, b in zip(edges[::2], edges[1::2]):
        part = rms[int(a * rate):int(b * rate)]
        if b - a < 0.35 or (part > loud).sum() < 0.12 * rate:  # too short, or under 0.12 s of voice in it
            continue
        listens = []
        for ctx in (0.5, 1.0):
            lo, hi = max(0.0, a - ctx), min(end, b + ctx)
            segs, _ = _whisper.transcribe(audio[int(lo * rate):int(hi * rate)], word_timestamps=True, vad_filter=True,
                                          hotwords=" ".join(hints) if hints else None)
            listens.append([{"w": w.word.strip(), "s": round(lo + w.start, 2), "e": round(lo + w.end, 2),
                             "p": round(w.probability, 2)} for seg in segs for w in seg.words
                            if a - 0.05 <= lo + (w.start + w.end) / 2 <= b + 0.05 and key(w.word)])
        for w in listens[0]:
            mid = (w["s"] + w["e"]) / 2
            agree = any(key(o["w"]) == key(w["w"]) and abs((o["s"] + o["e"]) / 2 - mid) < 0.25 for o in listens[1])
            known = any(key(o["w"]) == key(w["w"]) and abs((o["s"] + o["e"]) / 2 - mid) < 0.6 for o in words + added)
            if agree and not known:
                added.append(dict(w, s=max(w["s"], a), e=min(w["e"], b)))
    if added:
        fm.say("  Second listen added quiet words: " + ", ".join(f"'{w['w']}' at {w['s']:.1f}s" for w in added))
    return added


def align_words(audio, words):
    """Whisper's word times can be 0.5 s off; a forced aligner (wav2vec2, torchaudio) puts each word on the voice
    itself, to about 0.02 s. Words it cannot spell (numbers) keep Whisper's times."""
    import torch
    import torchaudio
    global _aligner
    if "_aligner" not in globals():
        bundle = torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H
        _aligner = (bundle.get_model().eval(), {c: i for i, c in enumerate(bundle.get_labels())}, bundle.sample_rate)
    model, labels, rate = _aligner
    spelled = [(i, re.sub(r"[^A-Z']", "", w["w"].upper())) for i, w in enumerate(words)]
    spelled = [(i, s) for i, s in spelled if s and not re.search(r"\d", words[i]["w"])]
    if not spelled:
        return words
    with torch.inference_mode():
        emission, _ = model(torch.from_numpy(audio).unsqueeze(0))
        emission = torch.log_softmax(emission, dim=-1)
    tokens = [labels[c] for _, s in spelled for c in s]
    path, _ = torchaudio.functional.forced_align(emission, torch.tensor([tokens], dtype=torch.int32), blank=0)
    path = path[0].tolist()
    sec = len(audio) / rate / emission.shape[1]  # seconds per emission frame (20 ms)
    spans, k, prev = [], -1, 0  # (first frame, last frame) of each token, in order
    for f, t in enumerate(path):
        if t != 0 and (t != prev or f == 0 or path[f - 1] == 0):
            k += 1
            spans.append([f, f])
        elif t != 0:
            spans[-1][1] = f
        prev = t
    if len(spans) != len(tokens):
        return words  # alignment did not cover the words: keep Whisper's times
    starts = voice_starts(audio)
    to_onset = lambda t: min((abs(t - o) for o in starts), default=9.0)
    at = 0
    for i, s in spelled:
        first, last = spans[at][0], spans[at + len(s) - 1][1]
        a, b = round(first * sec, 2), round((last + 1) * sec, 2)
        w = words[i]
        # Each can be wrong: when the aligner and Whisper are far apart, the one nearer a real voice start wins.
        if abs(a - w["s"]) <= 0.35 or to_onset(a) <= to_onset(w["s"]):
            w["s"], w["e"] = a, b
        at += len(s)
    placed = {i for i, _ in spelled}
    for i, w in enumerate(words):  # a word the aligner can't spell (500) keeps its place in what was said
        if i in placed:
            continue
        before = max((words[k]["e"] for k in range(i) if k in placed), default=0.0)
        after = min((words[k]["s"] for k in range(i + 1, len(words)) if k in placed), default=9e9)
        length = max(0.1, w["e"] - w["s"])
        w["s"] = round(min(max(w["s"], before), max(before, after - length)), 2)
        w["e"] = round(min(max(w["e"], w["s"] + 0.1), max(after, w["s"] + 0.1)), 2)
    return words


def voice_starts(audio, rate=16000):
    """Times where the voice comes back after a short quiet (10 ms frames; 60 ms quiet or more)."""
    hop = rate // 100
    frames = len(audio) // hop
    if frames < 2:
        return []
    env = np.sqrt((audio[:frames * hop].reshape(frames, hop) ** 2).mean(axis=1))
    db = 20 * np.log10(env + 1e-6)
    loud = db > np.percentile(db, 30) + 8
    out, quiet = [], 0
    for i, on in enumerate(loud):
        if on and quiet >= 6:
            out.append(i / 100)
        quiet = 0 if on else quiet + 1
    return out


def _reader():
    global _ocr
    if "_ocr" not in globals():
        import easyocr
        _ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
    return _ocr


def _text_colors(img, box):
    """Fill colours of the text in a box: (main colour, highlight colour or None) as #rrggbb. Text fill is the
    bright part of the box; a second, saturated cluster is the key-word colour."""
    import cv2
    x0, y0, x1, y1 = (int(v) for v in box)
    crop = img[max(0, y0):y1, max(0, x0):x1]
    if crop.size == 0:
        return None, None
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV).reshape(-1, 3).astype(np.float32)
    rgb = crop.reshape(-1, 3).astype(np.float32)
    bright = hsv[:, 2] > 170
    if bright.sum() < 20:
        return None, None
    sat = hsv[:, 1] > 110
    plain, colored = bright & ~sat, bright & sat
    hexc = lambda px: "#%02x%02x%02x" % tuple(int(v) for v in np.median(px, 0))
    main = hexc(rgb[plain]) if plain.sum() >= 20 else hexc(rgb[colored])
    high = None
    if colored.sum() >= max(20, 0.08 * bright.sum()) and plain.sum() >= 20:
        hues = hsv[colored, 0]
        top = np.bincount((hues // 10).astype(int), minlength=18).argmax()  # the main key-word hue
        high = hexc(rgb[colored][(hues // 10).astype(int) == top])
    return main, high


def _hue_name(hexcolor):
    import colorsys
    r, g, b = (int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, light, sat = colorsys.rgb_to_hls(r, g, b)
    if sat < 0.25 or light > 0.92:
        return "white" if light > 0.6 else "grey"
    deg = h * 360
    for name, upto in (("red", 15), ("orange", 45), ("yellow", 70), ("green", 165), ("cyan", 200), ("blue", 260),
                       ("purple", 290), ("pink", 340), ("red", 361)):
        if deg < upto:
            return name


def _color_cycle(reads):
    """Caption colours when whole captions rotate through 3+ colours (one colour per caption), else []."""
    if sum(bool(r["highlight"]) for r in reads) >= 0.15 * len(reads):
        return []  # many boxes mix a main colour with a key-word colour: key words, not rotating captions
    bright = lambda c: max(int(c[i:i + 2], 16) for i in (1, 3, 5)) > 200  # skip skin/background samples
    one = [r for r in reads if r["color"] and not r["highlight"] and bright(r["color"])]  # single-colour boxes
    by_name = {}
    for r in one:
        by_name.setdefault(_hue_name(r["color"]), []).append(r["color"])
    common = [(n, c) for n, c in by_name.items() if len(c) >= 0.1 * len(one)]
    if len(common) < 3:
        return []
    order = sorted(common, key=lambda nc: min(r["t"] for r in one if _hue_name(r["color"]) == nc[0]))
    return [max(set(c), key=c.count) for _, c in order]


def _line_text(row):
    """A text line as read in its fullest frame, boxes joined left to right."""
    frames_ = {}
    for r in row:
        frames_.setdefault(r["t"], []).append(r)
    best = max(frames_.values(), key=lambda rs: sum(len(r["text"]) for r in rs))
    return " ".join(r["text"] for r in sorted(best, key=lambda r: r["x0"]))


def text_layout(video, band, fps=2, max_frames=50):
    """Where the hook and captions sit, how big, their colours, words per caption and how often captions change -
    read with OCR from the frames. Sizes are font sizes as fractions of the frame height (what the editor uses)."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 30)
    reads = []
    fps = min(fps, max_frames / max(total, 1))
    for k in range(int(total * fps)):
        cap.set(cv2.CAP_PROP_POS_MSEC, (k + 0.5) / fps * 1000)
        ok, img = cap.read()
        if not ok:
            break
        h, w = img.shape[:2]
        img = cv2.cvtColor(cv2.resize(img, (540, round(540 * h / w))), cv2.COLOR_BGR2RGB)
        H_, W_ = img.shape[:2]
        for pts, text, conf in _reader().readtext(img):
            if conf < 0.3 or not re.search(r"[A-Za-z0-9$]", text):
                continue
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            main, high = _text_colors(img, (min(xs), min(ys), max(xs), max(ys)))
            if high and len(text.split()) == 1:  # one word is one colour: its saturated fill
                main, high = high, None
            reads.append({"t": (k + 0.5) / fps, "text": text, "cy": (min(ys) + max(ys)) / 2 / H_ - 0.5,
                          "h": (max(ys) - min(ys)) / H_, "x0": min(xs) / W_, "x1": max(xs) / W_,
                          "color": main, "highlight": high})
    cap.release()
    n_frames = max(1, int(total * fps))
    # Hook: the same text at the same height in most frames. Captions: text that keeps changing.
    rows = {}  # text lines by height; OCR reads the same line a little differently from frame to frame
    for r in reads:
        rows.setdefault(round(r["cy"] / 0.015), []).append(r)
    static = []
    for row in rows.values():
        per_frame = {}  # one line may come as several boxes: join them per frame
        for r in row:
            per_frame.setdefault(r["t"], set()).update(re.findall(r"[a-z0-9]+", r["text"].lower()))
        if len(per_frame) < 0.5 * n_frames:
            continue
        ref = max(per_frame.values(), key=len)
        same = [w for w in per_frame.values() if len(w & ref) >= 0.5 * max(1, len(w | ref))]
        if len(same) >= 0.6 * len(per_frame):  # the same words nearly every time: a fixed line (hook), not captions
            static.append(row)
    static_keys = {id(r) for v in static for r in v}
    moving = [r for r in reads if id(r) not in static_keys]

    def look(items):
        if not items:
            return None
        colors = [r["color"] for r in items if r["color"]]
        highs = [r["highlight"] for r in items if r["highlight"]]
        common = lambda xs: max(set(xs), key=xs.count) if xs else None
        letters = "".join(r["text"] for r in items if r["text"].isascii())
        return {"center_y": round(float(np.median([r["cy"] for r in items])), 3),
                "size": round(float(np.median([r["h"] for r in items])) / 1.08, 4),
                "color": common(colors), "highlight_color": common(highs),
                "uppercase": sum(c.isupper() for c in letters) > 0.7 * max(1, sum(c.isalpha() for c in letters))}

    out = {"hook": None, "captions": None}
    if static:
        ys = sorted(float(np.median([r["cy"] for r in v])) for v in static)
        hook = look([r for v in static for r in v])
        lines = [ys[0]] + [b for a, b in zip(ys, ys[1:]) if b - a > 0.6 * hook["size"]]  # one entry per text line
        hook.update(lines=len(lines), top=round(ys[0], 3), bottom=round(ys[-1], 3),
                    text=" ".join(_line_text(v) for v in sorted(static, key=lambda v: v[0]["cy"])))
        out["hook"] = hook
    if moving:
        caps = look(moving)
        per_frame = {}
        for r in moving:
            per_frame.setdefault(r["t"], []).append(r)
        texts = [" ".join(x["text"] for x in sorted(v, key=lambda x: x["x0"])) for _, v in sorted(per_frame.items())]
        changes = sum(a != b for a, b in zip(texts, texts[1:]))
        caps.update(words_per_caption=int(np.median([len(t.split()) for t in texts])),
                    changes_per_s=round(changes / max(total, 1), 2), cycle=_color_cycle(moving))
        out["captions"] = caps
    return out


def measure(video, words=None, text=True):
    """Every fact code can measure about a short-form edit: layout, picture edits, text (OCR) and sound (split into
    voice, music and effects when Bandit is installed)."""
    video = Path(video)
    f = frames(video)
    band = find_band(f)
    words = transcribe(video) if words is None else words
    pic = picture_events(video, f, band)
    stems = sound_split.split(video, video.parent / f"{video.stem}_stems")
    if stems:
        hits, levels = stem_sounds(stems)
    else:
        hits, levels = audio_hits(video, words), {"separated": False}
    dur = len(f) / FPS
    return {"length_s": round(dur, 2), "band": {"top": band[0], "bottom": band[1]},
            "framing": "fill" if band == (0.0, 1.0) else "band", "music_under_voice": music_under_voice(video),
            "events": pic, "sound_hits": hits, "sound": levels, "words": words,
            "text": text_layout(video, band) if text else None,
            "per_10s": {t: round(sum(e["type"] == t for e in pic) / max(dur, 1) * 10, 1)
                        for t in ("cut", "zoom_punch", "flash", "popup")} | {
                "sound_hit": round(sum(not h["in_word"] for h in hits) / max(dur, 1) * 10, 1)}}


def describe_facts(m):
    band = m["band"]
    lines = [f"length {m['length_s']} s",
             "picture covers the full frame (framing = fill)" if m["framing"] == "fill" else
             f"picture is a band from {band['top']:.0%} to {band['bottom']:.0%} of the frame height, black (or a "
             f"still background) above and below (framing = band)",
             "the audio never drops to silence, so music likely runs under the voice" if m["music_under_voice"]
             else "the audio has silent gaps (maybe no music bed)"]
    for kind in ("cut", "zoom_punch", "flash", "popup"):
        ts = [f"{e['t']:.1f}" + (f" ({e['what']})" if kind == "flash" else "") for e in m["events"] if e["type"] == kind]
        lines.append(f"{kind}: {len(ts)} at {', '.join(ts) or '-'} s")
    snd = m.get("sound") or {}
    if snd.get("separated"):
        lines.append("sound effects found on the split effects/music track (s, x stronger than around, dB vs voice): " +
                     ", ".join(f"{h['t']:.2f}(x{h['strength']},{h['vs_voice_db']:+.0f}dB)" for h in m["sound_hits"]))
        lines.append(f"sound effects sit {snd['sfx_vs_voice_db']} dB against the voice; music "
                     f"{snd['music_vs_voice_db']} dB against the voice")
    else:
        lines.append("sharp sound onsets (s, x stronger than around, * = inside a word): " +
                     ", ".join(f"{h['t']:.2f}({h['strength']}{'*' if h['in_word'] else ''})" for h in m["sound_hits"]))
    txt = m.get("text") or {}
    for part in ("hook", "captions"):
        if txt.get(part):
            t = txt[part]
            extra = (f", {t['lines']} line(s), reads '{t['text']}'" if part == "hook" else
                     f", {t['words_per_caption']} words at a time, changes {t['changes_per_s']}x a second")
            lines.append(f"{part} (OCR): centre {t['center_y']:+.3f} of the frame from the middle, font size "
                         f"{t['size']:.3f} of the frame height, colour {t['color']}, key words {t['highlight_color']}, "
                         f"{'UPPER case' if t['uppercase'] else 'normal case'}{extra}")
    return "\n".join(lines)


# ---------- Gemini reads the edit ----------

EVENT = {"type": "object", "properties": {
    "start": {"type": "number", "description": "seconds"},
    "end": {"type": "number", "description": "seconds"},
    "type": {"type": "string", "enum": list(EDIT_TYPES)},
    "trigger_word": {"type": "string", "description": "the spoken word it lands on, '' if none"},
    "what": {"type": "string", "description": "exactly what is seen or heard (for a sound: what it sounds like)"},
    "position": {"type": "string", "description": "where on screen (e.g. 'over the picture, lower-right', 'full frame'), "
                                                  "'' for sounds"},
    "why": {"type": "string", "description": "the editing idea: why this lands here"}},
    "required": ["start", "end", "type", "trigger_word", "what", "position", "why"]}

PICTURE_SCHEMA = {"type": "object", "properties": {
    "checklist": {"type": "object", "properties": {t: {"type": "object", "properties": {
        "used": {"type": "boolean"}, "count": {"type": "integer"}, "how": {"type": "string"}},
        "required": ["used", "count", "how"]} for t in EDIT_TYPES if t != "sound_effect"},
        "required": [t for t in EDIT_TYPES if t != "sound_effect"]},
    "layout": {"type": "string", "description": "where the picture, hook and captions sit and how big, in 2-3 lines"},
    "hook": {"type": "string", "description": "the hook text: place, size, lines, colours, emoji, how long it stays"},
    "captions": {"type": "string", "description": "captions: words at a time, font, colours, key-word colour, place, "
                                                  "animation"},
    "events": {"type": "array", "items": EVENT},
    "recipe": {"type": "array", "items": {"type": "string"},
               "description": "the editing ideas as rules 'WHEN <kind of moment> -> DO <edit> (+ sound)'"}},
    "required": ["checklist", "layout", "hook", "captions", "events", "recipe"]}

SOUND_SCHEMA = {"type": "object", "properties": {
    "music": {"type": "string", "description": "music under the voice: none, or its mood, tempo and level"},
    "sound_effects_used": {"type": "boolean"},
    "events": {"type": "array", "items": EVENT, "description": "every sound effect, type sound_effect"},
    "sound_recipe": {"type": "array", "items": {"type": "string"},
                     "description": "rules 'WHEN <moment or visual edit> -> SOUND <kind of sound>'"}},
    "required": ["music", "sound_effects_used", "events", "sound_recipe"]}

LABEL_SCHEMA = {"type": "object", "properties": {"labels": {"type": "array", "items": {"type": "object", "properties": {
    "t": {"type": "number"},
    "type": {"type": "string", "enum": list(EDIT_TYPES) + ["caption_change", "speech", "nothing"]},
    "what": {"type": "string"}}, "required": ["t", "type", "what"]}}}, "required": ["labels"]}

PICTURE_PROMPT = """You are a senior short-form video editor breaking down the REFERENCE Short above, so another editor
can copy its editing exactly. Watch the PICTURE frame by frame, start to end.
1. checklist: for EVERY edit type say if it is used, how many times and how it looks. Types: {types}
2. events: log every single picture edit with start/end seconds, the spoken word it lands on (transcript below), what
   is shown, where on screen, and why it is there. Do not skip repeats; a 30 s Short often has 20-40 events.
   Captions and the hook are described in their own fields, not as events.
3. layout, hook, captions: describe them precisely.
4. recipe: the ideas behind the edits as WHEN -> DO rules that work on any clip.
MEASURED BY CODE (times are exact; cut/zoom/flash ones are real; "popup" ones are only candidates - many are just a
hand moving or a caption changing, so log only what you truly see):
{facts}
TRANSCRIPT (word: start-end s): {words}"""

SOUND_PROMPT = """You are a sound designer breaking down the REFERENCE Short above. LISTEN to it start to end, ignoring
the voice itself: list every sound effect (whoosh, pop, click, hit, riser, ding, cash, meme sound...) with its time,
the word or visual edit it lands on, what it sounds like and why it is there; and describe the music under the voice.
The picture edits already found are listed so you can say which sound goes with which.
PICTURE EDITS: {picture}
SOUNDS MEASURED BY CODE: {hits_kind}
{hits}
Only list a sound you really hear; a pause with nothing in it is fine.
TRANSCRIPT (word: start-end s): {words}"""

VERIFY_SCHEMA = {"type": "object", "properties": {"checks": {"type": "array", "items": {"type": "object", "properties": {
    "index": {"type": "integer"}, "visible": {"type": "boolean"},
    "seen": {"type": "string", "description": "what the DURING still really shows at that place"}},
    "required": ["index", "visible", "seen"]}}}, "required": ["checks"]}

VERIFY_PROMPT = """Fact-check an edit breakdown of a Short. For each CLAIM there is a BEFORE still and two DURING stills.
visible = true only if the DURING still really shows the claimed element (a pop-up, a logo, a cut-away picture, a
colour flash, a new framing...) in EITHER during still and it is not just the speaker, a hand or the normal caption. Be strict: a claim you
cannot see in the still is false. In 'seen', say what is really there (e.g. 'green tint over the whole picture')."""

RECIPE_SCHEMA = {"type": "object", "properties": {"recipe": {"type": "array", "items": {"type": "string"}},
                                                  "how": {"type": "object", "properties": {
                                                      t: {"type": "string"} for t in EDIT_TYPES},
                                                      "required": list(EDIT_TYPES)}},
                 "required": ["recipe", "how"]}

RECIPE_PROMPT = """Below is the CHECKED edit log of a Short (every item was confirmed on its frames or its audio).
Write the editing ideas behind it as rules 'WHEN <kind of moment> -> DO <edit> (+ SOUND <kind of sound>)' that another
editor can apply to any clip, based ONLY on this log. Then for each edit type, say in one line how it is done here,
or 'not used'.
LOG:
{log}"""

LABEL_PROMPT = """Below are stills from the REFERENCE Short at moments where code measured a sudden change that the
edit breakdown did not explain. Each moment has three stills: 0.2 s before, at, and 0.3 s after. Say what happens at
each moment: one of {types}, or caption_change (only the caption text changed), or nothing. Most of these are
nothing; name an edit only if you clearly see it."""


def _words_text(words):
    return " ".join(f"{w['w']}:{w['s']:.2f}-{w['e']:.2f}" for w in words)


def _still(video, t, out):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0, t):.2f}", "-i", str(video), "-frames:v", "1",
                    "-vf", "scale=360:-2", str(out)])
    if not out.exists():  # t is past the last frame (an edit at the very end): take the last frame
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.1", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=360:-2", str(out)])
    return out


EXPLAINS = {  # which logged edit types account for a measured change
    "cut": {"cut", "cutaway_image", "cutaway_video", "transition", "flash"},
    "zoom_punch": {"zoom_punch", "zoom_smooth", "cut", "transition"},
    "flash": {"flash", "transition"},
    "popup": {"logo_popup", "emoji_popup", "text_popup", "cutaway_image", "cutaway_video"},
}


def _unexplained(measured, events, tol=0.4):
    """Measured changes with no logged edit of a matching kind starting near them."""
    return [m for m in measured
            if not any(e["type"] in EXPLAINS[m["type"]] and abs(e["start"] - m["t"]) <= tol for e in events)]


def read(gem, video, uri, folder, t0, words=None):
    """The full breakdown of a reference video. `uri` is what Gemini watches (a YouTube link or an uploaded file)."""
    cached = folder / TIMELINE_FILE
    if cached.is_file():
        return json.loads(cached.read_text(encoding="utf-8"))
    m = measure(video, words)
    facts = describe_facts(m)
    words_text = _words_text(m["words"])
    ref = {"type": "video", "uri": uri, "resolution": "high", "processing": "static"}
    if not uri.startswith("http"):
        ref["mime_type"] = "video/mp4"
    types = "; ".join(f"{k} = {v}" for k, v in EDIT_TYPES.items() if k != "sound_effect")
    pic = fm.ask(gem, [{"type": "text", "text": "REFERENCE SHORT:"}, ref,
                       {"type": "text", "text": PICTURE_PROMPT.format(types=types, facts=facts, words=words_text)}],
                 PICTURE_SCHEMA, "Gemini is logging every picture edit", t0)
    pic_text = "; ".join(f"{e['start']:.1f}s {e['type']} ({e['what']})" for e in pic["events"])
    hits = ", ".join(f"{h['t']:.2f}({h['strength']}{'*' if h['in_word'] else ''})" for h in m["sound_hits"])
    hits_kind = ("found on the music+effects track with the voice removed (s, strength); each one is a real sound or a "
                 "music hit - name every sound effect among them" if (m.get("sound") or {}).get("separated") else
                 "sharp onsets in the full mix (s, strength; * = inside a spoken word, often just speech) - explain "
                 "the strong ones")
    snd = fm.ask(gem, [{"type": "text", "text": "REFERENCE SHORT:"}, ref,
                       {"type": "text", "text": SOUND_PROMPT.format(picture=pic_text, hits=hits, hits_kind=hits_kind, words=words_text)}],
                 SOUND_SCHEMA, "Gemini is logging every sound", t0)
    stills = folder / "checks"
    stills.mkdir(parents=True, exist_ok=True)

    # Check 1: every measured picture change Gemini did not log is shown to it as stills.
    missed = _unexplained(m["events"], pic["events"])[:12]
    added = []
    if missed:
        parts = []
        for k, ev in enumerate(missed):
            parts.append({"type": "text", "text": f"MOMENT {k}: t = {ev['t']:.2f} s (code saw: {ev['type']}, {ev['what']})"})
            for dt, tag in ((-0.2, "before"), (0.0, "at"), (0.3, "after")):
                parts.append(fm.file_part(gem, _still(video, ev["t"] + dt, stills / f"m{k}_{tag}.png"), "image",
                                          "image/png")[1])
        parts.append({"type": "text", "text": LABEL_PROMPT.format(types=", ".join(EDIT_TYPES))})
        for lab in fm.ask(gem, parts, LABEL_SCHEMA, "Gemini is re-checking moments it missed", t0)["labels"]:
            if lab["type"] in EDIT_TYPES and lab["type"] != "sound_effect":
                added.append({"start": lab["t"], "end": lab["t"] + 0.3, "type": lab["type"], "trigger_word": "",
                              "what": lab["what"], "position": "", "why": "found by the code check"})

    # Check 2: every picture claim must show on its frames (or match a measured cut/zoom/flash).
    family = {"cut": "cut", "zoom_punch": "zoom_punch", "flash": "flash", "transition": "flash"}
    claims, kept = [], []
    for e in pic["events"]:
        same = [x for x in m["events"] if x["type"] == family.get(e["type"]) and abs(x["t"] - e["start"]) < 0.4]
        if same:
            kept.append({**e, "what": f"{e['what']} (measured: {same[0]['what']})"})
            continue
        near = [x for x in m["events"] if e["type"] in EXPLAINS[x["type"]] and abs(x["t"] - e["start"]) < 1.0]
        if near:  # Gemini's times drift; snap to the measured change
            x = min(near, key=lambda x: abs(x["t"] - e["start"]))
            e = {**e, "start": x["t"], "end": max(e["end"] + x["t"] - e["start"], x["t"] + 0.2)}
        claims.append(e)
    dropped = []
    if claims:
        parts = []
        for k, e in enumerate(claims[:24]):
            early, mid = e["start"] + 0.25, (e["start"] + max(e["end"], e["start"] + 0.5)) / 2
            parts.append({"type": "text", "text": f"CLAIM {k}: {e['type']} at {e['start']:.1f}-{e['end']:.1f}s: "
                                                  f"{e['what']} [{e['position']}]"})
            for t, tag in ((e["start"] - 0.3, "before"), (early, "during-1"), (mid, "during-2")):
                parts.append(fm.file_part(gem, _still(video, t, stills / f"c{k}_{tag}.png"), "image", "image/png")[1])
        parts.append({"type": "text", "text": VERIFY_PROMPT})
        verdict = {c["index"]: c for c in fm.ask(gem, parts, VERIFY_SCHEMA, "Gemini is fact-checking each claim", t0)["checks"]}
        for k, e in enumerate(claims[:24]):
            v = verdict.get(k)
            if v and v["visible"]:
                kept.append({**e, "what": f"{e['what']} (checked: {v['seen']})"})
            else:
                dropped.append(f"{e['start']:.1f}s {e['type']}: {e['what']}")
        kept += claims[24:]

    # Check 3: a sound effect must line up with a sharp onset the code measured.
    sounds, unheard = [], []
    for e in snd["events"]:  # snapped to the onset, as Gemini's times drift
        near = [h for h in m["sound_hits"] if abs(h["t"] - e["start"]) < 0.9]
        if near:
            h = min(near, key=lambda h: abs(h["t"] - e["start"]))
            sounds.append({**e, "type": "sound_effect", "start": h["t"], "end": h["t"] + max(0.2, e["end"] - e["start"])})
        else:
            unheard.append(e)
    events = sorted(kept + added + sounds, key=lambda e: e["start"])

    log = "\n".join(f"{e['start']:.1f}-{e['end']:.1f}s {e['type']} on '{e['trigger_word']}': {e['what']} [{e['position']}]"
                    for e in events)
    rec = fm.ask(gem, [{"type": "text", "text": RECIPE_PROMPT.format(log=log)}], RECIPE_SCHEMA,
                 "Gemini is writing the recipe from the checked log", t0)
    checklist = {t: {"used": any(e["type"] == t for e in events), "count": sum(e["type"] == t for e in events),
                     "how": rec["how"].get(t, "")} for t in EDIT_TYPES}
    out = {"measured": {k: v for k, v in m.items() if k != "words"}, "words": m["words"], "facts": facts,
           "checklist": checklist, "layout": pic["layout"], "hook": pic["hook"], "captions": pic["captions"],
           "music": snd["music"], "events": events, "recipe": rec["recipe"],
           "check": {"added_from_measured": len(added), "dropped_not_on_frames": dropped,
                     "dropped_sounds_not_heard": [f"{e['start']:.1f}s {e['what']}" for e in unheard]}}
    folder.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def summary(tl):
    """The breakdown as text for the planning prompt."""
    used = [f"{k} x{v['count']}: {v['how']}" for k, v in tl["checklist"].items() if v["used"]]
    unused = [k for k, v in tl["checklist"].items() if not v["used"]]
    ev = "\n".join(f"  {e['start']:.1f}-{e['end']:.1f}s {e['type']} on '{e['trigger_word']}': {e['what']} "
                   f"[{e['position']}] - {e['why']}" for e in tl["events"])
    return (f"LAYOUT: {tl['layout']}\nHOOK: {tl['hook']}\nCAPTIONS: {tl['captions']}\nMUSIC: {tl['music']}\n"
            f"USED: " + "; ".join(used) + f"\nNOT USED: {', '.join(unused) or '-'}\nEVENT LOG:\n{ev}\n"
            f"RECIPE:\n  " + "\n  ".join(tl["recipe"]) + f"\nMEASURED:\n{tl['facts']}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Break down every edit of a short-form video.")
    ap.add_argument("video", help="an .mp4 or a YouTube link")
    ap.add_argument("--out", help="folder for timeline.json (default: next to the video)")
    ap.add_argument("--measure-only", action="store_true", help="code measurements only, no Gemini")
    args = ap.parse_args()
    import time
    t0 = time.time()
    if args.video.startswith("http"):
        vid = re.sub(r"\W", "", args.video.rstrip("/").split("/")[-1].split("=")[-1])[:20]
        folder = Path(args.out or fm.ROOT / "references" / vid)
        video = download(args.video, folder)
    else:
        video = Path(args.video).resolve()
        folder = Path(args.out) if args.out else video.parent
    if args.measure_only:
        fm.say(describe_facts(measure(video)))
        return
    gem = fm.client()
    uri, f = args.video, None
    if not uri.startswith("http"):
        f = fm.upload(gem, video, "video/mp4")
        uri = f.uri
    try:
        tl = read(gem, video, uri, folder, t0)
    finally:
        if f:
            gem.files.delete(name=f.name)
    fm.say(summary(tl))
    fm.say(f"\nSaved: {folder / TIMELINE_FILE}")


def download(url, folder):
    folder.mkdir(parents=True, exist_ok=True)
    ref = folder / "reference.mp4"
    if not ref.is_file():
        subprocess.run(["yt-dlp", "-q", "--no-playlist", "-f", "bv*[height<=1080]+ba/b", "--merge-output-format", "mp4",
                        "-o", str(ref), url], capture_output=True)
    if not ref.is_file():
        fm.fail(f"Could not download {url}")
    return ref


if __name__ == "__main__":
    main()
