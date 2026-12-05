"""THE one command a session runs: it reads the repo's own state and prints THE next command to run.

Made for cheap models and any CLI (owner 2026-12-05): the model never decides what to do next, it
runs `ops.py next`, executes the printed command, relays what the block says, and stops on anything
the block does not cover. The workflow state lives in the repo (.claim, card.json, status.md,
previews/, .task), never in the chat.

    python ops.py next "<campaign>" [--by <session label>]   # print THE next command + context
    python ops.py task "<campaign>" --scan FILE --pick N --build   # edit after owner approval
    python ops.py channels "<campaign>"                      # list channels, Chrome profiles, today's counts + exact upload cmds
    python ops.py done "<campaign>"                          # the task's clip is final/live: clear the card

Rules baked in: claim before work; the owner approves cards/picks/finals/channels; a live upload is
submitted to Content Rewards BEFORE anything else; max 2 renders per clip (make_clip enforces it);
never hand-edit plan JSON (plan_schema fails on any bad key); never poll - check once when useful.
"""
import argparse
import hashlib
import subprocess
import json
import re
import sys
import time
from pathlib import Path

import campaign as card_tool
import find_moments as fm
import tools_lock


def task_lock(campaign):
    return ROOT / '.cache' / 'workflow' / campaign.name / 'task.lock'

ROOT = Path(__file__).resolve().parent

# Verified Chrome profile -> YouTube channels map (owner 2026-12-04; never drive 'Jerome Main')
PROFILE_CHANNELS = {
    "jeromeclipping01": [
        "Boss Talk Clips", "Prime Time Plays", "Blaster Trick Shots", "Spill Over Clips",
        "Blaster Battles Daily", "Wait For It Daily", "Couch Talk Daily", "Built Different Sports",
        "Goated Plays",
    ],
    "jeromeclipping02": [
        "Cut & Quote", "Green Room Clips", "Tech Unlocked", "Loose Lips", "Blaster Wishlist",
        "AI In A Second", "Scene Stealers", "Episode Unlocked", "Popcorn Moments", "Reality Replays",
    ],
    "jeromeclipping03": [
        "Plot Twist Clips", "Final Boss Moments", "Chat Lost It Bro", "Stream Went Left",
        "Maddock Dating Tips", "Fade Room Daily", "Taper Time Daily", "Barber Chair Moments",
        "Rewind That", "Founder Files 24", "Backroad Tunes", "Clutch or Crash",
        "Bucket Golf Replays", "Controller Down", "Jake Maddock Clips", "Blind Box Daily",
        "أسرار التداول",
    ],
}


def _today_channel_counts():
    """Count today's uploads per channel from publish-log.jsonl and schedule-plans/YYYY-MM-DD.json."""
    today = time.strftime("%Y-%m-%d")
    counts = {}
    plog = ROOT / "publish-log.jsonl"
    if plog.is_file():
        for ln in plog.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            ts = str(d.get("time") or d.get("published_at") or "")
            if today in ts or time.strftime("%m-%d") in ts:
                ch = d.get("account") or d.get("channel") or ""
                if ch:
                    counts[ch.lower()] = counts.get(ch.lower(), 0) + 1
    splan = ROOT / "schedule-plans" / f"{today}.json"
    if splan.is_file():
        try:
            sp = json.loads(splan.read_text(encoding="utf-8"))
            for ch, info in (sp.get("channels") or {}).items():
                n = len(info.get("slots") or []) + int(info.get("live_before", 0) or 0)
                counts[ch.lower()] = max(counts.get(ch.lower(), 0), n)
        except ValueError:
            pass
    return counts


