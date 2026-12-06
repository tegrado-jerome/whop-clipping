"""Find the best clip moment for a Whop campaign and open a rough cut.

Usage:
    python find_moments.py "<campaign>"            # read rules, scan footage, cut the top pick
    python find_moments.py "<campaign>" --pick 2   # cut a backup from the saved shortlist (no Gemini call)
    python find_moments.py "<campaign>" --list     # show the saved shortlist
"""

import lowcpu  # noqa: F401  CPU cap + low priority for this run and its children
import argparse
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
MODELS = list(dict.fromkeys([MODEL, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]))
PAD_SECONDS = 3
MAX_VIDEOS_PER_REQUEST = 10
# Static processing at low resolution costs about 100 tokens per second of video.
# Keep each request well under the 1M-token context window.
MAX_STATIC_SECONDS_PER_REQUEST = 2 * 3600

VIDEO_MIME = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mov", ".avi": "video/avi",
    ".webm": "video/webm", ".mpeg": "video/mpeg", ".mpg": "video/mpg", ".wmv": "video/wmv",
    ".flv": "video/x-flv", ".3gp": "video/3gpp",
}
OTHER_VIDEO_EXT = {".mkv", ".ts", ".mts", ".m2ts", ".vob", ".ogv"}
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".srt", ".vtt"}
DOC_MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
}
LINKS_FILE = "videos.txt"  # one YouTube link per line, inside resource-materials
YOUTUBE_RE = re.compile(r"https?://(www\.|m\.)?(youtube\.com/(watch|shorts|live)|youtu\.be/)")
IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}

RULES_SCHEMA = {
    "type": "object",
    "properties": {
        "checklist": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": [
                        "allowed footage", "required people/topics", "prohibited",
                        "clip length", "other"]},
                    "requirement": {"type": "string"},
                    "source_file": {"type": "string"},
                },
                "required": ["category", "requirement", "source_file"],
            },
        },
        "clip_min_seconds": {"type": ["number", "null"]},
        "clip_max_seconds": {"type": ["number", "null"]},
        "needs_clarification": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"rule": {"type": "string"}, "problem": {"type": "string"}},
                "required": ["rule", "problem"],
            },
        },
    },
    "required": ["checklist", "clip_min_seconds", "clip_max_seconds", "needs_clarification"],
}

PICKS_SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "video_number": {"type": "integer"},
                    "start": {"type": "string", "description": "HH:MM:SS from the start of the original video"},
                    "end": {"type": "string", "description": "HH:MM:SS from the start of the original video"},
                    "emotion": {"type": "string", "description": "the one feeling a viewer gets in the first 2 seconds"},
                    "opening": {"type": "string"},
                    "payoff": {"type": "string"},
                    "why_it_fits": {"type": "string"},
                    "score": {"type": "integer", "description": "1-10 overall clip strength"},
                },
                "required": ["video_number", "start", "end", "emotion", "opening", "payoff", "why_it_fits", "score"],
            },
        },
        "unusable_videos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"video_number": {"type": "integer"}, "reason": {"type": "string"}},
                "required": ["video_number", "reason"],
            },
        },
    },
    "required": ["picks", "unusable_videos"],
}


def studio_len(text):
    """Title length as YouTube Studio counts it: an emoji (any character outside the BMP) counts 2, and a picked
    @mention chip adds 2 (its hidden marks) - Studio showed 103/100 for a title len() called 99."""
    return len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF) + 2 * len(re.findall(r"(?<!\S)@[\w.-]+", text))


def say(msg=""):
    print(msg, flush=True)


def fail(msg, code=1):
    say(f"\nSTOP: {msg}")
    sys.exit(code)


def hms(seconds):
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def parse_time(text):
    parts = [float(p) for p in str(text).strip().split(":")]
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def elapsed(t0):
    s = int(time.time() - t0)
    return f"{s // 60}m {s % 60:02d}s"


# ---------- campaign folder ----------

def find_campaign(name):
    folders = [p for p in ROOT.iterdir()
               if p.is_dir() and not p.name.startswith((".", "_")) and p.name != "__pycache__"]
    if not folders:
        fail(f"No campaign folders found in {ROOT}.")
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    for match in (lambda p: p.name.lower() == name.lower(), lambda p: norm(p.name) == norm(name)):
        hits = [p for p in folders if match(p)]
        if len(hits) == 1:
            return hits[0]
    close = difflib.get_close_matches(norm(name), [norm(p.name) for p in folders], n=2, cutoff=0.6)
    if len(close) == 1:
        folder = next(p for p in folders if norm(p.name) == close[0])
        say(f"Using closest campaign folder: {folder.name}")
        return folder
    fail(f'No campaign folder matches "{name}". Folders: ' + ", ".join(p.name for p in folders))


# ---------- gemini helpers ----------

def client(*, enabled=False):
    """Use secrets/gemini_key.txt or GEMINI_API_KEY whenever present."""
    key_file = Path(__file__).resolve().parent / "secrets" / "gemini_key.txt"
    key = key_file.read_text(encoding="utf-8").strip() if key_file.exists() else ""
    key = key or os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    from google import genai
    return genai.Client(api_key=key)


