"""Campaign economics: what each campaign returned for the clips it burned (owner 2026-12-05).

    python passrate.py [--campaign <name>]

Reads publish-log.jsonl (posted/submitted per campaign) and the newest passed-* / pending-rejected-*
notes for CR outcomes, and prints one line per campaign: posted, submitted, passed, pending,
rejected, and a verdict. A clip never made costs zero - this is the table that decides which
campaigns get the next session (the biggest cost lever: reject traps like XSHOT V2, 6 rejected
past min views at 12-04, are pure loss).
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from campaign import _norm_url, unsubmitted_live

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
            what, info = parts[1].lower(), parts[2]
            urls = {_norm_url(url) for url in re.findall(r"https?://\S+", info)}
            if what in ("live", "uploaded", "posted"):
                live |= urls
            elif what in ("submitted", "cr submitted") and not re.search(
                    r"\b(failed|blocked|unverified|not_live_yet|dry_run|not verified)\b", info, re.I):
                submitted |= urls
        out[d.name] = {"posted": len(live), "submitted": len(submitted), "pending_uploads": len(unsubmitted_live(d))}
    return out


def cr_outcomes():
    """(campaign -> {passed, pending, rejected}) from the newest passed-* / pending-rejected-* notes."""
    folders = {re.sub(r"[^a-z0-9]", "", d.name.lower()): d.name for d in ROOT.iterdir() if d.is_dir()}
    out = defaultdict(lambda: {"passed": 0, "pending": 0, "rejected": 0})
    records = defaultdict(dict)
    files = sorted((p for p in ROOT.glob("*.md")
                    if p.name.startswith(("passed-live-", "passed-pending-", "pending-rejected-passed-"))),
                   key=lambda p: (p.stem[-10:], p.name.startswith("pending-rejected"), p.name))
    for fp in files:
        cur = None
        for ln in fp.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^## (.+)$", ln)
            if m:
                keys = [re.sub(r"[^a-z0-9]", "", part.lower())
                        for part in re.split(r"\s+(?:—|-)\s+", m.group(1))]
                cur = next((folders[key] for key in keys if key in folders), None)
                continue
            if not cur:
                continue
            match = re.search(r"https?://\S+", ln)
            if not match:
                continue
            key = _norm_url(match.group())
            if not key.startswith(("yt:", "ig:")):
                continue
            if ln.startswith(("PENDING", "REJECTED")):
                records[cur][key] = ln.split()[0].lower()
            elif (re.match(r"^- \d", ln) or re.match(r"^\d[\d,]* —", ln)) and key not in records[cur]:
                # A public views threshold does not supersede a known Content Rewards status.
                records[cur][key] = "passed"
    for campaign, clips in records.items():
        for status in clips.values():
            out[campaign][status] += 1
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
        elif s.get("pending_uploads"):
            verdict = "UNSUBMITTED LIVE (fix first, owner 12-05)"
        else:
            verdict = "keep"
        print(f"{c:28} {s['posted']:>6} {s['submitted']:>6} {o['passed']:>5} {o['pending']:>5} {o['rejected']:>6}  {verdict}")
    if not rows:
        print("(no campaigns with data: post clips or drop the passed-*.md notes in the repo root)")


if __name__ == "__main__":
    main()
