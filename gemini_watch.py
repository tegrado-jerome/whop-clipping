"""Find viral-moment candidates by letting Gemini 3.5 Flash Lite WATCH + LISTEN to a video.

Owner's own free-tier key (secrets/gemini_key.txt). Free limit: 500 requests/day, 15/min.
Sonnet stays the judge: this only lists candidates; topic_scan / Sonnet picks the final 3.

  python gemini_watch.py <video> [--start S] [--end E] [--chunk 480] [--ask "extra focus"]

Long videos are cut into chunks (default 35 min = 1 request for most episodes), shrunk to 360p, sent one by one
(spaced out, daily counter in secrets/gemini_usage.json, stops at 450/day).
Prints JSON lines: video time in seconds, quote, famous name, why.
"""
import argparse, base64, json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
KEY = os.path.join(ROOT, "secrets", "gemini_key.txt")
USAGE = os.path.join(ROOT, "secrets", "gemini_usage.json")
MODEL = os.environ.get("GEMINI_WATCH_MODEL", "gemini-3.5-flash-lite")
DAILY_STOP = 450
PROMPT = (
    "You watch and listen to this video chunk (a piece of a longer video). "
    "Find up to 4 moments for a 11-21 s vertical Short, using this method: TOPIC FIRST = the public's question "
    "about a famous name, brand or show said in the video (not just a funny anecdote, never a name glued onto a general point). "
    "Shapes: Question then Answer; mini story (who, rise, peak, twist); Then, Now, Prediction. "
    "Line 1 must say the famous name plus an action or the question out loud, with no setup needed. "
    "The answer or twist comes last and is said once; the proof line stays. Max 2 speakers, about 65 words or less, "
    "real words in real order. Anyone must get it (any gender, non-fans), no inside lore. "
    "Skip small talk, setup-only parts, sponsor reads. Use what you SEE (b-roll chances, reactions, on-screen text) and what you HEAR. {ask} "
    "Reply ONLY with JSON: a list of objects with keys start and end (MM:SS counted from the START OF THIS CHUNK), "
    "quote (exact words said, max 25 words), famous (the name/brand), question (the public's question in one line), "
    "shape (QA, story or then-now), why (one short line), score (1-10)."
)


def pacific_day():
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def bump_usage(n=1):
    from pathlib import Path
    from tools_lock import atomic_write, exclusive
    path = Path(USAGE)
    with exclusive(Path(ROOT) / ".cache" / "gemini-usage.lock", wait=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        u = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if u.get("day") != pacific_day():
            u = {"day": pacific_day(), "n": 0}
        if u["n"] + n > DAILY_STOP:
            sys.exit(f"STOP: {u['n']} Gemini requests used today (limit 500, stop at {DAILY_STOP}). Try tomorrow.")
        u["n"] += n
        atomic_write(path, json.dumps(u))
        return u["n"]


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout.strip()
    return float(out)


def cut(path, start, length, out):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-t", str(length), "-i", path,
                    "-vf", "scale=-2:360,fps=1", "-c:v", "libx264", "-crf", "30", "-preset", "veryfast",
                    "-c:a", "aac", "-b:a", "32k", "-ac", "1", out], check=True)


def call(parts):
    """ONE Gemini request (callers count it with bump_usage()); returns the parsed JSON or {"error": ...}."""
    from pathlib import Path
    key = (Path(KEY).read_text(encoding="utf-8").strip() if Path(KEY).is_file() else "") or os.getenv("GEMINI_API_KEY", "")
    if not key:
        sys.exit("STOP: configure Gemini before scanning.")
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "mediaResolution": "MEDIA_RESOLUTION_LOW"},
    }
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
        json.dumps(body).encode(), {"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        r = json.load(urllib.request.urlopen(req, timeout=300))
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} {e.read().decode()[:200]}"}
    print("prompt_tokens", r.get("usageMetadata", {}).get("promptTokenCount"), file=sys.stderr)
    try:
        return json.loads(r["candidates"][0]["content"]["parts"][0]["text"])
    except Exception:
        return {"error": "bad reply"}