def upload(gem, path, mime):
    if gem is None:
        fail("No hosted model client is configured. Review the saved transcript/frames with your active agent, then add a pick with --add.")
    for attempt in range(3):  # the upload connection sometimes drops; retry it
        try:
            f = gem.files.upload(file=str(path), config={"mime_type": mime, "display_name": path.name[:120]})
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    while f.state and f.state.name == "PROCESSING":
        time.sleep(4)
        f = gem.files.get(name=f.name)
    if not f.state or f.state.name != "ACTIVE":
        raise RuntimeError(f"Gemini file state is {f.state.name if f.state else 'unknown'}")
    return f


PROXY_MIN_BYTES = 30_000_000  # bigger source videos go up as a small 720p copy (Gemini watches ~1 frame/s)
UPLOAD_CACHE = ROOT / ".cache" / "gemini-uploads.json"
UPLOAD_KEEP_S = 44 * 3600  # Gemini keeps files 48 h
kept_uploads = set()  # names reused by later runs: main() does not delete these
cache_lock = threading.Lock()


def proxy(path):
    if path.stat().st_size < PROXY_MIN_BYTES:
        return path
    st = path.stat()
    out = ROOT / ".cache" / "gemini-proxy" / (hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16] + ".mp4")
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.mp4")
        audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                "stream=codec_name", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True).stdout.split()
        ok = [i for i, c in enumerate(audio) if c != "apple_apac"]  # iPhone spatial audio can't be decoded
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-map", "0:v:0",
                        *(["-map", f"0:a:{ok[0]}"] if ok else []),
                        "-vf", "scale=1280:1280:force_original_aspect_ratio=decrease:force_divisible_by=2",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
                        "-c:a", "aac", "-b:a", "96k", str(tmp)], capture_output=True)
        if r.returncode or not tmp.exists():  # can't shrink it: send the original
            tmp.unlink(missing_ok=True)
            return path
        tmp.replace(out)
    return out


def upload_source(gem, path, mime):
    """Upload a footage file once: small copy for big files, reused for 44 h across runs."""
    st = path.stat()
    key = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    cache = json.loads(UPLOAD_CACHE.read_text(encoding="utf-8")) if UPLOAD_CACHE.exists() else {}
    hit = cache.get(key)
    if hit and time.time() - hit["t"] < UPLOAD_KEEP_S:
        try:
            f = gem.files.get(name=hit["name"])
            if f.state and f.state.name == "ACTIVE":
                kept_uploads.add(f.name)
                return f
        except Exception:
            pass
    small = proxy(path)
    f = upload(gem, small, "video/mp4" if small != path else mime)
    with cache_lock:
        cache = json.loads(UPLOAD_CACHE.read_text(encoding="utf-8")) if UPLOAD_CACHE.exists() else {}
        cache = {k: v for k, v in cache.items() if time.time() - v["t"] < UPLOAD_KEEP_S}
        cache[key] = {"name": f.name, "t": time.time()}
        UPLOAD_CACHE.parent.mkdir(parents=True, exist_ok=True)
        UPLOAD_CACHE.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    kept_uploads.add(f.name)
    return f


def ask(gem, parts, schema, label, t0):
    if gem is None:
        fail(f"No hosted model client is configured for '{label}'. Use your active agent to review the saved materials and enter the result manually.")
    from gemini_watch import bump_usage
    waits = (5, 15, 30)
    last_err = None
    for round_i in range(len(waits) + 1):
        for model in MODELS:
            try:
                it = gem.interactions.create(
                    model=model,
                    input=parts,
                    response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                    background=True,
                )
            except Exception as e:
                last_err = e
                msg = type(e).__name__.lower() + str(e).lower()
                if not any(k in msg for k in ("connect", "disconnect", "timeout", "503", "429", "unavailable", "quota", "overloaded")):
                    raise
                say(f"  {model} busy/dropped ({e}); trying fallback...")
                continue
            polls = 0
            while it.status == "in_progress":  # checked every 2 s, said every 10 s
                if polls % 5 == 0:
                    say(f"  {label}... ({elapsed(t0)})")
                polls += 1
                time.sleep(2)
                for attempt in range(6):
                    try:
                        it = gem.interactions.get(it.id)
                        break
                    except Exception as e:
                        if attempt == 5 or "connect" not in type(e).__name__.lower() + str(e).lower():
                            raise
                        time.sleep(15)
            if it.status == "completed":
                request = bump_usage()
                say(f"Hosted Gemini request {request} today ({model}): {label}")
                return json.loads(it.output_text)
            last_err = RuntimeError(f"Gemini ({model}) returned status '{it.status}'")
            say(f"  {last_err}; trying fallback...")
        if round_i < len(waits):
            say(f"  All models busy; retrying in {waits[round_i]}s...")
            time.sleep(waits[round_i])
    raise last_err or RuntimeError("Gemini request failed")


def files_in(folder):
    return sorted(p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(("~$", ".")))


def file_part(gem, path, kind, mime):
    f = upload(gem, path, mime)
    return f, {"type": kind, "uri": f.uri, "mime_type": f.mime_type or mime}


