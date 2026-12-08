"""Code freeze while the tools run (audit 2026-11-29: editor changes mid-build broke sessions; another session
rewrote prebuild.py mid-run).

Every run of edit_template.py (builds, briefs, --check-only), prebuild.py, topic_scan.py, broll_finder.py and
context_clip.py holds a lock. Before changing tool or editor code:

    python tools_lock.py check     OK = tool/editor code may be changed; BUSY = a tool runs (wait for it)
"""
import contextlib
import ctypes
import json
import os
import sys
import time
import tempfile
from pathlib import Path

LOCKS = Path(__file__).resolve().parent / ".cache" / "building"


@contextlib.contextmanager
def exclusive(path, *, wait=False):
    """Non-blocking OS lock, released even if the owning process exits."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if not wait:
                            raise
                        time.sleep(0.5)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"WAIT: {path.stem} is busy. Try again after the current command finishes.")
        yield


def atomic_write(path, content):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
        except BaseException:
            handle.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def alive(pid):
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


@contextlib.contextmanager
def building(campaign, what):
    LOCKS.mkdir(parents=True, exist_ok=True)
    f = LOCKS / f"{os.getpid()}.json"
    if f.is_file():  # this process holds it already (a tool run from inside another): the outer one frees it
        yield
        return
    f.write_text(json.dumps({"pid": os.getpid(), "campaign": str(campaign), "what": what, "since": time.time()}),
                 encoding="utf-8")
    try:
        yield
    finally:
        f.unlink(missing_ok=True)


def held(campaign, what, fn):
    """fn() run while holding the lock (the tools' __main__)."""
    with building(campaign, what):
        return fn()


def busy():
    """The tool runs going on now (stale locks of ended processes are removed)."""
    out = []
    for f in sorted(LOCKS.glob("*.json")) if LOCKS.is_dir() else []:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if alive(int(d["pid"])):
            out.append(d)
        else:
            f.unlink(missing_ok=True)
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.argv[1:] != ["check"]:
        sys.exit(__doc__)
    now = busy()
    for d in now:
        print(f"BUSY: {d['campaign']} {d['what']} (pid {d['pid']}, since {time.strftime('%H:%M', time.localtime(d['since']))})")
    print("OK: nothing runs, tool and editor code may be changed" if not now else "Wait: do not change tool or editor code now")
    sys.exit(1 if now else 0)
