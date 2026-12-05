"""Campaign economics: what each campaign returned for the clips it burned (owner 2026-12-05).

    python passrate.py [--campaign <name>]

Reads publish-log.jsonl (posted/submitted per campaign) and the newest passed-* / pending-rejected-*
notes for CR outcomes, and prints one line per campaign: posted, submitted, passed, pending,
rejected, and a verdict. A clip never made costs zero - this is the table that decides which
campaigns get the next session (the biggest cost lever: reject traps like XSHOT V2, 6 rejected
past min views at 12-04, are pure loss).
"""
import argparse
import glob
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def log_stats():
    """(campaign -> {posted, submitted}) from each campaign's status.md (the log the gates use)."""
    out = defaultdict(lambda: {"posted": 0, "submitted": 0})
    for d in sorted(ROOT.iterdir()):
        f = d / "status.md"
        if not f.is_file():
            continue
        live, submitted = set(), set()
        for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.startswith("| "):
                continue
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) < 3:
                continue
            what, urls = parts[1].lower(), set(re.findall(r"https?://\S+", parts[2]))
            if what in ("live", "uploaded"):
                live |= urls
            elif what in ("submitted", "cr submitted"):
                submitted |= urls
        out[d.name] = {"posted": len(live), "submitted": len(submitted)}
    return out


def cr_outcomes():
    """(campaign -> {passed, pending, rejected}) from the newest passed-* / pending-rejected-* notes."""
    folders = {re.sub(r"[^a-z0-9]", "", d.name.lower()): d.name for d in ROOT.iterdir() if d.is_dir()}
    out = defaultdict(lambda: {"passed": 0, "pending": 0, "rejected": 0})
    files = sorted(glob.glob(str(ROOT / "passed-live-*.md")) + glob.glob(str(ROOT / "passed-pending-*.md"))
                   + glob.glob(str(ROOT / "pending-rejected-passed-*.md")))
    for fp in files:
        cur = None
        for ln in Path(fp).read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^## (.+?) (?:—|-) ", ln)
            if m:
                key = re.sub(r"[^a-z0-9]", "", m.group(1).lower())
                cur = folders.get(key)  # a heading that maps to no campaign folder = not clip data
                continue
            if not cur:
                continue
            if re.match(r"^- \d", ln) or re.match(r"^\d[\d,]* —", ln):
                out[cur]["passed"] += 1
            elif ln.startswith("PENDING"):
                out[cur]["pending"] += 1
            elif ln.startswith("REJECTED"):
                out[cur]["rejected"] += 1
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--campaign")
    a = ap.parse_args()
    stats, out = log_stats(), cr_outcomes()
    rows = sorted(set(stats) | set(out))
    if a.campaign:
        rows = [r for r in rows if a.campaign.lower() in r.lower()]
    print(f"{'campaign':28} {'posted':>6} {'submit':>6} {'pass':>5} {'pend':>5} {'reject':>6}  verdict")
    for c in rows:
        s, o = stats.get(c, {"posted": 0, "submitted": 0}), out.get(c, {"passed": 0, "pending": 0, "rejected": 0})
        decided = o["passed"] + o["rejected"]
        if o["rejected"] >= 3 and decided and o["rejected"] / decided >= 0.5:
            verdict = "PRUNE CANDIDATE (reject trap: every clip is re-review money lost)"
        elif o["rejected"] >= 1:
            verdict = "watch (has rejections)"
        elif s["submitted"] < s["posted"]:
            verdict = "UNSUBMITTED LIVE (fix first, owner 12-05)"
        else:
            verdict = "keep"
        print(f"{c:28} {s['posted']:>6} {s['submitted']:>6} {o['passed']:>5} {o['pending']:>5} {o['rejected']:>6}  {verdict}")
    if not rows:
        print("(no campaigns with data: post clips or drop the passed-*.md notes in the repo root)")


if __name__ == "__main__":
    main()
