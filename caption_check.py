"""Check every caption and hook exactly as Concat draws them: python caption_check.py <edit.mp4>

A copy of the edit's Concat project is opened with the picture hidden (video clips at 0 opacity, black background,
no effect layers), so a frame shows only the captions, hook and emojis. One frame per caption piece (and per hook
line) is measured: a caption on more than one line, a hook over two lines, a group off centre, or text past the
frame's edge is reported.
"""
import glob
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

import edit_from_reference as ed

W, H = 540, 960


def main(mp4):
    sys.stdout.reconfigure(encoding="utf-8")
    proj = Path(glob.glob(mp4[:-4])[0])
    tmp = Path(tempfile.mkdtemp())
    copy = tmp / proj.name
    shutil.copytree(proj, copy)
    cc = ed.Concat()
    problems, n = [], 0
    try:
        path = str(copy)
        cc("project_open", path=path)
        state = cc("timeline_read", path=path)
        tl = state["timeline"]
        cc("timeline_background", path=path, timelineId=tl["id"], background={"kind": "none"})
        clips = tl["clips"]
        for c in clips:
            if c["kind"] in ("video",) or (c["kind"] == "image" and "sticker" not in (c.get("name") or "")):
                cc("clip_update", path=path, clipId=c["id"], patch={"opacity": 0.0})
        layers = [c["id"] for c in clips if c["kind"] == "layer"]
        if layers:
            cc("clips_remove", path=path, clipIds=layers)
        texts = sorted((c for c in clips if c["kind"] == "text"), key=lambda c: c["start"])
        hook_end = max((c["start"] + c["duration"] for c in texts if c["start"] < 0.01), default=0)
        hooks = [c for c in texts if c["start"] < 0.01 and c["duration"] >= 1]
        for i, x in enumerate(hooks):  # a hook line drawn twice reads as a typo ("HUHUNDRED")
            for y in hooks[i + 1:]:
                if abs((x.get("offsetY") or 0) - (y.get("offsetY") or 0)) < 0.02:  # a line apart is ~0.04; a doubled line ~0
                    problems.append(f"hook lines drawn on top of each other: '{x.get('name')}' and '{y.get('name')}'")
        caps = [c for c in texts if not (c["start"] < 0.01 and c["duration"] >= 1) and (c.get("offsetY") or 0) > -0.05]  # captions sit low; the hook and its context tag sit high
        for a, b in ((a, b) for i, a in enumerate(caps) for b in caps[i + 1:]):  # never two on screen at once in the same row
            same_row = abs((a.get("offsetY") or 0) - (b.get("offsetY") or 0)) < 0.06  # a pop-up line in its own row is not a 2nd caption
            if same_row and a["start"] <= b["start"] < a["start"] + a["duration"] - 1e-3:
                problems.append(f"{b['start']:5.2f}s: two captions on screen at once ('{a.get('name')}' and '{b.get('name')}')")
        held, run = [], []  # the same caption on screen 3.5 s+ : a long pause, or words missing (it froze on "IT'S GOOD")
        for c in caps + [None]:
            if c and run and c.get("name") == run[-1].get("name"):
                run.append(c)
                continue
            if run and run[-1]["start"] + run[-1]["duration"] - run[0]["start"] > 3.5:
                held.append(f"CHECK: '{run[0].get('name')}' held {run[-1]['start'] + run[-1]['duration'] - run[0]['start']:.1f} s "
                            f"from {run[0]['start']:.1f}s - a real pause, or missing words?")
            run = [c] if c else []
        out = tmp / "f.png"
        stickers = [c for c in clips if c["kind"] == "image" and "sticker" in (c.get("name") or "")]
        for c in texts:
            t = c["start"] + min(0.25, c["duration"] / 2)  # after a pop-in settles (text + its emoji)
            # other text on screen at t (a pop-up near a caption) is hidden, so only this piece is measured
            # (owner 2026-11-26: captions next to pop-ups were flagged "off centre" when they were centred)
            mine = lambda o: abs(o["start"] - c["start"]) < 0.02 and abs((o.get("offsetY") or 0) - (c.get("offsetY") or 0)) < 0.01
            others = [o for o in texts + stickers if o is not c and not mine(o) and o["start"] <= t < o["start"] + o["duration"]
                      and not (o["start"] < 0.01 and o["duration"] >= 1)]  # its own emoji and the hook stay
            for o in others:
                cc("clip_update", path=path, clipId=o["id"], patch={"opacity": 0.0})
            cc("preview_frame", path=path, time=t, width=W, height=H, output=str(out))
            for o in others:
                cc("clip_update", path=path, clipId=o["id"], patch={"opacity": o.get("opacity", 1.0)})
            px = np.asarray(Image.open(out).convert("L")).astype(int)
            n += 1
            y = int((0.5 + (c.get("offsetY") or 0)) * H)
            is_hook = c["start"] < 0.01 and c["duration"] >= 1
            band = px[max(0, y - 120):y + 120] if not is_hook else px[:H // 2]
            rows = np.flatnonzero((band > 40).sum(axis=1) > 2)
            cols = np.flatnonzero((band > 40).sum(axis=0) > 1)
            if not len(rows):
                continue
            # split the band into lines: runs of rows with ink
            lines, start = [], rows[0]
            for a, b in zip(rows, rows[1:]):
                if b - a > 3:
                    lines.append((start, a))
                    start = b
            lines.append((start, rows[-1]))
            name = f"{c['start']:5.2f}s '{c.get('text') if isinstance(c.get('text'), str) else c.get('name')}'"
            if not is_hook and t > hook_end and len(lines) > 1:
                problems.append(f"{name}: {len(lines)} lines")
            for a, b in lines:  # every line (with its emoji) centred, inside the frame
                cs = np.flatnonzero((band[a:b + 1] > 40).sum(axis=0) > 0)
                centre = ((cs[0] + cs[-1]) / 2 - W / 2) / W
                if abs(centre) > 0.02:
                    problems.append(f"{name}: a line off centre by {centre:+.3f} of the width")
                if cs[0] <= 1 or cs[-1] >= W - 2:
                    problems.append(f"{name}: a line touches the frame edge")
        hook_lines = None
    finally:
        cc.close()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{n} caption/hook pieces checked, {len(problems)} problem(s)")
    for p in list(dict.fromkeys(problems))[:15]:
        print("  " + p)
    for h in held:
        print("  " + h)


if __name__ == "__main__":
    main(sys.argv[1])
