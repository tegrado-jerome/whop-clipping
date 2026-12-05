"""Watchdog for scheduled YouTube Shorts:
Supports TWO modes seamlessly:
  1. Studio-scheduled queue (NO YouTube API token needed):
       python watchdog.py add "<campaign>" <shorts-url> --at "14:00" [--channel "<name>"] [--title "..."]
     At `publish_at + 3 min` (configurable --delay), checks the public YouTube URL (1-second HTTP check)
     and the moment it is live, runs cr_submit.py -> campaign.py log submitted -> verifies /c/submissions -> ntfy.
  2. API-scheduled clips (from `publish.py --schedule`):
     Polls via the existing YouTube API token every ~5 min inside a configurable auto-submit window.

Draft-approval and proof-needed campaigns are ALWAYS excluded from auto-submit and flagged for manual handling.
Stops immediately with an urgent ntfy ping on CAPTCHA / unusual activity / unverified submit / YouTube hold >15 min.

Usage:
    python watchdog.py add "<campaign>" <url> --at "14:00" [--channel "<name>"] [--title "..."] [--delay 3]
    python watchdog.py [--window 08:00-23:00] [--interval 300] [--once] [--dry-run]
    python watchdog.py --status
"""

import argparse
from datetime import datetime, time as dtime, timedelta
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import campaign as camp_tool
import cr_submit
import find_moments as fm
import notify
import publish as pub

ROOT = fm.ROOT
CONFIG_FILE = ROOT / "watchdog-config.json"
STATE_FILE = ROOT / "watchdog-state.json"
QUEUE_FILE = ROOT / "watchdog-queue.jsonl"
DEFAULT_WINDOW = "08:00-23:00"
DEFAULT_INTERVAL_S = 300
DEFAULT_DELAY_MIN = 3
HOLD_ALERT_MIN = 15


def load_config(config_path=None):
    p = Path(config_path) if config_path else CONFIG_FILE
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"window": DEFAULT_WINDOW, "interval_s": DEFAULT_INTERVAL_S}


def load_state(state_path=None):
    p = Path(state_path) if state_path else STATE_FILE
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {"handled": {}}
    return {"handled": {}}


def save_state(state, state_path=None, dry_run=False):
    if dry_run and state_path is None:
        return
    p = Path(state_path) if state_path else STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def parse_window(spec):
    """Parse 'HH:MM-HH:MM' into (start_time, end_time). Supports overnight windows like '22:00-06:00'."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", spec or "")
    if not m:
        fm.fail(f"Invalid --window {spec!r}. Use 'HH:MM-HH:MM' (e.g. '08:00-23:00').")
    sh, sm, eh, em = (int(x) for x in m.groups())
    return dtime(sh, sm), dtime(eh, em)


def in_window(now_dt, window_spec):
    start_t, end_t = parse_window(window_spec)
    cur = now_dt.time().replace(second=0, microsecond=0)
    if start_t <= end_t:
        return start_t <= cur <= end_t
    return cur >= start_t or cur <= end_t


def auto_exclusion_reason(campaign_dir):
    """Return a non-empty reason string if this campaign MUST be excluded from auto-submit (draft approval or proof needed)."""
    reasons = []
    card = camp_tool.load_card(campaign_dir) or {}
    if card.get("draft_approval"):
        reasons.append("draft_approval required by card")
    else:
        rules_txt = pub.rules_text(campaign_dir)
        if pub.draft_rule(rules_txt):
            reasons.append("draft_approval rule in campaign-rules/")
    proof = (card.get("proof_needed") or "").strip()
    if proof and proof.lower() not in ("none", "no", "n/a", "-"):
        reasons.append(f"proof_needed ({proof})")
    return "; ".join(reasons)


def public_yt_status(url):
    """Lightweight public HTTP check (NO API key / OAuth token needed) to see if a scheduled Short is live."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            html_txt = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return {"privacy": "private", "upload_status": f"http_{e.code}"}
    except OSError as e:
        return {"privacy": "unknown", "upload_status": f"net_error:{e}"}

    if re.search(r'"playabilityStatus"\s*:\s*\{[^}]*"status"\s*:\s*"OK"', html_txt):
        return {"privacy": "public", "upload_status": "processed"}
    if re.search(r'"status"\s*:\s*"(?:LOGIN_REQUIRED|UNPLAYABLE|ERROR)"', html_txt):
        return {"privacy": "private", "upload_status": "scheduled_or_private"}
    return {"privacy": "private", "upload_status": "waiting"}