def cmd_channels(campaign):
    """Print eligible channels, Chrome profiles, today's counts, and exact post-confirmation commands."""
    counts = _today_channel_counts()
    default_yt = ""
    acc_file = ROOT / "accounts.json"
    if acc_file.is_file():
        try:
            acc = json.loads(acc_file.read_text(encoding="utf-8"))
            camp_cfg = (acc.get("campaigns") or {}).get(campaign.name) or {}
            default_yt = str(camp_cfg.get("youtube") or "")
        except ValueError:
            pass
    say(f"=== CHANNELS FOR {campaign.name} (confirm with owner BEFORE any upload) ===")
    if default_yt:
        say(f"Configured default in accounts.json: {default_yt}")
    say("Channel | Chrome profile | Logged today (cap 3 verified / 2 unverified)")
    for prof, chs in PROFILE_CHANNELS.items():
        for ch in chs:
            n = counts.get(ch.lower(), 0)
            flag = " [FULL]" if n >= 3 else (" [CHECK CAP]" if n == 2 else "")
            mark = " *default*" if default_yt and default_yt.lower() == ch.lower() else ""
            say(f"  {ch}{mark} | {prof} | {n}{flag}")
    say("Propose 1?2 eligible channels and wait for owner approval.",
        f'After approval: python ops.py channel "{campaign.name}" --by <label> --channel "<channel>"')


def say(*lines):
    print("\n".join(lines))


def relay(note=""):
    say("RELAY to the owner: the block above, nothing added, nothing invented.",
        *([note] if note else []))


def task_file(campaign):
    return campaign / ".task"


def claimed_by_other(campaign, by):
    """True when another session holds a fresh claim: no task cards may be written on its campaign."""
    f = campaign / ".claim"
    if not f.is_file():
        return False
    try:
        c = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:  # a corrupt claim file = no claim: re-claim
        return False
    return c.get("by") != by and time.time() - c.get("time", 0) < card_tool.CLAIM_HOURS * 3600


def read_claim(campaign):
    f = campaign / ".claim"
    if not f.is_file():
        return None
    try:
        claim = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(claim.get("by"), str) and isinstance(claim.get("time"), (float, int)):
            return claim
    except (ValueError, AttributeError):
        return None  # corrupt = treat as unclaimed


def load_task(campaign):
    f = task_file(campaign)
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None


def newest_topics(campaign):
    files = sorted((campaign / "previews" / "topics").glob("*.json"))
    return files[-1] if files else None


def save_task(campaign, task):
    tools_lock.atomic_write(task_file(campaign), json.dumps(task, indent=2, ensure_ascii=False))


def scan_path(campaign, path):
    directory = (campaign / "previews" / "topics").resolve()
    candidate = (directory / path).resolve()
    if candidate.parent != directory or candidate.suffix != ".json" or not candidate.is_file():
        fm.fail("STOP: choose a saved topics JSON filename from this campaign.")
    return candidate


def fingerprint(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(handle.read()).hexdigest()


def script_id(script):
    # Alignment can add timing data to the same scan. Pin the source and editorial choice.
    fields = [script.get(k) for k in ("source_url", "name", "rank", "hook")]
    fields += [[line.get(k) for k in ("text", "source_start_s", "source_end_s")]
               for line in script.get("lines", [])]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode("utf-8")).hexdigest()


def cmd_task(campaign, a):
    if claimed_by_other(campaign, a.by):
        fm.fail(f"STOP: {campaign.name} is claimed by another session.")
    previous = load_task(campaign) or {}
    if previous.get("url"):
        fm.fail("STOP: finish the recorded upload before changing the task.")
    if previous.get("job") and a.scan and a.scan != previous["scan"]:
        fm.fail("STOP: this task already has an approved scan. Finish it before starting another.")
    topics = scan_path(campaign, previous.get("scan", a.scan or "")) if previous.get("scan") or a.scan else None
    if topics is None:
        fm.fail("STOP: record the exact scan filename shown with the owner's pick using --scan.")
    pick = a.pick if a.pick is not None else previous.get("pick")
    script = next((s for s in json.loads(topics.read_text(encoding="utf-8"))["scripts"] if s["rank"] == pick), None)
    if script is None:
        fm.fail("STOP: that pick is missing from the approved scan.")
    if previous.get("job") and (pick != previous["pick"] or script_id(script) != previous["script_id"]):
        fm.fail("STOP: this task already has a different approved pick.")
    job = hashlib.sha256(f"{topics.name}:{script_id(script)}".encode()).hexdigest()[:16]
    t = {**previous, "scan": topics.name, "script_id": script_id(script), "job": job, "pick": pick,
         "hook": a.hook if a.hook is not None else previous.get("hook"),
         "title": a.title if a.title is not None else previous.get("title"),
         "accept": list(dict.fromkeys([*previous.get("accept", []), *a.accept])),
         "broll": a.broll if a.broll is not None else previous.get("broll", False),
         "note": " ".join(a.rest).strip() or previous.get("note", "")}
    if any(t[k] != previous.get(k) for k in ("hook", "title", "accept", "broll")):
        for key in ("final", "final_digest", "channel"):
            t.pop(key, None)
    save_task(campaign, t)
    say(f"Saved pick #{pick} from {topics.name} (job {job}).")


