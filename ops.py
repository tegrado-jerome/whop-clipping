"""THE one command a session runs: it reads the repo's own state and prints THE next command to run.

Made for cheap models and any CLI (owner 2026-12-05): the model never decides what to do next, it
runs `ops.py next`, executes the printed command, relays what the block says, and stops on anything
the block does not cover. The workflow state lives in the repo (.claim, card.json, status.md,
previews/, .task), never in the chat.

    python ops.py next "<campaign>" [--by <session label>]   # print THE next command + context
    python ops.py task "<campaign>" --pick N [--hook "..."] [--title "..."] [--accept CHECK]... [note]
                                                             # record the owner's decision as the scope card
    python ops.py done "<campaign>"                         # the task's clip is final/live: clear the card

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


def cmd_done(campaign):
    if claimed_by_other(campaign, "task-writer"):
        say(f"STOP: {campaign.name} is claimed by another session - ask the owner before clearing its scope card.")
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
            vids.read_text(encoding="utf-8").strip() else "(add the episode links to resource-materials/videos.txt)"
        if t and t.get("pick"):
            say(f"SCOPE CARD WAITING (pick {t['pick']}) but there is no topics scan to build from yet.")
        say("RUN:  fetch the episode (best quality) for: " + first,
            '      then:  python gemini_watch.py "<downloaded episode>"   (background; free key, no VPN)',
            f'      then:  python topic_scan.py "{campaign.name}"        (the code gate picks the top 3)')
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
        say(f"Every pick of {topics.stem} is built: show the owner the finals' reports (one block each,",
            "HUMAN items only) - they approve a final, then propose the channel and WAIT for their ok,",
            "then the phone/publish path, then IMMEDIATELY the CR submit (ops prints it when live).")
        return
    say(f"RELAY to the owner: the 3 picks from {topics.stem}.md (main point + 5 hooks + the text",
        "sequence, one block per pick, nothing added). Wait for their pick + hook, then:",
        f'RUN:  python ops.py task "{campaign.name}" --pick N --hook "..." [owner note]')
    # 8. finals waiting for upload = the owner confirms the channel first (owner 12-05, HARD)
    finals = [ln for ln in card_tool.status_lines(campaign, 40) if "| final |" in ln]
    if finals:
        say("A final is approved and not uploaded: propose the niche channel(s) to the owner and WAIT",
            "for their explicit ok (2 h gap / max 3/day / never off-niche), then the phone/publish path,",
            "then IMMEDIATELY the CR submit (ops prints it once the clip is live).")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="The next-command dispatcher for any coding agent")
    ap.add_argument("cmd", choices=["next", "task", "done"])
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
     "done": lambda: cmd_done(campaign)}[a.cmd]()


if __name__ == "__main__":
    main()
