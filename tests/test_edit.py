"""Self-test of the editor: python tests/test_edit.py

Rebuilds one known clip (TJR pick 3, template T3, plan in tests/fixtures/) with no Gemini runs and checks what has
broken before: the caption check (one line, centred, never two at once, nothing past the edge), words doubled by
mistake, words out of the order they are said, the flash-forward teaser opening on its payoff line, one coloured
word at a time, black frames, and sound peaks. Prints PASS or FAIL with every problem. Run it after any change to
edit_from_reference.py, edit_template.py, reference_analysis.py, word_check.py, emoji_align.py or story.py.
"""
import difflib
import glob
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import edit_from_reference as ed  # noqa: E402
import find_moments as fm  # noqa: E402
import reference_analysis as ra  # noqa: E402

PLAN = ROOT / "tests" / "fixtures" / "tjr_pick3_T3.json"
# A fixed source clip (not the shortlist). Point TEST_CLIP at any local .mp4 of the same moment.
CLIP = os.environ.get("TEST_CLIP") or str(ROOT / "tjr" / "previews" /
                                    "pick3_48_Hours_In_Vegas_Spending_My_Life_Savings_001005-001037.mp4")
key = lambda t: re.sub(r"[^a-z0-9']", "", t.lower())


def texts(mp4):
    proj = json.load(open(glob.glob(mp4[:-4] + "/concat.json")[0], encoding="utf-8"))
    seen, out = set(), []

    def walk(o):
        if isinstance(o, dict):
            if o.get("kind") == "text" and "start" in o and o["id"] not in seen:
                seen.add(o["id"])
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(proj)
    return sorted(out, key=lambda o: o["start"])


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not Path(CLIP).is_file() or not (ROOT / "tjr").is_dir():
        print(f"SKIP: fixture clip/campaign not present locally ({CLIP}). Set TEST_CLIP to run.")
        return 0
    run = subprocess.run([sys.executable, str(ROOT / "edit_template.py"), "tjr", "T3", CLIP, "--plan", str(PLAN), "--no-open",
                          "--no-listen", "--no-review", "--teaser", "--skip-sound-check"], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT)
    m = re.search(r"^Clip 1: (.+\.mp4)$", run.stdout, re.M)
    if not m:
        print("FAIL: the build did not finish\n" + (run.stdout + run.stderr)[-1500:])
        return 1
    mp4 = m.group(1).strip()
    problems = []

    cap = subprocess.run([sys.executable, str(ROOT / "caption_check.py"), mp4], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout
    if " 0 problem(s)" not in cap:
        problems += ["caption check: " + line.strip() for line in cap.splitlines()[1:]] or ["caption check failed"]

    caps = [o for o in texts(mp4) if o["duration"] < 3 and (o.get("offsetY") or 0) > -0.05]
    lines, last = [], None
    for o in caps:
        if o["text"]["content"] != last:
            lines.append(o)
            last = o["text"]["content"]
        lit = [r for r in o["text"].get("runs") or [] if r.get("color") and r["color"].lower() != o["text"]["color"].lower()]
        if len(lit) > 1:
            problems.append(f"{o['start']:.2f}s: {len(lit)} coloured words at once")
    shown = [key(w) for o in lines for w in o["text"]["content"].split() if key(w)]
    for a, b in zip(shown, shown[1:]):
        if a == b and a not in ("one", "two", "no", "yo"):
            problems.append(f"word shown twice in a row: '{a}'")

    plan = json.loads(PLAN.read_text(encoding="utf-8"))["clips"][0]
    clip = ed.resolve_clips(fm.find_campaign("tjr"), [CLIP], 0)[0]
    words = ra.transcribe(clip["path"])
    for f in plan.get("word_fixes", []):
        for w in words:
            if abs(w["s"] - f["start"]) < 0.3 and len(f["heard"].split()) == 1:
                w["w"] = f["said"]
    said = [key(x) for w in words if plan["trim_start"] <= w["s"] <= plan["trim_end"] for x in w["w"].split() if key(x)]
    story = shown[len(shown) - len(said):] if len(shown) >= len(said) else shown
    order = difflib.SequenceMatcher(None, said, story, autojunk=False).ratio()
    if order < 0.9:
        problems.append(f"captions don't follow what is said (match {order:.2f}): {' '.join(shown[:40])}")
    if shown[:2] != [key(w) for w in "yo what".split()]:
        problems.append(f"the flash-forward teaser should open on 'yo what', it opens on: {' '.join(shown[:3])}")

    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", mp4, "-vf", "scale=54:96", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True).stdout
    lum = np.frombuffer(raw, np.uint8).reshape(-1, 96 * 54).mean(axis=1)
    black = [i for i in range(len(lum)) if lum[i] < 8]
    if black:
        problems.append(f"black frames at {[round(i / 30, 2) for i in black]}")
    pcm = ed.pcm16k(mp4)
    peak = 20 * np.log10(np.abs(pcm).max() + 1e-9)
    if peak > -0.5:
        problems.append(f"sound peaks at {peak:.1f} dBFS")

    print(f"{'PASS' if not problems else 'FAIL'}: {Path(mp4).name}")
    for p in problems:
        print("  " + p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