def cmd_done(campaign, by="session"):
    un = card_tool.unsubmitted_live(campaign)
    if un:
        say(f"STOP: CANNOT finish {campaign.name} while Content Rewards verification is outstanding.",
            f'RUN: python cr_submit.py "{campaign.name}" "{un[0]}"')
        return
    if claimed_by_other(campaign, by):
        say(f"STOP: {campaign.name} is claimed by another session.")
        return
    t = load_task(campaign)
    if t and not t.get("url"):
        say("STOP: this task has no recorded upload. Use ops.py live after publishing.")
        return
    if t:
        directory = campaign / "previews" / "clips"
        directory.mkdir(parents=True, exist_ok=True)
        tools_lock.atomic_write(directory / f'{t["job"]}_completed.json',
                                json.dumps(t, indent=2, ensure_ascii=False))
        task_file(campaign).unlink()
        say(f"Scope card cleared for {campaign.name}.")
    else:
        say(f"No scope card on {campaign.name}.")
    claim = read_claim(campaign)
    if claim and claim.get("by") == by:
        (campaign / ".claim").unlink(missing_ok=True)


def cmd_next(campaign, by, pick=None):
    un = card_tool.unsubmitted_live(campaign)
    if un:
        say(f'RUN: python cr_submit.py "{campaign.name}" "{un[0]}"')
        return
    with tools_lock.exclusive(task_lock(campaign)):
        if claimed_by_other(campaign, by):
            say(f"STOP: {campaign.name} is claimed under label '{read_claim(campaign)['by']}'. Use that label for the same job.")
            return
        t = load_task(campaign)
        if t and t.get("url"):
            cmd_done(campaign, by)
            return
        if not any(p.suffix.lower() in fm.TEXT_EXT for p in fm.files_in(campaign / "campaign-rules")):
            say("STOP: save and read the full campaign rules before starting.")
            return
        c = read_claim(campaign)
        if not c or time.time() - c["time"] >= card_tool.CLAIM_HOURS * 3600:
            if not card_tool.claim(campaign, by, quiet=True):
                return
        card = card_tool.load_card(campaign)
        if not card:
            card = card_tool.draft_card(campaign)
            card_tool.save_card(campaign, card)
    mine = [d for d in tools_lock.busy() if str(d.get("campaign", "")).lower() in
            (str(campaign).lower(), campaign.name.lower())]
    if mine:
        say(f"WAIT: {mine[0]['what']} is running (pid {mine[0]['pid']}).")
        return
    cmd = f'python ops.py {{}} "{campaign.name}" --by "{by}"'
    if t and not t.get("job"):
        say("STOP: legacy task has no pinned scan. Confirm the original pick and resave with --scan.")
        return
    if t and t.get("final"):
        if not final_current(campaign, t):
            say("RUN: " + cmd.format("build"))
        elif not t.get("channel"):
            say("RUN: " + cmd.format("channels"))
        else:
            outstanding = card_tool.pending_uploads(campaign.parent)
            if outstanding:
                other, url = outstanding[0]
                say(f'UPLOAD WAIT: verify the outstanding Content Rewards submission first.',
                    f'RUN: python cr_submit.py "{other}" "{url}"')
                return
            if time.time() - card.get("live_checked_at", 0) >= card_tool.LIVE_HOURS * 3600:
                say("RUN: check all live campaign rules before uploading.",
                    f'After checking them, run python campaign.py live-checked "{campaign.name}".')
                return
            channel = t["channel"]
            profile = next(p for p, names in PROFILE_CHANNELS.items() if channel in names)
            say(f'RUN: {cmd.format("upload-check")}  (channel "{channel}", profile {profile})')
        return
    if t:
        state = task_state(campaign, t)
        if state.get("steps", {}).get("report", {}).get("done") and plan_current(state):
            say(f'WAIT: show the owner {state["steps"]["report"]["report"]}.',
                f'After final approval run {cmd.format("final")}. If the owner also confirms a channel, include --channel "<channel>".')
            return
        if state.get("checks_last", {}).get("ok") is False and plan_current(state) and state.get("accept") == t.get("accept"):
            say(f'WAIT: show the unresolved checks in {state["report_path"]}. Apply owner tweaks or record an accepted check.')
            return
        say("RUN: " + cmd.format("build"))
        return
    topics = newest_topics(campaign)
    if topics:
        present_pick(campaign, topics, cmd, pick)
    else:
        vids = campaign / "resource-materials" / "videos.txt"
        if vids.is_file() and vids.read_text(encoding="utf-8").strip():
            say("RUN: " + cmd.format("scan"))
        else:
            say(f"STOP: no source links are listed in {vids}.")


