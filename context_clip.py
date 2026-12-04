"""Join a few scenes of ONE source video into one clip, in story order (setup -> moment -> payoff), for the editor.

    python context_clip.py "<campaign>" <youtube-url or file> <name> 178.6-185.0 1222-1238.8 1595.3-1600.5

Saves <campaign>/previews/ctx_<name>.mp4 and ctx_<name>_scenes.png: 4 frames from each scene, one row per scene.
Also saves ctx_<name>.json (source, scenes, the clip-file times of every join): the pre-build JOIN LISTEN hears
each join. topic_scan.py prints this command with exact word-level pieces (cut words left out).
Look at the sheet before building: a scene that is another place/outfit/time with nothing tying it to the main
moment confuses viewers (TJR clip 4, 2026-11-16). Add a scene only when the clip can't be understood without it.
"""
import json
import subprocess
import sys
import time
import tempfile
from pathlib import Path

import find_moments as fm
import progress

FPS = 30
XF = 0.0 if "--hard-joins" in sys.argv else 0.03  # s of overlap each side of a join: a 60 ms equal-power crossfade


def crossfade(sounds, frames, out):
    """The parts' sounds laid on the picture's frame grid, each join an equal-power crossfade 2*XF long centred on
    the join (each part carries XF s of extra sound at its inner edges): same length as the picture, no stitched jump."""
    import numpy as np
    import soundfile as sf
    total = round(sum(frames) / FPS * 48000)
    mix = np.zeros((total, 2))
    pos, x = 0, round(XF * 48000)
    for i, (snd, n) in enumerate(zip(sounds, frames)):
        y, _ = sf.read(str(snd), dtype="float64", always_2d=True)
        w = np.ones(len(y))
        if i:
            w[:2 * x] = np.sin(np.linspace(0, np.pi / 2, 2 * x)) ** 2
        if i < len(sounds) - 1:
            w[-2 * x:] = np.cos(np.linspace(0, np.pi / 2, 2 * x)) ** 2
        start = pos - (x if i else 0)
        a, b = max(0, start), min(total, start + len(y))
        mix[a:b] += (y * w[:, None])[a - start:b - start]
        pos += round(n / FPS * 48000)
    sf.write(str(out), np.clip(mix, -1, 1), 48000, subtype="PCM_16")
    return out


def frame_gaps(path, fps=FPS):
    """Seconds where a video skips a frame slot (two frames more than 1.5 frames apart), [] = one frame every 1/fps."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    ts = sorted(float(x.split(",")[0]) for x in out.split() if x.split(",")[0].replace(".", "", 1).isdigit())
    return [round(a, 3) for a, b in zip(ts, ts[1:]) if b - a > 1.5 / fps]


def rms_frames(src, a, d, step=0.01):
    """Loudness of the source's sound in 10 ms frames from a for d seconds (16 kHz mono)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, a):.3f}", "-t", f"{d:.3f}", "-i", src, "-ac", "1",
                          "-ar", "16000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    n = int(16000 * step)
    return np.array([float(np.sqrt(np.mean(x[i:i + n] ** 2))) for i in range(0, max(0, len(x) - n + 1), n)])


def words_near(src, t, before=1.5, after=0.9):
    """Whisper words (source seconds, start s / end e) around t (cached per sound by reference_analysis)."""
    import numpy as np
    import reference_analysis as ra
    a = max(0.0, t - before)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{before + after:.3f}", "-i", src, "-ac", "1",
                          "-ar", "16000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    ws = ra.transcribe_audio(np.frombuffer(raw, np.int16).astype(np.float32) / 32768)
    return [dict(w, s=w["s"] + a, e=w["e"] + a) for w in ws]


