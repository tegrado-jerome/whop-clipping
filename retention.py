"""The dead feedback loop, restarted (owner 2026-12-05, audit: 0 retention entries in the lessons).

    python retention.py            # clips live for 2+ days with no retention recorded: RETENTION DUE
    python retention.py log <url> <stayed_pct> [swipe_second]
                                    # record 'stayed to watch' (Studio: content > audience > Shorts feed)

The method is judged by what RETAINS, not by what passes checks: two days after a clip goes live,
read its Studio 'stayed to watch' % and log it here (the script prints which clips are due). The
numbers land in retention.jsonl next to this script; read them before picking hooks/lengths:
    python -c "import json;[print(json.loads(l)) for l in open('retention.jsonl',encoding='utf-8')]"
"""
import argparse
import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RET = ROOT / "retention.jsonl"
LIVE = re.compile(r"^\| (\d\d-\d\d) \d\d:\d\d \| live \| (https?://\S+) (.*)$")


def campaigns():
    for d in sorted(ROOT.iterdir()):
        if (d / "status.md").is_file():
            yield d


def recorded():
    urls = set()
    if RET.is_file():
        for ln in RET.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                urls.add(json.loads(ln).get("url", ""))
            except ValueError:
                pass
    return urls


def due_today():
    """[(campaign, url, live_date, days_out)] - live for 2+ days and not recorded yet."""
    seen, out = set(), []
    for c in campaigns():
        for ln in (c / "status.md").read_text(encoding="utf-8", errors="replace").splitlines():
            m = LIVE.match(ln.strip())
            if not m:
                continue
            live = datetime.strptime(f"{date.today().year}-{m.group(1)}", "%Y-%m-%d").date()
            days = (date.today() - live).days
            if m.group(2) in seen or days < 2:
                continue
            seen.add(m.group(2))
            out.append((c.name, m.group(2), m.group(3).strip()[:60], live, days))
    have = recorded()
    return [x for x in out if x[1] not in have]


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="due", choices=["due", "log"])
    ap.add_argument("url", nargs="?")
    ap.add_argument("stayed_pct", nargs="?", type=float)
    ap.add_argument("swipe_second", nargs="?", type=float)
    a = ap.parse_args()
    if a.cmd == "due":
        rows = due_today()
        if not rows:
            print("No retention due: every clip live 2+ days is recorded.")
            return
        print(f"RETENTION DUE ({len(rows)}) - read 'stayed to watch' in Studio, then log it:")
        for c, url, title, live, days in rows:
            print(f"  [{c}] {days} days live: {title}\n      {url}")
            print(f"      python retention.py log {url} <pct> [swipe_second]")
        return
    if a.stayed_pct is None:
        sys.exit("log needs the url and the stayed_pct, e.g.: python retention.py log https://... 74 2.1")
    with RET.open("a", encoding="utf-8") as h:
        h.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M"), "url": a.url,
                            "stayed_pct": a.stayed_pct, "swipe_second": a.swipe_second}) + "\n")
    print(f"recorded: {a.url} stayed {a.stayed_pct}%")


if __name__ == "__main__":
    main()
