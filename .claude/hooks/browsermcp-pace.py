"""Human pace for the Browser MCP tool (mcp__browsermcp__browser).

PreToolUse: blocks page scripts, turns typed text into small uneven chunks, adds uneven pauses between steps.
PostToolUse: stops the agent on CAPTCHA / unusual-activity / sign-in checks.

Shared turn across Claude sessions: a call that acts on a page waits until no other call is acting,
plus a random 1-2.5 s gap, so two Chrome profiles never act in the same second. Read-only calls skip it.
"""

import json
import os
import random
import re
import sys
import time
from pathlib import Path

STOP = re.compile(r"captcha|unusual activity|verify (you are|it.s) (a )?human|are you a robot|suspicious|"
                  r"too many requests|try again later|confirm it.s you|account (is )?(locked|restricted)", re.I)
URL = re.compile(r"^https?://\S+$")
TEXT_CMD = re.compile(r'^(fill|type)\s*(.*?)\s*"((?:[^"\\]|\\.)*)"\s*(--submit)?\s*$', re.I)
READS = ("snapshot", "get ", "find ", "tab list", "screenshot", "console", "requests", "help", "browser ")
TURN = Path.home() / ".claude" / "browsermcp-turn.json"
MUTEX = TURN.with_suffix(".mutex")
MAX_WAIT_S = 100


def emit(obj):
    print(json.dumps(obj))
    sys.exit(0)


def pause(lo, hi):
    return f"wait {random.randint(lo, hi)}"


def chunks(text):
    i = 0
    while i < len(text):
        n = random.randint(1, 8)
        yield text[i:i + n]
        i += n


def typed(text):
    out = []
    for c in chunks(text):
        out += [f"type {json.dumps(c)}", pause(60, 420)]
        if random.random() < 0.08:
            out.append(pause(600, 1800))
    return out


def rewrite(lines):
    out = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        word = s.split(None, 1)[0].lower()
        if word == "eval":
            emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                  "permissionDecisionReason": "eval is blocked: page scripts are not real input. Use click/type."}})
        if word == "wait":
            out.append(s)  # waiting is not an action
            continue
        m = TEXT_CMD.match(s) if word in ("fill", "type") else None
        if word in ("fill", "type") and not m:
            emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                  "permissionDecisionReason": 'Put the text in double quotes: fill <target> "text" or type "text".'}})
        if m:
            target, text, submit = m.group(2).strip(), json.loads(f'"{m.group(3)}"'), bool(m.group(4))
            if URL.match(text) or len(text) <= 1:
                out.append(s)  # links are pasted, like a person would
            else:
                if word == "fill":
                    out += [f"click {target}", pause(250, 900), "press Control+A", pause(120, 400)]
                out += typed(text)
                if submit:
                    out += [pause(300, 1100), "press Enter"]
            out.append(pause(400, 1500))
            continue
        out.append(s)
        if any(s.startswith(r) for r in READS):
            continue  # reading the page is not an action
        if word in ("goto", "reload", "back", "forward") or s.startswith("tab new"):
            out.append(pause(1200, 3200))
        else:
            out.append(pause(400, 1400))
        if random.random() < 0.1:
            out.append(pause(1500, 3500))  # an occasional hesitation, so timing never settles into a pattern
    return out


def locked(fn):
    """Run fn on the turn file while holding a short cross-process mutex (mkdir is atomic)."""
    for _ in range(200):
        try:
            MUTEX.mkdir()
            break
        except FileExistsError:
            try:
                if time.time() - MUTEX.stat().st_mtime > 10:
                    MUTEX.rmdir()  # left behind by a crashed hook
            except OSError:
                pass
            time.sleep(0.05)
    try:
        try:
            turn = json.loads(TURN.read_text()) if TURN.exists() else {}
            if not isinstance(turn, dict):
                turn = {}
        except (ValueError, OSError):
            turn = {}  # a broken turn file must never stop the pace (it was all zero bytes 11-19 -> 12-03)
        new = fn(turn)
        if new is not None:
            tmp = TURN.with_suffix(".tmp")
            tmp.write_text(json.dumps(new))
            os.replace(tmp, TURN)  # atomic: a crash mid-write can't corrupt the file again
        return new
    finally:
        try:
            os.rmdir(MUTEX)
        except OSError:
            pass


def duration_s(lines):
    total = 0.0
    for s in lines:
        m = re.fullmatch(r"wait (\d+)", s)
        total += int(m.group(1)) / 1000 if m else (4 if s.split(None, 1)[0] in ("goto", "reload", "tab") else 1.5)
    return min(total + 5, 120)


def take_turn(owner, lines):
    """Wait for the shared turn; hold it until this call should be done (released early by PostToolUse)."""
    deadline = time.time() + MAX_WAIT_S
    gap = random.uniform(1.0, 2.5)
    while True:
        now = time.time()

        def claim(turn):
            held = turn.get("owner") not in (None, owner)
            if held and turn.get("until", 0) > now:
                return None
            last = max(turn.get("released", 0), turn.get("until", 0) if held else 0)
            if now < last + gap:
                return None
            return {"owner": owner, "until": now + duration_s(lines), "released": turn.get("released", 0)}

        if locked(claim):
            return True
        if now > deadline:
            return False
        time.sleep(random.uniform(0.2, 0.5))


def release(owner):
    def free(turn):
        if turn.get("owner") == owner:
            return {"owner": None, "until": 0, "released": time.time()}
        return None
    locked(free)


data = json.load(sys.stdin)
owner = data.get("tool_use_id") or data.get("session_id") or "?"
if data.get("hook_event_name") == "PostToolUse":
    text = json.dumps(data.get("tool_response", ""))
    try:
        release(owner)
    except Exception:
        pass  # the CAPTCHA / warning stop below must always run
    if STOP.search(text):
        emit({"decision": "block", "reason": "STOP: the page shows a CAPTCHA, warning or sign-in check. "
              "Touch nothing more in the browser and tell the owner now."})
    sys.exit(0)

cmds = (data.get("tool_input") or {}).get("commands", "")
lines = rewrite(cmds.splitlines())
acts = [x for x in lines if not x.startswith("wait") and not any(x.startswith(r) for r in READS)]
try:
    got_turn = take_turn(owner, lines) if acts else True
except Exception:
    got_turn = True  # turn file trouble: still send the human-paced commands below
if not got_turn:
    emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
          "permissionDecisionReason": "Another Chrome profile has been acting for over 100 s. Try this call again shortly."}})
emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
      "updatedInput": {"commands": "\n".join(lines)}}})
