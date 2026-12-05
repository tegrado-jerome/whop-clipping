"""Post a clip from the phone apps, ping ntfy when it is public, then submit it on Content Rewards in phone Chrome.

  python phone_post.py yt "<campaign>" <mp4> --account "Plot Twist Clips" --title "... #TJR" --sound "lofi hip hop" [--music 15] [--upload]
  python phone_post.py live <@handle> "<title>"                  # wait until the Short is public, ntfy "Live"
  python phone_post.py cr "<campaign>" <post-link> [--submit]     # Content Rewards in phone Chrome

Without --upload / --submit it stops right before the final button (a dry run) and backs out.
Human pace comes from phone.py (uneven pauses, random tap spots, chunked typing). Any warning or
CAPTCHA screen stops the run and sends an urgent ntfy.
"""

import argparse
import json
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import notify
import phone as ph

ROOT = Path(__file__).resolve().parent
YT = "com.google.android.youtube"
DANGER = re.compile(r"captcha|unusual activity|suspicious|verify (it'?s|you)|are you a robot|try again later|"
                    r"temporarily (locked|blocked)|community guidelines|restricted", re.I)


def stop(msg):
    notify.send(f"Stopped: {msg}", urgent=True)
    sys.exit(f"STOP: {msg}")


def texts():
    return [t for t, _, _ in ph.nodes()]


def guard(extra=()):
    """Stop at once on any warning screen (native UI text, plus OCR text for web pages)."""
    for t in list(texts()) + list(extra):
        if DANGER.search(t):
            stop(f"warning on screen: {t[:80]}")


def tap(text, timeout=8):
    hit = ph.find(text, timeout)
    if not hit:
        guard()
        stop(f"no '{text}' on screen")
    ph.tap_box(hit[0][1])
    ph.pause()


def has(text, timeout=4):
    return bool(ph.find(text, timeout))


def keys(*codes):
    ph.adb("shell", "input", "keyevent", *map(str, codes))
    ph.pause()


# ---------- YouTube ----------

def push(mp4):
    dest = "/sdcard/Movies/WhopClipping/" + re.sub(r"[^\w.-]", "_", Path(mp4).name)
    ph.adb("shell", "mkdir", "-p", "/sdcard/Movies/WhopClipping")
    ph.adb("push", str(Path(mp4).resolve()), dest)
    ph.adb("shell", "touch", dest)  # newest file, so it is the first tile in the gallery
    ph.adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", "file://" + dest)
    return dest


def yt_reset():
    """Leave any half-made Short without saving it, until the normal YouTube feed shows."""
    for _ in range(8):
        t = texts()
        if "Create" in t and "Home" in t and "Close camera" not in t:
            return
        for label in ("Discard edits", "Start over", "Close", "Exit editor", "Close camera", "Navigate up"):
            if label in t:
                tap(label)
                break
        else:
            keys(4)
        time.sleep(random.uniform(0.6, 1.2))
    stop("could not get back to the YouTube feed")


def yt_switch(account):
    tap("You")
    if ph.find(account, 2) and ph.find("View channel", 1):
        return
    tap("Accounts")
    for _ in range(4):
        if ph.find(account, 2):
            break
        ph.adb("shell", "input", "swipe", "540", str(random.randint(1450, 1600)), "540", str(random.randint(850, 1000)),
               str(random.randint(250, 450)))
        ph.pause()
    tap(account)
    tap("You")
    if not ph.find(account, 5):
        stop(f"could not switch to '{account}'")


def set_music(pct):
    """Drag the second Volume slider (the added sound) to about pct %."""
    for _ in range(3):
        levels = [(t, b) for t, b, _ in ph.nodes() if re.fullmatch(r"\d+%", t)]
        if len(levels) < 2:
            stop("volume sliders not found")
        t, b = levels[1]
        cur = int(t[:-1])
        if abs(cur - pct) <= 5:
            return cur
        y = b[3] + 84  # slider sits just under its label
        x0, x1 = 36, 1023
        sx, tx = x0 + (x1 - x0) * cur / 100, x0 + (x1 - x0) * pct / 100
        ph.adb("shell", "input", "swipe", str(int(sx)), str(y), str(int(tx + random.randint(-8, 8))),
               str(y + random.randint(-6, 6)), str(random.randint(300, 600)))
        ph.pause()
    stop("could not set the music volume")


def pick_sound(query):
    tap("Add sound")
    tap("Search")
    ph.main_steps([f"type:{query}"])
    time.sleep(random.uniform(0.8, 1.4))
    sugg = [b for t, b, _ in ph.nodes() if t.strip().lower() == f"trigger a new search with {query}".lower()]
    if sugg:
        ph.tap_box(sugg[0])
        ph.pause()
    else:
        keys(66)
    if not has("Official music", 8):  # Enter sometimes does nothing: tap the app's first suggestion row instead
        rows = [b for t, b, _ in ph.nodes() if t.strip().lower().startswith("trigger a new search with")]
        if rows:
            ph.tap_box(rows[0])
            ph.pause()
        if not has("Official music", 8):  # this tab only shows on a results page
            stop(f"sound search for '{query}' did not load")
    time.sleep(random.uniform(0.8, 1.5))
    # result rows only: full-width list rows (the "For you" carousel behind it also says "Shorts")
    rows = [(t, b) for t, b, c in ph.nodes() if c and b[0] == 0 and b[1] > 500 and re.search(r"[\d.]+[KM]? Shorts", t)]
    if not rows:
        stop(f"no sounds found for '{query}'")
    ph.tap_box(rows[0][1])  # top result = most relevant
    ph.pause()
    time.sleep(random.uniform(0.6, 1.4))  # the preview plays
    tap("Add this music to your video")
    if not has("Volume", 6) or has("Add this music to your video", 1):
        stop("sound was not added")
    return rows[0][0].split(",")[0]


