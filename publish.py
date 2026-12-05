"""Publish chosen clips to YouTube Shorts and/or Instagram Reels with the official APIs, then submit them.

Usage:
    python publish.py "<campaign>" --youtube <clip> [<clip> ...] --instagram <clip> [...] [--submit] [--dry-run]
        <clip> = an .mp4 path, or part of a file name in ~/Videos/whop-clipping/<campaign>/
    python publish.py "<campaign>" --youtube <clip> ... --schedule "2026-12-06 14:00" [--channel-confirmed] [--dry-run]
    python publish.py "<campaign>" --youtube <clip> ... --schedule-batch [--schedule "14:00"] [--dry-run]
    python publish.py auth youtube <account-name>     # one-time Google sign-in for a channel
    python publish.py auth instagram <account-name>   # one-time: paste an Instagram API access token
    python publish.py log [<campaign>]                # what was posted, scheduled and submitted

Before each upload it checks publish-log.jsonl and the account's own recent posts, and skips a clip whose
moment (same source and overlapping time, so re-exports count) or title/caption is already on that
destination. An upload that times out is checked on the platform before anything is retried.
Scheduled uploads (--schedule / --schedule-batch) space clips per channel rules (2 h gap, max 3/day
verified, max 2/day unverified, counting from live channel history + publish-log) and record the day's
channel plan once per batch. watchdog.py submits scheduled clips to Content Rewards when they flip live.
"""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import difflib
import hashlib
import http.server
import json
import re
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import find_moments as fm

ROOT = fm.ROOT
LOG = ROOT / "publish-log.jsonl"
PLANS_DIR = ROOT / "schedule-plans"
ACCOUNTS = ROOT / "accounts.json"
SECRETS = ROOT / "secrets"
YT_API = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
YT_SCOPE = "https://www.googleapis.com/auth/youtube"
IG_API = "https://graph.instagram.com/v24.0"
DESTS = {"youtube": "YouTube Shorts", "instagram": "Instagram Reels"}
YT_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|live/)([A-Za-z0-9_-]{11})")
MOMENT_TAG = re.compile(r"^clip ([\w.-]+) (\d+)-(\d+)$")
YT_DAILY_LIMIT_RE = re.compile(r"uploadLimitExceeded|daily upload limit|exceeded the number of videos", re.I)

MIN_GAP_HOURS = 2.0
MAX_DAILY_VERIFIED = 3
MAX_DAILY_UNVERIFIED = 2
DEFAULT_STAGGER_MIN = 5  # minimum gap across DIFFERENT channels so cr_submit never fires two clips in the same minute


class ApiError(RuntimeError):
    pass


class DailyLimitError(ApiError):
    """YouTube's own daily upload cap was hit for this channel: stop for the day, never retry."""
    pass


# ---------- config, log ----------

def config():
    if not ACCOUNTS.is_file():
        fm.fail(f"Missing {ACCOUNTS.name}.")
    return json.loads(ACCOUNTS.read_text(encoding="utf-8"))


def first_file(paths):
    for p in paths:
        p = (ROOT / p).resolve()
        if p.is_file():
            return p
    return None