# ---------- step 1: rules ----------

def read_rules(gem, campaign, t0, uploaded):
    rules_dir = campaign / "campaign-rules"
    files = files_in(rules_dir) if rules_dir.is_dir() else []
    if not files:
        fail(f"No rule files in {rules_dir}. Add the campaign rules first.")

    say(f"\n[1/4] Reading campaign rules ({len(files)} file(s))")
    parts, skipped = [], []
    for p in files:
        ext = p.suffix.lower()
        rel = p.relative_to(campaign)
        if ext in TEXT_EXT:
            text = p.read_text(encoding="utf-8", errors="replace")
            parts.append({"type": "text", "text": f"--- RULE FILE: {rel} ---\n{text}"})
        elif ext in DOC_MIME or ext in IMAGE_MIME:
            kind = "document" if ext in DOC_MIME else "image"
            f, part = file_part(gem, p, kind, DOC_MIME.get(ext) or IMAGE_MIME[ext])
            uploaded.append(f)
            parts += [{"type": "text", "text": f"--- RULE FILE: {rel} ---"}, part]
        else:
            skipped.append(rel)
        say(f"  read {rel}" if rel not in skipped else f"  skipped {rel} (unsupported type)")
    if not parts:
        fail("None of the rule files could be read. Use .txt, .md, .pdf, .docx or images.")
    notes = campaign / "rules-notes.md"  # how we settled rules that seemed to clash (campaign-rules/ is never edited)
    if notes.is_file():
        say(f"  read {notes.name} (settled rule questions)")
        parts.append({"type": "text", "text": "--- SETTLED RULE QUESTIONS (these answer any clash above; do not ask "
                                              "about them again) ---\n" + notes.read_text(encoding="utf-8")})

    parts.append({"type": "text", "text": (
        "These are the rules for a Whop clipping campaign. Clippers cut short clips from the "
        "campaign's source footage. Extract every requirement that decides whether a moment "
        "qualifies: allowed footage, required people or topics, prohibited content, clip length "
        "(in seconds), and other hard rules. Keep each requirement short and cite its file. "
        "Add an entry to needs_clarification ONLY when a rule is missing, vague or contradicts "
        "another rule in a way that makes it impossible to decide whether a moment qualifies. "
        "Do not invent rules. Use null for a clip length limit that is not stated."
    )})
    rules = ask(gem, parts, RULES_SCHEMA, "Gemini is reading the rules", t0)

    say("\nCampaign checklist:")
    for item in rules["checklist"]:
        say(f"  [ ] {item['category']}: {item['requirement']}  ({item['source_file']})")
    lo, hi = rules["clip_min_seconds"], rules["clip_max_seconds"]
    say(f"  Clip length: {lo if lo is not None else 'no min'} to {hi if hi is not None else 'no max'} seconds")
    if rules["needs_clarification"]:
        say("\nThese rules need clarification before I can judge eligibility:")
        for c in rules["needs_clarification"]:
            say(f"  - {c['rule']}: {c['problem']}")
        fail("Fix or clarify the rules above, then run again. No footage was uploaded.", 2)
    return rules


# ---------- step 2: footage ----------

def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return None


