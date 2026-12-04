"""One line per step of every long build or scan, so "what is running?" is answered at once:

    <edits dir>/progress.txt   ->   "<time> <campaign> <step> <n/m>"

    python progress.py        shows the last 15 lines

Every step logs its START and its DONE ("<step> start" ... "<step> done (<took>)", or `with progress.step(...)`),
so retro.py measures the real step time and reports the idle time between steps on its own.
"""
import contextlib
import os
import sys
import time
from pathlib import Path

FILE = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping")) / "progress.txt"
KEEP = 400  # lines kept (the file never grows past this)


def log(campaign, step, n=None, m=None):
    name = getattr(campaign, "name", campaign)
    count = f" {n}/{m}" if n is not None and m is not None else ""
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        lines = FILE.read_text(encoding="utf-8").splitlines()[-KEEP:] if FILE.is_file() else []
        lines.append(f"{time.strftime('%m-%d %H:%M:%S')} {name} {step}{count}")
        FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:  # a busy file must never stop a build
        pass


@contextlib.contextmanager
def step(campaign, name):
    """with progress.step(campaign, "context clip x"): ... -> "<name> start" and "<name> done (12 s)" (or "failed")."""
    t0 = time.time()
    log(campaign, f"{name} start")
    ok = False
    try:
        yield
        ok = True
    finally:
        log(campaign, f"{name} {'done' if ok else 'failed'} ({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("\n".join(FILE.read_text(encoding="utf-8").splitlines()[-15:]) if FILE.is_file() else "no progress yet")
