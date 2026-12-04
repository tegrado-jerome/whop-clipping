"""After every clip: real time per step (start -> done), runs per step, rebuilds, idle time, and a lessons entry to fill in.

    python retro.py "<campaign>" [--since "11-29 18:00"] [--no-save]   # prints the retro, appends a draft to workflow-lessons.md

Reads <edits dir>/progress.txt (every build/scan/brief/cut/check logs its start and done).
A step with no done line (an old log, a crash) runs until the next line and is marked '~'. Idle = the span minus
every step's busy time (reading, choosing, hand work, waiting for the owner). The draft lists measured facts; I add
the quality misses, hallucinations and what worked, then the top problem goes to the background fixer (only when
`python tools_lock.py check` says OK).
"""
import argparse
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROGRESS = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping")) / "progress.txt"
LESSONS = ROOT / "workflow-lessons.md"
# step: (start line, done line, target seconds per run)
STEPS = {
    "topic scan": (r"^topic (scan: transcripts|scan start|align start)", r"^topic (scan|align) (done|failed)", 300),
    "broll": (r"^broll(: searches| start)", r"^broll (done|failed)", 600),
    "context clip": (r"^context clip .*start$", r"^context clip .*(done|failed)", 60),
    "brief": (r"^brief .*start$", r"^brief (done|failed)", 60),
    "pre-build": (r"^pre-build checks(?! done)", r"^pre-build (checks )?(done|failed)", 30),
    "build": (r"^build T\d+", r"^build (done|failed)", 150),
}


def parse(since):
    rows = []
    year = datetime.now().year
    for line in PROGRESS.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"(\d\d-\d\d \d\d:\d\d:\d\d) (\S+) (.*)", line)
        if not m:
            continue
        t = datetime.strptime(f"{year}-{m[1]}", "%Y-%m-%d %H:%M:%S")
        if since and t < since:
            continue
        rows.append((t, m[2], m[3]))
    return rows


def runs(rows):
    """[(step, start, end, exact)] - exact = closed by its own done line."""
    out, open_ = [], {}
    for i, (t, _, s) in enumerate(rows):
        for name, (start, done, _) in STEPS.items():
            if re.search(done, s) and name in open_:
                out.append((name, open_.pop(name), t, True))
            elif re.search(start, s):
                if name in open_:  # started again with no done: the old run ends here
                    out.append((name, open_.pop(name), t, False))
                open_[name] = t
    last = rows[-1][0]
    for name, t in open_.items():  # never closed: until the next line after it
        out.append((name, t, next((r[0] for r in rows if r[0] > t), last), False))
    # a run with no done line counts at most its target (the rest of the gap is idle, not a slow step)
    out = [(n, a, b if exact else min(b, a + timedelta(seconds=STEPS[n][2])), exact) for n, a, b, exact in out]
    return sorted(out, key=lambda r: r[1])


def busy_seconds(rs):
    """Seconds covered by at least one step (steps overlap when they run in parallel)."""
    total, cur = 0.0, None
    for _, a, b, _ in sorted(rs, key=lambda r: r[1]):
        if cur and a <= cur[1]:
            cur[1] = max(cur[1], b)
            continue
        if cur:
            total += (cur[1] - cur[0]).total_seconds()
        cur = [a, b]
    return total + ((cur[1] - cur[0]).total_seconds() if cur else 0.0)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("campaign")
    ap.add_argument("--since", help='"MM-DD HH:MM" (default: last 6 h)')
    ap.add_argument("--no-save", action="store_true", help="print only, do not append to workflow-lessons.md")
    a = ap.parse_args()
    since = (datetime.strptime(f"{datetime.now().year}-{a.since}", "%Y-%m-%d %H:%M") if a.since
             else datetime.fromtimestamp(datetime.now().timestamp() - 6 * 3600))
    rows = [r for r in parse(since) if r[1] == a.campaign]
    if not rows:
        sys.exit(f"No progress lines for {a.campaign} since {since:%m-%d %H:%M}")
    rs = runs(rows)
    span = (rows[-1][0] - rows[0][0]).total_seconds()
    busy = busy_seconds(rs)
    count = {k: sum(1 for r in rs if r[0] == k) for k in STEPS}
    out = [f"## Retro {a.campaign} {datetime.now():%Y-%m-%d %H:%M}", "",
           f"Span: {rows[0][0]:%H:%M:%S} -> {rows[-1][0]:%H:%M:%S} = {span / 60:.0f} min: tools busy {busy / 60:.1f} min, "
           f"idle {(span - busy) / 60:.1f} min (reading, choosing, hand work, waiting)", "",
           "Runs: " + ", ".join(f"{k} {v}" for k, v in count.items() if v), "",
           "| step | started | took | target | slow? |", "|---|---|---|---|---|"]
    for name, t1, t2, exact in rs:
        took = (t2 - t1).total_seconds()
        target = STEPS[name][2]
        out.append(f"| {name} | {t1:%H:%M:%S} | {f'{took:.0f} s' if exact else f'? (no done line, counted {took:.0f} s)'} | "
                   f"{target} s | {'SLOW' if exact and took > target else ''} |")
    out.append("")
    out.append("Per step (all runs): " + "; ".join(
        f"{k} {sum((r[2] - r[1]).total_seconds() for r in rs if r[0] == k):.0f} s" for k, v in count.items() if v))
    edges = sorted(rs, key=lambda r: r[1])
    gaps, end = [], rows[0][0]
    for name, t1, t2, _ in edges:
        if (t1 - end).total_seconds() > 120:
            gaps.append(f"{(t1 - end).total_seconds() / 60:.0f} min before {name} at {t1:%H:%M}")
        end = max(end, t2)
    if gaps:
        out.append("Idle gaps over 2 min: " + "; ".join(gaps))
    if any(v > 1 for k, v in count.items() if k != "pre-build") or count["pre-build"] > 2:
        out.append("Repeated steps: " + ", ".join(f"{k} x{v}" for k, v in count.items() if v > 1) +
                   " (target: 1 each, pre-build 2 = check + after --autofix)")
    out += ["", "- Rebuild causes: ", "- Quality misses (owner/QA caught): ", "- Hallucinations / wrong claims: ",
            "- What worked (keep): ", "- Top problem -> fix: ", ""]
    text = "\n".join(out)
    print(text)
    if a.no_save:
        return
    if not LESSONS.exists():
        LESSONS.write_text("# Workflow lessons\n\n", encoding="utf-8")
    with LESSONS.open("a", encoding="utf-8") as f:
        f.write(text + "\n")


if __name__ == "__main__":
    main()