def present_pick(campaign, topics, cmd, pick):
    scripts = json.loads(topics.read_text(encoding="utf-8"))["scripts"]
    completed = {p.stem.removesuffix("_completed")
                 for p in (campaign / "previews" / "clips").glob("*_completed.json")}
    available = [s for s in scripts
                 if hashlib.sha256(f"{topics.name}:{script_id(s)}".encode()).hexdigest()[:16] not in completed]
    if pick:
        available = [s for s in available if s["rank"] == pick]
    if not available:
        say("WAIT: no remaining pick at that rank. Use an approved new source or request another available rank.")
        return
    script = available[0]
    rank = script["rank"]
    say(f'Moment {rank} of {len(scripts)} — {script["name"]} | {script.get("angle", "")}',
        f'Source: {script.get("source_url", "")}', "Hooks:",
        *[f"- {hook}" for hook in dict.fromkeys([script["hook"], *script.get("hook_options", [])])],
        "Dialogue:",
        *[f'- {line["source_start_s"]:.1f}s | {line.get("speaker") or "Unknown speaker"} (inferred): {line["text"]}'
          for line in script.get("lines", [])])
    say("WAIT: show this moment only. Edit when the owner says edit.",
        f'RUN after edit approval: {cmd.format("task")} --scan "{topics.name}" --pick {rank} --build',
        'Add --hook only for an owner-selected alternative. Add --broll only if requested.')
    following = next((s["rank"] for s in scripts if s["rank"] > rank), None)
    if following:
        say(f'If the owner asks for the next moment: {cmd.format("next")} --pick {following}')


def task_state(campaign, t):
    files = list((campaign / "previews" / "clips").glob(f'*_{t["job"]}_state.json'))
    return json.loads(files[0].read_text(encoding="utf-8")) if files else {}


def plan_current(state):
    path = Path(state.get("steps", {}).get("plan", {}).get("plan", ""))
    return path.is_file() and state.get("plan_digest") == fingerprint(path)


def final_current(campaign, t):
    file = Path(t["final"])
    return file.is_file() and fingerprint(file) == t.get("final_digest") and plan_current(task_state(campaign, t))