def link_info(url):
    out = subprocess.run(["yt-dlp", "--no-playlist", "--skip-download", "--print", "%(duration)s\t%(title)s", url],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        dur, title = out.stdout.strip().splitlines()[-1].split("\t", 1)
        return {"dur": float(dur), "title": title}
    except (ValueError, IndexError):
        return None


def video_part(v, processing):
    if "url" in v:  # Gemini reads public YouTube links directly
        return {"type": "video", "uri": v["url"], "resolution": "low", "processing": processing}
    return {"type": "video", "uri": v["file"].uri, "mime_type": v["file"].mime_type,
            "resolution": "low", "processing": processing}


def scan_footage(gem, campaign, rules, t0, uploaded, want=3, avoid=(), focus=None, only=None,
                 scene_search=False, source_dir=None):
    res_dir = campaign / "resource-materials"
    scan_dir = (res_dir / source_dir).resolve() if source_dir else res_dir
    if not scan_dir.is_relative_to(res_dir.resolve()):
        fail("Source directory must be inside resource-materials.")
    files = files_in(scan_dir) if scan_dir.is_dir() else []
    if only:  # Match against the relative path so equally named exports can be distinguished.
        files = [p for p in files if p.suffix.lower() not in VIDEO_MIME
                 or any(w.casefold() in p.relative_to(res_dir).as_posix().casefold() for w in only)]
    say(f"\n[2/4] Scanning {res_dir.relative_to(ROOT)}")

    notes, sources, examples, problems = [], [], [], []
    for p in files:
        ext, rel = p.suffix.lower(), p.relative_to(res_dir)
        is_example = "example" in str(rel).lower()
        if p.name.lower() == LINKS_FILE:
            for url in re.findall(r"https?://\S+", p.read_text(encoding="utf-8", errors="replace")):
                if not YOUTUBE_RE.match(url):
                    problems.append((url, "only YouTube links work; download it and drop the file in the folder"))
                    continue
                info = link_info(url)
                if not info:
                    problems.append((url, "yt-dlp could not read it (private, removed or blocked)"))
                    continue
                say(f"  link: {info['title']} ({hms(info['dur'])})")
                (examples if is_example else sources).append(
                    {"url": url, "rel": info["title"], "dur": info["dur"]})
        elif ext in TEXT_EXT:
            notes.append({"type": "text", "text": f"--- NOTE: {rel} ---\n"
                          + p.read_text(encoding="utf-8", errors="replace")})
        elif ext in VIDEO_MIME:
            dur = probe_duration(p)
            if not dur:
                problems.append((rel, "FFprobe could not read it (damaged or not a video)"))
            else:
                (examples if is_example else sources).append({"path": p, "rel": rel, "dur": dur})
        elif ext in OTHER_VIDEO_EXT:
            problems.append((rel, f"{ext} is not a Gemini video format; convert to .mp4"))
        elif ext in IMAGE_MIME or ext in DOC_MIME:
            notes.append(("upload", p, rel, ext))
        else:
            problems.append((rel, "unsupported file type"))

    say(f"  {len(sources)} source video(s), {len(examples)} labeled example(s), "
        f"{len(notes)} note file(s)")
    if not sources:
        for rel, why in problems:
            say(f"  could not use {rel}: {why}")
        fail("No usable source videos found.")

    # Upload in parallel; small notes first.
    note_parts = []
    for n in notes:
        if isinstance(n, tuple):
            _, p, rel, ext = n
            kind = "document" if ext in DOC_MIME else "image"
            try:
                f, part = file_part(gem, p, kind, DOC_MIME.get(ext) or IMAGE_MIME[ext])
                uploaded.append(f)
                note_parts += [{"type": "text", "text": f"--- NOTE: {rel} ---"}, part]
            except Exception as e:
                problems.append((rel, f"upload failed: {e}"))
        else:
            note_parts.append(n)

    videos = [v for v in examples + sources if "path" in v]
    if videos:
        total_mb = sum(v["path"].stat().st_size for v in videos) / 1e6
        say(f"  Uploading {len(videos)} video(s), {total_mb:,.0f} MB total...")

    def up(v):
        try:
            v["file"] = upload_source(gem, v["path"], VIDEO_MIME[v["path"].suffix.lower()])
            uploaded.append(v["file"])
            say(f"  uploaded {v['rel']} ({hms(v['dur'])}) ({elapsed(t0)})")
        except Exception as e:
            v["error"] = str(e)
            say(f"  FAILED {v['rel']}: {e}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(up, videos))
    for v in videos:
        if "error" in v:
            problems.append((v["rel"], f"upload failed: {v['error']}"))
    examples = [v for v in examples if "error" not in v]
    sources = [v for v in sources if "error" not in v]
    if not sources:
        fail("No source video could be uploaded.")

    # Group sources into requests that fit the model's limits.
    example_secs = sum(e["dur"] for e in examples)
    batches, cur, cur_secs = [], [], example_secs
    for v in sources:
        static = v["dur"] + example_secs <= MAX_STATIC_SECONDS_PER_REQUEST
        cost = v["dur"] if static else 0
        if cur and (len(cur) + len(examples) >= MAX_VIDEOS_PER_REQUEST
                    or cur_secs + cost > MAX_STATIC_SECONDS_PER_REQUEST):
            batches.append(cur)
            cur, cur_secs = [], example_secs
        v["processing"] = "static" if static else "agentic"
        cur.append(v)
        cur_secs += cost
    batches.append(cur)

    rules_text = json.dumps(rules, indent=1)
    picks, analyzed = [], []
    for b, batch in enumerate(batches, 1):
        label = f"Gemini is watching batch {b}/{len(batches)}" if len(batches) > 1 else "Gemini is watching the footage"
        parts = [{"type": "text", "text": "CAMPAIGN RULES (already extracted):\n" + rules_text}] + note_parts
        for i, e in enumerate(examples, 1):
            parts += [{"type": "text", "text": f"LABELED EXAMPLE {i}: {e['rel']} (guidance only, never pick from it)"},
                      video_part(e, "static")]
        for n, v in enumerate(batch, 1):
            parts += [{"type": "text", "text": f"VIDEO {n}: {v['rel']} (length {hms(v['dur'])})"},
                      video_part(v, v["processing"])]
        prompt = (SCENE_PROMPT if scene_search else PICK_PROMPT).format(n=len(batch), k=want)
        if scene_search:
            from gemini_watch import used_moments_note
            prompt += used_moments_note(campaign.name)
        if focus:
            prompt += f"\nFOCUS: only return moments that are {focus}."
        if avoid:
            prompt += "\nAlready picked, so do NOT return these or anything overlapping them:\n" + "\n".join(
                f"- {a['file']} {hms(a['start'])}-{hms(a['end'])}" for a in avoid)
        parts.append({"type": "text", "text": prompt})
        schema = json.loads(json.dumps(PICKS_SCHEMA))
        schema["properties"]["picks"]["maxItems"] = want
        try:
            result = ask(gem, parts, schema, label, t0)
        except Exception as e:
            for v in batch:
                problems.append((v["rel"], f"Gemini analysis failed: {e}"))
            continue
        bad = {u["video_number"]: u["reason"] for u in result.get("unusable_videos", [])}
        for n, v in enumerate(batch, 1):
            if n in bad:
                problems.append((v["rel"], f"Gemini could not use it: {bad[n]}"))
            else:
                analyzed.append(v)
        for p in result["picks"]:
            if 1 <= p["video_number"] <= len(batch):
                picks.append(check_pick(p, batch[p["video_number"] - 1], rules))

    say("\nAnalyzed:")
    for v in analyzed:
        say(f"  - {v['rel']} ({hms(v['dur'])})")
    if problems:
        say("Could not process:")
        for rel, why in problems:
            say(f"  - {rel}: {why}")

    picks = [p for p in picks if p]
    picks.sort(key=lambda p: p["score"], reverse=True)
    taken = [(a["file"], a["start"], a["end"]) for a in avoid]
    picks = [p for p in picks if not any(f == p["file"] and p["start"] < e and s < p["end"] for f, s, e in taken)]
    if scene_search and picks:
        return review_scenes(gem, picks, sources, rules_text, t0)[:want]
    return picks[:want]


def review_scenes(gem, picks, sources, rules_text, t0):
    """Review proposed cuts from source video without the discovery model's pitch or scores."""
    source_by_name = {str(v["rel"]): v for v in sources}
    schema = {"type": "object", "properties": {
        "approved": {"type": "array", "items": {"type": "integer"}},
        "rejected": {"type": "array", "items": {"type": "object", "properties": {
            "number": {"type": "integer"}, "reason": {"type": "string"}
        }, "required": ["number", "reason"]}}
    }, "required": ["approved", "rejected"]}
    approved = []
    # Respect the API video limit while keeping the original footage references.
    for offset in range(0, len(picks), MAX_VIDEOS_PER_REQUEST):
        batch = picks[offset:offset + MAX_VIDEOS_PER_REQUEST]
        parts = [{"type": "text", "text": "Campaign rules:\n" + rules_text}]
        for number, pick in enumerate(batch, 1):
            parts += [{"type": "text", "text": f"PROPOSED CUT {number} (video below is only this cut)"},
                      video_part(source_by_name[pick["file"]], {
                          "type": "static", "start_offset": f"{pick['start']:g}s",
                          "end_offset": f"{pick['end']:g}s", "fps": 3})]
        parts.append({"type": "text", "text": (
            "Review these proposed Shorts as a viewer who has never seen the show. "
            "Approve a cut only if its opening creates immediate curiosity, its stakes can be understood, "
            "and a concrete reveal, reversal or outcome actually lands before the end. "
            "Exposition, a question whose answer is missing, general tension, and a character simply stating why "
            "they are there are not payoffs. An action clip must show both the event and a readable consequence. "
            "Reject major spoilers and do not invent dialogue or context. Rank approved cut numbers best first. "
            "Reject uncertain cuts and give each rejection a specific reason. Return an empty approved list if needed."
        )})
        verdict = ask(gem, parts, schema, "Gemini is reviewing the proposed cuts", t0)
        chosen = dict.fromkeys(i for i in verdict["approved"] if 1 <= i <= len(batch))
        for rejection in verdict["rejected"]:
            say(f"  Scene review rejected cut {offset + rejection['number']}: {rejection['reason']}")
        approved.extend(batch[i - 1] for i in chosen)
    return approved


PICK_PROMPT = """You are finding short-form clips for this Whop clipping campaign.
Watch and listen to all {n} numbered VIDEO(s). Find the best moments across all of them.
The moment is most of the clip: a weak moment can't be saved by editing. Be strict.
Every pick must:
- obey every campaign rule above (allowed footage, required people/topics, nothing prohibited, clip length),
- hit one clear feeling in the first 2 seconds (shock, laugh, anger, awe, suspense, cringe, excitement) that a stranger who never saw the creator feels too; name it in "emotion",
- open on the peak or a strong line or action in the first 1-2 seconds, with only the setup needed to understand it (no slow build-up, no mid-sentence start),
- from 3 seconds to the end, be worth the viewer's time: a story that builds, new info, a lesson, a laugh or a twist, something new every 2-3 seconds and a promise that pays off (no filler, no rambling),
- make sense on its own without the rest of the video,
- end on a clear payoff (punchline, reveal, result, strong statement, big reaction), not mid-thought.
Good signs: loud reactions from the creator, the other person or chat, a line people would quote.
Prefer strong moments other clippers are likely to miss (deep in a long video, not only the one famous moment everyone clips), but never a weaker moment just because it is less known.
Skip: calm talk with no feeling, inside jokes only fans get, payoffs that need other scenes.
Score honestly: 8-10 = would stop a stranger's scroll and hold them; 7 = solid; below 7 = don't return it.
Use the notes and labeled examples as guidance on style and what wins.
Return up to {k} picks, best first, each from any VIDEO. Return fewer, or zero, if fewer moments truly fit.
Timestamps are HH:MM:SS measured from the very start of that original video file.
List any VIDEO you could not watch or hear in unusable_videos."""

SCENE_PROMPT = """Watch and listen to all {n} approved numbered videos and compare them before selecting.
Obey the campaign rules, especially spoiler limits. Find at most {k} standalone scenes, best first.
Search for an explicit conflict or choice, a funny reversal, an unexpected reveal, a vulnerable admission
that gets a meaningful response, or an action with an observable consequence. Consider quiet exchanges too.
When campaign history mentions a used moment, exclude that specific beat and overlaps with it.
A different, self-contained event from the same source scene can qualify. Do not exclude whole files on that basis.
First locate what changes, then find the shortest continuous cut that includes its cause and consequence.
Prefer 11–21 seconds when the complete scene fits. Preserve real dialogue and reactions in source order.
The opening must give a new viewer a concrete reason to watch within two seconds.
The ending must deliver a specific outcome or a clear reversal, even if the wider conflict remains unresolved.
Reject generic exposition, unexplained lore, dialogue that only sounds dramatic, screaming or flashy action alone,
and scenes that need a misleading hook or a missing scene. If no candidate qualifies, return an empty list.
In opening and payoff, give the timestamp and exact audible words or observable action. In why_it_fits,
explain what changed for the character and why a viewer who never saw the show can follow it.
Score editorial strength against the other videos. Do not fill the quota or return alternate cuts of the same event.
Use HH:MM:SS measured from the original video file. Use unusable_videos only for media you cannot
watch or hear, never for footage that you watched and found unsuitable."""


def check_pick(p, video, rules):
    try:
        start, end = parse_time(p["start"]), parse_time(p["end"])
    except ValueError:
        say(f"  dropped a pick with unreadable timestamps: {p['start']} - {p['end']}")
        return None
    if not (0 <= start < end <= video["dur"] + 1):
        say(f"  dropped a pick outside the video length: {video['rel']} {p['start']} - {p['end']}")
        return None
    if p["score"] < 7:
        say(f"  dropped a weak pick (score {p['score']}/10): {video['rel']} {p['start']}")
        return None
    lo, hi = rules["clip_min_seconds"], rules["clip_max_seconds"]
    length = end - start
    if (lo and length < lo - 1) or (hi and length > hi + 1):
        say(f"  dropped a {length:.0f}s pick that breaks the clip length rule: {video['rel']} {hms(start)}")
        return None
    return {"source": video.get("url") or str(video["path"]), "file": str(video["rel"]), "start": start, "end": min(end, video["dur"]),
            "duration": video["dur"], "emotion": p.get("emotion", ""), "opening": p["opening"], "payoff": p["payoff"],
            "why_it_fits": p["why_it_fits"], "score": p["score"]}


# ---------- step 3/4: show picks and cut ----------

def show_picks(picks, first=1):
    for i, p in enumerate(picks, first):
        tag = "BEST PICK" if i == 1 else f"BACKUP {i - 1}"
        say(f"\n#{i} {tag}  (score {p['score']}/10)")
        say(f"  File:    {p['file']}")
        say(f"  Time:    {hms(p['start'])} - {hms(p['end'])}  ({p['end'] - p['start']:.0f}s)")
        if p.get("emotion"):
            say(f"  Feeling: {p['emotion']}")
        say(f"  Opening: {p['opening']}")
        say(f"  Payoff:  {p['payoff']}")
        if p.get("why_it_fits"):
            say(f"  Fits:    {p['why_it_fits']}")


def cut(campaign, pick, number, t0, open_it=True):
    is_link = pick["source"].startswith("http")
    if is_link:
        out = subprocess.run(["yt-dlp", "--no-playlist", "-g", "-f", "bv*[height<=2160]+ba/b[height<=2160]/b",  # best up to 4K: crop then scale down = sharper
                              pick["source"]], capture_output=True, text=True)
        inputs = out.stdout.split()
        if out.returncode or not inputs:
            fail("yt-dlp could not get the video: " + out.stderr.strip()[-300:])
        name = pick["file"]
    else:
        src = Path(pick["source"])
        if not src.is_file():
            fail(f"Source video is missing: {src}")
        inputs, name = [str(src)], src.stem
    previews = campaign / "previews"
    previews.mkdir(exist_ok=True)
    a = max(0.0, pick["start"] - PAD_SECONDS)
    b = min(pick["duration"], pick["end"] + PAD_SECONDS)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:60]
    out = previews / f"pick{number}_{stem}_{hms(pick['start']).replace(':', '')}-{hms(pick['end']).replace(':', '')}.mp4"

    say(f"\n[4/4] Cutting pick #{number} ({hms(a)} - {hms(b)}, 3s padding)")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for i in inputs:  # a link gives separate video and audio streams
        cmd += ["-ss", f"{a:.3f}", "-i", i]
    audio = "1:a:0" if len(inputs) > 1 else "0:a:0?"  # first track only: iPhone .MOV adds an undecodable spatial track
    cmd += ["-t", f"{b - a:.3f}", "-map", "0:v:0", "-map", audio, "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
           "-progress", "pipe:1", "-nostats", str(out)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    last = -1
    for line in proc.stdout:
        if line.startswith("out_time_us=") and line.strip()[12:].isdigit():
            pct = min(100, int(int(line.strip()[12:]) / 1e6 / (b - a) * 100))
            if pct // 10 != last // 10:
                say(f"  {pct}%")
                last = pct
    if proc.wait() != 0:
        fail("FFmpeg failed: " + proc.stderr.read().strip()[-500:])

    say(f"\nRough cut saved: {out}")
    if open_it:
        os.startfile(out)
        say("Opened in your default player.")
    say(f"Time to first playable preview: {elapsed(t0)}")
    return out


def load_shortlist(campaign):
    path = campaign / "previews" / "shortlist.json"
    if not path.is_file():
        fail(f'No saved shortlist for {campaign.name}. Run: python find_moments.py "{campaign.name}"')
    return json.loads(path.read_text(encoding="utf-8"))


def prep_in_background(campaign, numbers):
    """Whisper + voice cleaning for the picks while the owner chooses, so the build starts warm (prep_clips.py)."""
    import prep_clips
    prep_clips.start(campaign, list(numbers))
    say("  Getting the picks ready in the background (Whisper + voice cleaning, low priority)")


def captions(campaign, t0):
    """Talking videos: the active agent finds moments in what is said; hosted video analysis is a separate optional path:
    each YouTube link's own captions as timed lines in previews/captions/<title>.md, in seconds. No Gemini call."""
    links = re.findall(r"https?://\S+", (campaign / "resource-materials" / LINKS_FILE).read_text(encoding="utf-8"))
    out_dir = campaign / "previews" / "captions"
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = [f for f in (caption_file(url, out_dir) for url in links) if f]
    say(f"  Done in {elapsed(t0)}. Review the captions with your active agent and add picks with --add.")
    return saved


def caption_file(url, out_dir):
    """One YouTube link's own captions as timed lines in out_dir/<title>.md (None when it has none)."""
    import tempfile
    info = link_info(url) or fail(f"yt-dlp could not read {url}")
    with tempfile.TemporaryDirectory() as tmp:
        for attempt in range(3):  # YouTube sometimes refuses a caption download for a moment: try again
            subprocess.run(["yt-dlp", "--no-playlist", "--skip-download", "--write-subs", "--write-auto-subs",
                            "--sub-langs", "en-orig,en", "--sub-format", "json3", "-o", str(Path(tmp) / "subs"), url],
                           capture_output=True, text=True)
            files = sorted(Path(tmp).glob("subs*.json3"), key=lambda f: ("orig" not in f.name, len(f.name)))
            if files:
                break
            time.sleep(5 + 5 * attempt)
        if not files:
            say(f"  No captions for {info['title']}: use Gemini for this one (python find_moments.py ...)")
            return None
        events = json.loads(files[0].read_text(encoding="utf-8")).get("events", [])
    lines = []
    for e in events:
        text = " ".join("".join(sg.get("utf8", "") for sg in e.get("segs") or []).split())
        if text:
            lines.append(f"{e['tStartMs'] / 1000:7.1f}  {text}")
    f = out_dir / f"{re.sub(r'[^0-9A-Za-z -]', '', info['title'])[:80].strip()}.md"
    head = [f"# {info['title']}", url, f"Length {info['dur']:.0f} s. Times in seconds.", ""]
    f.write_text("\n".join(head + lines), encoding="utf-8")
    say(f"  {info['title']}: {len(lines)} caption lines -> {f}")
    return f


FEELINGS = ("shock", "laugh", "anger", "awe", "suspense", "cringe", "excitement")


def add_pick(campaign, url, start, end, feeling, score, stop, value, t0):
    """A moment selected by the active agent from captions, added to the shortlist and cut (the same as hosted-model picks).
    Same bar as Gemini's: one clear feeling, what stops the scroll in the first 2 s, what is worth watching from 3 s
    to the end (incl. the payoff), score 7+ (owner 2026-11-18)."""
    if feeling.split()[0].lower().strip(",:") not in FEELINGS:
        fail(f'Feeling "{feeling}" must start with one of: {", ".join(FEELINGS)}')
    if not stop.strip() or not value.strip():
        fail("Say what stops the scroll in the first 2 s and what is worth watching from 3 s to the end.")
    score = int(score)
    if score < 7:
        say(f"  dropped a weak pick (score {score}/10): {start}-{end} {feeling}")
        return None
    if url.startswith("http"):
        info = link_info(url) or fail(f"yt-dlp could not read {url}")
    else:  # a local file in resource-materials
        src = Path(url).resolve()
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                             capture_output=True, text=True).stdout.strip() or fail(f"ffprobe could not read {src}")
        url, info = str(src), {"dur": float(dur), "title": src.name}
    path = campaign / "previews" / "shortlist.json"
    data = load_shortlist(campaign) if path.is_file() else {"model": "active-agent", "rules": "", "picks": []}
    data["picks"].append({"source": url, "file": info["title"], "start": float(start), "end": float(end),
                          "duration": info["dur"], "emotion": feeling, "opening": stop, "payoff": value,
                          "why_it_fits": "", "score": score,
                          "found_by": "active-agent"})
    data["created"] = time.strftime("%Y-%m-%d %H:%M")
    (campaign / "previews").mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    n = len(data["picks"])
    show_picks([data["picks"][-1]], first=n)
    cut(campaign, data["picks"][-1], n, t0, open_it=False)
    return n


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Find a clip moment for a Whop campaign.")
    ap.add_argument("campaign")
    ap.add_argument("--pick", type=int, help="cut this pick number from the saved shortlist")
    ap.add_argument("--list", action="store_true", help="show the saved shortlist")
    ap.add_argument("--more", type=int, help="find this many extra moments and add them to the shortlist")
    ap.add_argument("--focus", help='kind of moment to look for, e.g. "funny and entertaining"')
    ap.add_argument("--only", nargs="+", help="scan only videos matching one of these relative path fragments")
    ap.add_argument("--source-dir", help="scan a specific directory inside resource-materials")
    ap.add_argument("--scene-search", action="store_true", help="look for self-contained scripted scenes")
    ap.add_argument("--scan-only", type=Path, metavar="JSON", help="save candidates without cutting or opening footage")
    ap.add_argument("--limit", type=int, default=3, help="maximum number of candidates for a fresh scan")
    ap.add_argument("--no-open", action="store_true", help="(default now) save the rough cut without opening it")
    ap.add_argument("--open", action="store_true", help="open the rough cut (previews stay closed by default)")
    ap.add_argument("--captions", action="store_true",
                    help="talking videos: save each link's YouTube captions for active-agent review (no hosted model)")
    ap.add_argument("--add", nargs=7, metavar=("URL", "START_S", "END_S", "FEELING", "SCORE", "STOP_0_2S", "VALUE_3S_TO_END"),
                    action="append",
                    help="add a moment selected by the active agent (seconds); score under 7 is refused; repeat for more; "
                         "then prepares them in the background")
    args = ap.parse_args()
    if args.limit < 1:
        ap.error("--limit must be positive")
    if args.scan_only and (args.pick or args.more or args.list or args.open or args.add or args.captions):
        ap.error("--scan-only is for a fresh scan")
    t0 = time.time()
    campaign = find_campaign(args.campaign)
    say(f"Campaign: {campaign.name}   Model: {MODEL}")
    if args.captions:
        captions(campaign, t0)
        return
    if args.add:
        numbers = [n for n in (add_pick(campaign, *a, t0) for a in args.add) if n]
        if numbers:
            prep_in_background(campaign, numbers)
        return

    if (args.list or args.pick) and not args.more:
        picks = load_shortlist(campaign)["picks"]
        show_picks(picks)
        if args.pick:
            if not 1 <= args.pick <= len(picks):
                fail(f"Pick {args.pick} does not exist. Shortlist has {len(picks)} pick(s).")
            cut(campaign, picks[args.pick - 1], args.pick, t0, args.open)
        return

    old = load_shortlist(campaign) if args.more else {}
    gem, uploaded = client(enabled=True), []
    try:
        rules = old.get("rules") or read_rules(gem, campaign, t0, uploaded)
        picks = scan_footage(gem, campaign, rules, t0, uploaded,
                             want=args.more or args.limit, avoid=old.get("picks", []), focus=args.focus,
                             only=args.only, scene_search=args.scene_search, source_dir=args.source_dir)
    finally:
        for f in uploaded:
            if f.name in kept_uploads:
                continue
            try:
                gem.files.delete(name=f.name)
            except Exception:
                pass

    if args.scan_only:
        args.scan_only.parent.mkdir(parents=True, exist_ok=True)
        args.scan_only.write_text(json.dumps({"model": MODEL, "scene_search": args.scene_search,
                                             "rules": rules, "picks": picks}, indent=2), encoding="utf-8")
        show_picks(picks)
        say(f"Saved {len(picks)} candidate(s) to {args.scan_only}")
        return

    if args.more:
        start = len(old["picks"]) + 1
        say(f"\n[3/4] {len(picks)} new moment(s)")
        if not picks:
            say("  No more moments in this footage fit the campaign.")
            return
        old["picks"] += picks
        (campaign / "previews" / "shortlist.json").write_text(json.dumps(old, indent=2), encoding="utf-8")
        for n, p in enumerate(picks, start):
            show_picks([p], first=n)
            cut(campaign, p, n, t0, open_it=False)
        prep_in_background(campaign, range(start, start + len(picks)))
        return

    say("\n[3/4] Shortlist")
    if not picks:
        say("  Zero picks: no moment in the supplied footage fits this campaign.")
        say(f"  Total time: {elapsed(t0)}")
        return
    show_picks(picks)
    (campaign / "previews").mkdir(exist_ok=True)
    (campaign / "previews" / "shortlist.json").write_text(
        json.dumps({"model": MODEL, "created": time.strftime("%Y-%m-%d %H:%M"), "rules": rules, "picks": picks}, indent=2),
        encoding="utf-8")
    cut(campaign, picks[0], 1, t0, args.open)
    prep_in_background(campaign, range(1, len(picks) + 1))
    if len(picks) > 1:
        say(f'Want a backup instead? Run: python find_moments.py "{campaign.name}" --pick 2')


if __name__ == "__main__":
    main()
