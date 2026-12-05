"""One-time-per-session broadcast of critical owner workflow rules to all Claude Code sessions.

Fires once per (session_id, NOTICE_ID) on UserPromptSubmit or PreToolUse so both
already-open and newly-started Claude Code sessions immediately receive the latest
hard rules without burning tokens on repeated calls.
"""

import json
import sys
import tempfile
from pathlib import Path

NOTICE_ID = "2026-12-05-cr-submit-and-channel-v1"
NOTICE = (
    "[OWNER HARD DIRECTIVE 2026-12-05 — STRICT WORKFLOW FOR ALL SESSIONS]\n"
    "1. UPLOAD = IMMEDIATE CONTENT REWARDS SUBMIT (NON-NEGOTIABLE): Submitting the live link "
    "to Content Rewards (same profile, verify on /c/submissions, run `python campaign.py log "
    "\"<campaign>\" submitted <url>`) is a mandatory part of EVERY upload. NEVER stop at "
    "\"uploaded\", NEVER end your turn, and NEVER start another upload while any live upload "
    "is unsubmitted (`campaign.py check` now blocks on unsubmitted live uploads).\n"
    "2. ALWAYS DISCUSS & CONFIRM CHANNEL WITH OWNER BEFORE UPLOADING: NEVER pick a channel "
    "and upload on your own (replaces the old 11-29 \"say it in 1 line\" rule). Always propose "
    "the target niche channel(s) and wait for the owner's explicit confirmation first. "
    "`campaign.py check` now requires `--channel \"<name>\" --channel-confirmed`."
)


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    event = data.get("hook_event_name") or ""
    if event not in ("UserPromptSubmit", "PreToolUse", "SessionStart"):
        sys.exit(0)
    sid = str(data.get("session_id") or "default").replace("/", "_").replace("\\", "_")[:64]
    marker_dir = Path(tempfile.gettempdir()) / "claude-workflow-notice"
    marker_dir.mkdir(exist_ok=True)
    marker = marker_dir / f"{NOTICE_ID}_{sid}.seen"
    if marker.exists():
        sys.exit(0)
    try:
        marker.write_text("1", encoding="utf-8")
    except OSError:
        pass
    out = {"hookEventName": event, "additionalContext": NOTICE}
    if event == "PreToolUse":
        out["permissionDecision"] = "allow"
    print(json.dumps({"hookSpecificOutput": out}))
    sys.exit(0)


if __name__ == "__main__":
    main()
