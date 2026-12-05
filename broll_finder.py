"""B-roll finder: ONE run plans every b-roll moment of the whole script (~40% of the clip, 1.2-1.9 s each) ->
searches (YouTube, Pixabay, Wikimedia) -> Gemini watches the candidates and picks the exact 1.2-1.9 s that shows it
-> only that section is downloaded (best up to 4K), ffprobe-checked, cached per name in broll-library/<entity>/index.json (the next clip about that name reuses it).

    python broll_finder.py "<campaign>" <topic json | plan json | lines json> [--pick 1] [--max-downloads 14]

Fewer pieces than wanted = up to 2 more search rounds inside the same run (the failed moments with new searches,
then new moments from other sources: Wikimedia photos, stock, other YouTube wording); still none = the speaker.
Rejected: logos/watermarks (when the card bans them), burned-in text/subtitles (Gemini + OCR), video under 720p,
the same piece twice in one clip.
Writes previews/broll/<stamp>.json: the pieces + ready b-roll events for the plan (time: null, set by its sync_word).
PC safety: only yt-dlp on youtube.com and media files from Pixabay / Wikimedia; each download in its own new folder,
ffprobe-checked, nothing downloaded is ever run.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import find_moments as fm
import progress

LIBRARY = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping")) / "broll-library"
UA = {"User-Agent": "broll-finder/1.0 (personal video editing)"}
PIECE_S = (1.2, 1.9)
CUT_S = 2.0  # downloaded per piece: the plan trims it to 1.2-1.9 s on the word
SHEET_DIR = Path(__import__('tempfile').gettempdir()) / 'broll-sheets'  # storyboard frames for agent review
MAX_WATCH = 12  # YouTube videos per round (watched in parallel, one Gemini call per moment)
GW_MAX_VIDEOS = 6  # --gemini-watch: candidate videos in the ONE request
GW_MAX_VIDEO_S = 6 * 60
MAX_VIDEO_S = 8 * 60  # short candidates only (Gemini watches the whole video)
MEDIA_EXT = {".mp4", ".webm", ".mkv", ".mov", ".jpg", ".jpeg", ".png", ".webp"}
WHOOSH = ["sfx/videoeditingsfx/whoosh-transitions/fast_whoosh.mp3", "sfx/videoeditingsfx/whoosh-transitions/swish_1.mp3",
          "sfx/videoeditingsfx/whoosh-transitions/simple_whoosh_1.mp3", "sfx/videoeditingsfx/whoosh-transitions/swish_2.mp3"]

SLOT = {"type": "object", "properties": {
    "slot": {"type": "integer"}, "line": {"type": "integer", "description": "the script line it lands in"},
    "entity": {"type": "string", "description": "the famous name/brand/place it shows, e.g. 'Joe Gorga'"},
    "sync_word": {"type": "string", "description": "the word of the line the b-roll lands on (a noun/name/action), copied from the line"},
    "idea": {"type": "string", "description": "the one picture that shows exactly that word's meaning in this line"},
    "youtube_queries": {"type": "array", "items": {"type": "string"}, "description": "2-3 searches for official/news/high-view clips"},
    "stock_query": {"type": "string", "description": "a plain stock-footage search (no names), or ''"},
    "photo_query": {"type": "string", "description": "a Wikimedia Commons search for a photo of the person/place, or ''"},
    "reuse": {"type": "string", "description": "id of a library piece that already shows exactly this, or ''"}},
    "required": ["slot", "line", "entity", "sync_word", "idea", "youtube_queries", "stock_query", "photo_query", "reuse"]}
QUERY_SCHEMA = {"type": "object", "properties": {"slots": {"type": "array", "items": SLOT}}, "required": ["slots"]}
QUERY_PROMPT = """You find b-roll for a YouTube Short (~{length:.0f} s). Plan EXACTLY {n} b-roll moments for the WHOLE script
below at once (b-roll is 30-50% of the clip, pieces 1.2-1.9 s): each one lands on a noun/name/action word of a line
(copy that word as sync_word) and shows exactly what that word means in that line. Spread them: the first in line 1
after the famous name is said, at most 2 per line, none on the last line's final clause (it stays on the speaker's
face), never two on the same idea. For each, write searches that find footage of EXACTLY that: YouTube queries for
official trailers, network/news clips, keynotes, high-view clips of that exact thing (HD, no burned-in subtitles).
{rules}
LIBRARY (pieces we already have; reuse one when it shows exactly the idea; each piece once per clip):
{library}