def pub_campaign_name(a):
    import publish as pub
    return pub.fm.find_campaign(a.campaign).name


def rules_check(a):
    """Short rules gate before anything goes public: platform allowed, required hashtags, draft approval, length."""
    import publish as pub
    camp = pub.fm.find_campaign(a.campaign)
    import campaign as card_tool
    text = pub.rules_text(camp)
    problems = []
    if a.upload and not a.channel_confirmed:
        problems.append("get the owner's channel approval before uploading and pass --channel-confirmed")
    if a.upload and card_tool.pending_uploads(camp.parent):
        problems.append("verify outstanding Content Rewards submissions before uploading again")
    if not pub.platform_allowed(text, "youtube"):
        problems.append("rules don't list YouTube")
    for tag in pub.required_tags(text):
        if tag.lower() not in a.title.lower():
            problems.append(f"caption is missing {tag}")
    if pub.draft_rule(text):
        approved = {Path(e["clip"]).resolve() for e in pub.read_log() if e.get("type") == "draft_approved"}
        if Path(a.mp4).resolve() not in approved:
            problems.append("campaign needs draft approval first (python publish.py draft-approved)")
    side = Path(a.mp4).with_suffix(".json")
    if side.is_file():
        info = json.loads(side.read_text(encoding="utf-8"))
        if not 5 <= info.get("length_s", 15) <= 60:
            problems.append(f"length {info['length_s']} s")
        if info.get("skipped_for_rules"):
            print("left out for rules:", "; ".join(info["skipped_for_rules"]))
    if problems:
        stop("rules check failed: " + "; ".join(problems))
    print(f"rules check OK ({camp.name})")


def yt(a):
    rules_check(a)
    if a.upload:
        import campaign as card_tool
        if not card_tool.ip_gate(pub_campaign_name(a), "before opening YouTube", youtube=True)[0]:
            stop("YouTube requires a verified US IP")
    push(a.mp4)
    ph.adb("shell", "monkey", "-p", YT, "-c", "android.intent.category.LAUNCHER", "1")
    time.sleep(random.uniform(1.8, 2.8))
    guard()
    yt_reset()
    yt_switch(a.account)
    if a.upload and not card_tool.ip_gate(pub_campaign_name(a), "before selecting the video file", youtube=True)[0]:
        stop("YouTube requires a verified US IP")
    tap("Create")
    if has("Create from gallery", 4):  # newer app: gallery opens at once, tile 1 = camera, tile 2 = newest
        ph.adb("shell", "input", "tap", str(random.randint(420, 660)), str(random.randint(900, 1300)))
    else:
        tap("Import video from photo library")
        time.sleep(random.uniform(0.8, 1.5))
        ph.adb("shell", "input", "tap", str(random.randint(90, 270)), str(random.randint(700, 1020)))  # newest tile
    ph.pause()
    if not has("Selected Video", 4):
        stop("clip not selected in gallery")
    tap("Next")
    if not has("Add sound", 10):
        stop("Shorts editor did not open")
    sound = pick_sound(a.sound) if a.sound else None
    if sound:
        tap("Volume")
        got = set_music(a.music)
        tap("Done")
        if has("Drag to adjust sound", 3):  # the sound trim screen can open after Volume
            tap("Done")
        print(f"sound: {sound} at {got}%")
    tap("Next")
    tap("Caption your Short")
    ph.main_steps([f"type:{a.title} "])  # trailing space closes the hashtag list before anything else is tapped
    time.sleep(random.uniform(0.5, 1.0))
    keys(4)  # close keyboard
    field = [t for t, b, c in ph.nodes() if c and b[0] > 200 and t.strip().startswith(a.title.strip()[:20])]
    if not field or field[0].strip() != a.title.strip():
        stop(f"caption came out as {field[:1]}; editable on screen: {[(t[:60], b) for t, b, c in ph.nodes() if c and t.strip()][:12]}")
    if not has("Show more", 3):
        stop("details screen not shown")
    tap("Show more")
    time.sleep(random.uniform(0.6, 1.2))
    seen = [t for t, _ in ocr()]  # this part of the screen is not in the button list, so read it
    guard(seen)
    handle = next((t for t in seen if t.startswith("@")), "")
    if a.account not in seen:
        stop(f"posting channel is not {a.account}")
    i = seen.index("Visibility") if "Visibility" in seen else -1
    if i < 0 or "Public" not in seen[i + 1:i + 3]:
        stop("visibility is not Public")
    guard()
    print(json.dumps({"account": a.account, "handle": handle, "title": a.title, "sound": sound}))
    if not a.upload:
        print("dry run: stopping before Upload Short")
        yt_reset()
        ph.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        return
    rules_check(a)  # once more, right before it goes public
    import campaign as card_tool
    if not card_tool.ip_gate(pub_campaign_name(a), "right before Upload Short", youtube=True)[0]:
        yt_reset()
        ph.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        sys.exit("STOP: IP is not the campaign VPN country: upload waits (phone already pinged)")
    tap("Upload Short")
    time.sleep(random.uniform(2, 3.5))
    guard()
    url = live(argparse.Namespace(handle=handle, title=a.title))
    import ops
    campaign = ops.fm.find_campaign(a.campaign)
    with ops.tools_lock.exclusive(ops.task_lock(campaign)):
        ops.mutate_approval(campaign, argparse.Namespace(cmd="live", url=url))


