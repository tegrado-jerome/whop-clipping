"""Phone alerts on ntfy, titled WHOP CLIPPING. Own topic in secrets/ntfy_topic.txt.

    python notify.py "Live: <title> <link>"          # normal ping
    python notify.py --urgent "Stopped: CAPTCHA on CR"
"""

import sys
import urllib.request
from datetime import datetime
from pathlib import Path

TOPIC_FILE = Path(__file__).resolve().parent / "secrets" / "ntfy_topic.txt"


def send(text, urgent=False, click=None):
    """True when ntfy accepted it. Never raises: a failed ping must not stop a run."""
    if not TOPIC_FILE.is_file():
        return False
    stamp = datetime.now().strftime("%I:%M %p").lstrip("0")
    headers = {"Title": "WHOP CLIPPING", "Priority": "5" if urgent else "3",
               "Tags": "rotating_light" if urgent else "bell"}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(f"https://ntfy.sh/{TOPIC_FILE.read_text(encoding='utf-8').strip()}",
                                 data=f"[{stamp}]\n{text}".encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return 200 <= r.status < 300
    except OSError:
        return False


if __name__ == "__main__":
    args = sys.argv[1:]
    urgent = "--urgent" in args
    text = " ".join(a for a in args if a != "--urgent") or "Test: WHOP CLIPPING alerts work."
    ok = send(text, urgent)
    print("sent" if ok else "not sent")
    sys.exit(0 if ok else 1)