LINES:
{lines}"""
RETRY_PROMPT = """These b-roll moments of a YouTube Short found NO usable footage (reason after each). Write NEW, different
searches for each: a broader or related view of the same idea (the place, the product, the era, archival news or
keynote footage, the company's own channel), a plain stock search and a photo search. Same slot numbers and
sync_word; you may give a new idea that still shows the line's meaning.
{rules}
FAILED MOMENTS:
{failed}

LINES:
{lines}"""
MORE_PROMPT = """A YouTube Short still needs {k} more b-roll moment(s) (search round {round}; b-roll is 30-50% of the
clip, pieces 1.2-1.9 s). Plan {k} NEW moments on words of the lines below that no piece covers yet (a noun/name/action
copied as sync_word; at most 2 per line, none on the last line's final clause, never two on the same idea), or a
failed idea again from a different source. Use other sources than before: a Wikimedia Commons photo search for a
person, place, building or product; a plain stock-footage search for a generic idea (people at work, a meeting, a
city); YouTube queries in different words (archival news, the company's own channel, a documentary).
{rules}
ALREADY FOUND (do not repeat these ideas):
{have}

FAILED SO FAR:
{failed}

LINES:
{lines}"""

PICK_SCHEMA ={"type": "object", "properties": {"picks": {"type": "array", "items": {"type": "object", "properties": {
    "slot": {"type": "integer"},
    "choices": {"type": "array", "items": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["youtube", "stock", "photo"]},
        "candidate": {"type": "string", "description": "the candidate id (Y1, S2, P3...)"},
        "start_s": {"type": "number", "description": "youtube/stock: second where the best 1.9 s starts (0.1 s)"},
        "shows": {"type": "string", "description": "what the 1.9 s shows, plainly"},
        "logo_or_watermark": {"type": "boolean", "description": "a channel logo, watermark, network bug or big brand logo is on screen"},
        "text_on_screen": {"type": "boolean", "description": "burned-in subtitles/captions, a lower-third or a news ticker is on screen in those 1.9 s (not text that belongs to the scene, like a product name on a keynote screen)"},
        "fit": {"type": "integer", "description": "1-10 how exactly it shows the line"}},
        "required": ["kind", "candidate", "start_s", "shows", "logo_or_watermark", "text_on_screen", "fit"]},
        "description": "best first, at most 3; none fits = empty"}},
    "required": ["slot", "choices"]}}}, "required": ["picks"]}
PICK_PROMPT = """You are the b-roll editor. Watch the YouTube candidates above (Y...), read the stock (S...) and photo
(P...) candidates below, and for each b-roll moment (slot) pick the footage that shows EXACTLY its idea for 1.9 s: a
clear, steady, sharp HD moment (no talking-head interview of someone else, no text slides, no burned-in subtitles,
no thumbnails, no black frames, no hard cut inside the 1.9 s). Give the start second to 0.1 s. Prefer real footage
of the named person/thing; a stock shot only for a generic idea; a photo only for a person/place when no video
shows them. Never a different product, person or era than the line means (an Apple Newton is not the iPhone; an
interview of someone else is not "the superstars"): nothing true fits = no choice. Flag any logo/watermark/network
bug and any text on screen. Never the same 1.9 s for two slots.
{rules}
MOMENTS:
{slots}

STOCK CANDIDATES:
{stock}

PHOTO CANDIDATES:
{photos}"""
GW_PROMPT = """You are the b-roll editor. Watch ALL the videos above (VIDEO Y1, Y2...). For each b-roll moment below pick the best
{lo}-{hi} s section (start_s and end_s in seconds of that video) that shows exactly its idea with the REAL {subject}
(the real person, not a lookalike, not a fan, not another streamer). The section must be sharp HD, steady, with the
subject centred in the frame, one continuous shot (no cut inside), and NO burned-in text, subtitles, lower-thirds,
news tickers, logos or watermarks. Never the same section for two moments. None fits = leave that slot out.
Reply ONLY with JSON: a list of objects with keys slot (int), candidate (the Y id), start_s, end_s, shows (plainly,
one line), reason (one line why it fits), logo_or_watermark (bool), text_on_screen (bool), fit (1-10).
MOMENTS:
{slots}"""
MIN_VIDEO_H = 1080  # owner 11-30: every piece very HD (the 480p keynote and 640x360 pieces looked soft)



def storyboard(url, out_dir, max_sheets=6):
    """YouTube's own preview frames (no download of the video): sheets of 160x90 tiles, ~2 s apart. Returns
    [(jpg path, first tile second, seconds per tile, columns, rows)] or [] when the video has none."""
    try:
        r = subprocess.run(["yt-dlp", "-J", "--skip-download", "--no-warnings", url], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        info = json.loads(r.stdout)
    except Exception:
        return []
    if not isinstance(info, dict):
        return []
    sb = [f for f in info.get("formats", []) if f.get("format_id") in ("sb1", "sb0", "sb2")]
    if not sb:
        return []
    f = sorted(sb, key=lambda f: {"sb1": 0, "sb0": 1, "sb2": 2}[f["format_id"]])[0]
    step = 1 / f["fps"] if f.get("fps") else 2.0
    frags = f.get("fragments") or []
    pick = frags if len(frags) <= max_sheets else [frags[round(i * (len(frags) - 1) / (max_sheets - 1))] for i in range(max_sheets)]
    out, t = [], 0.0
    starts = {}
    for fr in frags:
        starts[fr["url"]] = t
        t += fr.get("duration") or 0
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, fr in enumerate(pick):
        p = out_dir / f"{info.get('id', 'v')}_{i}.jpg"
        try:
            req = urllib.request.Request(fr["url"], headers=UA)
            with urllib.request.urlopen(req, timeout=20) as resp:
                p.write_bytes(resp.read())
        except Exception:
            continue
        out.append((str(p), starts[fr["url"]], step, f.get("columns") or 5, f.get("rows") or 5))
    return out


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "misc"


def get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch(url, out):
    """A direct media file from Pixabay / Wikimedia into its own folder."""
    host = urllib.parse.urlparse(url).hostname or ""
    if not re.search(r"(^|\.)(pixabay\.com|wikimedia\.org)$", host):
        raise ValueError(f"not an allowed host: {host}")
    if Path(urllib.parse.urlparse(url).path).suffix.lower() not in MEDIA_EXT:
        raise ValueError("not a media file")
    out.parent.mkdir(parents=True, exist_ok=False)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(out, "wb") as f:
        f.write(r.read(200_000_000))
    return out


def probe(path):
    """(width, height, duration) of the first video stream, or None (not a real media file)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_type,width,height:format=duration", "-of", "json", str(path)], capture_output=True, text=True)
    try:
        d = json.loads(r.stdout)
        s = d["streams"][0]
        dur = d.get("format", {}).get("duration") or "0"
        return s["width"], s["height"], float(dur) if re.fullmatch(r"[\d.]+", dur) else 0.0
    except (ValueError, KeyError, IndexError):
        return None


def load_lines(path, pick):
    """(name, lines, spoken seconds) of a topic_scan script, a plan's cut-aways without a file, or a lines json."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if "scripts" in d:  # topic_scan
        s = d["scripts"][pick - 1]
        length = (s.get("cut") or {}).get("length_s") or sum(ln["source_end_s"] - ln["source_start_s"] for ln in s["lines"])
        return s["name"], [{"line": k, "text": ln["text"], "idea": ln["broll_idea"]} for k, ln in enumerate(s["lines"], 1)], length
    if "clips" in d:  # a plan: its cut-aways that have no file yet
        c = d["clips"][0]
        evs = [e for e in c.get("events", []) if e["type"] == "cutaway_video" and not Path(e.get("file") or "").is_file()]
        return c.get("hook_text", ""), [{"line": k, "text": e.get("sync_word", ""), "idea": e.get("copies", "")}
                                        for k, e in enumerate(evs, 1)], 1.6 * len(evs) / 0.4
    lines = [{"line": k, "text": ln["text"], "idea": ln.get("broll_idea") or ln.get("idea", "")} for k, ln in enumerate(d["lines"], 1)]
    return d.get("name", ""), lines, d.get("length_s") or 17.0


def library():
    out = []
    for f in sorted(LIBRARY.glob("*/index.json")):
        for p in json.loads(f.read_text(encoding="utf-8")).get("pieces", []):
            if Path(p["file"]).is_file() and (p.get("kind") == "photo" or
                                              min(p.get("width") or 0, p.get("height") or 0) >= MIN_VIDEO_H):  # old soft pieces stay out
                out.append(dict(p, entity=f.parent.name))
    return out


def yt_search(q, n=6):
    r = subprocess.run(["yt-dlp", "--flat-playlist", "-J", "--no-warnings", f"ytsearch{n}:{q}"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    try:
        return [e for e in json.loads(r.stdout).get("entries") or [] if e.get("id")]
    except ValueError:
        return []


def pixabay(q):
    key = os.environ.get("PIXABAY_API_KEY")
    if not key or not q:
        return []
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode({"key": key, "q": q[:90], "per_page": 4, "safesearch": "true"})
    try:
        hits = get_json(url).get("hits", [])
    except Exception:
        return []
    out = []
    for h in hits:
        v = h["videos"].get("large") or h["videos"].get("medium") or {}
        if v.get("url"):
            out.append({"url": v["url"], "tags": h.get("tags", ""), "dur": h.get("duration", 0), "w": v.get("width"),
                        "h": v.get("height"), "page": h.get("pageURL", "")})
    return out


def commons(q):
    if not q:
        return []
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrsearch": f"filetype:bitmap {q}", "gsrnamespace": 6, "gsrlimit": 4,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600, "format": "json"})
    try:
        pages = (get_json(url).get("query") or {}).get("pages", {}).values()
    except Exception:
        return []
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("mime") in ("image/jpeg", "image/png") and ii.get("width", 0) >= 600:
            desc = re.sub(r"<[^>]+>", "", ((ii.get("extmetadata") or {}).get("ImageDescription") or {}).get("value", ""))[:160]
            out.append({"url": ii.get("thumburl") or ii["url"], "title": p["title"], "desc": desc,
                        "w": ii.get("width"), "h": ii.get("height"), "page": ii.get("descriptionurl", "")})
    return out


def score(e, entity):
    views = e.get("view_count") or 0
    official = any(w in (e.get("channel") or "").lower() for w in slug(entity).split("-") if len(w) > 2) \
        or re.search(r"official|news|netflix|hulu|bravo|peacock|abc|nbc|cbs|fox|espn|tmz|e!", (e.get("channel") or "").lower())
    return math.log10(views + 10) + (2 if official else 0) + (e.get("channel_is_verified") and 1 or 0)


def cut_youtube(url, start, out_dir):
    """Only the section, best video up to 4K, then one clean h264 30 fps piece without sound (ffprobe-checked)."""
    out_dir.mkdir(parents=True, exist_ok=False)
    a, b = max(0.0, start - 0.1), start + CUT_S + 0.1
    subprocess.run(["yt-dlp", "--no-playlist", "--no-warnings", "-f", "bv*[height<=2160]/b[height<=2160]",
                    "--download-sections", f"*{a:.2f}-{b:.2f}", "--force-keyframes-at-cuts", "-o", str(out_dir / "raw.%(ext)s"), url],
                   capture_output=True, text=True, timeout=300)
    raw = next((f for f in out_dir.glob("raw.*") if f.suffix.lower() in MEDIA_EXT), None)
    return encode(raw, 0.1 if raw else 0, out_dir) if raw else None


def encode(raw, start, out_dir):
    if not probe(raw):
        return None
    piece = out_dir / "piece.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", str(raw), "-t", f"{CUT_S:.2f}", "-an",
                    "-vf", "fps=30,scale='min(3840,iw)':-2", "-c:v", "libx264", "-crf", "16", "-preset", "fast",
                    "-pix_fmt", "yuv420p", str(piece)], check=True)
    raw.unlink(missing_ok=True)
    info = probe(piece)
    if not info or not 1.0 <= info[2] <= 3.0:
        piece.unlink(missing_ok=True)
        return None
    return piece


def text_in_piece(f):
    """Burned-in subtitles / a text slide in a downloaded piece (OCR of a frame): the words, or ''."""
    try:
        import prebuild
        boxes = prebuild.ocr_boxes(f, None if Path(f).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") else 0.9)
    except Exception:
        return ""
    low = [b for b in boxes if b[2] > 0.55]  # the subtitle zone: the lower part of the picture
    chars = sum(len(b[0]) for b in boxes)
    return " ".join(b[0] for b in boxes)[:60] if (low and sum(len(b[0]) for b in low) >= 8) or chars > 30 else ""


def hd_video(vid):
    """True when YouTube offers this video in 1080p or more (a metadata look, nothing downloaded)."""
    try:
        r = subprocess.run(["yt-dlp", "-J", "--skip-download", "--no-warnings", f"https://www.youtube.com/watch?v={vid}"],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        return max((f.get("height") or 0) for f in json.loads(r.stdout).get("formats", [])) >= MIN_VIDEO_H
    except Exception:
        return False


def gemini_picks(todo, yt, lines, subject, state):
    """--gemini-watch: ONE Gemini request for the whole clip. It watches every candidate YouTube video (by URL) and picks
    the best section per slot. Returns {slot: [choice in the same shape as PICK_SCHEMA choices]}."""
    import gemini_watch as gw
    parts = []
    for cid, e in yt.items():
        parts += [{"text": f"VIDEO {cid}: {e.get('title')} - {e.get('channel')}, {e.get('duration')} s"},
                  {"file_data": {"mime_type": "video/*", "file_uri": e["url"]}}]
    slots = "\n".join(f"slot {x['slot']} (line {x['line']} \"{lines[x['line'] - 1]['text']}\", on '{x['sync_word']}'): {x['idea']}"
                      for x in todo)
    parts.append({"text": GW_PROMPT.format(lo=PIECE_S[0], hi=PIECE_S[1], subject=subject, slots=slots)})
    n = gw.bump_usage()
    state["gemini_requests"] = state.get("gemini_requests", 0) + 1
    fm.say(f"  Gemini watches {len(yt)} videos in ONE request (request {state['gemini_requests']} of this run, {n} today)")
    res = gw.call(parts)
    if isinstance(res, dict) and res.get("error"):
        state["rejected"].append(f"gemini-watch: {res['error']}")
        return {}
    if isinstance(res, dict):
        res = res.get("picks") or res.get("slots") or [res]
    out = {}
    for r in res:
        try:
            if not (r["candidate"] in yt and float(r["end_s"]) - float(r["start_s"]) >= PIECE_S[0] - 0.1):
                continue
            out.setdefault(int(r["slot"]), []).append({
                "kind": "youtube", "candidate": r["candidate"], "start_s": float(r["start_s"]),
                "shows": f"{r['shows']} ({r.get('reason', '')})", "logo_or_watermark": bool(r.get("logo_or_watermark")),
                "text_on_screen": bool(r.get("text_on_screen")), "fit": int(r.get("fit", 7))})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def find(gem, slots, lines, rules, have, used, args, state, t0, campaign, label):
    """One search round for these slots: searches -> Gemini watches -> best piece per slot downloaded and checked.
    Returns {slot: piece} and {slot: why it failed}."""
    q = {x["slot"]: x for x in slots}
    got, why = {}, {}
    import prebuild
    for k, x in q.items():
        p = next((p for p in have if p["id"] == x.get("reuse") and p["id"] not in used
                  and not [t for t in prebuild.piece_flaws(p["file"]) if t < PIECE_S[0] + 0.05]), None)
        if p:
            used.add(p["id"])
            got[k] = dict(p, slot=k, line=x["line"], sync_word=x["sync_word"], reused=True)
    todo = [x for k, x in q.items() if k not in got]
    if not todo:
        return got, why

    def search(x):
        vids = [e for qq in x["youtube_queries"][:3] for e in yt_search(qq)]
        if args.gemini_watch:  # the real person only: no stock, no photos
            return x["slot"], vids, [], []
        return x["slot"], vids, pixabay(x["stock_query"]), commons(x["photo_query"])

    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(search, todo))
    yt, stock, photos = {}, {}, {}
    per = max(1, (GW_MAX_VIDEOS if args.gemini_watch else MAX_WATCH) // max(1, len(todo)))
    for k, vids, st, ph in found:
        ok = [e for e in vids if e["id"] not in state["seen"] and 15 <= (e.get("duration") or 0) <= (GW_MAX_VIDEO_S if args.gemini_watch else MAX_VIDEO_S)
              and (not args.gemini_watch or hd_video(e["id"]))]
        for e in sorted(ok, key=lambda e: -score(e, q[k]["entity"]))[:per]:
            state["seen"].add(e["id"])
            yt[f"Y{state['n'] + len(yt) + 1}"] = dict(e, slot=k, url=f"https://www.youtube.com/watch?v={e['id']}")
        for c in st[:2]:
            stock[f"S{state['n'] + len(stock) + 1}"] = dict(c, slot=k)
        for c in ph[:3]:
            photos[f"P{state['n'] + len(photos) + 1}"] = dict(c, slot=k)
    state["n"] += max(len(yt), len(stock), len(photos))
    yt = dict(list(yt.items())[:GW_MAX_VIDEOS if args.gemini_watch else MAX_WATCH])
    fm.say(f"  {label}: {len(todo)} moment(s), candidates {len(yt)} YouTube, {len(stock)} Pixabay, {len(photos)} Wikimedia "
           f"({fm.elapsed(t0)})")
    if not (yt or stock or photos):
        return got, {x["slot"]: "no search results" for x in todo}
    progress.log(campaign, f"broll: Gemini watches {len(yt)} videos ({label})")

    def watch(x):  # one Gemini call per moment, all at once: the wait is the slowest one, not all videos in a row
        k = x["slot"]
        parts = []
        for cid, e in yt.items():
            if e["slot"] == k:
                parts += [{"type": "text", "text": f"VIDEO {cid}: {e.get('title')} - {e.get('channel')}, "
                                                   f"{e.get('view_count') or 0} views, {e.get('duration')} s"},
                          *([{"type": "video", "uri": e["url"], "resolution": "low"}] if gem is not None else
                            [x for path, t0s, step, cols, rows in storyboard(e["url"], SHEET_DIR / cid)
                             for x in ({"type": "text", "text": f"{cid} frame sheet: {cols}x{rows} tiles left-to-right, "
                                        f"top-to-bottom, first tile at {t0s:.1f} s, {step:.1f} s per tile"},
                                       {"type": "image", "path": path})])]
        st = {c: v for c, v in stock.items() if v["slot"] == k}
        ph = {c: v for c, v in photos.items() if v["slot"] == k}
        if not (parts or st or ph):
            return k, []
        parts.append({"type": "text", "text": PICK_PROMPT.format(
            rules=rules, slots=f"slot {k} (line {x['line']} \"{lines[x['line'] - 1]['text']}\", on '{x['sync_word']}'): {x['idea']}",
            stock="\n".join(f"{c}: {v['tags']}, {v['dur']} s, {v['w']}x{v['h']}" for c, v in st.items()) or "none",
            photos="\n".join(f"{c}: {v['title']} - {v['desc']} ({v['w']}x{v['h']})" for c, v in ph.items()) or "none")})
        try:
            res = fm.ask(gem, parts, PICK_SCHEMA, f"Review b-roll candidates for slot {k}", t0)["picks"]
        except Exception as e:
            state["rejected"].append(f"slot {k}: could not watch ({str(e)[:80]})")
            return k, []
        return k, [c for p in res for c in p["choices"]]

    if args.gemini_watch:
        picks = gemini_picks([x for x in todo if any(e["slot"] == x["slot"] for e in yt.values())] if yt else [], yt, lines,
                             state["subject"], state) if yt else {}
    else:
        with ThreadPoolExecutor(6) as pool:
            picks = dict(pool.map(watch, todo))
    for x in todo:
        k = x["slot"]
        reasons = []
        for ch in sorted(picks.get(k, []), key=lambda c: -c["fit"]):
            if ch["fit"] < 6:
                reasons.append(f"{ch['candidate']} fit {ch['fit']}")
                break
            if state["downloads"] >= args.max_downloads:
                reasons.append("download limit")
                break
            if state["no_logos"] and ch["logo_or_watermark"]:
                state["rejected"].append(f"slot {k} {ch['candidate']}: logo/watermark ({ch['shows']})")
                reasons.append("logo")
                continue
            if ch.get("text_on_screen"):
                state["rejected"].append(f"slot {k} {ch['candidate']}: text/subtitles on screen ({ch['shows']})")
                reasons.append("text on screen")
                continue
            src = yt.get(ch["candidate"]) or stock.get(ch["candidate"]) or photos.get(ch["candidate"])
            dup = f"{(src or {}).get('url')}@{round(ch['start_s'])}"
            if not src or dup in used or dup in state["bad"]:
                continue
            state["bad"].add(dup)  # tried once: a rejected piece is never downloaded again in this run
            ent = slug(x.get("entity") or state["name"])
            folder = LIBRARY / ent / f"{ch['candidate'].lower()}_{time.strftime('%H%M%S')}_{int(ch['start_s'] * 10)}"
            state["downloads"] += 1
            try:
                if ch["kind"] == "youtube" and ch["candidate"] in yt:
                    f = cut_youtube(src["url"], ch["start_s"], folder)
                elif ch["kind"] == "stock" and ch["candidate"] in stock:
                    raw = fetch(src["url"], folder / ("raw" + Path(urllib.parse.urlparse(src["url"]).path).suffix))
                    f = encode(raw, ch["start_s"], folder)
                elif ch["kind"] == "photo" and ch["candidate"] in photos:
                    f = fetch(src["url"], folder / ("photo" + Path(urllib.parse.urlparse(src["url"]).path).suffix.lower()))
                    f = f if probe(f) else None
                else:
                    f = None
            except Exception as e:
                state["rejected"].append(f"slot {k} {ch['candidate']}: download failed ({str(e)[:80]})")
                reasons.append("download failed")
                continue
            info = probe(f) if f else None
            if not info:
                state["rejected"].append(f"slot {k} {ch['candidate']}: no usable media after ffprobe")
                reasons.append("unusable media")
                continue
            if ch["kind"] != "photo" and info[1] < MIN_VIDEO_H:
                state["rejected"].append(f"slot {k} {ch['candidate']}: {info[1]}p (under {MIN_VIDEO_H}p)")
                reasons.append(f"{info[1]}p")
                continue
            weak = prebuild.piece_quality(f)
            if weak:
                state["rejected"].append(f"slot {k} {ch['candidate']}: {' and '.join(weak)}")
                reasons.append(weak[0])
                continue
            flaws = [t for t in prebuild.piece_flaws(f) if t < PIECE_S[0] + 0.05]
            if flaws:  # its own picture cuts or flashes before 1.2 s: no clean piece in it
                state["rejected"].append(f"slot {k} {ch['candidate']}: cut/flash inside at {flaws[0]:.2f} s")
                reasons.append("cut or flash inside")
                continue
            text = text_in_piece(f)
            if text and ch["kind"] != "photo":
                state["rejected"].append(f"slot {k} {ch['candidate']}: printed text/subtitles ('{text}')")
                reasons.append("printed text")
                continue
            piece = {"id": f"{ent}/{folder.name}", "file": f.as_posix(), "kind": ch["kind"], "shows": ch["shows"],
                     "source_url": src.get("url") if ch["kind"] == "youtube" else src.get("page") or src.get("url"),
                     "start_s": ch["start_s"], "width": info[0], "height": info[1], "fit": ch["fit"],
                     "logo_or_watermark": ch["logo_or_watermark"], "text": text, "line_text": lines[x["line"] - 1]["text"],
                     "idea": x["idea"], "added": time.strftime("%Y-%m-%d %H:%M")}
            idx = LIBRARY / ent / "index.json"
            data = json.loads(idx.read_text(encoding="utf-8")) if idx.is_file() else \
                {"entity": x.get("entity") or state["name"], "pieces": []}
            data["pieces"].append(piece)
            idx.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            used.update({piece["id"], dup})
            got[k] = dict(piece, slot=k, line=x["line"], sync_word=x["sync_word"])
            break
        if k not in got:
            why[k] = ", ".join(reasons) or "no fitting candidate"
    return got, why


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("campaign")
    ap.add_argument("script", help="topic_scan json, a plan json, or {\"lines\": [{text, broll_idea}]}")
    ap.add_argument("--pick", type=int, default=1, help="which topic_scan script (1 = the top one)")
    ap.add_argument("--max-downloads", type=int, default=14)
    ap.add_argument("--rounds", type=int, choices=(1, 2, 3), default=3)
    ap.add_argument("--pieces", type=int, help="b-roll moments to find (default: ~40%% of the clip at 1.6 s each, 3-6)")
    ap.add_argument("--gemini-watch", action="store_true", help="b-roll of the real featured person: ONE Gemini request per clip "
                    "watches the candidate YouTube videos and picks the sections (free key, counted in secrets/gemini_usage.json)")
    ap.add_argument("--subject", help="the featured person for --gemini-watch (default: the card's only_sources[0])")
    ap.add_argument("--out", help="folder for the result json (default: <campaign>/previews/broll)")
    args = ap.parse_args()
    t0 = time.time()
    campaign = fm.find_campaign(args.campaign)
    progress.log(campaign, "broll start")
    import campaign as card_tool
    card = card_tool.load_card(campaign) or {}
    rules_text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                           if p.suffix.lower() in fm.TEXT_EXT)
    bans = " ".join(card.get("banned", []) + card.get("extra_rules", [])).lower()
    no_logos = bool(re.search(r"logo|watermark", bans))
    m = re.search(r"b-?roll[^\n]{0,80}?(\d+(?:\.\d+)?)\s*(?:s\b|sec|seconds)\s*max", rules_text, re.I)
    max_piece = min(PIECE_S[1], float(m.group(1))) if m else PIECE_S[1]
    rules = ("RULES: no logos or watermarks on screen (the campaign bans them). " if no_logos else "") + \
            (f"Campaign b-roll limit: {m.group(0)}." if m else "")
    subject = args.subject or (card.get("only_sources") or [campaign.name])[0]
    if args.gemini_watch:
        rules += (f" --gemini-watch: the b-roll is of the REAL {subject}. EVERY youtube query must contain '{subject}' plus the "
                  f"topic (e.g. '{subject} <event>', '{subject} stream reaction'); official or high-view HD clips; no stock or photo queries.")
    name, lines, length = load_lines(args.script, args.pick)
    if not lines:
        fm.fail("No lines with a b-roll idea in that file")
    n = args.pieces or max(3, min(6, round(0.4 * length / 1.6)))
    fm.say(f"B-roll for {campaign.name}: '{name}', {len(lines)} lines, ~{length:.0f} s -> {n} b-roll moments in ONE run"
           + ("  (no logos/watermarks)" if no_logos else ""))
    gem = fm.client(enabled=True)
    have = library()
    progress.log(campaign, "broll: searches", 1, 4)
    line_text = "\n".join(f"{ln['line']}. \"{ln['text']}\"  b-roll idea: {ln['idea']}" for ln in lines)
    slots = fm.ask(gem, [{"type": "text", "text": QUERY_PROMPT.format(
        rules=rules, n=n, length=length, lines=line_text,
        library="\n".join(f"{p['id']}: {p['entity']}: {p['shows']}" for p in have) or "empty")}],
        QUERY_SCHEMA, "Gemini plans the b-roll moments", t0)["slots"]
    slots = [dict(x, slot=k) for k, x in enumerate(slots, 1) if 1 <= x["line"] <= len(lines)]
    used = set()
    state = {"seen": set(), "bad": set(), "n": 0, "downloads": 0, "rejected": [], "no_logos": no_logos, "name": name, "subject": subject}
    progress.log(campaign, "broll: round 1", 2, 4)
    got, why = find(gem, slots, lines, rules, have, used, args, state, t0, campaign, "round 1")
    for rnd in range(2, args.rounds + 1):
        short = n - len(got)
        if short <= 0:
            break
        failed = [x for x in slots if x["slot"] in why] if rnd == 2 else []
        progress.log(campaign, f"broll: round {rnd} for {short} more piece(s)", 3, 4)
        alt = []
        if failed:
            new = fm.ask(gem, [{"type": "text", "text": RETRY_PROMPT.format(
                rules=rules, lines=line_text, failed="\n".join(
                    f"slot {x['slot']} (line {x['line']}, on '{x['sync_word']}'): {x['idea']} - searched {x['youtube_queries']}: "
                    f"{why[x['slot']]}" for x in failed))}], QUERY_SCHEMA, "Gemini writes new searches", t0)["slots"]
            by_slot = {a["slot"]: a for a in new}
            alt = [dict(by_slot.get(x["slot"]) or (new[i] if i < len(new) else x), slot=x["slot"], line=x["line"],
                        sync_word=(by_slot.get(x["slot"]) or {}).get("sync_word") or x["sync_word"]) for i, x in enumerate(failed)]
        if short > len(alt):  # Gemini planned too few, or the retries cannot make up the count: new moments
            k = short - len(alt)
            new = fm.ask(gem, [{"type": "text", "text": MORE_PROMPT.format(
                rules=rules, lines=line_text, k=k, round=rnd,
                have="\n".join(f"line {p['line']} on '{p['sync_word']}': {p['shows']}" for p in got.values()) or "none",
                failed="\n".join(f"line {x['line']} on '{x['sync_word']}': {x['idea']} ({why.get(x['slot'], 'not found')})"
                                 for x in slots if x["slot"] not in got) or "none")}],
                QUERY_SCHEMA, f"Gemini plans {k} more b-roll moment(s)", t0)["slots"]
            top = max([x["slot"] for x in slots] + [0])
            more = [dict(x, slot=top + i) for i, x in enumerate(new[:k], 1) if 1 <= x["line"] <= len(lines)]
            slots += more
            alt += more
        if not alt:
            break
        got2, why2 = find(gem, alt, lines, rules, have, used, args, state, t0, campaign, f"round {rnd}")
        got.update(got2)
        why = {k: v for k, v in {**why, **why2}.items() if k not in got}
    pieces = sorted(got.values(), key=lambda p: (p["line"], p["slot"]))
    events = []
    for k, p in enumerate(pieces):
        ev = {"type": "cutaway_video", "time": None, "sync_word": p["sync_word"], "position": "on", "line": p["line"],
              "duration_s": round(min(max_piece, 1.6), 2), "content": "", "source_time": -1, "screen_x": 0, "screen_y": 0,
              "file": p["file"], "subject_x": 0.5, "sfx_file": WHOOSH[k % len(WHOOSH)], "sfx_max_s": 0.6,
              "copies": f"b-roll: {p['shows']} on '{p['sync_word']}'"}
        if k % 2 == 0:
            ev.update(fx="concat.zoom-blur", fx_s=0.133)
        events.append(ev)
    out = Path(args.out) if args.out else campaign / "previews" / "broll"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    res = {"stamp": stamp, "script": str(args.script), "pick": args.pick, "name": name, "pieces": pieces,
           "events": events, "rejected": state["rejected"], "max_piece_s": max_piece,
           "missing": [{"slot": x["slot"], "line": x["line"], "sync_word": x["sync_word"], "why": why[x["slot"]]}
                       for x in slots if x["slot"] in why],
           "note": "set each event's time to its sync_word's start (clip-file seconds) and keep 1.2-1.9 s; "
                   "the pre-build checks test share, timing and density (python prebuild.py ... --autofix)"}
    (out / f"{stamp}.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    for p in pieces:
        fm.say(f"  line {p['line']} on '{p['sync_word']}': {p['shows']}  [{p['kind']}{', reused' if p.get('reused') else ''}, "
               f"{p.get('height', '?')}p] {p['source_url']} @ {p.get('start_s', 0):.1f}s -> {p['file']}")
    for r in state["rejected"]:
        fm.say(f"  rejected: {r}")
    for x in res["missing"]:
        fm.say(f"  no b-roll after the search rounds for line {x['line']} on '{x['sync_word']}' ({x['why']}): stays on the speaker")
    progress.log(campaign, f"broll done: {len(pieces)} of {n} pieces, {state['downloads']} downloads ({fm.elapsed(t0)})")
    if args.gemini_watch:
        fm.say(f"Gemini requests this run: {state.get('gemini_requests', 0)} (free key, daily counter in secrets/gemini_usage.json)")
        res["gemini_requests"] = state.get("gemini_requests", 0)
        (out / f"{stamp}.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    fm.say(f"\nSaved {out / (stamp + '.json')} ({len(pieces)} of {n} moments, {state['downloads']} downloads)\nDone in {fm.elapsed(t0)}")


if __name__ == "__main__":
    import tools_lock  # tool code is not changed while this runs
    tools_lock.held(sys.argv[1] if len(sys.argv) > 1 else "?", "broll_finder", main)