def add_to_queue(campaign_name, url, at_spec, channel="", title="", delay_min=DEFAULT_DELAY_MIN,
                 queue_file=None, now_dt=None):
    """Queue a Studio-scheduled YouTube Short for auto-submit at `publish_at + delay_min` (no YT API token needed)."""
    camp_dir = fm.find_campaign(campaign_name)
    m = pub.YT_ID.search(url or "")
    if not m:
        fm.fail(f"Not a valid YouTube URL: {url!r}")
    vid = m.group(1)
    norm_url = f"https://www.youtube.com/shorts/{vid}"
    pub_dt = pub.parse_schedule_time(at_spec, now=now_dt)
    submit_after = pub_dt + timedelta(minutes=max(0, int(delay_min)))
    entry = {
        "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "public_url",
        "campaign": camp_dir.name,
        "account": channel or "",
        "video_id": vid,
        "url": norm_url,
        "title": title or vid,
        "publish_at": pub_dt.isoformat(timespec="seconds"),
        "submit_after": submit_after.isoformat(timespec="seconds"),
        "delay_min": int(delay_min),
    }
    qf = Path(queue_file) if queue_file else QUEUE_FILE
    qf.parent.mkdir(parents=True, exist_ok=True)
    with qf.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    excl = auto_exclusion_reason(camp_dir)
    mode_txt = f"MANUAL EXCLUDED ({excl})" if excl else f"AUTO at {submit_after.strftime('%Y-%m-%d %H:%M')} (+{delay_min}m)"
    fm.say(f"Queued [{mode_txt}]: {camp_dir.name}  {norm_url}  (scheduled {pub_dt.strftime('%Y-%m-%d %H:%M')})")
    return entry


def _read_jsonl(path):
    p = Path(path)
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def pending_scheduled_clips(log_file=None, queue_file=None, state=None):
    """Collect pending scheduled clips from both publish-log.jsonl (API) and watchdog-queue.jsonl (Studio --at)."""
    entries = _read_jsonl(log_file or pub.LOG)
    submitted_urls = set()
    for e in entries:
        if e.get("type") == "submission" and e.get("status") in ("submitted", "already_submitted") and e.get("url"):
            submitted_urls.add(camp_tool._norm_url(e["url"]))

    handled = (state or {}).get("handled", {})
    done_states = {"submitted", "already_submitted", "manual_flagged", "yt_failed", "held_timeout"}
    pending = []
    seen_vids = set()

    # 1. Studio-scheduled queue (public_url mode, no YT API token needed)
    for e in _read_jsonl(queue_file or QUEUE_FILE):
        vid = e.get("video_id") or ""
        url = e.get("url") or (f"https://www.youtube.com/shorts/{vid}" if vid else "")
        if not vid or vid in seen_vids:
            continue
        if url and camp_tool._norm_url(url) in submitted_urls:
            continue
        if handled.get(vid, {}).get("status") in done_states:
            continue
        seen_vids.add(vid)
        pending.append({
            "mode": "public_url",
            "video_id": vid,
            "url": url,
            "campaign": e.get("campaign", ""),
            "account": e.get("account", ""),
            "title": e.get("title", ""),
            "publish_at": e.get("publish_at", ""),
            "submit_after": e.get("submit_after", ""),
        })

    # 2. API-scheduled clips in publish-log.jsonl
    for e in entries:
        if e.get("type") != "post" or e.get("dest") != "youtube" or e.get("status") != "scheduled":
            continue
        url = e.get("url") or ""
        vid = e.get("video_id") or ""
        if not vid and url:
            m = pub.YT_ID.search(url)
            vid = m.group(1) if m else ""
        if not vid or vid in seen_vids:
            continue
        if url and camp_tool._norm_url(url) in submitted_urls:
            continue
        if handled.get(vid, {}).get("status") in done_states:
            continue
        seen_vids.add(vid)
        pending.append({
            "mode": "api",
            "video_id": vid,
            "url": url or f"https://www.youtube.com/shorts/{vid}",
            "campaign": e.get("campaign", ""),
            "account": e.get("account", ""),
            "title": e.get("title", ""),
            "publish_at": e.get("publish_at", ""),
            "submit_after": "",
        })
    return pending