def whole_words(src, scenes):
    """Never end (or start) a piece inside a word (owner 11-30: 'ecosystem' was cut off; it kept happening), and
    never into the next word ('Netflix | or it's like' came along once). Whisper words around each end give the
    word the cut sits in and the next word's start; the sound decides where the word really stops: 80 ms under 8 %
    of the piece's loud speech (word tails s/t/m are soft but still the word); an end with no pause before the next
    word stays and says LISTEN (set it by ear). Each start moves back (max 0.06 s) to the quiet before it.
    Returns (scenes, notes)."""
    import numpy as np
    out, notes = [], []
    for i, (a, b) in enumerate(scenes):
        lv = rms_frames(src, a, b - a)
        thr = 0.08 * float(np.percentile(lv, 95)) if len(lv) else 0.0
        ws = words_near(src, b)
        inside = next((w for w in ws if w["s"] <= b < w["e"]), None)
        nxt = next((w["s"] for w in ws if w["s"] > b + 0.01 and (not inside or w["s"] >= inside["e"] - 0.01)), b + 0.6)
        limit = max(0.0, min(0.6, nxt - 0.02 - b))
        tail = rms_frames(src, b, max(0.1, limit))
        run = 8
        quiet = [k for k in range(len(tail) - run + 1) if (tail[k:k + run] < thr).all()]
        if len(tail) and tail[:2].max() >= thr and quiet:  # the word goes on until a pause before the next word
            nb = round(min(b + quiet[0] * 0.01 + 0.02, nxt - 0.02), 3)
            if nb > b:
                what = f"'{inside['w'].strip()}'" if inside else "a word"
                notes.append(f"piece {i + 1}: end {b:.2f} -> {nb:.2f} s (it cut into {what})")
                b = nb
        elif len(tail) and tail[:2].max() >= thr:  # no pause before the next word: moving could take it in
            notes.append(f"piece {i + 1}: end {b:.2f} s runs straight into the next word: LISTEN there (set it by ear)")
        if i + 1 < len(scenes) and b > scenes[i + 1][0] > a:
            b = scenes[i + 1][0]  # never into the next piece
        if i:
            head = rms_frames(src, a - 0.2, 0.2)
            qs = [k for k in range(len(head) - 6 + 1) if (head[k:k + 6] < thr).all()]
            if len(head) and head[-2:].max() >= thr and qs:  # sound right before the cut: back to the quiet
                na = round(a - 0.2 + (qs[-1] + 6) * 0.01 - 0.01, 3)
                if a - 0.06 <= na < a:  # max 0.06 s back: further is the previous word ('like the' run together)
                    notes.append(f"piece {i + 1}: start {a:.2f} -> {na:.2f} s (it cut into a word)")
                    a = na
        out.append((a, b))
    return out, notes


