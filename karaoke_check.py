"""Check an edit's coloured caption words against its own sound: python karaoke_check.py <edit.mp4>

The finished MP4's audio is transcribed and aligned again; every coloured caption piece is compared with the word
really spoken at that moment. Prints each mismatch (wrong word, early, late) and a summary.
"""
import glob
import json
import re
import subprocess
import sys

import numpy as np

import reference_analysis as ra


def pieces(mp4):
    """(start, end, lit word) of every caption piece with a coloured word, from the Concat project next to the MP4."""
    proj = json.load(open(glob.glob(mp4[:-4] + "/concat.json")[0], encoding="utf-8"))
    seen, out = set(), []

    def walk(o):
        if isinstance(o, dict):
            if o.get("kind") == "text" and "start" in o and o["id"] not in seen and o["duration"] < 5:
                seen.add(o["id"])
                st = o["text"]
                lit = [r for r in st.get("runs") or [] if r.get("color") and r["color"].lower() != st["color"].lower()]
                if lit:
                    out.append((o["start"], o["start"] + o["duration"], st["content"][lit[-1]["start"]:lit[-1]["end"]]))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(proj)
    return sorted(out)


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def main(mp4):
    sys.stdout.reconfigure(encoding="utf-8")
    spoken = ra.transcribe(mp4)
    bad = 0
    lit = pieces(mp4)
    for s, e, word in lit:
        same = [w for w in spoken if norm(w["w"]) == norm(word) and w["e"] > s - 0.6 and w["s"] < e + 0.6]
        if not same:
            bad += 1
            now = [w["w"] for w in spoken if w["s"] < e and w["e"] > s]
            print(f"  {s:6.2f}s '{word}' lit, but spoken then: {' '.join(now) or '(nothing)'}")
            continue
        w = min(same, key=lambda w: abs(w["s"] - s))
        off = s - w["s"]
        if abs(off) > 0.12:
            bad += 1
            print(f"  {s:6.2f}s '{word}' lit {abs(off):.2f}s {'early' if off < 0 else 'late'} (said at {w['s']:.2f}s)")
    print(f"{len(lit)} coloured words, {bad} off")


if __name__ == "__main__":
    main(sys.argv[1])
