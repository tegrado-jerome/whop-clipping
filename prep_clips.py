"""Get shortlisted moments ready while the owner picks: python prep_clips.py "<campaign>" <pick> [<pick> ...]

Started in the background by find_moments.py when a shortlist is saved. For each pick: the preview clip is cut,
Whisper hears it (saved in .cache/whisper/) and the voice is cleaned (saved in previews/clean/), so the build
skips those first-time steps (~3 min a clip). Runs at low priority with no window. While it runs,
previews/prep.lock holds its process id; a build (edit_template.py) lets it finish its current clip, then stops it.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOW = 0x00004000 | 0x08000000  # BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW


def lock_file(campaign):
    return Path(campaign) / "previews" / "prep.lock"


def start(campaign, picks):
    """Launch the prep in the background (no window, low priority); returns at once."""
    log = open(Path(campaign) / "previews" / "prep.log", "w", encoding="utf-8")
    subprocess.Popen([sys.executable, str(ROOT / "prep_clips.py"), str(Path(campaign).name), *map(str, picks)],
                     cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=LOW)


def running(campaign):
    """True while a prep for this campaign is still working."""
    f = lock_file(campaign)
    if not f.is_file():
        return False
    pid = f.read_text().strip()
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return pid.isdigit() and pid in out and "python" in out.lower()  # a reused id (old lock) is not a prep


def wait(campaign, say):
    """Before a build: the prep finishes the clip it is on, then stops (the build does the rest itself)."""
    if running(campaign):
        say("  Background prep: finishing its current clip, then stopping...")
        stop_file(campaign).touch()
        while running(campaign):
            time.sleep(3)
    stop_file(campaign).unlink(missing_ok=True)


def stop_file(campaign):
    return Path(campaign) / "previews" / "prep.stop"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import edit_from_reference as ed
    import edit_template as et
    import find_moments as fm
    import reference_analysis as ra
    import word_check as wc
    campaign = fm.find_campaign(sys.argv[1])
    lock = lock_file(campaign)
    lock.write_text(str(os.getpid()))
    t0 = time.time()
    try:
        hints = wc.load_hints(campaign)
        stop_file(campaign).unlink(missing_ok=True)
        for spec in sys.argv[2:]:
            if stop_file(campaign).is_file():  # a build started: it needs the PC now
                fm.say("Stopped: a build started")
                break
            try:
                clip = ed.resolve_clips(campaign, [spec], t0)[0]
                ra.transcribe(clip["path"], hints)
                et.clean_voice(clip)
                fm.say(f"Pick {spec} ready: {clip['path'].name} ({fm.elapsed(t0)})")
            except BaseException as e:  # one bad pick never stops the others
                fm.say(f"Pick {spec} not prepared: {type(e).__name__}: {e}")
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