def _ping(text, urgent=False, click=None, dry_run=False):
    if dry_run:
        lvl = "URGENT" if urgent else "normal"
        fm.say(f"  [DRY-RUN ntfy {lvl}] {text}")
        return True
    ok = notify.send(text, urgent=urgent, click=click)
    if not ok:
        fm.say(f"  WARNING: ntfy ping failed ({'URGENT' if urgent else 'normal'}): {text}")
    return ok


def poll_once(window_spec, log_file=None, queue_file=None, state_file=None, dry_run=False,
              mock_status=None, mock_cr=None, now_dt=None):
    """Run one watchdog poll cycle.
    Returns dict: {'action': 'ok'|'outside_window'|'idle'|'stopped', 'processed': [...], 'stopped_reason': str|None}."""
    now_dt = now_dt or datetime.now().astimezone()
    if not in_window(now_dt, window_spec):
        fm.say(f"[{now_dt.strftime('%H:%M')}] Outside auto-submit window ({window_spec}); skipping poll.")
        return {"action": "outside_window", "processed": [], "stopped_reason": None}

    state = load_state(state_file)
    pending = pending_scheduled_clips(log_file=log_file, queue_file=queue_file, state=state)
    if not pending:
        fm.say(f"[{now_dt.strftime('%H:%M')}] Watchdog: no pending scheduled clips.")
        return {"action": "idle", "processed": [], "stopped_reason": None}

    fm.say(f"[{now_dt.strftime('%H:%M')}] Watchdog: checking {len(pending)} scheduled clip(s) (window {window_spec})"
           f"{' [DRY-RUN]' if dry_run else ''}...")

    statuses = {}
    if mock_status is not None:
        statuses = dict(mock_status)
    else:
        # Poll API-mode clips grouped by account (1 YT API call per channel)
        by_account = {}
        for item in pending:
            if item["mode"] == "api" and item["account"]:
                by_account.setdefault(item["account"], []).append(item)
        for account, items in by_account.items():
            vids = [i["video_id"] for i in items]
            try:
                statuses.update(pub.yt_video_statuses(account, vids))
            except Exception as e:
                msg = f"Watchdog API poll failed for {account}: {e}"
                fm.say(f"  STOP: {msg}")
                _ping(msg, urgent=True, dry_run=dry_run)
                return {"action": "stopped", "processed": [], "stopped_reason": msg}

    processed = []
    for item in pending:
        vid, url, camp_name, account = item["video_id"], item["url"], item["campaign"], item["account"]
        title = item["title"] or vid
        try:
            camp_dir = fm.find_campaign(camp_name)
        except SystemExit:
            msg = f"Watchdog: campaign folder '{camp_name}' not found for {url}"
            fm.say(f"  STOP: {msg}")
            _ping(msg, urgent=True, dry_run=dry_run)
            return {"action": "stopped", "processed": processed, "stopped_reason": msg}

        excl = auto_exclusion_reason(camp_dir)

        # For public_url (--at) items: do not touch YouTube until submit_after (publish_at + 3 min)
        if item["mode"] == "public_url":
            sa_dt = pub.parse_iso_dt(item.get("submit_after")) or pub.parse_iso_dt(item.get("publish_at"))
            if sa_dt and now_dt < sa_dt:
                note = f" [MANUAL EXCLUDED: {excl}]" if excl else ""
                fm.say(f"  {vid} ({camp_name}): waiting until {sa_dt.strftime('%H:%M')} (+delay){note}")
                continue
            st = statuses.get(vid) if mock_status is not None else public_yt_status(url)
        else:
            st = statuses.get(vid)

        if not st:
            fm.say(f"  {vid} ({camp_name}): not returned by YouTube yet (waiting)")
            continue

        privacy = st.get("privacy", "")
        up_status = st.get("upload_status", "")

        if up_status in ("rejected", "failed"):
            why = st.get("rejection_reason") or st.get("failure_reason") or up_status
            msg = f"Scheduled video {up_status} on YouTube: {title} {url} ({camp_name}) — {why}"
            fm.say(f"  URGENT: {msg}")
            state["handled"][vid] = {"status": "yt_failed", "at": now_dt.isoformat(), "detail": why}
            save_state(state, state_file, dry_run=dry_run)
            _ping(msg, urgent=True, click=url, dry_run=dry_run)
            processed.append({"video_id": vid, "outcome": "yt_failed", "detail": why})
            continue

        if privacy != "public" or up_status != "processed":
            pub_dt = pub.parse_iso_dt(item.get("publish_at"))
            if pub_dt and (now_dt - pub_dt).total_seconds() > HOLD_ALERT_MIN * 60:
                msg = (f"URGENT: Scheduled Short still not public {HOLD_ALERT_MIN}+ min past {item['publish_at']}: "
                       f"{title} {url} ({camp_name}) — check YouTube Studio for hold/copyright.")
                fm.say(f"  HOLD ALERT: {msg}")
                state["handled"][vid] = {"status": "held_timeout", "at": now_dt.isoformat(), "detail": f"{privacy}/{up_status}"}
                save_state(state, state_file, dry_run=dry_run)
                _ping(msg, urgent=True, click=url, dry_run=dry_run)
                processed.append({"video_id": vid, "outcome": "held_timeout", "detail": f"{privacy}/{up_status}"})
                continue
            note = f" [MANUAL EXCLUDED: {excl}]" if excl else ""
            fm.say(f"  {vid} ({camp_name}): still {privacy}/{up_status} (scheduled for {item['publish_at'] or '?'}){note}")
            continue

        # Video just flipped LIVE!
        fm.say(f"  LIVE DETECTED: {title}  {url}  ({camp_name}" + (f" on {account}" if account else "") + ")")

        # Exclusion gate: draft-approval and proof-needed campaigns NEVER auto-submit
        if excl:
            msg = f"MANUAL REQUIRED (excluded from auto): {title} {url} ({camp_name}) is LIVE — {excl}"
            fm.say(f"  FLAG MANUAL: {msg}")
            if not dry_run:
                camp_tool.log(camp_dir, "live", f"{url} {title} (manual CR submit: {excl})")
            state["handled"][vid] = {"status": "manual_flagged", "at": now_dt.isoformat(), "reason": excl}
            save_state(state, state_file, dry_run=dry_run)
            _ping(msg, urgent=True, click=url, dry_run=dry_run)
            processed.append({"video_id": vid, "outcome": "manual_flagged", "detail": excl})
            continue

        if not dry_run:
            camp_tool.log(camp_dir, "live", f"{url} {title} (flipped live from schedule)")

        # Run cr_submit.py (exact existing pacing + stop-on-CAPTCHA behavior)
        if mock_cr is not None:
            r = mock_cr.get(vid) or mock_cr.get("default") or {
                "status": "submitted", "detail": "mock submitted", "verified": True}
        elif dry_run:
            r = cr_submit.submit(camp_dir, url, dry_run=True)
            fm.say(f"  [DRY-RUN cr_submit] {r['status']}: {r['detail']}")
            _ping(f"Live + would submit: {title} {url} ({camp_name})", urgent=False, click=url, dry_run=True)
            processed.append({"video_id": vid, "outcome": "dry_run", "detail": r["detail"]})
            continue
        else:
            r = cr_submit.submit(camp_dir, url)

        status, detail, verified = r.get("status", "failed"), r.get("detail", ""), bool(r.get("verified"))
        fm.say(f"  Content Rewards: {status} — {detail}"
               + (" (verified on /c/submissions)" if verified else " (NOT verified on /c/submissions)"))

        if not dry_run:
            pub.log_submission(camp_name, url, r)

        if status == "blocked":
            msg = f"STOPPED (CAPTCHA / block): {url} ({camp_name}) — {detail}. Watchdog halted; touch nothing."
            fm.say(f"  HALT: {msg}")
            state["handled"][vid] = {"status": "blocked", "at": now_dt.isoformat(), "detail": detail}
            save_state(state, state_file, dry_run=dry_run)
            _ping(msg, urgent=True, click=url, dry_run=dry_run)
            processed.append({"video_id": vid, "outcome": "blocked", "detail": detail})
            return {"action": "stopped", "processed": processed, "stopped_reason": msg}

        if status in ("submitted", "already_submitted"):
            if not dry_run:
                camp_tool.log(camp_dir, "submitted", f"{url} {status}" + (" (verified)" if verified else " (UNVERIFIED)"))
            else:
                fm.say(f"  [DRY-RUN campaign.py log] \"{camp_name}\" submitted {url} {status}")

            if verified:
                state["handled"][vid] = {"status": status, "at": now_dt.isoformat(), "verified": True}
                save_state(state, state_file, dry_run=dry_run)
                _ping(f"Live + submitted: {title} {url} ({camp_name})", urgent=False, click=url, dry_run=dry_run)
                processed.append({"video_id": vid, "outcome": "submitted_verified", "detail": detail})
            else:
                msg = f"URGENT: submitted {url} ({camp_name}) but NOT seen on /c/submissions — check by hand. Watchdog stopped."
                fm.say(f"  HALT: {msg}")
                state["handled"][vid] = {"status": "unverified_submit", "at": now_dt.isoformat(), "detail": detail}
                save_state(state, state_file, dry_run=dry_run)
                _ping(msg, urgent=True, click=url, dry_run=dry_run)
                processed.append({"video_id": vid, "outcome": "unverified_submit", "detail": detail})
                return {"action": "stopped", "processed": processed, "stopped_reason": msg}
        else:
            msg = f"URGENT: CR submit failed for {url} ({camp_name}): {detail}. Watchdog stopped."
            fm.say(f"  HALT: {msg}")
            state["handled"][vid] = {"status": "failed", "at": now_dt.isoformat(), "detail": detail}
            save_state(state, state_file, dry_run=dry_run)
            _ping(msg, urgent=True, click=url, dry_run=dry_run)
            processed.append({"video_id": vid, "outcome": "failed", "detail": detail})
            return {"action": "stopped", "processed": processed, "stopped_reason": msg}

    return {"action": "ok", "processed": processed, "stopped_reason": None}


