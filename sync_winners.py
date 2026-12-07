"""Sync live YouTube Shorts view counts across active channels and refresh my-taste.md.

Usage:
    python sync_winners.py [--limit 15]
"""
import argparse
import json
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TASTE = ROOT / "my-taste.md"
CACHE = ROOT / ".cache" / "winners_live.json"

HANDLES = [
    "@bosstalkdaily", "@spilloverclips", "@waitforitdailyclips", "@couchtalkdaily",
    "@builtdifferentsportsdaily", "@primetimeplaysclips", "@goatedplayssports",
    "@xshotbattlesdaily", "@xshottrickshots",
    "@cutandquoteclips", "@greenroomdailyclips", "@looselipsclips", "@techunlockedclips",
    "@aiinasecond", "@popcornmomentsclips", "@realityreplaysdaily",
    "@scenestealersmoments", "@episodeunlockedmoments", "@xshotwishlist",
    "@plottwistcliphq", "@chatlostitbro", "@streamwentleftclips", "@rewindthatbro",
    "@founderfiles24", "@controllerdowndaily", "@clutchorcrashclips", "@finalbossmoments",
    "@blindboxdailyclips", "@backroadtunesdaily", "@jakemaddockclipsdaily",
    "@maddockdatingtips", "@barberchairmoments", "@faderoomdaily", "@tapertimedaily",
    "@bucketgolfreplaysdaily",
]


def fetch_channel(handle):
    url = f"https://www.youtube.com/{handle}/shorts"
    try:
        p = subprocess.run(
            ["yt-dlp", "--flat-playlist", "--dump-json", "--no-warnings", "--playlist-end", "40", url],
            capture_output=True, text=True, timeout=45, encoding="utf-8", errors="ignore",
        )
        rows = []
        for line in p.stdout.splitlines():
            try:
                d = json.loads(line)
                rows.append({
                    "channel": handle,
                    "id": d.get("id", ""),
                    "title": d.get("title", ""),
                    "views": int(d.get("view_count") or 0),
                })
            except Exception:
                pass
        return rows
    except Exception:
        return []


def update_taste(vids, limit=12):
    if not TASTE.is_file():
        return
    ch = defaultdict(lambda: [0, 0, 0, 0])
    for v in vids:
        c = ch[v["channel"]]
        c[0] += 1
        if v["views"] >= 1000:
            c[1] += 1
        if v["views"] >= 3000:
            c[2] += 1
        c[3] += v["views"]
    top_ch = sorted(ch.items(), key=lambda x: (x[1][2], x[1][3]), reverse=True)[:5]
    dead_ch = [h for h, (n, k1, k3, _) in ch.items() if n >= 10 and k3 == 0]

    lines = [
        "- **Top breakout channels:** " + ", ".join(
            f"`{h}` ({s[2]}x 3K+, {100*s[1]//max(1,s[0])}% >=1K)" for h, s in top_ch
        ),
    ]
    if dead_ch:
        lines.append("- **0-breakout channels (only send 9+/10 bangers):** " + ", ".join(f"`{h}`" for h in dead_ch[:8]))
    lines.append("- **Newest/Top Winners:**")
    for v in vids[:limit]:
        lines.append(f"  - **{v['views']:,}** (`{v['channel']}`): {v['title'][:85]}")

    block = "<!-- SYNC_START -->\n" + "\n".join(lines) + "\n<!-- SYNC_END -->"
    txt = TASTE.read_text(encoding="utf-8")
    if "<!-- SYNC_START -->" in txt:
        txt = re.sub(r"<!-- SYNC_START -->.*?<!-- SYNC_END -->", block, txt, flags=re.S)
    else:
        txt = txt.rstrip() + "\n\n" + block + "\n"
    TASTE.write_text(txt, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=12)
    a = ap.parse_args()
    all_rows = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for rows in ex.map(fetch_channel, HANDLES):
            all_rows.extend(rows)
    seen = {}
    for r in all_rows:
        if r["id"] and (r["id"] not in seen or r["views"] > seen[r["id"]]["views"]):
            seen[r["id"]] = r
    vids = sorted(seen.values(), key=lambda x: x["views"], reverse=True)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(vids, indent=2), encoding="utf-8")
    update_taste(vids, limit=a.limit)
    print(f"Synced {len(vids)} Shorts across {len(HANDLES)} channels -> {TASTE.name}")


if __name__ == "__main__":
    main()
