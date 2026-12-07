"""Submit a live post link to a Content Rewards campaign in the agent's own browser.

Usage:
    python cr_submit.py "<campaign>" <post-link> [--dry-run]

The campaign page comes from the contentrewards.com/c/campaigns/... link in <campaign>/campaign-rules/.
Human pace: real mouse moves and clicks, uneven pauses, the link pasted from the clipboard.
It stops at once on a login page, CAPTCHA or "unusual activity" and touches nothing.
"--dry-run" only opens the campaign page and checks the Submit clip button is there.
"""

import argparse
import random
import re
import subprocess
import sys
import time

import browser
import find_moments as fm

CR_LINK = re.compile(r"https://(?:www\.)?contentrewards\.com/c/campaigns/[0-9a-f-]{36}")
STOP_WORDS = re.compile(r"captcha|unusual activity|verify you are human|are you a robot|suspicious|too many requests", re.I)
NOT_LIVE_YET = re.compile(r"couldn.t confirm exactly when this post went live", re.I)
ALREADY = re.compile(r"already (been )?submitted", re.I)
SUBMISSIONS_URL = "https://contentrewards.com/c/submissions"
RETRY_WAITS = [(120, 240), (180, 300), (240, 420)]


class Blocked(RuntimeError):
    pass


def campaign_url(campaign):
    for p in fm.files_in(campaign / "campaign-rules"):
        if p.suffix.lower() in fm.TEXT_EXT:
            m = CR_LINK.search(p.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group(0)
    # Fallback: check card.json and status.md when live campaign rules were checked in browser
    for fname in ("card.json", "status.md"):
        p = campaign / fname
        if p.is_file():
            m = CR_LINK.search(p.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group(0)
    return None


def pause(a=0.6, b=2.2):
    time.sleep(random.uniform(a, b) * random.choice([1, 1, 1, 1.6]))


def human_click(page, locator, hold=0.0):
    locator.scroll_into_view_if_needed()
    pause(0.3, 0.9)
    box = locator.bounding_box()
    if not box:
        raise RuntimeError("element is not on screen")
    x = box["x"] + box["width"] * random.uniform(0.3, 0.7)
    y = box["y"] + box["height"] * random.uniform(0.35, 0.65)
    page.mouse.move(x + random.uniform(-40, 40), y + random.uniform(-25, 25), steps=random.randint(4, 9))
    page.mouse.move(x, y, steps=random.randint(6, 14))
    pause(0.15, 0.5)
    page.mouse.down()
    time.sleep(hold or random.uniform(0.06, 0.16))
    page.mouse.up()


def check_page(page, campaign_page=False):
    text = page.inner_text("body")[:20000]
    if STOP_WORDS.search(text):
        raise Blocked("the page shows a CAPTCHA / unusual-activity check")
    if re.search(r"/(login|sign-?in|auth)(?:[/?#]|$)", page.url):
        raise Blocked("not signed in: run `python browser.py signin` and sign in once")
    if campaign_page and not re.search(r"submit clip", text, re.I):
        why = "not joined to this campaign (it shows Join Campaign)" if re.search(r"join campaign", text, re.I) else "no Submit clip button"
        raise Blocked(f"{why}; if you are not signed in, run `python browser.py signin`. Never joins by itself")
    return text


def open_campaign(page, url):
    page.goto(url, wait_until="domcontentloaded")
    try:
        page.get_by_text(re.compile(r"submit clip|join campaign|log in|sign in", re.I)).first.wait_for(timeout=20000)
    except Exception:
        pass
    pause(1.0, 2.5)
    return check_page(page, campaign_page=True)


def set_clipboard(text):
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $args[0]", text],
                   check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def submit_once(page, url, link):
    open_campaign(page, url)
    page.mouse.wheel(0, random.randint(120, 420))
    pause()
    human_click(page, page.get_by_role("button", name=re.compile(r"submit clip", re.I)).first)
    pause(1.0, 2.0)
    hold = page.get_by_role("button", name=re.compile(r"hold to confirm", re.I))
    if hold.count():
        human_click(page, hold.first, hold=random.uniform(2.2, 3.4))
        pause(1.0, 2.0)
    dialog = page.get_by_role("dialog").last
    for box in dialog.get_by_role("checkbox", checked=True).all():  # a clip pre-ticked for another campaign
        if not re.search(r"read|requirement", box.get_attribute("aria-label") or box.inner_text() or "", re.I):
            human_click(page, box)
            pause(0.4, 1.0)
    paste = dialog.get_by_text(re.compile(r"paste a link", re.I))
    if paste.count():
        human_click(page, paste.first)
        pause(0.5, 1.2)
    field = dialog.locator("input[type=url], input[type=text], input:not([type])").last
    human_click(page, field)
    set_clipboard(link)
    pause(0.3, 0.8)
    page.keyboard.press("Control+V")
    pause(0.8, 1.6)
    if field.input_value().strip() != link:
        raise RuntimeError(f"the link field shows {field.input_value()!r} after pasting")
    page.keyboard.press("Tab")
    pause(2.0, 4.0)
    ack = dialog.get_by_text(re.compile(r"read the requirements", re.I))
    if ack.count():
        human_click(page, ack.first)
        pause(0.6, 1.4)
    human_click(page, dialog.get_by_role("button", name=re.compile(r"^submit", re.I)).last)
    for _ in range(30):
        time.sleep(1)
        text = page.inner_text("body")
        if STOP_WORDS.search(text):
            raise Blocked("a CAPTCHA / unusual-activity check appeared after submitting")
        if re.search(r"clip submitted", text, re.I):
            return "submitted", "Content Rewards showed 'Clip submitted'"
        if ALREADY.search(text):
            return "already_submitted", ALREADY.search(text).group(0)
        if NOT_LIVE_YET.search(text):
            return "not_live_yet", NOT_LIVE_YET.search(text).group(0)
    errors = dialog.get_by_role("alert").all_inner_texts() if dialog.count() else []
    return "failed", "; ".join(errors) or "no confirmation within 30 s"


def verify(page, link):
    pause(2, 5)
    page.goto(SUBMISSIONS_URL, wait_until="domcontentloaded")
    try:
        page.wait_for_selector("a[href]", timeout=15000)
    except Exception:
        pass
    pause(2, 4)
    check_page(page)
    from campaign import _norm_url
    key = _norm_url(link)
    vid_m = re.search(r"(?:shorts/|v=|youtu\.be/|reel/|video/)([A-Za-z0-9_-]{8,})", link)
    vid_id = vid_m.group(1) if vid_m else ""
    urls = page.locator("a[href]").evaluate_all("(links) => links.map(link => link.href)")
    body = page.inner_text("body")
    urls.extend(re.findall(r"https?://[^\s<>\"]+", body))
    if any(_norm_url(url) == key for url in urls):
        return True
    return bool(vid_id and (vid_id in body or any(vid_id in u for u in urls)))


def submit(campaign, link, dry_run=False, url_override=None):
    """Returns {"status", "detail", "verified"}; status is submitted, already_submitted, failed, blocked or dry_run."""
    from tools_lock import exclusive
    with exclusive(fm.ROOT / ".cache" / "workflow" / "cr-browser.lock"):
        return submit_locked(campaign, link, dry_run, url_override=url_override)


def submit_locked(campaign, link, dry_run, url_override=None):
    url = url_override or campaign_url(campaign)
    if not url:
        return {"status": "failed", "detail": "no contentrewards.com campaign link in campaign-rules/", "verified": False}
    if dry_run and not browser.running():
        return {"status": "dry_run", "detail": f"would submit {link} at {url} (agent browser not running)", "verified": False}
    browser.start()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(browser.CDP)
        page = b.contexts[0].new_page()
        try:
            if dry_run:
                open_campaign(page, url)
                return {"status": "dry_run", "verified": False,
                        "detail": "campaign page open, signed in and joined, Submit clip button found; nothing clicked"}
            result = None
            for attempt, wait in enumerate([None] + RETRY_WAITS):
                if wait:
                    s = random.uniform(*wait)
                    fm.say(f"  retrying the same link in {s / 60:.1f} min ({result[1]})")
                    time.sleep(s)
                try:
                    result = submit_once(page, url, link)
                except Blocked:
                    raise
                except Exception as e:
                    result = ("failed", str(e).splitlines()[0])
                if result[0] in ("submitted", "already_submitted"):
                    break
            status, detail = result
            ok = status in ("submitted", "already_submitted") and verify(page, link)
            return {"status": status, "detail": detail, "verified": ok}
        except Blocked as e:
            return {"status": "blocked", "detail": f"STOPPED, nothing else touched: {e}", "verified": False}
        finally:
            page.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Submit a live post link on Content Rewards.")
    ap.add_argument("campaign")
    ap.add_argument("link")
    ap.add_argument("--url", help="override Content Rewards campaign URL if not saved in campaign-rules/")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    campaign = fm.find_campaign(args.campaign)
    r = submit(campaign, args.link, args.dry_run, url_override=args.url)
    fm.say(f"{r['status']}: {r['detail']}" + ("  (seen in your submissions)" if r["verified"] else ""))
    if not args.dry_run:
        import publish
        publish.log_submission(campaign.name, args.link, r)
        if r["verified"]:
            import campaign as card_tool
            card_tool.log(campaign, "submitted", f"{args.link} (verified)")
    sys.exit(0 if r["verified"] or r["status"] == "dry_run" else 1)


if __name__ == "__main__":
    main()
