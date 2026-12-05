"""5 fps frame strips of an edit, for my own look at captions, framing and the story before showing the owner.

    python strip.py <edit.mp4> [--sound] [--hd]

Saves <edit>_strip_1.png, _2.png ... (5 fps, 30 frames = 6 s per sheet) next to the edit and prints their paths.
Auto-shrinks sheets to max 1400 px on the longest side (all CLIs/models save image tokens; pass --hd for full size).
--sound: under each 2 s row of frames, the waveform (loudness) and the spectrogram (pitch: whooshes, booms, music)
of the same 2 s, lined up in time, so every sound hit sits under the frame it lands on.
"""
import subprocess
import sys
from pathlib import Path

import find_moments as fm

ROW_S, FPS, THUMB = 2, 5, 180  # 2 s per row, 10 frames of 180 px
MAX_SIDE = 1400


def shrink_sheet(path, max_side=MAX_SIDE):
    """Downscale a sheet in-place so max(w, h) <= max_side (saves AI image tokens across all CLIs)."""
    from PIL import Image
    p = Path(path)
    if not p.is_file() or "_hd" in p.stem.lower():
        return
    with Image.open(p) as im:
        w, h = im.size
        if max(w, h) <= max_side:
            return
        scale = max_side / max(w, h)
        resized = im.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
        resized.save(p, optimize=True)


def ff(*args):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def sound_sheet(mp4, start, out, length):
    width = ROW_S * FPS * THUMB
    tmp = out.with_suffix("")
    rows = []
    for r in range(3):
        t = start + r * ROW_S
        if t > length - 0.1:  # the edit ends before this row: a short last sheet
            break
        parts = [tmp.with_name(f"{tmp.name}_{r}{s}.png") for s in ("f", "w", "s")]
        ff("-ss", str(t), "-t", str(ROW_S), "-i", str(mp4), "-vf",
           f"fps={FPS},scale={THUMB}:-1,tile={ROW_S * FPS}x1", "-frames:v", "1", str(parts[0]))
        ff("-ss", str(t), "-t", str(ROW_S), "-i", str(mp4), "-filter_complex",
           f"aformat=channel_layouts=mono,showwavespic=s={width}x110:colors=0x33ff66:scale=sqrt", "-frames:v", "1", str(parts[1]))
        ff("-ss", str(t), "-t", str(ROW_S), "-i", str(mp4), "-filter_complex",
           f"aformat=channel_layouts=mono,showspectrumpic=s={width}x140:legend=0:scale=log:fscale=log:color=intensity",
           "-frames:v", "1", str(parts[2]))
        rows += parts
    inputs = [x for p in rows for x in ("-i", str(p))]
    ff(*inputs, "-filter_complex", "".join(f"[{i}]scale={width}:-1[v{i}];" for i in range(len(rows)))
       + "".join(f"[v{i}]" for i in range(len(rows))) + f"vstack={len(rows)}", "-frames:v", "1", str(out))
    for p in rows:
        p.unlink(missing_ok=True)


def main():
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        sys.exit(__doc__)
    mp4 = Path(args[0])
    length = fm.probe_duration(mp4) or fm.fail(f"Can't read {mp4}")
    for k in range(int(length // 6) + 1):
        if k * 6 > length - 0.1:
            break
        out = mp4.with_name(f"{mp4.stem}_strip_{k + 1}.png")
        if "--sound" in flags:
            sound_sheet(mp4, k * 6, out, length)
        else:
            ff("-ss", str(k * 6), "-t", "6", "-i", str(mp4), "-vf", "fps=5,scale=180:-1,tile=10x3", "-frames:v", "1", str(out))
        if "--hd" not in flags:
            shrink_sheet(out)
        print(out)


if __name__ == "__main__":
    main()
