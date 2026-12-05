"""Publish chosen clips to YouTube Shorts and/or Instagram Reels with the official APIs, then submit them.

Usage:
    python publish.py "<campaign>" --youtube <clip> [<clip> ...] --instagram <clip> [...] [--submit] [--dry-run]
        <clip> = an .mp4 path, or part of a file name in ~/Videos/whop-clipping/<campaign>/
    python publish.py auth youtube <account-name>     # one-time Google sign-in for a channel
    python publish.py auth instagram <account-name>   # one-time: paste an Instagram API access token
    python publish.py log [<campaign>]                # what was posted and submitted

Before each upload it checks publish-log.jsonl and the account's own recent posts, and skips a clip whose
moment (same source and overlapping time, so re-exports count) or title/caption is already on that
destination. An upload that times out is checked on the platform before anything is retried.
"""

import argparse
import base64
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
ACCOUNTS = ROOT / "accounts.json"
SECRETS = ROOT / "secrets"
YT_API = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
YT_SCOPE = "https://www.googleapis.com/auth/youtube"
IG_API = "https://graph.instagram.com/v24.0"
DESTS = {"youtube": "YouTube Shorts", "instagram": "Instagram Reels"}
YT_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|live/)([A-Za-z0-9_-]{11})")
MOMENT_TAG = re.compile(r"^clip ([\w.-]+) (\d+)-(\d+)$")


class ApiError(RuntimeError):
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
            out.append({"url": f"https://www.youtube.com/shorts/{v['id']}", "title": v["snippet"]["title"],
                        "caption": v["snippet"].get("description", ""), "moment": moment,
                        "privacy": v["status"]["privacyStatus"]})
    return out


def yt_upload(account, clip, campaign):
    t = yt_token(account)
    size = clip["path"].stat().st_size
    m = clip["moment"]
    title = clip["title"][:100].replace("<", "").replace(">", "")
    body = {"snippet": {"title": title, "description": clip["caption"].replace("<", "").replace(">", ""),
                        "categoryId": "22", "defaultLanguage": "en", "defaultAudioLanguage": "en",
                        "tags": [campaign, f"clip {m['source_id']} {int(m['start'])}-{int(m['end'])}"]},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": False}}
    status, hdrs, _ = http("POST", f"{YT_UPLOAD}?uploadType=resumable&part=snippet,status", t, body=body, raw=True,
                           headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
    session = hdrs.get("Location") or hdrs.get("location")
    if status >= 300 or not session:
        raise ApiError(f"YouTube refused the upload (HTTP {status})")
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
                raise ApiError(f"YouTube upload failed: HTTP {st} {payload[:300]!r}")
        except Exception as e:
            if not is_timeout(e) and not isinstance(e, ConnectionError):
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


# ---------- main ----------

def publish(args):
    campaign = fm.find_campaign(args.campaign)
    cfg = config()
    accounts = cfg.get("campaigns", {}).get(campaign.name.lower(), {})
    text = rules_text(campaign)
    tags = required_tags(text)
    jobs = [("youtube", c) for c in args.youtube or []] + [("instagram", c) for c in args.instagram or []]
    if not jobs:
        fm.fail("Name the clips: --youtube <clip> ... and/or --instagram <clip> ...")
    fm.say(f"Campaign: {campaign.name}{'   DRY RUN: nothing is uploaded or submitted' if args.dry_run else ''}")

    drafts = draft_rule(text)
    if drafts:
        approved = {e["clip"] for e in read_log() if e.get("type") == "draft_approved"}
        fm.say("Draft approval rule:\n  " + "\n  ".join(drafts))
        missing = [c for _, c in jobs if str(resolve_clip(campaign, c)["path"]) not in approved]
        if missing:
            fm.fail("These clips need an approved draft before posting: " + ", ".join(missing)
                    + "\nSubmit the drafts on Content Rewards, then record approval with "
                      'python publish.py draft-approved "<campaign>" <clip>')

    history, results = {}, []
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
                               channel=account, channel_confirmed=args.channel_confirmed):
            fm.say("  SKIP: the pre-upload check failed (see FAIL lines)")
            continue
        do_submit = not args.no_submit
        if args.dry_run:
            fm.say("  would upload now" + (" and IMMEDIATELY submit to Content Rewards when live" if do_submit else ""))
            if do_submit:
                import cr_submit
                r = cr_submit.submit(campaign, "https://www.youtube.com/shorts/DRYRUN00000", dry_run=True)
                fm.say(f"  submit check: {r['detail']}")
            continue

        entry = {"type": "post", "campaign": campaign.name, "dest": dest, "account": account, "clip": str(clip["path"]),
                 "moment": clip["moment"], "sha1": clip["sha1"], "title": clip["title"], "caption": clip["caption"]}
        if not card_tool.ip_gate(campaign.name, f"right before uploading {Path(clip['path']).name}")[0]:
            fm.say("  SKIP: IP is not the campaign VPN country (phone pinged); upload waits")
            continue
        try:
            if dest == "youtube":
                vid = yt_upload(account, clip, campaign.name)
                url = f"https://www.youtube.com/shorts/{vid}"
                live, why = yt_wait_live(account, vid)
            else:
                url = ig_upload(account, clip)
                live, why = True, "published"
        except Exception as e:
            write_log({**entry, "status": "failed", "error": str(e)})
            fm.say(f"  FAILED: {e}")
            continue
        write_log({**entry, "status": "live" if live else "uploaded", "url": url, "detail": why})
        card_tool.log(campaign, "live" if live else "uploaded", f"{url} {name} on {account}")
        fm.say(f"  {'LIVE' if live else 'UPLOADED, NOT LIVE'}: {url} ({why})")
        results.append((url, live))
        if do_submit:
            if not live:
                fm.say("  not submitted: the post is not live")
                continue
            import cr_submit
            r = cr_submit.submit(campaign, url)
            log_submission(campaign.name, url, r)
            card_tool.log(campaign, "submitted", f"{url} {r['status']}")
            fm.say(f"  Content Rewards: {r['status']} - {r['detail']}"
                   + (" (seen in your submissions)" if r["verified"] else " (NOT seen in your submissions yet)"))
            if r["status"] == "blocked":
                fm.fail("Stopped on a browser check. Nothing else was submitted.")


def show_log(campaign=None):
    for e in read_log():
        if campaign and e.get("campaign", "").lower() != campaign.lower():
            continue
        if e["type"] == "post":
            fm.say(f"{e['time']}  {e['dest']:9} {e['account']:16} {e.get('status'):8} {e.get('url', '-')}  {Path(e['clip']).name}")
        elif e["type"] == "submission":
            fm.say(f"{e['time']}  submit    {e['status']:25} {e['url']}  {e.get('detail', '')}")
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
    ap.add_argument("--submit", action="store_true", help="submit each link to Content Rewards as soon as it is live (now ON by default)")
    ap.add_argument("--no-submit", action="store_true", help="skip immediate CR submit (only if owner explicitly requested)")
    ap.add_argument("--channel-confirmed", action="store_true", help="owner explicitly discussed and confirmed the target channel before uploading")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--vpn-on", action="store_true", help="Tier 1 campaign: the owner said the VPN is on")
    publish(ap.parse_args())


if __name__ == "__main__":
    main()
