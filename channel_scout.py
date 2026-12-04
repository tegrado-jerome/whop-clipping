"""Find young clipper channels that grew fast on the creators we clip (public YouTube search, no login).

    python channel_scout.py "Iced Coffee Hour" "@IAmMarkManson" ... [--max-age-days 120] [--per-query 40]

A query starting with @ is a campaign's required tag: only Shorts with that tag in the title count (= that campaign's clippers).

For each search it collects the channels posting Shorts of that creator, then reads each channel's Shorts list
(views per Short) and the date of its oldest Short. Writes scout.json + scout.md in
<edits dir>/benchmarks/scout/ ($EDITS_DIR, default ~/Videos/whop-clipping) ranked by views per Short.
"""

import argparse
import json
import os
import random
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

OUT = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping")) / "benchmarks" / "scout"


def ytdlp_json(*args):
    time.sleep(random.uniform(1.5, 4))
    r = subprocess.run(["yt-dlp", "-J", "--flat-playlist", "--no-warnings", *args],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def upload_date(video_id):
    time.sleep(random.uniform(1.5, 4))
    r = subprocess.run(["yt-dlp", "--skip-download", "--no-warnings", "--print", "%(upload_date)s",
                        f"https://www.youtube.com/shorts/{video_id}"], capture_output=True, text=True)
    d = r.stdout.strip()
    return datetime.strptime(d, "%Y%m%d").date() if d.isdigit() else None


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("queries", nargs="+")
    ap.add_argument("--max-age-days", type=int, default=120)
    ap.add_argument("--per-query", type=int, default=40)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    cache_path = OUT / "channels.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}

    found = {}  # channel id -> {name, url, queries}
    for q in a.queries:
        tag = q.startswith("@")  # a campaign's required @tag: only Shorts that carry it in the title = clippers of that campaign
        this_month = ("https://www.youtube.com/results?search_query=" + (q + " #shorts").replace(" ", "+")
                      .replace("#", "%23").replace("@", "%40") + "&sp=EgIIBA%3D%3D")
        entries = []
        top_month = this_month.replace("&sp=EgIIBA%3D%3D", "&sp=CAMSBAgEGAE%253D").replace("+%23shorts", "")
        for src in (f"ytsearch{a.per_query}:{q}" + ("" if tag else " clips #shorts"), this_month, top_month):  # relevance, this month, most viewed short videos this month
            entries += (ytdlp_json("--playlist-end", str(a.per_query), src) or {}).get("entries") or []
        if tag:
            entries = [e for e in entries if q.lower() in (e.get("title") or "").lower()]
        for e in entries:
            cid = e.get("channel_id")
            if cid:
                c = found.setdefault(cid, {"name": e.get("channel") or e.get("uploader"), "queries": set()})
                c["queries"].add(q)
        print(f"{q}: {len(entries)} results, {len(found)} channels so far", flush=True)

    rows = []
    for cid, c in found.items():
        if cid not in cache:
            pl = ytdlp_json("--playlist-end", "300", f"https://www.youtube.com/channel/{cid}/shorts")
            entries = [e for e in (pl or {}).get("entries") or [] if e.get("id")]
            if not entries:
                cache[cid] = None
            else:
                views = [e.get("view_count") or 0 for e in entries]  # newest first
                cache[cid] = {"name": c["name"], "subs": (pl or {}).get("channel_follower_count"),
                              "shorts": len(entries), "views": views,
                              "oldest": str(upload_date(entries[-1]["id"]) or ""),
                              "top": sorted(({"id": e["id"], "views": e.get("view_count") or 0,
                                              "title": e.get("title", "")} for e in entries),
                                             key=lambda x: -x["views"])[:5]}
            cache_path.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
        d = cache[cid]
        if not d or not d["oldest"]:
            continue
        age = (date.today() - date.fromisoformat(d["oldest"])).days
        if d["shorts"] >= 300 or age > a.max_age_days:  # 300 = list cut off, so the channel is older/bigger
            continue
        total = sum(d["views"])
        half = len(d["views"]) // 2
        newer, older = d["views"][:half], d["views"][half:]
        rows.append({"id": cid, "url": f"https://www.youtube.com/channel/{cid}", "name": d["name"],
                     "queries": sorted(c["queries"]), "subs": d["subs"], "age_days": age, "shorts": d["shorts"],
                     "total_views": total, "per_short": total // max(1, d["shorts"]),
                     "median": sorted(d["views"])[len(d["views"]) // 2],
                     "growth": round((sum(newer) / max(1, len(newer))) / max(1, sum(older) / max(1, len(older))), 1),
                     "top": d["top"]})
    rows.sort(key=lambda r: -r["total_views"])
    (OUT / "scout.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    md = ["| channel | age d | shorts | total views | median | newer/older | searched |", "|---|---|---|---|---|---|---|"]
    md += [f"| [{r['name']}]({r['url']}) | {r['age_days']} | {r['shorts']} | {r['total_views']:,} | {r['median']:,} | "
           f"{r['growth']}x | {', '.join(r['queries'])} |" for r in rows]
    (OUT / "scout.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
