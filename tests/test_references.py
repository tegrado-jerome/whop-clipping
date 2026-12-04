"""Check that the reference breakdown still reads known Shorts right.

    python tests/test_references.py            # uses each saved breakdown, reads the missing ones
    python tests/test_references.py --fresh    # reads every reference again (run after changing reference_analysis.py)

Known answers are in tests/references.json. Each reference is downloaded once to tests/references/<id>/.
"""

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import find_moments as fm  # noqa: E402
import reference_analysis as ra  # noqa: E402


def check(want, tl):
    m, used = tl["measured"], {k for k, v in tl["checklist"].items() if v["used"]}
    fails = []
    if m["framing"] != want["framing"]:
        fails.append(f"framing {m['framing']}, want {want['framing']}")
    for edge in ("top", "bottom"):
        lo, hi = want[f"band_{edge}"]
        if not lo <= m["band"][edge] <= hi:
            fails.append(f"band {edge} {m['band'][edge]:.2f}, want {lo}-{hi}")
    fails += [f"missing {t}" for t in want["must_use"] if t not in used]
    fails += [f"missing one of {'/'.join(group)}" for group in want["any_of"] if not used & set(group)]
    fails += [f"found {t}, which the reference does not use" for t in want["must_not"] if t in used]
    if len(tl["events"]) < want["min_events"]:
        fails.append(f"{len(tl['events'])} events, want {want['min_events']}+")
    text = m.get("text") or {}
    for part in ("hook", "captions"):
        got, need = text.get(part), want.get(part)
        if not need:
            continue
        if not got:
            fails.append(f"no {part} read by OCR")
            continue
        lo, hi = need.get("center_y", [-1, 1])
        if not lo <= got["center_y"] <= hi:
            fails.append(f"{part} at {got['center_y']:+.3f}, want {lo}..{hi}")
        if "highlight" in need and hue(got["highlight_color"]) != need["highlight"]:
            fails.append(f"{part} key-word colour {got['highlight_color']} ({hue(got['highlight_color'])}), "
                         f"want {need['highlight']}")
        if "cycle" in need and len(got.get("cycle") or []) != need["cycle"]:
            fails.append(f"{len(got.get('cycle') or [])} rotating caption colours, want {need['cycle']}")
        if "words" in need and not need["words"][0] <= got.get("words_per_caption", 0) <= need["words"][1]:
            fails.append(f"{got.get('words_per_caption')} words per caption, want {need['words']}")
    hits = len(m.get("sound_hits", []))
    if hits < want.get("min_sound_hits", 0):
        fails.append(f"{hits} sound hits, want {want['min_sound_hits']}+")
    return fails


def hue(hexcolor):
    """A colour's plain name: white, yellow, green, red, blue..."""
    import colorsys
    if not hexcolor:
        return None
    r, g, b = (int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    if s < 0.25 or l > 0.92:
        return "white" if l > 0.6 else "grey"
    deg = h * 360
    for name, upto in (("red", 15), ("orange", 45), ("yellow", 70), ("green", 165), ("cyan", 200), ("blue", 260),
                       ("purple", 290), ("pink", 340), ("red", 361)):
        if deg < upto:
            return name


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="read every reference again")
    args = ap.parse_args()
    cases = {k: v for k, v in json.loads((HERE / "references.json").read_text(encoding="utf-8")).items()
             if not k.startswith("_")}
    gem, t0, failed = fm.client(), time.time(), 0
    for ref_id, want in cases.items():
        folder = HERE / "references" / ref_id
        if args.fresh and (folder / ra.TIMELINE_FILE).is_file():
            (folder / ra.TIMELINE_FILE).unlink()
        video = ra.download(want["url"], folder)
        tl = ra.read(gem, video, want["url"], folder, t0)
        fails = check(want, tl)
        failed += bool(fails)
        fm.say(f"{'PASS' if not fails else 'FAIL'}  {ref_id}  ({want['about']})")
        for f in fails:
            fm.say(f"      - {f}")
    fm.say(f"\n{len(cases) - failed}/{len(cases)} passed ({fm.elapsed(t0)})")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
