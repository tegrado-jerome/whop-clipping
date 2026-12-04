"""Find moments on a topic and edit them like a reference YouTube Short, in one go.

Usage:
    python edit_like.py "<campaign>" <reference-url or "Template 1"> --topic "trading mistakes" [--count 2] [--no-open]

1. find_moments.py finds <count> new moments about the topic (skips ones already picked).
2. edit_from_reference.py learns the reference's edit recipe and applies it to those moments.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import find_moments as fm

HERE = Path(__file__).resolve().parent


def run(*args):
    if subprocess.run([sys.executable, *args], cwd=HERE).returncode:
        fm.fail("Stopped: the step above failed.")


def shortlist_size(campaign):
    return len(fm.load_shortlist(campaign)["picks"]) if (campaign / "previews" / "shortlist.json").is_file() else 0


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Find moments on a topic and edit them like a reference Short.")
    ap.add_argument("campaign")
    ap.add_argument("reference", help="YouTube Short link or saved template name (e.g. \"Template 1\")")
    ap.add_argument("--topic", required=True, help='what the clips should be about, e.g. "trading mistakes"')
    ap.add_argument("--count", type=int, default=2, help="how many clips to make (default 2)")
    ap.add_argument("--no-open", action="store_true", help="save the MP4s without opening them")
    args = ap.parse_args()
    import template
    if not fm.YOUTUBE_RE.match(args.reference) and not template.find(args.reference):
        fm.fail("The reference must be a YouTube link or a saved template name (python template.py list).")
    campaign = fm.find_campaign(args.campaign)

    before = shortlist_size(campaign)
    fm.say(f'== Step 1: finding {args.count} moment(s) about "{args.topic}" ==')
    focus = f"about {args.topic}"
    if before:
        run("find_moments.py", campaign.name, "--more", str(args.count), "--focus", focus, "--no-open")
    else:
        run("find_moments.py", campaign.name, "--focus", focus, "--no-open")
    after = shortlist_size(campaign)
    picks = [str(n) for n in range(before + 1, after + 1)][:args.count]
    if not picks:
        fm.fail(f'No new moments about "{args.topic}" in this footage.')

    fm.say(f"\n== Step 2: editing pick(s) {', '.join(picks)} like the reference ==")
    run("edit_from_reference.py", campaign.name, args.reference, *picks, *(["--no-open"] if args.no_open else []))


if __name__ == "__main__":
    main()
