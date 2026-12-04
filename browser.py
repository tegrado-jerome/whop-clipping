"""The agent's own Chrome: a separate window and profile used by cr_submit.py.

Usage:
    python browser.py           # start it (minimized) if it is not running
    python browser.py signin    # start it on screen with the Content Rewards login, for the one-time sign-in

The profile lives in .browser-profile/ and stays signed in. Chrome listens for automation on
127.0.0.1 only. Your own Chrome and its profiles are never touched.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / ".browser-profile"
PORT = int(os.environ.get("AGENT_BROWSER_PORT", "9333"))
CDP = f"http://127.0.0.1:{PORT}"
CHROME = Path(os.environ.get("CHROME_EXE", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
SIGNIN_URL = "https://contentrewards.com/"


def running():
    try:
        with urllib.request.urlopen(f"{CDP}/json/version", timeout=2) as r:
            return json.load(r).get("Browser")
    except OSError:
        return None


def start(show=False, url="about:blank"):
    if running():
        return
    if not CHROME.is_file():
        sys.exit(f"Chrome not found at {CHROME}. Set CHROME_EXE.")
    PROFILE.mkdir(exist_ok=True)
    args = [str(CHROME), f"--user-data-dir={PROFILE}", f"--remote-debugging-port={PORT}",
            "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check"]
    if not show:
        args.append("--start-minimized")
    subprocess.Popen(args + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    for _ in range(40):
        if running():
            return
        time.sleep(0.5)
    sys.exit(f"Chrome did not open its automation port {PORT}. Close any Chrome using {PROFILE} and retry.")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "start"
    if cmd == "signin":
        was = running()
        start(show=True, url=SIGNIN_URL)
        print("Agent browser is open." if not was else "Agent browser was already running; use its window.")
        print("Sign in to Whop / Content Rewards there once. The login stays in .browser-profile/.")
        return
    if cmd == "start":
        start()
        print(f"Agent browser running: {running()} on {CDP} (profile {PROFILE})")
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