def main():
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    args = [x for x in sys.argv[1:] if x not in ("--no-snap", "--hard-joins")]
    campaign, src, name = fm.find_campaign(args[0]), args[1], args[2]
    scenes = [tuple(float(x) for x in s.split("-")) for s in args[3:]]
    if not src.startswith("http") and "--no-snap" not in sys.argv:
        scenes, snapped = whole_words(src, scenes)
        for n_ in snapped:
            fm.say("  WHOLE WORD: " + n_)
    t0 = time.time()
    progress.log(campaign, f"context clip {name} start")
    if src.startswith("http"):
        r = subprocess.run(["yt-dlp", "--no-playlist", "-g", "-f", "bv*[height<=2160]+ba/b[height<=2160]/b", src],  # best up to 4K
                           capture_output=True, text=True)
        inputs = r.stdout.split() or fm.fail("yt-dlp could not get the video: " + r.stderr.strip()[-300:])
    else:
        inputs = [src]
    out = campaign / "previews" / f"ctx_{name}.mp4"
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height", "-of",
                            "csv=p=0", inputs[0]], capture_output=True, text=True).stdout.split()
    src_h = next((int(x) for x in probe if x.isdigit()), 1080)  # ffprobe 9 prints the height twice (stream groups)
    vh = 2160 if src_h >= 2160 else 1440 if src_h >= 1440 else 1080  # keep the source's detail: the editor crops, then scales down
    vw = vh * 16 // 9
    sheet = out.with_name(f"ctx_{name}_scenes.png")
    with tempfile.TemporaryDirectory() as tmp:
        parts, sounds, rows = [], [], []
        for i, (a, b) in enumerate(scenes):
            # exactly n frames of picture and exactly n/30 s of sound per part, joined separately: a part whose AAC
            # sound ran a few ms longer than its picture left an empty frame slot at the join (Jobs clip, 2026-11-29),
            # and the editor then played the picture 1-2 frames ahead of the sound and the plan
            n = max(1, round((b - a) * FPS))
            part, snd = Path(tmp) / f"s{i}.mp4", Path(tmp) / f"s{i}.wav"
            cmd = ["ffmpeg", "-loglevel", "error", "-y"]
            for x in inputs:
                cmd += ["-ss", f"{a:.3f}", "-i", x]
            subprocess.run(cmd + ["-map", "0:v:0", "-frames:v", str(n), "-an", "-fps_mode", "cfr",
                                  "-vf", f"fps={FPS},scale={vw}:{vh}:force_original_aspect_ratio=decrease,pad={vw}:{vh}:-1:-1,setsar=1",
                                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(part)], check=True)
            # the sound carries XF s of real sound past each inner edge, crossfaded below so the voice flows as one
            # phrase (owner 12-02: hard joins sounded stitched); --hard-joins = the old 12 ms edge fades (owner 11-30)
            head, tail = (XF if i else 0.0), (XF if i < len(scenes) - 1 else 0.0)
            acmd = ["ffmpeg", "-loglevel", "error", "-y"]
            for x in inputs:
                acmd += ["-ss", f"{max(0.0, a - head):.3f}", "-i", x]
            fades = "" if XF else (",afade=t=in:d=0.012" if i else "") + (
                f",afade=t=out:st={n / FPS - 0.012:.3f}:d=0.012" if i < len(scenes) - 1 else "")
            subprocess.run(acmd + ["-map", "1:a:0" if len(inputs) > 1 else "0:a:0", "-vn", "-af",
                                   f"aresample=48000,apad,atrim=end_sample={round((n / FPS + head + tail) * 48000)}{fades}",
                                   "-ac", "2", "-c:a", "pcm_s16le", str(snd)], check=True)
            parts.append(part)
            sounds.append(snd)
            row = Path(tmp) / f"r{i}.png"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(part), "-vf",
                            f"fps={4 / max(b - a, 0.5):.4f},scale=320:-1,tile=4x1", "-frames:v", "1", str(row)], check=True)
            rows.append(row)
        lst, alst = Path(tmp) / "list.txt", Path(tmp) / "alist.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts))
        if XF:
            sounds = [crossfade(sounds, [max(1, round((b - a) * FPS)) for a, b in scenes], Path(tmp) / "voice.wav")]
        alst.write_text("".join(f"file '{p.as_posix()}'\n" for p in sounds))
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-f", "concat",
                        "-safe", "0", "-i", str(alst), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a",
                        "192k", "-movflags", "+faststart", str(out)], check=True)
        gaps = frame_gaps(out)
        if gaps:
            fm.fail(f"frame gap at {', '.join(f'{t:.2f}' for t in gaps[:5])} s in {out.name}: the joined clip is not one frame "
                    "every 1/30 s")
        cmd = ["ffmpeg", "-loglevel", "error", "-y"]
        for r in rows:
            cmd += ["-i", str(r)]
        cmd += ["-filter_complex", "".join(f"[{i}]" for i in range(len(rows))) + f"vstack={len(rows)}" if len(rows) > 1
                else "null", str(sheet)]
        subprocess.run(cmd, check=True)
    joins, pos = [], 0.0  # the parts are cut at 30 fps: each join sits on the frame the next part starts
    for a, b in scenes[:-1]:
        pos += max(1, round((b - a) * FPS)) / FPS
        joins.append(round(pos, 3))
    out.with_suffix(".json").write_text(json.dumps({"source": src, "scenes": scenes, "joins_s": joins}, indent=1), encoding="utf-8")
    progress.log(campaign, f"context clip {name} done ({fm.elapsed(t0)})")
    fm.say(f"Clip: {out}\nScenes sheet (look at it: same place/time, or a clear link?): {sheet}")


if __name__ == "__main__":
    import tools_lock  # tool code is not changed while this runs
    tools_lock.held(sys.argv[1] if len(sys.argv) > 1 else "?", "context_clip", main)
