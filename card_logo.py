"""Fetch a brand's logo ONCE and make the square photo card for it (white canvas, logo centred, nothing cropped).
Usage: python card_logo.py "<brand name>" [--library-name uber] [--search "Uber logo"]
Writes <edits dir>/broll-library/<name>/card_logo/{logo.png,photo_card.png}; reuses them next time
(edits dir = $EDITS_DIR, default ~/Videos/whop-clipping).
Source: Wikimedia Commons (public). Look at photo_card.png once before using it (right brand, sharp, whole logo)."""
import argparse
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image

LIB = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping")) / "broll-library"
UA = {"User-Agent": "clip-tool/1.0 (local clipping tool)"}
API = "https://commons.wikimedia.org/w/api.php?"


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
        return r.read()


def search(q):
    p = {"action": "query", "format": "json", "generator": "search", "gsrsearch": f"{q} filetype:bitmap|drawing",
         "gsrnamespace": 6, "gsrlimit": 10, "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 2000}
    pages = json.loads(get(API + urllib.parse.urlencode(p))).get("query", {}).get("pages", {})
    out = []
    for pg in pages.values():
        ii = (pg.get("imageinfo") or [{}])[0]
        title = pg.get("title", "")
        if not ii.get("thumburl") or not re.search(r"logo", title, re.I) or re.search(r"old|former|wordmark old|icon", title, re.I) is None and False:
            continue
        out.append((pg.get("index", 99), title, ii["thumburl"], ii.get("width", 0)))
    return sorted(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("brand")
    ap.add_argument("--library-name")
    ap.add_argument("--search")
    a = ap.parse_args()
    name = a.library_name or re.sub(r"[^a-z0-9]+", "-", a.brand.lower()).strip("-")
    d = LIB / name / "card_logo"
    card = d / "photo_card.png"
    if card.is_file():
        print(f"already there: {card}")
        return
    hits = search(a.search or f"{a.brand} logo")
    if not hits:
        sys.exit(f"no logo found for '{a.brand}': try --search with other words, or send the owner for a picture")
    _, title, url, _w = hits[0]
    d.mkdir(parents=True, exist_ok=True)
    img = Image.open(io.BytesIO(get(url)))
    img.save(d / "logo.png")
    rgba = img.convert("RGBA")
    box = rgba.getbbox() if rgba.getchannel("A").getextrema()[0] < 255 else None
    if box:
        rgba = rgba.crop(box)
    side = 2048
    inner = int(side * 0.78)
    s = min(inner / rgba.width, inner / rgba.height)
    rgba = rgba.resize((max(1, round(rgba.width * s)), max(1, round(rgba.height * s))), Image.LANCZOS)
    canvas = Image.new("RGB", (side, side), "white")
    canvas.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2), rgba)
    canvas.save(card)
    print(f"{title}\n{url}\n-> {card}  (LOOK at it once: right brand, whole logo, sharp)")


main()