def show_status(window_spec, log_file=None, queue_file=None, state_file=None):
    state = load_state(state_file)
    pending = pending_scheduled_clips(log_file=log_file, queue_file=queue_file, state=state)
    fm.say(f"Watchdog window: {window_spec}   pending scheduled clips: {len(pending)}")
    for item in pending:
        try:
            excl = auto_exclusion_reason(fm.find_campaign(item["campaign"]))
        except SystemExit:
            excl = "campaign folder missing"
        mode = f"MANUAL ({excl})" if excl else f"AUTO/{item['mode']}"
        when = item.get("submit_after") or item.get("publish_at") or "?"
        fm.say(f"  [{mode:28}] {item['campaign']:20} {item['account'] or '-':16} {when:22} {item['url']}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    if len(sys.argv) > 1 and sys.argv[1] == "add":
        ap = argparse.ArgumentParser(prog="watchdog.py add", description="Queue a Studio-scheduled Short for +3 min auto-submit.")
        ap.add_argument("campaign")
        ap.add_argument("url")
        ap.add_argument("--at", required=True, help="scheduled publish time ('YYYY-MM-DD HH:MM', 'HH:MM', 'now+2h', ISO-8601)")
        ap.add_argument("--channel", default="", help="target channel name (optional)")
        ap.add_argument("--title", default="", help="clip title for logs/ntfy (optional)")
        ap.add_argument("--delay", type=int, default=DEFAULT_DELAY_MIN, help="minutes after publish time to check & submit (default 3)")
        ap.add_argument("--queue-file", help="override watchdog-queue.jsonl path (for scratch testing)")
        ap.add_argument("--now", help="override current local time (for testing)")
        a = ap.parse_args(sys.argv[2:])
        now_dt = pub.parse_iso_dt(a.now) if a.now else None
        add_to_queue(a.campaign, a.url, a.at, channel=a.channel, title=a.title,
                     delay_min=a.delay, queue_file=a.queue_file, now_dt=now_dt)
        return

    cfg = load_config()
    ap = argparse.ArgumentParser(description="Poll scheduled YouTube clips and auto-submit to Content Rewards when live.")
    ap.add_argument("--window", default=cfg.get("window", DEFAULT_WINDOW),
                    help="auto-submit window 'HH:MM-HH:MM' local time (default from watchdog-config.json or 08:00-23:00)")
    ap.add_argument("--interval", type=int, default=int(cfg.get("interval_s", DEFAULT_INTERVAL_S)),
                    help="poll interval in seconds (default 300 = 5 min)")
    ap.add_argument("--once", action="store_true", help="run a single poll cycle and exit")
    ap.add_argument("--status", action="store_true", help="list pending scheduled clips and whether each is AUTO or MANUAL")
    ap.add_argument("--dry-run", action="store_true", help="do not submit, modify real logs, or send real ntfy pings")
    ap.add_argument("--log-file", help="override publish-log.jsonl path (for scratch testing)")
    ap.add_argument("--queue-file", help="override watchdog-queue.jsonl path (for scratch testing)")
    ap.add_argument("--state-file", help="override watchdog-state.json path (for scratch testing)")
    ap.add_argument("--mock-status", help="dry-run only: JSON file mapping video_id -> mock YouTube status dict")
    ap.add_argument("--mock-cr", help="dry-run only: JSON file mapping video_id -> mock cr_submit result dict")
    ap.add_argument("--now", help="dry-run only: override current local time ('YYYY-MM-DD HH:MM') to test window/delay gating")
    args = ap.parse_args()

    if (args.mock_status or args.mock_cr or args.now) and not args.dry_run:
        fm.fail("--mock-status, --mock-cr and --now are only allowed with --dry-run.")

    parse_window(args.window)

    if args.status:
        show_status(args.window, log_file=args.log_file, queue_file=args.queue_file, state_file=args.state_file)
        return

    mock_status = json.loads(Path(args.mock_status).read_text(encoding="utf-8")) if args.mock_status else None
    mock_cr = json.loads(Path(args.mock_cr).read_text(encoding="utf-8")) if args.mock_cr else None
    now_dt = pub.parse_iso_dt(args.now) if args.now else None

    if args.once:
        res = poll_once(args.window, log_file=args.log_file, queue_file=args.queue_file,
                        state_file=args.state_file, dry_run=args.dry_run,
                        mock_status=mock_status, mock_cr=mock_cr, now_dt=now_dt)
        sys.exit(2 if res["action"] == "stopped" else 0)

    fm.say(f"Starting watchdog (window={args.window}, interval={args.interval}s, dry_run={args.dry_run})...")
    while True:
        res = poll_once(args.window, log_file=args.log_file, queue_file=args.queue_file,
                        state_file=args.state_file, dry_run=args.dry_run,
                        mock_status=mock_status, mock_cr=mock_cr, now_dt=now_dt)
        if res["action"] == "stopped":
            fm.say(f"Watchdog STOPPED: {res['stopped_reason']}")
            sys.exit(2)
        time.sleep(max(30, args.interval))


if __name__ == "__main__":
    main()