def mutate_approval(campaign, a):
    t = load_task(campaign) or {}
    if a.cmd == "live":
        if not a.url or not card_tool._norm_url(a.url).startswith("yt:"):
            fm.fail("STOP: provide the live YouTube URL with --url.")
        if t.get("url") and card_tool._norm_url(t["url"]) != card_tool._norm_url(a.url):
            fm.fail("STOP: this task already has a different live URL.")
        card_tool.log(campaign, "live", a.url)
        if t.get("job"):
            t["url"] = a.url
            save_task(campaign, t)
        try:
            card_tool.live(campaign, a.url)
        finally:
            run_tool("cr_submit.py", campaign.name, a.url)
        if t.get("job") and not card_tool.unsubmitted_live(campaign):
            cmd_done(campaign, getattr(a, "by", (read_claim(campaign) or {}).get("by", "session")))
        return
    if not t.get("job") or t.get("url"):
        fm.fail("STOP: this action needs an active task without a recorded upload.")
    state = task_state(campaign, t)
    if a.cmd == "final":
        upload = state.get("steps", {}).get("build", {}).get("upload")
        file = Path(a.file or upload or "").resolve()
        if not upload or Path(upload).resolve() != file or not file.is_file() or not plan_current(state) or not state.get("steps", {}).get("report", {}).get("done"):
            fm.fail("STOP: approve the current upload MP4 named in the completed review card.")
        t.update(final=str(file), final_digest=fingerprint(file))
        t.pop("channel", None)
        if getattr(a, "channel", None):
            t["channel"] = approved_channel(a.channel)
        save_task(campaign, t)
        card_tool.log(campaign, "final", file)
        return
    if not t.get("final") or not final_current(campaign, t):
        fm.fail("STOP: the current export needs final approval.")
    if a.cmd == "channel":
        t["channel"] = approved_channel(a.channel)
        save_task(campaign, t)
        return
    if not t.get("channel"):
        fm.fail("STOP: record the owner's channel approval first.")
    if a.cmd == "upload-check":
        plan = json.loads(Path(state["steps"]["plan"]["plan"]).read_text(encoding="utf-8"))["clips"][0]
        if not card_tool.check(campaign, t["final"], plan["title"], plan["caption"], "youtube",
                               channel=t["channel"], channel_confirmed=True, approved_job=True):
            raise SystemExit(1)
        profile = next(p for p, names in PROFILE_CHANNELS.items() if t["channel"] in names)
        say(f'Channel: {t["channel"]} ({profile})', f'Approved file: {t["final"]}',
            f'Title: {plan["title"]}', f'Description: {plan["caption"]}')
        say(f'Run python campaign.py ip "{campaign.name}" immediately before opening upload or attaching the file, '
            "and again immediately before pressing Publish. Continue only on a verified US IP.")
        say(f'Immediately when live: python ops.py live "{campaign.name}" --by "{a.by}" --url "<url>".')
        return


def approved_channel(channel):
    if not any(channel in channels for channels in PROFILE_CHANNELS.values()):
        fm.fail("STOP: choose an owner-approved channel from ops.py channels.")
    return channel


def run_tool(*args):
    result = subprocess.run([sys.executable, "-X", "utf8", *map(str, args)], cwd=ROOT)
    if result.returncode:
        raise SystemExit(result.returncode)


def cmd_scan(campaign):
    import topic_scan

    source_list = campaign / "resource-materials" / "videos.txt"
    urls = list(dict.fromkeys(line.strip() for line in source_list.read_text(encoding="utf-8").splitlines()
                             if line.strip().startswith(("http://", "https://"))))
    if not urls or any(not topic_scan.source_id(url) for url in urls):
        fm.fail("STOP: list the approved YouTube source links in videos.txt.")
    directory = campaign / "previews" / "sources"
    directory.mkdir(parents=True, exist_ok=True)
    manifests = []
    with tools_lock.exclusive(task_lock(campaign).with_name("scan.lock")):
        for url in urls:
            video_id = topic_scan.source_id(url)
            video = directory / f"{video_id}.mp4"
            manifest = directory / f"{video_id}.moments.json"
            if not video.is_file():
                subprocess.run(["yt-dlp", "--no-playlist", "-f", "bv*+ba/b", "--merge-output-format", "mp4",
                                "--remux-video", "mp4", "-o", str(directory / f"{video_id}.%(ext)s"), url], check=True)
            stat = video.stat()
            cached = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
            if (cached.get("size"), cached.get("mtime_ns"), cached.get("url")) != (stat.st_size, stat.st_mtime_ns, url):
                run_tool("gemini_watch.py", video, "--source-url", url, "--out", manifest)
            manifests.extend(["--moments", manifest])
        run_tool("topic_scan.py", campaign.name, *urls, *manifests)


