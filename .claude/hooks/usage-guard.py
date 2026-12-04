"""Keeps AI usage low without anyone doing anything (owner 2026-12-03).

Read:  a picture wider/taller than MAX_SIDE is shrunk to a temp copy first, and the AI reads that.
       Big strip sheets stay in the chat and are re-read on every later step, so this cuts cost a lot.
       A file name containing "_hd" is left full size (for sharpness checks).
Bash:  a foreground wait loop (sleep >= 15 s, until/while ... sleep) is blocked: each poll re-reads the
       whole chat. Background runs (run_in_background) are allowed, they notify when done.
"""

import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

MAX_SIDE = 1400
IMG = {".png", ".jpg", ".jpeg", ".webp"}
SLEEP = re.compile(r"(?:^|[;&|(]\s*)sleep\s+(\d+)")
LOOP = re.compile(r"\b(until|while)\b[\s\S]*\bsleep\b")


def emit(obj):
    print(json.dumps(obj))
    sys.exit(0)


def shrink(inp):
    path = inp.get("file_path") or ""
    p = Path(path)
    if p.suffix.lower() not in IMG or "_hd" in p.stem.lower() or not p.is_file():
        return
    from PIL import Image
    with Image.open(p) as im:
        w, h = im.size
        if max(w, h) <= MAX_SIDE:
            return
        st = p.stat()
        key = hashlib.sha1(f"{p.resolve()}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()[:16]
        out_dir = Path(tempfile.gettempdir()) / "claude-small-img"
        out_dir.mkdir(exist_ok=True)
        out = out_dir / f"{p.stem[:60]}_{key}{p.suffix.lower()}"
        if not out.exists():
            s = MAX_SIDE / max(w, h)
            small = im.convert("RGB") if p.suffix.lower() in (".jpg", ".jpeg") else im.copy()
            small = small.resize((round(w * s), round(h * s)), Image.LANCZOS)
            small.save(out, quality=90) if p.suffix.lower() in (".jpg", ".jpeg") else small.save(out)
    emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": f"usage-guard: picture shrunk {w}x{h} -> max {MAX_SIDE}px (name it *_hd* to keep full size)",
        "updatedInput": {**inp, "file_path": str(out)},
    }})


def no_polling(inp):
    if inp.get("run_in_background"):
        return
    cmd = inp.get("command") or ""
    long_sleep = any(int(n) >= 15 for n in SLEEP.findall(cmd))
    if long_sleep or LOOP.search(cmd):
        emit({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "usage-guard: no foreground waiting/polling (every poll re-reads the whole chat). "
                "Start the long job with run_in_background=true and end your turn: you are re-invoked "
                "automatically when it finishes. To wait on a condition, run the until-loop itself with "
                "run_in_background=true."),
        }})


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    tool, inp = data.get("tool_name"), data.get("tool_input") or {}
    try:
        if tool == "Read":
            shrink(inp)
        elif tool == "Bash":
            no_polling(inp)
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
