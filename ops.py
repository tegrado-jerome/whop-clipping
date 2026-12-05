"""THE one command a session runs: it reads the repo's own state and prints THE next command to run.

Made for cheap models and any CLI (owner 2026-12-05): the model never decides what to do next, it
runs `ops.py next`, executes the printed command, relays what the block says, and stops on anything
the block does not cover. The workflow state lives in the repo (.claim, card.json, status.md,
previews/, .task), never in the chat.

    python ops.py next "<campaign>" [--by <session label>]   # print THE next command + context
    python ops.py task "<campaign>" --pick N [--hook "..."] [--title "..."] [--accept CHECK]... [note]
                                                             # record the owner's decision as the scope card
    python ops.py channels "<campaign>"                      # list channels, Chrome profiles, today's counts + exact upload cmds
    python ops.py done "<campaign>"                          # the task's clip is final/live: clear the card

Rules baked in: claim before work; the owner approves cards/picks/finals/channels; a live upload is
submitted to Content Rewards BEFORE anything else; max 2 renders per clip (make_clip enforces it);
never hand-edit plan JSON (plan_schema fails on any bad key); never poll - check once when useful.
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import campaign as card_tool
import find_moments as fm
import tools_lock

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
    say("",
        "RELAY to the owner: propose the best 1-2 niche channels from above and WAIT for their explicit OK.",
        "AFTER owner confirms <CHANNEL> (and BEFORE opening Studio or uploading):",
        f'  1. python campaign.py ip "{campaign.name}"',
        f'  2. python campaign.py check "{campaign.name}" "<FINAL_MP4>" --title "<TITLE>" --description "<DESC>" --channel "<CHANNEL>" --channel-confirmed',
        f'  3. Upload via Studio in that channel\'s Chrome profile (or: python publish.py "{campaign.name}" --youtube "<FINAL_MP4>" --channel-confirmed)',
        f'  4. MANDATORY IMMEDIATELY ONCE LIVE (NEVER FAIL THIS, NEVER END TURN BEFORE THIS):',
        f'     python campaign.py live "{campaign.name}" "<LIVE_URL>"',
        f'     python cr_submit.py "{campaign.name}" "<LIVE_URL>"',
        f'     python campaign.py log "{campaign.name}" submitted "<LIVE_URL>"',
        '     Then verify on /c/submissions BEFORE ending your turn or starting another upload.')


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
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return None  # corrupt = treat as unclaimed


def load_task(campaign):
    f = task_file(campaign)
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None


def newest_topics(campaign):
    files = sorted((campaign / "previews" / "topics").glob("*.json"))
    return files[-1] if files else None


def cmd_task(campaign, a):
    if claimed_by_other(campaign, "task-writer"):
        say(f"STOP: {campaign.name} is claimed by another session - ask the owner before scoping work on it.")
        return
    t = {"time": time.strftime("%m-%d %H:%M"), "pick": a.pick, "hook": a.hook, "title": a.title,
         "accept": a.accept, "note": " ".join(a.rest).strip()}
    task_file(campaign).write_text(json.dumps(t, indent=2, ensure_ascii=False), encoding="utf-8")
    say(f"Scope card saved for {campaign.name}: " + json.dumps(t, ensure_ascii=False),
        "Now run:  python ops.py next \"" + campaign.name + "\"")


def cmd_done(campaign, by="task-writer"):
    if claimed_by_other(campaign, by):
        say(f"STOP: {campaign.name} is claimed by another session - ask the owner before clearing its scope card.")
        return
    un = card_tool.unsubmitted_live(campaign)
    if un:
        say(f"STOP: CANNOT finish {campaign.name} — {len(un)} LIVE upload(s) NOT submitted to Content Rewards yet!",
            "HARD RULE (NEVER FAIL THIS): submit to Content Rewards IMMEDIATELY after every upload:")
        for url in un:
            say(f'  RUN:  python cr_submit.py "{campaign.name}" {url}',
                f'  THEN: python campaign.py log "{campaign.name}" submitted {url}',
                "  THEN: verify on /c/submissions, then rerun ops.py done.")
        return
    if task_file(campaign).is_file():
        task_file(campaign).unlink()
        say(f"Scope card cleared for {campaign.name}.")
    else:
        say(f"No scope card on {campaign.name}.")
    say(f"Next:  python ops.py next \"{campaign.name}\"")


def cmd_next(campaign, by):
    # 1. the claim: no session works an owned campaign
    c = read_claim(campaign)
    if c and c.get("by") != by and time.time() - c.get("time", 0) < card_tool.CLAIM_HOURS * 3600:
        say(f"STOP: {campaign.name} is claimed by '{c['by']}' since "
            f"{time.strftime('%H:%M', time.localtime(c['time']))} - ask the owner; do not work on it.")
        return
    if not c:
        say(f'RUN:  python campaign.py claim "{campaign.name}" --by {by}',
            "       (it prints status.md; a claim WARNING means stop and ask the owner)",
            f'THEN:  python ops.py next "{campaign.name}" --by {by}')
        return
    # 2. the card: drafted, approved, fresh against the live page
    card = card_tool.load_card(campaign)
    if not card:
        say(f'RUN:  python campaign.py card "{campaign.name}"',
            "       then show the owner the card summary; approve ONLY after their ok, then:")
        return
    if not card.get("approved_by_owner"):
        say("STOP: the card is not approved by the owner yet. Show them the card summary;",
            '      after their ok run:  python campaign.py approve "' + campaign.name + '"')
        return
    age_h = (time.time() - card.get("live_checked_at", 0)) / 3600
    if age_h > card_tool.LIVE_HOURS:
        say("RUN (the ONE browser step, read-only): read the LIVE Content Rewards campaign page",
            "     (Browser MCP, the session's profile) + any new agency message; update the card if a rule changed;",
            '     a changed POSTING rule = tell the owner first, they approve again, then:',
            f'     python campaign.py live-checked "{campaign.name}" <what changed>')
        return
    # 3. a live upload is submitted to Content Rewards BEFORE anything else (owner 12-05, HARD)
    un = card_tool.unsubmitted_live(campaign)
    if un:
        for url in un:
            say(f"RUN:  python cr_submit.py \"{campaign.name}\" {url}",
                f'      then:  python campaign.py log "{campaign.name}" submitted {url}',
                "      then verify on /c/submissions. NEVER start another upload or step first (owner 12-05).")
        return
    # 4. a tool run in progress: wait, never poll
    busy = tools_lock.busy()
    mine = [d for d in busy if str(campaign) in d.get("campaign", "")]
    if mine:
        say(f"WAIT: {mine[0]['what']} is running (pid {mine[0]['pid']}, since "
            f"{time.strftime('%H:%M', time.localtime(mine[0]['since']))}).",
            "      Collect its result when it finishes (one progress.py check when useful); do not poll,",
            "      do not start a second build of the same campaign.")
        return
    # 5. the owner's scope card = the exact clip to build
    t = load_task(campaign)
    topics = newest_topics(campaign)
    if t and t.get("pick") and topics:
        parts = [f'python make_clip.py "{campaign.name}" "{topics.relative_to(campaign).as_posix()}" --pick {t["pick"]}']
        if t.get("hook"):
            parts.append(f'--hook "{t["hook"]}"')
        if t.get("title"):
            parts.append(f'--title "{t["title"]}"')
        for acc in t.get("accept") or []:
            parts.append(f'--accept "{acc}"')
        say("RUN:  " + " ".join(parts) + "     (background; it caps itself: 4 runs, 2 renders, then it stops)",
            f"SCOPE: {t['note'] or 'the owner picked #' + str(t['pick'])}",
            "TWEAKS: if the owner asks for a plan fix, NEVER edit JSON by hand — run:",
            f'        python plan_edit.py "{campaign.name}/previews/clips/plan_<clip>.json" --show   (then apply flags + rerun make_clip)',
            "RELAY: its report's HUMAN items to the owner, one block, nothing added.",
            "NEVER: hand-edit the plan JSON (ops rails fail unknown keys), rerun checks without a change,",
            "       or pick a channel yourself.")
        return
    if t and not t.get("pick"):
        say("SCOPE (owner): " + (t.get("note") or ""), "The pick number is missing:",
            f'RUN:  python ops.py task "{campaign.name}" --pick N [note]')
        return
    # 6. no scan yet: the exact starter commands
    if not topics:
        vids = campaign / "resource-materials" / "videos.txt"
        first = vids.read_text(encoding="utf-8").strip().splitlines()[0] if vids.is_file() and \
            vids.read_text(encoding="utf-8").strip() else ""
        if t and t.get("pick"):
            say(f"SCOPE CARD WAITING (pick {t['pick']}) but there is no topics scan to build from yet.")
        if first:
            out_tpl = f"{campaign.name}/resource-materials/%(title).80s [%(id)s].%(ext)s"
            say(f'RUN:  yt-dlp -f "bv*+ba/b" --merge-output-format mp4 -o "{out_tpl}" "{first}"',
                '      then:  python gemini_watch.py "<downloaded episode>"   (background; free key, no VPN)',
                f'      then:  python topic_scan.py "{campaign.name}"        (code gate + Whisper picks the top 3)')
        else:
            say(f"STOP: add the episode link(s) to {campaign.name}/resource-materials/videos.txt first, then rerun ops.py next.")
        return
    # 7. picks ready: relay them and wait for the owner's pick (unless every pick is already built)
    try:
        scripts = json.loads(topics.read_text(encoding="utf-8")).get("scripts") or []
    except ValueError:
        scripts = []
    slug = lambda s: re.sub(r"[^a-z0-9]+", "_", s.get("name", "").lower()).strip("_")[:20] or "clip"
    built = [s for s in scripts if (campaign / "previews" / "clips"
                                    / f"{slug(s)}_r{s.get('rank')}_state.json").is_file()]
    if scripts and len(built) >= len(scripts):
        say(f"Every pick of {topics.stem} is built: show the owner the finals' Owner Review Cards (HUMAN items only).",
            "If the owner approves a final, run:",
            f'  python campaign.py log "{campaign.name}" final "<FINAL_MP4>"',
            f'  python ops.py channels "{campaign.name}"   (propose niche channel & WAIT for owner OK)')
        return
    say(f"RELAY to the owner: the 3 picks from {topics.stem}.md (main point + 5 hooks + the text",
        "sequence, one block per pick, nothing added). Wait for their pick + hook, then:",
        f'RUN:  python ops.py task "{campaign.name}" --pick N --hook "..." [owner note]')
    # 8. finals waiting for upload = the owner confirms the channel first (owner 12-05, HARD)
    finals = [ln for ln in card_tool.status_lines(campaign, 40) if "| final |" in ln]
    if finals:
        say("A final is approved and not uploaded. Run this to propose the channel and WAIT for owner OK:",
            f'RUN:  python ops.py channels "{campaign.name}"')


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="The next-command dispatcher for any coding agent")
    ap.add_argument("cmd", choices=["next", "task", "channels", "done"])
    ap.add_argument("campaign")
    ap.add_argument("--by", default="session", help="the session label for the claim")
    ap.add_argument("--pick", type=int)
    ap.add_argument("--hook")
    ap.add_argument("--title")
    ap.add_argument("--accept", action="append", default=[])
    ap.add_argument("rest", nargs="*", help="task note (the owner's words)")
    a = ap.parse_args()
    campaign = fm.find_campaign(a.campaign)
    {"next": lambda: cmd_next(campaign, a.by),
     "task": lambda: cmd_task(campaign, a),
     "channels": lambda: cmd_channels(campaign),
     "done": lambda: cmd_done(campaign, a.by if a.by != "session" else "task-writer")}[a.cmd]()


if __name__ == "__main__":
    main()
