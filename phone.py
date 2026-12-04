"""Drive the S20+ over wifi adb by button text, many steps in one call.

  python phone.py see                       # clickable texts on screen
  python phone.py open:com.google.android.youtube "tap:Create" see
  steps: tap:<text> (exact, else contains; waits up to 8 s for it) | xy:<x>,<y> | swipe:<x1>,<y1>,<x2>,<y2>
         | type:<text> (small uneven chunks) | open:<package> | back | home | wait[:<s>] | see | shot[:<png>]
Taps get a small random offset and a 0.35-1.1 s uneven pause: fast, but still a human rhythm.
It never presses anything by itself: the caller names every tap.
"""
import os
import random
import re
import subprocess
import sys
import time

os.environ["MSYS_NO_PATHCONV"] = "1"
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def adb(*args, binary=False):
    dev = os.environ.get("PHONE_ADB") or subprocess.run(
        ["adb", "devices"], capture_output=True, text=True).stdout.split("\n")[1].split()[0]
    out = subprocess.run(["adb", "-s", dev, *args], capture_output=True)
    return out.stdout if binary else out.stdout.decode("utf-8", "replace")


def nodes():
    adb("shell", "uiautomator", "dump", "/sdcard/u.xml")
    xml = adb("exec-out", "cat", "/sdcard/u.xml", binary=True).decode("utf-8", "replace")
    found = []
    for n in re.findall(r"<node [^>]*>", xml):
        get = lambda k: (re.search(k + r'="([^"]*)"', n) or [None, ""])[1]
        text = get("text") or get("content-desc")
        b = [int(v) for v in re.findall(r"\d+", get("bounds"))]
        if text and len(b) == 4:
            found.append((text, b, get("clickable") == "true"))
    return found


def see():
    for text, b, click in nodes():
        if click:
            print(repr(text[:70]), (b[0] + b[2]) // 2, (b[1] + b[3]) // 2)


def pause():
    # mostly quick, sometimes a longer look at the screen, so the rhythm never repeats
    time.sleep(random.uniform(1.4, 3.2) if random.random() < 0.12 else random.uniform(0.3, 1.0))


def tap_xy(x, y):
    adb("shell", "input", "tap", str(x + random.randint(-6, 6)), str(y + random.randint(-6, 6)))


def tap_box(b):
    """Tap a random spot in the middle part of a button, never the exact centre each time."""
    w, h = b[2] - b[0], b[3] - b[1]
    adb("shell", "input", "tap", str(int(b[0] + w * random.uniform(0.3, 0.7))),
        str(int(b[1] + h * random.uniform(0.3, 0.7))))


def find(text, timeout=8):
    """Wait until a button (or a label) with this text shows (exact, else contains), then return it."""
    end = time.time() + timeout
    while True:
        alls = nodes()
        btns = [n for n in alls if n[2]]
        near = lambda n: re.search(r"(?<!\w)" + re.escape(text.lower()) + r"(?!\w)", n[0].lower()) and len(n[0]) <= 3 * len(text) + 20
        # exact button, exact label (list rows), then a close "contains" match; never a long popup text
        hit = ([n for n in btns if n[0] == text] or [n for n in alls if n[0] == text]
               or [n for n in btns if near(n)] or [n for n in alls if near(n)])
        if hit or time.time() > end:
            return hit


def tap_text(text):
    hit = find(text)
    if not hit:
        sys.exit(f"STOP: no button '{text}' on screen")
    tap_box(hit[0][1])
    print("tapped", repr(hit[0][0][:50]))


def main_steps(steps):
    for s in steps:
        kind, _, arg = s.partition(":")
        if kind == "see":
            see()
        elif kind == "tap":
            tap_text(arg)
        elif kind == "xy":
            tap_xy(*map(int, arg.split(",")))
        elif kind == "open":
            adb("shell", "monkey", "-p", arg, "-c", "android.intent.category.LAUNCHER", "1")
            time.sleep(random.uniform(1.5, 2.5))
        elif kind == "back":
            adb("shell", "input", "keyevent", "KEYCODE_BACK")
        elif kind == "home":
            adb("shell", "input", "keyevent", "KEYCODE_HOME")
        elif kind == "wait":
            time.sleep(float(arg or 1.5))
        elif kind == "type":
            i = 0
            while i < len(arg):  # small uneven chunks, each quoted so # & ' reach the phone as typed
                n = random.randint(1, 8)
                chunk = arg[i:i + n].replace(" ", "%s").replace("'", "'\''")
                adb("shell", f"input text '{chunk}'")
                i += n
                time.sleep(random.uniform(0.05, 0.25))
        elif kind == "swipe":
            x1, y1, x2, y2 = map(int, arg.split(","))
            j = lambda v: str(v + random.randint(-15, 15))
            adb("shell", "input", "swipe", j(x1), j(y1), j(x2), j(y2), str(random.randint(250, 450)))
        elif kind == "shot":
            png = adb("exec-out", "screencap", "-p", binary=True)
            out = arg or os.path.join(os.environ.get("TEMP", "."), "phone.png")
            open(out, "wb").write(png)
            try:
                from PIL import Image
                im = Image.open(out)
                im.resize((im.width // 3, im.height // 3)).save(out)
            except ImportError:
                pass
            print("shot", out)
            continue
        else:
            sys.exit(f"unknown step {s}")
        pause()


def main():
    main_steps(sys.argv[1:])


if __name__ == "__main__":
    main()