def cmd_build(campaign):
    t = load_task(campaign) or {}
    if not t.get("job") or t.get("url") or (t.get("final") and final_current(campaign, t)):
        fm.fail("STOP: use ops.py next to find the current action.")
    if t.get("final"):
        for key in ("final", "final_digest", "channel"):
            t.pop(key, None)
        save_task(campaign, t)
    scan = scan_path(campaign, t["scan"])
    script = next((s for s in json.loads(scan.read_text(encoding="utf-8"))["scripts"] if s["rank"] == t["pick"]), None)
    if not script or script_id(script) != t["script_id"]:
        fm.fail("STOP: the approved scan changed. Review the original source and pick.")
    args = ["make_clip.py", campaign.name, scan, "--pick", t["pick"], "--job", t["job"]]
    for key in ("hook", "title"):
        if t.get(key):
            args.extend([f"--{key}", t[key]])
    for check in t.get("accept", []):
        args.extend(["--accept", check])
    if t.get("broll"):
        args.append("--broll")
    run_tool(*args)


def check_work_ready(campaign, by):
    claim = read_claim(campaign)
    if not claim or claim["by"] != by or time.time() - claim["time"] >= card_tool.CLAIM_HOURS * 3600:
        fm.fail("STOP: acquire or renew the campaign claim with ops.py next.")
    if not card_tool.load_card(campaign) or not any(
            p.suffix.lower() in fm.TEXT_EXT for p in fm.files_in(campaign / "campaign-rules")):
        fm.fail("STOP: save and read all campaign rules first.")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="The next-command dispatcher for any coding agent")
    ap.add_argument("cmd", choices=["next", "task", "channels", "done", "scan", "build", "final", "channel", "upload-check", "live"])
    ap.add_argument("campaign")
    ap.add_argument("--by", default="session", help="the session label for the claim")
    ap.add_argument("--pick", type=int)
    ap.add_argument("--hook")
    ap.add_argument("--title")
    ap.add_argument("--accept", action="append", default=[])
    ap.add_argument("rest", nargs="*", help="task note (the owner's words)")
    ap.add_argument("--scan")
    ap.add_argument("--build", action="store_true", help="build immediately after recording the approved pick")
    ap.add_argument("--broll", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--file")
    ap.add_argument("--channel")
    ap.add_argument("--url")
    a = ap.parse_intermixed_args()
    if a.campaign.startswith(("http://", "https://")):
        from cr_submit import campaign_url
        url = a.campaign.split("?", 1)[0].rstrip("/")
        campaign = next((folder for folder in ROOT.iterdir()
                         if (folder / "campaign-rules").is_dir() and campaign_url(folder) == url), None)
        if campaign is None:
            fm.fail("STOP: set up this campaign folder from templates/campaign, save its full rules and source links, then run ops.py next.")
    else:
        campaign = fm.find_campaign(a.campaign)
    if a.cmd == "next":
        cmd_next(campaign, a.by, a.pick)
    elif a.cmd == "channels":
        cmd_channels(campaign)
    elif a.cmd in ("scan", "build"):
        with tools_lock.exclusive(task_lock(campaign)):
            check_work_ready(campaign, a.by)
            if a.cmd == "build":
                cmd_build(campaign)
            else:
                cmd_scan(campaign)
        if a.cmd == "scan":
            cmd_next(campaign, a.by)
    else:
        with tools_lock.exclusive(task_lock(campaign)):
            if claimed_by_other(campaign, a.by):
                fm.fail("STOP: another session owns this campaign.")
            if a.cmd == "task":
                if a.build:
                    check_work_ready(campaign, a.by)
                cmd_task(campaign, a)
                if a.build:
                    cmd_build(campaign)
            elif a.cmd == "done":
                cmd_done(campaign, a.by)
            else:
                mutate_approval(campaign, a)


if __name__ == "__main__":
    main()