# ---------- live check (public only, no login) ----------

def live(a):
    want = a.title.split("#")[0].strip().lower()
    for _ in range(40):  # about 20 min
        out = subprocess.run(["yt-dlp", "--flat-playlist", "--playlist-end", "5", "--print", "%(title)s\t%(url)s",
                              f"https://www.youtube.com/{a.handle}/shorts"], capture_output=True, text=True).stdout
        for line in out.splitlines():
            title, _, url = line.partition("\t")
            if want and want in title.lower():
                notify.send(f"Live: {title}\n{url}", click=url)
                print(url)
                return url
        time.sleep(random.uniform(25, 40))
    stop(f"'{a.title}' not public on {a.handle} after 20 min")


# ---------- Content Rewards (phone Chrome, web page = OCR) ----------

_ocr = []


def ocr():
    import easyocr
    if not _ocr:
        _ocr.append(easyocr.Reader(["en"], gpu=False, verbose=False))
    png = ph.adb("exec-out", "screencap", "-p", binary=True)
    return [(t, [int(min(p[0] for p in box)), int(min(p[1] for p in box)), int(max(p[0] for p in box)),
                 int(max(p[1] for p in box))]) for box, t, conf in _ocr[0].readtext(png) if conf > 0.3]


def web_tap(text, timeout=12):
    end = time.time() + timeout
    while time.time() < end:
        words = ocr()
        guard([t for t, _ in words])
        hit = [b for t, b in words if text.lower() in t.lower()]
        if hit:
            ph.tap_box(hit[-1])
            ph.pause()
            return
        time.sleep(random.uniform(0.8, 1.4))
    stop(f"no '{text}' on the Content Rewards page")


def campaign_url(campaign):
    for f in sorted((ROOT / campaign / "campaign-rules").glob("*.md")):
        m = re.search(r"https://contentrewards\.com/c/campaigns/[\w-]+", f.read_text(encoding="utf-8"))
        if m:
            return m.group(0)
    stop(f"no Content Rewards link in {campaign}/campaign-rules")


def cr(a):
    url = campaign_url(a.campaign)
    ph.adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url, "com.android.chrome")
    time.sleep(random.uniform(3, 4.5))
    words = [t for t, _ in ocr()]
    guard(words)
    page = " ".join(words).lower()
    if "join campaign" in page or "sign in" in page:
        stop("Content Rewards on the phone is signed out or not joined")
    web_tap("Submit clip")
    web_tap("Paste a link")
    ph.main_steps([f"type:{a.link}"])
    keys(4)
    web_tap("I've read the requirements")
    if not a.submit:
        print("dry run: stopping before Submit clip")
        keys(4)
        ph.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        return
    web_tap("Submit clip")
    time.sleep(random.uniform(2, 3.5))
    words = [t for t, _ in ocr()]
    guard(words)
    page = " ".join(words).lower()
    ok = "submitted" in page or "pending" in page or "in review" in page
    if ok:
        notify.send("Submitted ✓ " + a.link)
    print("submitted" if ok else "not confirmed")
    ph.adb("shell", "input", "keyevent", "KEYCODE_HOME")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    y = sub.add_parser("yt")
    y.add_argument("campaign")
    y.add_argument("mp4")
    y.add_argument("--account", required=True)
    y.add_argument("--title", required=True)
    y.add_argument("--sound")
    y.add_argument("--music", type=int, default=15)
    y.add_argument("--upload", action="store_true")
    y.add_argument("--channel-confirmed", action="store_true")
    lv = sub.add_parser("live")
    lv.add_argument("handle")
    lv.add_argument("title")
    c = sub.add_parser("cr")
    c.add_argument("campaign")
    c.add_argument("link")
    c.add_argument("--submit", action="store_true")
    a = p.parse_args()
    if a.cmd == "yt" and a.upload:
        from tools_lock import exclusive
        with exclusive(ROOT / ".cache" / "workflow" / "upload.lock"):
            yt(a)
    else:
        {"yt": yt, "live": live, "cr": cr}[a.cmd](a)


if __name__ == "__main__":
    main()
