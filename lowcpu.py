"""Keep the PC usable while clips build (owner 2026-11-26: CPU hit 100%).

Imported first by the editor scripts. It:
- runs this process and every child (ffmpeg, Whisper, Bandit) at below-normal priority, so the PC stays responsive,
- gives every ffmpeg call and the math libraries at most THREADS threads (about half the CPU),
- build_slot(): at most BUILD_SLOTS builds run at once across all sessions; the rest wait their turn.
Change with the env vars LOWCPU_THREADS and LOWCPU_SLOTS (default 2).
(A Windows job-object CPU cap was tried, but did not constrain child processes in the tested agent host.)
"""
import contextlib
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

THREADS = os.environ.get("LOWCPU_THREADS", str(max(2, (os.cpu_count() or 8) // 2)))
BUILD_SLOTS = int(os.environ.get("LOWCPU_SLOTS", "2"))
LOCKS = Path(__file__).resolve().parent / ".cache" / "build-slots"

for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(var, THREADS)

if sys.platform == "win32":
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL: children inherit it

_start = subprocess.Popen.__init__


def _init(self, args, *a, **kw):
    """ffmpeg gets '-threads N' as an output option (just before the output, its last argument)."""
    if isinstance(args, (list, tuple)) and args and Path(str(args[0])).stem.lower() == "ffmpeg" \
            and "-threads" not in args and len(args) > 2:
        args = [*args[:-1], "-threads", THREADS, args[-1]]
    _start(self, args, *a, **kw)


if not getattr(subprocess.Popen.__init__, "_lowcpu", False):
    _init._lowcpu = True
    subprocess.Popen.__init__ = _init


@contextlib.contextmanager
def build_slot(say=print):
    """Wait for a free build slot (shared by every session), hold it for the build."""
    import msvcrt
    LOCKS.mkdir(parents=True, exist_ok=True)
    told = False
    while True:
        for n in range(BUILD_SLOTS):
            f = open(LOCKS / f"slot{n}.lock", "a+")
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                f.close()
                continue
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                f.close()
            return
        if not told:
            say(f"Waiting for a build slot ({BUILD_SLOTS} builds already running in other sessions)...")
            told = True
        time.sleep(5)