def ask(chunk_path, off, extra):
    data = base64.b64encode(open(chunk_path, "rb").read()).decode()
    return call([{"inline_data": {"mime_type": "video/mp4", "data": data}},
                 {"text": PROMPT.format(off=int(off), ask=extra)}])


_WHISPER = None


def transcript(chunk_path):
    """Local Whisper words with times for this chunk (no key, no VPN)."""
    global _WHISPER
    import numpy as np
    from faster_whisper import WhisperModel
    if _WHISPER is None:
        _WHISPER = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=4)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", chunk_path, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    segs, _ = _WHISPER.transcribe(np.frombuffer(raw, np.float32), language="en", word_timestamps=True)
    words = []
    for sg in segs:
        for w in sg.words or []:
            t = "".join(c for c in w.word.lower() if c.isalnum() or c == "'")
            if t:
                words.append((t, w.start, w.end))
    return words


def mmss(x):
    try:
        parts = [float(p) for p in str(x).split(":")]
    except ValueError:
        return None
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def verify(moments, words, off):
    """Find each Gemini quote in the Whisper words; keep only real matches, with real times."""
    import difflib
    out = []
    texts = [w[0] for w in words]
    for m in moments if isinstance(moments, list) else []:
        q = [("".join(c for c in x.lower() if c.isalnum() or c == "'")) for x in str(m.get("quote", "")).split()]
        q = [x for x in q if x]
        if len(q) < 3 or len(texts) < len(q):
            m["verified"] = False
            out.append(m)
            continue
        qs = " ".join(q)
        best, bi = 0.0, 0
        n = len(q)
        claimed_start = mmss(m.get("start"))
        claimed_end = mmss(m.get("end"))
        for i in range(0, len(texts) - n + 1):
            if claimed_start is not None and words[i][1] < claimed_start - 20:
                continue
            if claimed_end is not None and words[i + n - 1][2] > claimed_end + 20:
                break
            r = difflib.SequenceMatcher(None, qs, " ".join(texts[i:i + n])).ratio()
            if r > best:
                best, bi = r, i
        m["verified"] = best >= 0.7
        m["match"] = round(best, 2)
        if m["verified"]:
            m["real_start_s"] = round(off + words[bi][1], 1)
            m["real_end_s"] = round(off + words[min(bi + n, len(words)) - 1][2], 1)
            m["real_words"] = " ".join(texts[bi:bi + n])
        out.append(m)
    return out


def main():
    a = argparse.ArgumentParser()
    a.add_argument("video")
    a.add_argument("--start", type=float, default=0)
    a.add_argument("--end", type=float, default=0)
    a.add_argument("--chunk", type=float, default=2100)
    a.add_argument("--ask", default="")
    a.add_argument("--out", help="save verified moments and source metadata for topic_scan")
    a.add_argument("--source-url", help="source link for the downloaded video")
    a = a.parse_args()
    end = a.end or duration(a.video)
    t = a.start
    moments, requests = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        while t < end:
            length = min(a.chunk, end - t)
            out = os.path.join(tmp, "c.mp4")
            cut(a.video, t, length, out)
            while os.path.getsize(out) > 14_000_000 and length > 120:
                length /= 2
                cut(a.video, t, length, out)
            n = bump_usage()
            requests += 1
            res = ask(out, t, a.ask)
            if not isinstance(res, list):
                sys.exit(f"STOP: Gemini scan failed at {t:.0f}s: {res}")
            res = verify(res, transcript(out), t)
            moments.extend(m for m in res if m["verified"])
            print(json.dumps({"chunk_start": t, "requests_today": n, "moments": res}, ensure_ascii=False), flush=True)
            t += length
            if t < end:
                time.sleep(5 + (n % 4))
    if a.out:
        from pathlib import Path
        from tools_lock import atomic_write
        source = Path(a.video).resolve()
        stat = source.stat()
        atomic_write(Path(a.out), json.dumps({"source": str(source), "url": a.source_url,
                     "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                     "moments": moments, "requests": requests}, ensure_ascii=False))


if __name__ == "__main__":
    main()