def read_log():
    if not LOG.is_file():
        return []
    return [json.loads(line) for line in LOG.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_log(entry):
    entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def log_submission(campaign, link, result):
    write_log({"type": "submission", "campaign": campaign, "url": link, **result})


# ---------- http ----------

def http(method, url, token=None, body=None, data=None, form=None, headers=None, timeout=60, raw=False):
    hdrs = dict(headers or {})
    if token:
        hdrs.setdefault("Authorization", f"Bearer {token}")
    if body is not None:
        data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json; charset=UTF-8"
    elif form is not None:
        data, hdrs["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            return (r.status, dict(r.headers), payload) if raw else json.loads(payload or b"{}")
    except urllib.error.HTTPError as e:
        if raw:
            return e.code, dict(e.headers), e.read()
        raise ApiError(f"HTTP {e.code} {url.split('?')[0]}: {e.read()[:400].decode(errors='replace')}") from None


def is_timeout(e):
    return isinstance(e, (TimeoutError, socket.timeout)) or (
        isinstance(e, urllib.error.URLError) and isinstance(e.reason, (TimeoutError, socket.timeout, OSError)))


# ---------- clips and moments ----------

def resolve_clip(campaign, spec):
    p = Path(spec)
    if not p.is_absolute():
        p = campaign / spec if (campaign / spec).is_file() else Path.cwd() / spec
    if not p.is_file():
        import edit_from_reference
        folder = edit_from_reference.edits_dir(campaign)
        hits = [m for m in sorted(folder.glob("*.mp4")) if spec.lower() in m.name.lower()]
        if len(hits) != 1:
            fm.fail(f'"{spec}" matches {len(hits)} edits in {folder}. Use a full file name.')
        p = hits[0]
    p = p.resolve()
    side = p.with_suffix(".json")
    info = json.loads(side.read_text(encoding="utf-8")) if side.is_file() else {}
    moment = info.get("moment") or {"source": str(p), "start": 0, "end": fm.probe_duration(p) or 0}
    src = YT_ID.search(moment["source"])
    moment["source_id"] = src.group(1) if src else Path(moment["source"]).stem[:40]
    h = hashlib.sha1()
    with p.open("rb") as f:
        h.update(f.read(4 << 20))
    return {"path": p, "moment": moment, "sha1": h.hexdigest() + f"-{p.stat().st_size}",
            "title": info.get("title") or p.stem.replace("_", " ")[:90], "caption": info.get("caption") or ""}


def same_moment(a, b):
    if a.get("source_id") != b.get("source_id"):
        return False
    overlap = min(a["end"], b["end"]) - max(a["start"], b["start"])
    return overlap > 0.5 * min(a["end"] - a["start"], b["end"] - b["start"])


def similar(a, b):
    clean = lambda s: re.sub(r"#\w+|[^a-z0-9 ]", "", (s or "").lower()).split()
    a, b = " ".join(clean(a)), " ".join(clean(b))
    return len(a) > 12 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


def earlier_post(clip, dest, account, history):
    for e in read_log():
        if e.get("type") == "post" and e.get("dest") == dest and e.get("account") == account and e.get("url") and (
                e.get("sha1") == clip["sha1"] or same_moment(clip["moment"], e.get("moment", {}))):
            return e["url"], f"publish log {e['time']} ({Path(e['clip']).name})"
    for h in history:
        if h.get("moment") and same_moment(clip["moment"], h["moment"]):
            return h["url"], "account history (same source moment)"
        if similar(clip["title"], h.get("title")) or similar(clip["caption"], h.get("caption")):
            return h["url"], "account history (same title/caption)"
    return None


# ---------- YouTube ----------

def yt_token(account):
    cfg = config()
    path = first_file([f"{d}/{account}.json" for d in cfg["youtube_token_dirs"]])
    client = first_file(cfg["google_client"])
    if not path or not client:
        raise ApiError(f"no YouTube sign-in for '{account}': run  python publish.py auth youtube {account}")
    tok = json.loads(path.read_text(encoding="utf-8"))
    if tok.get("expires_at", 0) < time.time() + 60:
        c = json.loads(client.read_text(encoding="utf-8"))
        c = c.get("installed") or c.get("web") or c
        new = http("POST", c.get("token_uri", "https://oauth2.googleapis.com/token"), form={
            "refresh_token": tok["refresh_token"], "client_id": c["client_id"],
            "client_secret": c.get("client_secret", ""), "grant_type": "refresh_token"})
        tok.update(access_token=new["access_token"], expires_at=time.time() + int(new.get("expires_in", 3600)) - 60)
        if SECRETS in path.parents:  # never rewrite another project's token files
            path.write_text(json.dumps(tok, indent=2), encoding="utf-8")
    return tok["access_token"]


def yt_history(account, limit=50):
    t = yt_token(account)
    ch = http("GET", f"{YT_API}/channels?part=contentDetails&mine=true", t)
    uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = http("GET", f"{YT_API}/playlistItems?part=contentDetails&maxResults={limit}&playlistId={uploads}", t).get("items", [])
    ids = [i["contentDetails"]["videoId"] for i in items]
    out = []
    for k in range(0, len(ids), 50):
        res = http("GET", f"{YT_API}/videos?part=snippet,status&id={','.join(ids[k:k + 50])}", t)
        for v in res.get("items", []):
            moment = None
            for tag in v["snippet"].get("tags", []):
                m = MOMENT_TAG.match(tag)
                if m:
                    moment = {"source_id": m.group(1), "start": int(m.group(2)), "end": int(m.group(3))}
            st = v.get("status", {})
            out.append({"video_id": v["id"], "url": f"https://www.youtube.com/shorts/{v['id']}",
                        "title": v["snippet"]["title"], "caption": v["snippet"].get("description", ""),
                        "moment": moment, "privacy": st.get("privacyStatus", ""),
                        "upload_status": st.get("uploadStatus", ""),
                        "published_at": v["snippet"].get("publishedAt", ""),
                        "publish_at": st.get("publishAt", "")})
    return out


def yt_video_statuses(account, video_ids):
    """Fetch current status + snippet for up to N video IDs via the channel's existing OAuth token."""
    if not video_ids:
        return {}
    t = yt_token(account)
    out = {}
    for k in range(0, len(video_ids), 50):
        res = http("GET", f"{YT_API}/videos?part=snippet,status&id={','.join(video_ids[k:k + 50])}", t)
        for v in res.get("items", []):
            st = v.get("status", {})
            sn = v.get("snippet", {})
            out[v["id"]] = {
                "video_id": v["id"],
                "url": f"https://www.youtube.com/shorts/{v['id']}",
                "title": sn.get("title", ""),
                "privacy": st.get("privacyStatus", ""),
                "upload_status": st.get("uploadStatus", ""),
                "publish_at": st.get("publishAt", ""),
                "published_at": sn.get("publishedAt", ""),
                "rejection_reason": st.get("rejectionReason", ""),
                "failure_reason": st.get("failureReason", ""),
            }
    return out


def yt_upload(account, clip, campaign, publish_at_utc=None):
    t = yt_token(account)
    size = clip["path"].stat().st_size
    m = clip["moment"]
    title = clip["title"][:100].replace("<", "").replace(">", "")
    status_obj = {"privacyStatus": "private" if publish_at_utc else "public",
                  "selfDeclaredMadeForKids": False, "containsSyntheticMedia": False}
    if publish_at_utc:
        status_obj["publishAt"] = publish_at_utc
    body = {"snippet": {"title": title, "description": clip["caption"].replace("<", "").replace(">", ""),
                        "categoryId": "22", "defaultLanguage": "en", "defaultAudioLanguage": "en",
                        "tags": [campaign, f"clip {m['source_id']} {int(m['start'])}-{int(m['end'])}"]},
            "status": status_obj}
    status, hdrs, err_payload = http("POST", f"{YT_UPLOAD}?uploadType=resumable&part=snippet,status", t, body=body, raw=True,
                                     headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
    session = hdrs.get("Location") or hdrs.get("location")
    if status >= 300 or not session:
        msg = (err_payload or b"")[:400].decode(errors="replace")
        if YT_DAILY_LIMIT_RE.search(msg):
            raise DailyLimitError(f"YouTube daily upload limit reached for '{account}': {msg}")
        raise ApiError(f"YouTube refused the upload (HTTP {status}): {msg}")
    data = clip["path"].read_bytes()
    offset = 0
    for attempt in range(5):
        try:
            hdr = {"Content-Type": "video/mp4"}
            if offset:
                hdr["Content-Range"] = f"bytes {offset}-{size - 1}/{size}"
            st, _, payload = http("PUT", session, t, data=data[offset:], headers=hdr, timeout=900, raw=True)
            if st in (200, 201):
                return json.loads(payload)["id"]
            if st != 308 and st < 500:
                msg = (payload or b"")[:300].decode(errors="replace")
                if YT_DAILY_LIMIT_RE.search(msg):
                    raise DailyLimitError(f"YouTube daily upload limit reached for '{account}': {msg}")
                raise ApiError(f"YouTube upload failed: HTTP {st} {msg}")
        except Exception as e:
            if isinstance(e, DailyLimitError) or (not is_timeout(e) and not isinstance(e, ConnectionError)):
                raise
            fm.say(f"  upload timed out; asking YouTube how much arrived before retrying")
        # Did it go through? Ask the session before sending anything again.
        st, h, payload = http("PUT", session, t, data=b"", headers={"Content-Range": f"bytes */{size}"}, raw=True)
        if st in (200, 201):
            return json.loads(payload)["id"]
        rng = h.get("Range") or h.get("range")
        offset = int(rng.split("-")[1]) + 1 if rng else 0
        time.sleep(5 * (attempt + 1))
    raise ApiError("YouTube upload did not finish after 5 tries")


def yt_wait_live(account, video_id, minutes=10):
    t = yt_token(account)
    end = time.time() + minutes * 60
    while time.time() < end:
        v = http("GET", f"{YT_API}/videos?part=status&id={video_id}", t)["items"]
        s = v[0]["status"] if v else {}
        if s.get("uploadStatus") in ("rejected", "failed"):
            return False, f"YouTube {s['uploadStatus']}: {s.get('rejectionReason') or s.get('failureReason')}"
        if s.get("privacyStatus") != "public":
            return False, f"YouTube set it to {s.get('privacyStatus')} (an unverified API project uploads as private)"
        if s.get("uploadStatus") == "processed":
            return True, "public and processed"
        time.sleep(15)
    return False, "still processing after 10 min"


def yt_wait_scheduled(account, video_id, minutes=10):
    t = yt_token(account)
    end = time.time() + minutes * 60
    while time.time() < end:
        v = http("GET", f"{YT_API}/videos?part=status&id={video_id}", t)["items"]
        s = v[0]["status"] if v else {}
        if s.get("uploadStatus") in ("rejected", "failed"):
            return False, f"YouTube {s['uploadStatus']}: {s.get('rejectionReason') or s.get('failureReason')}"
        if s.get("uploadStatus") == "processed":
            pub = s.get("publishAt") or ""
            return True, f"scheduled ({s.get('privacyStatus')}, publishAt={pub or 'set'})"
        time.sleep(15)
    return False, "still processing after 10 min"


def yt_auth(account):
    client = first_file(config()["google_client"])
    if not client:
        fm.fail("No Google OAuth client file. See docs/agent-setup.md for one-time setup.")
    c = json.loads(client.read_text(encoding="utf-8"))
    c = c.get("installed") or c.get("web") or c
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state, got = secrets.token_urlsafe(16), {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.update(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Signed in. You can close this tab.")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.handle_request, daemon=True).start()
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": YT_SCOPE,
        "access_type": "offline", "prompt": "consent select_account", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    fm.say(f"Sign in with the Google account that owns the channel for '{account}':\n{url}")
    webbrowser.open(url)
    for _ in range(600):
        if got:
            break
        time.sleep(0.5)
    if got.get("state", [""])[0] != state or "code" not in got:
        fm.fail("Google sign-in did not finish.")
    tok = http("POST", c.get("token_uri", "https://oauth2.googleapis.com/token"), form={
        "code": got["code"][0], "client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
    me = http("GET", f"{YT_API}/channels?part=id,snippet&mine=true", tok["access_token"])["items"][0]
    (SECRETS / "youtube").mkdir(parents=True, exist_ok=True)
    (SECRETS / "youtube" / f"{account}.json").write_text(json.dumps({
        "refresh_token": tok["refresh_token"], "access_token": tok["access_token"],
        "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60,
        "channel_id": me["id"], "channel_title": me["snippet"]["title"]}, indent=2), encoding="utf-8")
    fm.say(f"Saved YouTube sign-in for '{account}': {me['snippet']['title']}")


# ---------- Instagram (Instagram API with Instagram Login) ----------

def ig_token(account):
    path = SECRETS / "instagram" / f"{account}.json"
    if not path.is_file():
        raise ApiError(f"no Instagram sign-in for '{account}': run  python publish.py auth instagram {account}")
    tok = json.loads(path.read_text(encoding="utf-8"))
    if tok["expires_at"] < time.time() + 7 * 86400:
        new = http("GET", f"https://graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token"
                          f"&access_token={tok['access_token']}")
        tok.update(access_token=new["access_token"], expires_at=time.time() + int(new.get("expires_in", 5184000)))
        path.write_text(json.dumps(tok, indent=2), encoding="utf-8")
    return tok["access_token"], tok["user_id"]


def ig_history(account, limit=50):
    t, uid = ig_token(account)
    res = http("GET", f"{IG_API}/{uid}/media?fields=id,caption,permalink,timestamp,media_type&limit={limit}", t)
    return [{"url": m.get("permalink"), "title": "", "caption": m.get("caption", ""), "moment": None}
            for m in res.get("data", [])]


def ig_upload(account, clip):
    t, uid = ig_token(account)
    c = http("POST", f"{IG_API}/{uid}/media", t, form={
        "media_type": "REELS", "upload_type": "resumable", "caption": clip["caption"], "share_to_feed": "true"})
    container, uri = c["id"], c["uri"]
    data = clip["path"].read_bytes()
    for attempt in range(3):
        try:
            http("POST", uri, data=data, timeout=900,
                 headers={"Authorization": f"OAuth {t}", "offset": "0", "file_size": str(len(data))})
            break
        except Exception as e:
            if not is_timeout(e) or attempt == 2:
                raise
            fm.say("  upload timed out; checking the container before retrying")
            if ig_status(t, container) in ("FINISHED", "IN_PROGRESS"):
                break
    for _ in range(80):
        st = ig_status(t, container)
        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            raise ApiError(f"Instagram could not process the video ({st})")
        time.sleep(8)
    try:
        media = http("POST", f"{IG_API}/{uid}/media_publish", t, form={"creation_id": container}, timeout=120)["id"]
    except Exception as e:
        if not is_timeout(e):
            raise
        fm.say("  publish timed out; checking whether it went live before retrying")
        if ig_status(t, container) != "PUBLISHED":
            media = http("POST", f"{IG_API}/{uid}/media_publish", t, form={"creation_id": container}, timeout=120)["id"]
        else:
            return next(h["url"] for h in ig_history(account, 10) if h["caption"] == clip["caption"])
    return http("GET", f"{IG_API}/{media}?fields=permalink", t)["permalink"]


def ig_status(t, container):
    return http("GET", f"{IG_API}/{container}?fields=status_code", t).get("status_code")


def ig_auth(account):
    fm.say("Paste the Instagram access token from your Meta app (Instagram API with Instagram Login > Generate token):")
    token = input("> ").strip()
    me = http("GET", f"{IG_API}/me?fields=user_id,username", token)
    (SECRETS / "instagram").mkdir(parents=True, exist_ok=True)
    (SECRETS / "instagram" / f"{account}.json").write_text(json.dumps({
        "access_token": token, "user_id": me["user_id"], "username": me["username"],
        "expires_at": time.time() + 55 * 86400}, indent=2), encoding="utf-8")
    fm.say(f"Saved Instagram sign-in for '{account}': @{me['username']}")


# ---------- campaign checks ----------

def rules_text(campaign):
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                     if p.suffix.lower() in fm.TEXT_EXT)


def draft_rule(text):
    lines = [ln.strip() for ln in text.splitlines() if re.search(r"\bdrafts?\b", ln, re.I)
             and re.search(r"approv|review|before (you )?post", ln, re.I)]
    return lines


def platform_allowed(text, dest):
    words = {"youtube": r"youtube( shorts)?", "instagram": r"instagram( reels)?"}[dest]
    return re.search(words, text, re.I) is not None


def required_tags(text):
    import edit_from_reference
    return edit_from_reference.required_hashtags(text)


# ---------- lane-aware scheduler ----------

def _local_tz():
    return datetime.now().astimezone().tzinfo


def parse_iso_dt(val):
    if not val:
        return None
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(_local_tz()) if dt.tzinfo else dt.replace(tzinfo=_local_tz())
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=_local_tz())
        except ValueError:
            continue
    return None


def parse_schedule_time(spec, now=None):
    """Parse ISO-8601, 'YYYY-MM-DD HH:MM', 'HH:MM', or 'now+2h' / '+30m' into a local timezone-aware datetime."""
    now = now or datetime.now().astimezone()
    if not spec:
        # default: 15 min from now, rounded up to next 5 min
        base = now + timedelta(minutes=15)
        rem = base.minute % 5
        if rem:
            base += timedelta(minutes=5 - rem)
        return base.replace(second=0, microsecond=0)
    s = spec.strip()
    m = re.fullmatch(r"(?:now)?\+(\d+(?:\.\d+)?)([hm])", s, re.I)
    if m:
        amt, unit = float(m.group(1)), m.group(2).lower()
        delta = timedelta(hours=amt) if unit == "h" else timedelta(minutes=amt)
        return (now + delta).replace(second=0, microsecond=0)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if dt <= now:
            dt += timedelta(days=1)
        return dt
    dt = parse_iso_dt(s)
    if dt:
        return dt
    fm.fail(f"Could not parse schedule time {spec!r}. Use 'YYYY-MM-DD HH:MM', 'HH:MM', 'now+2h', or ISO-8601.")


def to_yt_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def channel_daily_cap(account, cfg, unverified_accounts=None):
    """Return (cap, verified_bool, reason) for a YouTube channel."""
    unv = {a.lower() for a in (cfg.get("unverified_channels") or [])}
    unv |= {a.lower() for a in (unverified_accounts or [])}
    caps = {k.lower(): int(v) for k, v in (cfg.get("channel_caps") or {}).items()}
    low = account.lower()
    if low in unv:
        cap = min(caps.get(low, MAX_DAILY_UNVERIFIED), MAX_DAILY_UNVERIFIED)
        return cap, False, f"unverified channel cap ({cap}/day)"
    if low in caps:
        cap = min(caps[low], MAX_DAILY_VERIFIED)
        return cap, cap >= MAX_DAILY_VERIFIED, f"configured cap ({cap}/day)"
    return MAX_DAILY_VERIFIED, True, f"standard cap ({MAX_DAILY_VERIFIED}/day)"


def load_day_plan(day_str, plan_dir=None):
    p = (Path(plan_dir) if plan_dir else PLANS_DIR) / f"{day_str}.json"
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def channel_occupied_times(account, history, log_entries=None, plan_dir=None):
    """Collect all occupied timestamps for a channel from LIVE YouTube history + publish-log + recorded day plans.
    Returns (events_list, daily_limit_dates) where each event is {'dt': datetime, 'source': str, 'id': str}."""
    events = []
    seen_ids = set()

    def _add(dt, source, vid=""):
        if not dt:
            return
        if vid and vid in seen_ids:
            return
        # Dedupe if same timestamp within 60s from another source (e.g. publish-log + live history)
        for existing in events:
            if abs((existing["dt"] - dt).total_seconds()) < 60:
                if source == "live" and existing["source"] != "live":
                    existing["source"] = "live"
                return
        if vid:
            seen_ids.add(vid)
        events.append({"dt": dt, "source": source, "id": vid})

    # 1. Live channel data (primary source of truth per AGENTS.md 2026-12-04)
    for h in history or []:
        dt = parse_iso_dt(h.get("publish_at")) or parse_iso_dt(h.get("published_at"))
        _add(dt, "live", h.get("video_id") or "")

    # 2. publish-log.jsonl (catches just-scheduled or recently uploaded clips)
    daily_limit_dates = set()
    for e in (log_entries if log_entries is not None else read_log()):
        if (e.get("account") or "").lower() != account.lower():
            continue
        if e.get("type") == "daily_limit_hit" and e.get("date"):
            daily_limit_dates.add(e["date"])
        elif e.get("type") == "post" and e.get("status") in ("live", "uploaded", "scheduled"):
            dt = parse_iso_dt(e.get("publish_at")) or parse_iso_dt(e.get("time"))
            _add(dt, "log", e.get("video_id") or "")

    # 3. Any recorded day plans in plan_dir
    pdir = Path(plan_dir) if plan_dir else PLANS_DIR
    if pdir.is_dir():
        for pf in sorted(pdir.glob("????-??-??.json")):
            try:
                plan = json.loads(pf.read_text(encoding="utf-8"))
            except Exception:
                continue
            ch_info = (plan.get("channels") or {}).get(account)
            if not ch_info:
                continue
            for sl in ch_info.get("slots") or []:
                if sl.get("status") in ("planned", "scheduled", "live"):
                    dt = parse_iso_dt(sl.get("publish_at"))
                    _add(dt, "plan", sl.get("video_id") or "")

    events.sort(key=lambda x: x["dt"])
    return events, daily_limit_dates


def plan_schedule_slots(jobs, start_dt, history_by_account, cfg, unverified_accounts=None,
                        allow_next_day=False, now=None, log_entries=None, plan_dir=None,
                        stagger_min=DEFAULT_STAGGER_MIN):
    """Assign legal publish_at timestamps to jobs respecting:
    - 2 h minimum gap between any two posts on the same channel
    - stagger_min (default 5 min) minimum gap across DIFFERENT channels so CR submits stay human-paced
    - max 3/day per verified channel, max 2/day per unverified channel
    - YouTube's own daily upload limit (if hit today -> 0 remaining slots)
    - counts from live channel history + publish-log + recorded day plans.
    Returns list of slot dicts (each has 'ok', 'publish_at', 'publish_at_utc', 'reason', 'day_used', 'cap', 'live_count').
    """
    now = now or datetime.now().astimezone()
    min_start = max(start_dt, (now + timedelta(minutes=5)).replace(second=0, microsecond=0))
    gap = timedelta(hours=MIN_GAP_HOURS)
    stagger = timedelta(minutes=max(0, int(stagger_min or 0)))
    state = {}  # account -> (events, daily_limit_dates, cap, verified, cap_reason)
    global_slots = []  # all planned timestamps across channels for cross-channel staggering
    planned = []

    for job in jobs:
        account = job["account"]
        if account not in state:
            evs, lim_dates = channel_occupied_times(
                account, history_by_account.get(account, []), log_entries=log_entries, plan_dir=plan_dir)
            cap, verified, cap_reason = channel_daily_cap(account, cfg, unverified_accounts)
            state[account] = {"events": evs, "limit_dates": lim_dates, "cap": cap,
                              "verified": verified, "cap_reason": cap_reason}

        st = state[account]
        cap = st["cap"]
        candidate = min_start
        assigned = None
        fail_reason = None

        for _day_try in range(7 if allow_next_day else 1):
            day_date = candidate.date()
            day_str = day_date.isoformat()
            day_events = [e for e in st["events"] if e["dt"].date() == day_date]
            live_on_day = sum(1 for e in day_events if e["source"] == "live")

            if day_str in st["limit_dates"]:
                fail_reason = f"YouTube daily upload limit already hit on {day_str} for {account} (stop, never retry)"
            elif len(day_events) >= cap:
                fail_reason = (f"channel {account} full on {day_str}: {len(day_events)}/{cap} "
                               f"(live={live_on_day}, {st['cap_reason']})")
            else:
                # Advance candidate until >= 2 h from same-channel events AND >= stagger from other channels
                bumped = True
                while bumped:
                    bumped = False
                    for ev in st["events"]:
                        diff = (candidate - ev["dt"]).total_seconds()
                        if -MIN_GAP_HOURS * 3600 < diff < MIN_GAP_HOURS * 3600:
                            candidate = (ev["dt"] + gap).replace(second=0, microsecond=0)
                            bumped = True
                            break
                    if not bumped and stagger.total_seconds() > 0:
                        for gs in global_slots:
                            if abs((candidate - gs).total_seconds()) < stagger.total_seconds():
                                candidate = (gs + stagger).replace(second=0, microsecond=0)
                                bumped = True
                                break
                if candidate.date() == day_date:
                    assigned = candidate
                    st["events"].append({"dt": assigned, "source": "batch", "id": ""})
                    st["events"].sort(key=lambda x: x["dt"])
                    global_slots.append(assigned)
                    global_slots.sort()
                    break
                fail_reason = (f"2 h spacing pushed {account} past midnight of {day_str} "
                               f"({len(day_events)}/{cap} already used)")

            if allow_next_day:
                next_day = day_date + timedelta(days=1)
                candidate = candidate.replace(year=next_day.year, month=next_day.month, day=next_day.day,
                                              hour=start_dt.hour, minute=start_dt.minute, second=0, microsecond=0)
                fail_reason = None
            else:
                break

        day_str = (assigned or min_start).date().isoformat()
        day_events = [e for e in st["events"] if e["dt"].date().isoformat() == day_str]
        live_on_day = sum(1 for e in day_events if e["source"] == "live")
        planned.append({
            **job,
            "ok": assigned is not None,
            "publish_at": assigned.isoformat(timespec="seconds") if assigned else None,
            "publish_at_utc": to_yt_utc(assigned) if assigned else None,
            "day": day_str,
            "cap": cap,
            "verified": st["verified"],
            "cap_reason": st["cap_reason"],
            "live_count": live_on_day,
            "day_used": len(day_events),
            "reason": f"slot {len(day_events)}/{cap} ({st['cap_reason']})" if assigned else fail_reason,
        })
    return planned


def record_channel_plan(planned_slots, batch_confirmed=False, dry_run=False, plan_dir=None):
    """Record the day's channel plan once per batch into schedule-plans/YYYY-MM-DD.json."""
    by_day = {}
    for sl in planned_slots:
        by_day.setdefault(sl["day"], []).append(sl)
    written = []
    target_dir = Path(plan_dir) if plan_dir else PLANS_DIR
    for day_str, items in sorted(by_day.items()):
        existing = load_day_plan(day_str, plan_dir=target_dir) or {
            "date": day_str, "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "batch_confirmed": bool(batch_confirmed), "channels": {}}
        existing["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        existing["batch_confirmed"] = bool(existing.get("batch_confirmed") or batch_confirmed)
        for sl in items:
            ch = existing["channels"].setdefault(sl["account"], {
                "cap": sl["cap"], "verified": sl["verified"],
                "live_count_at_plan": sl["live_count"], "slots": []})
            ch["cap"] = sl["cap"]
            ch["verified"] = sl["verified"]
            ch["live_count_at_plan"] = sl["live_count"]
            ch["slots"].append({
                "campaign": sl["campaign"],
                "clip": str(sl["clip"]["path"]),
                "title": sl["clip"]["title"],
                "publish_at": sl["publish_at"],
                "publish_at_utc": sl["publish_at_utc"],
                "status": "planned" if sl["ok"] else "overflow",
                "reason": sl["reason"],
            })
        out_path = target_dir / f"{day_str}.json"
        if not dry_run or plan_dir is not None:
            target_dir.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
            written.append(out_path)
            if not dry_run:
                write_log({"type": "channel_plan", "date": day_str, "plan_file": str(out_path),
                           "count": sum(1 for s in items if s["ok"]), "batch_confirmed": bool(batch_confirmed)})
    return written


# ---------- main ----------

def publish(args):
    if args.no_submit and not args.dry_run:
        fm.fail("STOP: uploads require immediate Content Rewards submission.")
    campaign = fm.find_campaign(args.campaign)
    cfg = config()
    accounts = cfg.get("campaigns", {}).get(campaign.name.lower(), {})
    text = rules_text(campaign)
    tags = required_tags(text)
    jobs = [("youtube", c) for c in args.youtube or []] + [("instagram", c) for c in args.instagram or []]
    if not jobs:
        fm.fail("Name the clips: --youtube <clip> ... and/or --instagram <clip> ...")
    scheduling = bool(args.schedule or args.schedule_batch)
    if scheduling and args.instagram:
        fm.fail("Scheduled publishing (--schedule / --schedule-batch) is supported for YouTube only (Instagram API has no native publishAt).")
    if args.mock_history and not args.dry_run:
        fm.fail("--mock-history is only allowed with --dry-run.")
    fm.say(f"Campaign: {campaign.name}"
           f"{'   SCHEDULED' if scheduling else ''}"
           f"{'   DRY RUN: nothing is uploaded or submitted' if args.dry_run else ''}")

    drafts = draft_rule(text)
    if drafts:
        approved = {e["clip"] for e in read_log() if e.get("type") == "draft_approved"}
        fm.say("Draft approval rule:\n  " + "\n  ".join(drafts))
        missing = [c for _, c in jobs if str(resolve_clip(campaign, c)["path"]) not in approved]
        if missing:
            fm.fail("These clips need an approved draft before posting: " + ", ".join(missing)
                    + "\nSubmit the drafts on Content Rewards, then record approval with "
                      'python publish.py draft-approved "<campaign>" <clip>')

    mock_hist = json.loads(Path(args.mock_history).read_text(encoding="utf-8")) if args.mock_history else None
    history, results = {}, []
    prepared = []

    for dest, spec in jobs:
        clip = resolve_clip(campaign, spec)
        account = getattr(args, f"{dest}_account") or accounts.get(dest)
        name = clip["path"].name
        fm.say(f"\n{DESTS[dest]}: {name}")
        if not account:
            fm.fail(f"No {DESTS[dest]} account set for {campaign.name}. Add it to accounts.json "
                    f'("campaigns": {{"{campaign.name.lower()}": {{"{dest}": "<account>"}}}}) or pass --{dest}-account.')
        if not platform_allowed(text, dest):
            fm.say(f"  SKIP: the campaign rules do not list {DESTS[dest]}")
            continue
        missing = [t for t in tags if t.lower() not in clip["caption"].lower()]
        if missing:
            clip["caption"] = f"{clip['caption'].rstrip()} {' '.join(missing)}".strip()
        if account not in history:
            if mock_hist is not None:
                history[account] = mock_hist.get(account, [])
                fm.say(f"  loaded {len(history[account])} mock history item(s) for {account}")
            else:
                try:
                    history[account] = (yt_history if dest == "youtube" else ig_history)(account)
                    fm.say(f"  checked {len(history[account])} recent post(s) on {account}")
                except Exception as e:
                    history[account] = []
                    fm.say(f"  could not read {account}'s history: {e}")
                    if not args.dry_run:
                        fm.fail("Not posting without checking the account history. Fix the sign-in first.")
        dup = earlier_post(clip, dest, account, history[account])
        if dup:
            fm.say(f"  SKIP: already posted to {account}: {dup[0]}  ({dup[1]})")
            continue
        fm.say(f"  account: {account}\n  title:   {clip['title']}\n  caption: {clip['caption']}")
        import campaign as card_tool  # the pre-upload check: channel confirmed, no unsubmitted live, card, title tags, length, source, safe zone, VPN
        if not card_tool.check(campaign, clip["path"], clip["title"], clip["caption"], dest, args.vpn_on,
                               ocr=not (args.no_ocr and args.dry_run), channel=account, channel_confirmed=args.channel_confirmed):
            fm.say("  SKIP: the pre-upload check failed (see FAIL lines)")
            continue
        prepared.append({"campaign": campaign.name, "dest": dest, "account": account, "clip": clip, "name": name})

    if not prepared:
        fm.say("\nNo clips ready to publish.")
        return

    # Lane-aware scheduling pass
    slot_map = {}
    if scheduling:
        start_dt = parse_schedule_time(args.schedule)
        unv = set(args.unverified or [])
        planned = plan_schedule_slots(
            prepared, start_dt, history, cfg, unverified_accounts=unv,
            allow_next_day=args.allow_next_day,
            log_entries=[] if mock_hist is not None else None,
            plan_dir=args.plan_dir,
            stagger_min=args.stagger)
        fm.say("\n=== CHANNEL SCHEDULE PLAN ===")
        for idx, sl in enumerate(planned):
            slot_map[idx] = sl
            when = sl["publish_at"] or "OVERFLOW"
            tag = "OK" if sl["ok"] else "SKIP/FULL"
            fm.say(f"  [{tag:9}] {sl['account']:18} {when:25} {sl['name']}  ({sl['reason']}; live={sl['live_count']})")
        written = record_channel_plan(planned, batch_confirmed=args.channel_confirmed,
                                      dry_run=args.dry_run, plan_dir=args.plan_dir)
        for wp in written:
            fm.say(f"  recorded day plan: {wp}")
        if args.dry_run:
            fm.say("\nDRY RUN complete: no videos uploaded and nothing submitted.")
            return

    import campaign as card_tool
    capped_channels = set()
    for idx, item in enumerate(prepared):
        dest, account, clip, name = item["dest"], item["account"], item["clip"], item["name"]
        do_submit = not args.no_submit
        sl = slot_map.get(idx)
        if sl and not sl["ok"]:
            fm.say(f"\n  SKIP {name}: {sl['reason']}")
            continue
        if account in capped_channels:
            fm.say(f"\n  SKIP {name}: channel {account} already hit YouTube's daily upload limit today (stop, never retry)")
            continue
        if args.dry_run:
            fm.say(f"\n  {name}: would upload now" + (" and IMMEDIATELY submit to Content Rewards when live" if do_submit else ""))
            if do_submit:
                import cr_submit
                r = cr_submit.submit(campaign, "https://www.youtube.com/shorts/DRYRUN00000", dry_run=True)
                fm.say(f"  submit check: {r['detail']}")
            continue

        if card_tool.pending_uploads(campaign.parent):
            fm.fail("STOP: an upload is pending Content Rewards verification. Run ops.py next.")
        entry = {"type": "post", "campaign": campaign.name, "dest": dest, "account": account, "clip": str(clip["path"]),
                 "moment": clip["moment"], "sha1": clip["sha1"], "title": clip["title"], "caption": clip["caption"]}
        if not card_tool.ip_gate(campaign.name, f"right before uploading {Path(clip['path']).name}",
                                 youtube=dest == "youtube")[0]:
            fm.say("  SKIP: IP is not the campaign VPN country (phone pinged); upload waits")
            fm.fail("STOP: upload requires a matching VPN country.")
        try:
            if dest == "youtube":
                pub_utc = sl["publish_at_utc"] if sl else None
                vid = yt_upload(account, clip, campaign.name, publish_at_utc=pub_utc)
                url = f"https://www.youtube.com/shorts/{vid}"
                if pub_utc:
                    ok_sched, why = yt_wait_scheduled(account, vid)
                    write_log({**entry, "status": "scheduled" if ok_sched else "uploaded", "video_id": vid,
                               "url": url, "publish_at": sl["publish_at"], "publish_at_utc": pub_utc, "detail": why})
                    card_tool.log(campaign, "scheduled" if ok_sched else "uploaded",
                                  f"{url} {name} on {account} for {sl['publish_at']}")
                    fm.say(f"  {'SCHEDULED' if ok_sched else 'UPLOADED'}: {url} for {sl['publish_at']} ({why})")
                    fm.say("  watchdog.py will auto-submit to Content Rewards when it flips live (unless draft-approval / proof-needed).")
                    results.append((url, False))
                    continue
                card_tool.log(campaign, "uploaded", f"{url} {name} on {account}")
                live, why = yt_wait_live(account, vid)
            else:
                vid = ""
                url = ig_upload(account, clip)
                live, why = True, "published"
        except DailyLimitError as e:
            capped_channels.add(account)
            write_log({"type": "daily_limit_hit", "account": account, "date": time.strftime("%Y-%m-%d"),
                       "campaign": campaign.name, "detail": str(e)})
            import notify
            notify.send(f"YouTube daily upload cap hit on {account} ({campaign.name}): stopped, not retrying.", urgent=True)
            fm.say(f"  STOP (DAILY CAP): {e}")
            continue
        except Exception as e:
            write_log({**entry, "status": "failed", "error": str(e)})
            fm.say(f"  FAILED: {e}")
            continue
        write_log({**entry, "status": "live" if live else "uploaded", "video_id": vid, "url": url, "detail": why})
        card_tool.log(campaign, "live" if live else "uploaded", f"{url} {name} on {account}")
        fm.say(f"  {'LIVE' if live else 'UPLOADED, NOT LIVE'}: {url} ({why})")
        results.append((url, live))
        if do_submit:
            if not live:
                fm.say("  not submitted: the post is not live")
                fm.fail("STOP: the uploaded URL must go live and be submitted before another upload.")
            import cr_submit
            r = cr_submit.submit(campaign, url)
            log_submission(campaign.name, url, r)
            if r["verified"]:
                card_tool.log(campaign, "submitted", f"{url} (verified)")
            fm.say(f"  Content Rewards: {r['status']} - {r['detail']}"
                   + (" (seen in your submissions)" if r["verified"] else " (NOT seen in your submissions yet)"))
            if not r["verified"]:
                fm.fail("STOP: Content Rewards verification is outstanding. No further upload will start.")


def show_log(campaign=None):
    for e in read_log():
        if campaign and e.get("campaign", "").lower() != campaign.lower():
            continue
        if e["type"] == "post":
            extra = f"  [for {e['publish_at']}]" if e.get("publish_at") else ""
            fm.say(f"{e['time']}  {e['dest']:9} {e['account']:16} {e.get('status'):9} {e.get('url', '-')}  {Path(e['clip']).name}{extra}")
        elif e["type"] == "submission":
            fm.say(f"{e['time']}  submit    {e['status']:25} {e['url']}  {e.get('detail', '')}")
        elif e["type"] == "channel_plan":
            fm.say(f"{e['time']}  plan      {e.get('date')}  {e.get('count')} slot(s)  {e.get('plan_file', '')}")
        elif e["type"] == "daily_limit_hit":
            fm.say(f"{e['time']}  cap-hit   {e.get('account')}  {e.get('date')}  {e.get('detail', '')}")
        else:
            fm.say(f"{e['time']}  {e['type']}  {e.get('clip', '')}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1 and sys.argv[1] == "auth":
        if len(sys.argv) != 4 or sys.argv[2] not in DESTS:
            fm.fail("python publish.py auth youtube|instagram <account-name>")
        (yt_auth if sys.argv[2] == "youtube" else ig_auth)(sys.argv[3])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "log":
        show_log(sys.argv[2] if len(sys.argv) > 2 else None)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "draft-approved":
        campaign = fm.find_campaign(sys.argv[2])
        for spec in sys.argv[3:]:
            write_log({"type": "draft_approved", "campaign": campaign.name,
                       "clip": str(resolve_clip(campaign, spec)["path"])})
        return
    ap = argparse.ArgumentParser(description="Publish selected clips and submit them.")
    ap.add_argument("campaign")
    ap.add_argument("--youtube", nargs="+", metavar="CLIP")
    ap.add_argument("--instagram", nargs="+", metavar="CLIP")
    ap.add_argument("--youtube-account")
    ap.add_argument("--instagram-account")
    ap.add_argument("--schedule", metavar="TIME", help="schedule YouTube upload(s) starting at TIME ('YYYY-MM-DD HH:MM', 'HH:MM', 'now+2h', ISO-8601)")
    ap.add_argument("--schedule-batch", action="store_true", help="lane-aware batch planner (2 h gap, max 3/day verified, max 2/day unverified, live channel counts, records day plan)")
    ap.add_argument("--unverified", nargs="*", metavar="ACCOUNT", help="treat these channel account(s) as unverified (YouTube 2/day cap)")
    ap.add_argument("--allow-next-day", action="store_true", help="roll overflow slots onto the next calendar day instead of flagging OVERFLOW")
    ap.add_argument("--stagger", type=int, default=DEFAULT_STAGGER_MIN, help="minimum minutes between slots on DIFFERENT channels (default 5)")
    ap.add_argument("--plan-dir", help="override directory for day channel plan JSONs (useful for dry-run / scratch tests)")
    ap.add_argument("--mock-history", help="dry-run only: JSON file mapping account -> list of mock live YouTube history items")
    ap.add_argument("--no-ocr", action="store_true", help="skip OCR safe-zone check in campaign.py check (e.g. for synthetic scratch tests)")
    ap.add_argument("--submit", action="store_true", help="submit each link to Content Rewards as soon as it is live (now ON by default)")
    ap.add_argument("--no-submit", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--channel-confirmed", action="store_true", help="owner explicitly discussed and confirmed the target channel before uploading")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--vpn-on", action="store_true", help="Tier 1 campaign: the owner said the VPN is on")
    args = ap.parse_args()
    if args.dry_run:
        publish(args)
    else:
        from tools_lock import exclusive
        with exclusive(ROOT / ".cache" / "workflow" / "upload.lock"):
            publish(args)


if __name__ == "__main__":
    main()
