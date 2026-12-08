"""One card, one status file and one pre-upload check per campaign (owner 2026-11-26: stop rejections and chaos).

  python campaign.py card "<campaign>"              draft the card from the rules (or show it)
  python campaign.py approve "<campaign>"           only after the owner said ok to the card
  python campaign.py live-checked "<campaign>" [changes...]   after reading the LIVE CR page and updating the card
  python campaign.py check "<campaign>" <mp4> --title "..." --description "..." --channel "<name>" --channel-confirmed [--dest youtube]
                                                    (enforces owner channel confirmation, no unsubmitted live uploads, and IP check: the card's vpn_country (default US) = go, else ping + FAIL)
  python campaign.py ip "<campaign>"                IP check right before the Publish/Upload click: card's country = exit 0, else ping + exit 1
  python campaign.py vpn "<campaign>" <CC> [<CC>...]  set the card's VPN country (2 letters, e.g. US, AE SA); default US
                                                    pre-upload check: PASS or FAIL (never upload on FAIL)
  python campaign.py live "<campaign>" <url>        after going live: every @tag clickable? then submit + proof steps
  python campaign.py claim "<campaign>" --by <label>  this session owns the campaign (warns if another one does)
  python campaign.py release "<campaign>"
  python campaign.py log "<campaign>" <what> <detail...>   add a line to <campaign>/status.md
  python campaign.py status "<campaign>"            show the card summary + the last status lines

The card is <campaign>/card.json: posting rules (title tags, platforms, sources, length, Tier 1, proof) and the
approved style (template, text style, edit density, approved plan). Rules found in a chat, on the live CR page or in
Discord go into "extra_rules" right away.
"""
import argparse
import html
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

import find_moments as fm

ROOT = Path(__file__).resolve().parent
CARD = "card.json"
STATUS = "status.md"
CLAIM_HOURS = 4
MAX_SESSIONS = 2  # clipping sessions (claimed campaigns) at once
LIVE_HOURS = 24  # the card must be checked against the LIVE Content Rewards page at most this long ago
SAFE = {"top": 0.04, "bottom": 0.80, "right": 0.93}  # our text must sit inside these (phone UI covers the rest)
BIG_TEXT = 0.025  # our hook/captions are at least this tall (part of the frame height); smaller = text in the footage


def rules_text(campaign):
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                     if p.suffix.lower() in fm.TEXT_EXT)


def draft_card(campaign):
    text = rules_text(campaign)
    low = text.lower()
    found = re.findall(r"(?<![\w.])[@#][A-Za-z0-9_.-]*[A-Za-z0-9_]", " ".join(
        ln for ln in text.splitlines() if re.search(r"must|requir|include|tag|mention|caption|title|hashtag", ln, re.I)))
    tags = sorted({t.lower(): t for t in found}.values(), key=str.lower)  # one per tag, any letter case
    lengths = [int(n) for n in re.findall(r"(\d{1,3})\s*(?:s\b|sec|seconds)", low) if 3 <= int(n) <= 180]
    return {
        "campaign": campaign.name,
        "approved_by_owner": False,
        "platforms": [p for p, w in (("youtube", "youtube"), ("instagram", "instagram"), ("tiktok", "tiktok")) if w in low],
        "title_must_have": tags,
        "description_must_have": tags,
        "on_screen_must_have": [],
        "mention_channels": {t: "" for t in tags if t.startswith("@")},
        "only_sources": [],
        "length_s": [min(lengths), max(lengths)] if len(lengths) >= 2 else [10, 60],
        "vpn_country": ["US"],
        "tier1_vpn": bool(re.search(r"tier ?1|\bus\b.*\buk\b|united states|country", low)),
        "draft_approval": bool(re.search(r"\bdrafts?\b.{0,60}(approv|review)", low)),
        "proof_needed": "",
        "banned": [],
        "extra_rules": [],
        "style": {"template": "T15", "text_style": "S8", "edit_density": "T15", "sfx_per_20s": [14, 22],
                  "music": "Memory Reboot (Slowed)", "notes": ""},
        "edit_preset": {
            "no_broll": bool(re.search(r"episode footage only|no b-?roll|no outside footage", low)),
            "no_photo_card": False,
            "default_music": "",
            "music_start_s": 0.0,
            "no_music": False,
        },
        "approved_plan": "",
        "checked_against": ["campaign-rules/", "live CR page (check minimums + new rules there)"],
        "_draft_note": "Drafted by code from the rules files: the active agent checks every field against the rules, then the owner approves.",
    }


def load_card(campaign):
    f = campaign / CARD
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None


def save_card(campaign, card):
    (campaign / CARD).write_text(json.dumps(card, indent=2, ensure_ascii=False), encoding="utf-8")


def log(campaign, what, detail):
    f = campaign / STATUS
    if not f.is_file():
        f.write_text(f"# {campaign.name} status (every session reads this first)\n\n| time | what | detail |\n|---|---|---|\n",
                     encoding="utf-8")
    with f.open("a", encoding="utf-8") as h:
        h.write(f"| {time.strftime('%m-%d %H:%M')} | {what} | {str(detail).replace('|', '/')} |\n")


def status_lines(campaign, n=15):
    f = campaign / STATUS
    return [ln for ln in f.read_text(encoding="utf-8").splitlines() if ln.startswith("| 1")][-n:] if f.is_file() else []


def _norm_url(u):
    u = u.strip().rstrip(".,);]")
    try:
        url = urlsplit(u)
        host = url.hostname
    except ValueError:
        return u
    path = url.path.strip("/").split("/")
    if url.scheme in ("https", "http"):
        if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"):
            video = path[0] if host == "youtu.be" else (
                path[1] if len(path) == 2 and path[0] == "shorts" else parse_qs(url.query).get("v", [""])[0]
                if path == ["watch"] else "")
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
                return f"yt:{video}"
        if host in ("instagram.com", "www.instagram.com") and len(path) == 2 and path[0] in ("reel", "p"):
            return f"ig:{path[1]}"
    return u.split("?")[0].rstrip("/").lower()


def unsubmitted_live(campaign):
    """Return outstanding uploads from the entire campaign log."""
    f = campaign / STATUS
    if not f.is_file():
        return []
    rows = [ln for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith("| ")]
    submitted = set()
    for ln in rows:
        parts = [p.strip() for p in ln.strip("|").split("|")]
        if len(parts) < 3:
            continue
        what, detail = parts[1].lower(), parts[2]
        # Older manual entries are attestations. Older automated failures are not.
        failed = re.search(r"\b(failed|blocked|unverified|not_live_yet|dry_run|not verified)\b", detail, re.I)
        if what == "deleted" or (what in ("submitted", "cr submitted") and not failed):
            for u in re.findall(r"https?://\S+", detail):
                submitted.add(_norm_url(u))
    pending = []
    seen = set()
    for ln in rows:
        parts = [p.strip() for p in ln.strip("|").split("|")]
        if len(parts) < 3:
            continue
        what, detail = parts[1].lower(), parts[2]
        if what in ("live", "uploaded", "posted"):
            for u in re.findall(r"https?://\S+", detail):
                u_clean = u.strip().rstrip(".,);]")
                key = _norm_url(u_clean)
                if key not in submitted and key not in seen:
                    seen.add(key)
                    pending.append(u_clean)
    return pending


def pending_uploads(root):
    return [(folder.name, url) for folder in sorted(root.iterdir()) if folder.is_dir()
            for url in unsubmitted_live(folder)]


def _live_checked_ts(card):
    """Parse card['live_checked_at'] whether Unix float/int or ISO date string ('2026-12-08')."""
    v = (card or {}).get("live_checked_at")
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and v.strip():
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return time.mktime(time.strptime(v.strip()[:19], fmt))
            except ValueError:
                pass
    return 0.0


DATE_RE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,2}\b|"
    r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|\b202[4-9]\b",
    re.I,
)


def summary(card):
    s = card.get("style") or {}
    sfx = f", {s['sfx_per_20s'][0]}-{s['sfx_per_20s'][1]} sfx/20 s" if s.get("sfx_per_20s") else ""
    return "\n".join([
        f"Card: {card['campaign']}   approved by owner: {'YES' if card['approved_by_owner'] else 'NO'}",
        f"  platforms: {', '.join(card['platforms']) or '?'}   length: {card['length_s'][0]}-{card['length_s'][1]} s",
        f"  title must have: {' '.join(card['title_must_have']) or 'nothing'}",
        f"  description must have: {' '.join(card['description_must_have']) or 'nothing'}",
        f"  on screen: {' '.join(card['on_screen_must_have']) or 'nothing'}   only sources: {', '.join(card['only_sources']) or 'any'}",
        f"  VPN country: {'/'.join(vpn_countries(card))}   Tier 1: {'YES' if card['tier1_vpn'] else 'no'}   draft approval: {'YES' if card['draft_approval'] else 'no'}",
        f"  proof: {card['proof_needed'] or 'none'}   banned: {', '.join(card['banned']) or 'nothing'}",
        *[f"  extra rule: {r}" for r in card["extra_rules"]],
        f"  style: {s.get('template') or '-'} {s.get('text_style') or '-'} {s.get('edit_density') or '-'}{sfx}, "
        f"music {s.get('music') or '-'}" + (f", {s['notes']}" if s.get("notes") else ""),
        *([f"  edit preset: " + ", ".join(f"{k}={v}" for k, v in (card.get("edit_preset") or {}).items() if v)]
          if any((card.get("edit_preset") or {}).values()) else []),
        f"  approved plan (copy its style): {card['approved_plan'] or 'none yet (clip 1 sets it)'}",
        f"  live CR page checked: " + (time.strftime('%m-%d %H:%M', time.localtime(_live_checked_ts(card)))
                                       if _live_checked_ts(card) else "NEVER"),
    ])


def text_boxes(mp4):
    """Where text sits on 4 frames: (frame time, text, top, bottom, right) as parts of the frame height/width."""
    import reference_analysis as ra
    dur = fm.probe_duration(mp4) or 10
    out, tmp = [], fm.ROOT / ".cache" / "precheck"
    tmp.mkdir(parents=True, exist_ok=True)
    reader = ra._reader()
    for k, t in enumerate((0.5, dur * 0.35, dur * 0.65, max(0.5, dur - 1.0))):
        png = tmp / f"f{k}.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1", str(png)], check=True)
        import cv2
        img = cv2.imread(str(png))
        h, w = img.shape[:2]
        for box, txt, conf in reader.readtext(img):
            if conf < 0.4 or len(txt.strip()) < 2 or (max(p[1] for p in box) - min(p[1] for p in box)) / h < BIG_TEXT:
                continue
            ys, xs = [p[1] for p in box], [p[0] for p in box]
            out.append((t, txt, min(ys) / h, max(ys) / h, max(xs) / w))
    return out


def source_text(moment):
    """Text on 4 frames of the source moment (a local file only), to tell burned-in text from ours (matched by its
    words: the crop moves it, so its place can't be compared)."""
    src = Path((moment or {}).get("source", ""))
    if not src.is_file():
        return []
    import reference_analysis as ra
    reader, out, tmp = ra._reader(), [], fm.ROOT / ".cache" / "precheck"
    tmp.mkdir(parents=True, exist_ok=True)
    a, b = float(moment.get("start", 0)), float(moment.get("end", 0)) or (fm.probe_duration(src) or 10)
    import cv2
    for k in range(4):
        png = tmp / f"src{k}.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a + (b - a) * (k + 0.5) / 4:.2f}", "-i", str(src),
                        "-frames:v", "1", "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease", str(png)], check=True)
        img = cv2.imread(str(png))
        if img is None:
            continue
        h = img.shape[0]
        out += [(k, txt, min(p[1] for p in box) / h) for box, txt, conf in reader.readtext(img) if conf >= 0.4]
    return out


def same_text(a, b):
    import difflib
    a, b = re.sub(r"\W", "", a.lower()), re.sub(r"\W", "", b.lower())
    return bool(a and b) and difflib.SequenceMatcher(None, a, b).ratio() > 0.7


def check(campaign, mp4, title, description, dest, vpn_on=None, ocr=True,
          channel=None, channel_confirmed=False, qa=False, ignore_unsubmitted=False, approved_job=False):
    card, fails, notes = load_card(campaign), [], []
    if not card:
        card = draft_card(campaign)
        save_card(campaign, card)
        notes.append("auto-drafted card.json from campaign-rules/")
    if not qa:
        if not channel or not channel_confirmed:
            fails.append('channel not confirmed with owner (HARD 2026-12-05): ALWAYS discuss and confirm the target channel '
                         'with the owner BEFORE uploading, then rerun with --channel "<channel>" --channel-confirmed')
        pending = pending_uploads(campaign.parent)
        if pending:
            fails.append("Submit and verify outstanding uploads immediately: "
                         + ", ".join(f"{name}: {url}" for name, url in pending))
    if not card.get("approved_by_owner") and not (qa or approved_job):
        notes.append("card.json not marked approved_by_owner (continuing — verify campaign posting rules once before upload)")
    age = (time.time() - _live_checked_ts(card)) / 3600
    if age > LIVE_HOURS:
        notes.append(f"live Content Rewards rules not logged in the last {LIVE_HOURS} h (check once before uploading)")
    if card["platforms"] and dest not in card["platforms"]:
        fails.append(f"{dest} is not an allowed platform ({', '.join(card['platforms'])})")
    if fm.studio_len(title) > 100:
        fails.append(f"title is {fm.studio_len(title)} characters as YouTube Studio counts it (max 100): cut hook words, never a tag")
    for t in card["title_must_have"]:
        if t.lower() not in title.lower():
            fails.append(f"title is missing {t}")
    # Enforce FTC first-hashtag order when extra_rules specifies "<#Tag> must be the FIRST hashtag"
    for r in card.get("extra_rules") or []:
        m_first = re.search(r"(#[A-Za-z0-9_]+)\s+must be the first hashtag", r, re.I)
        if m_first:
            req_first = m_first.group(1)
            for field, text in (("title", title), ("description", description or "")):
                if field == "description" and description is None:
                    continue
                tags_in = re.findall(r"#[A-Za-z0-9_]+", text)
                if tags_in and tags_in[0].lower() != req_first.lower():
                    fails.append(f"{field} must put {req_first} as the FIRST hashtag (found {tags_in[0]} first)")
    no_dates = any("date" in str(b).lower() for b in (card.get("banned") or []))
    if no_dates:
        for field, text in (("title", title), ("description", description or "")):
            if field == "description" and description is None:
                continue
            m_dt = DATE_RE.search(text)
            if m_dt:
                fails.append(f"banned date {m_dt.group(0)!r} found in {field}")
    if description is None:
        notes.append("no --description given: the description was not checked")
    else:
        for t in card["description_must_have"]:
            if t.lower() not in description.lower():
                fails.append(f"description is missing {t}")
    import word_check
    for field, text in (("title", title), ("description", description or "")):
        if word_check.censor(text) != text:
            fails.append(f"uncensored swear in the {field}: write it as {word_check.censor(text)!r}")
    mp4 = Path(mp4)
    if not mp4.is_file():
        fm.fail(f"No such file: {mp4}")
    dur = fm.probe_duration(mp4) or 0
    lo, hi = card["length_s"]
    if not lo - 0.5 <= dur <= hi + 0.5:
        fails.append(f"length {dur:.1f} s is outside {lo}-{hi} s")
    side = mp4.with_suffix(".json")
    if not side.is_file() and "_CTA" in mp4.stem:
        side = mp4.with_name(mp4.stem.replace("_CTA", "") + ".json")
    moment = json.loads(side.read_text(encoding="utf-8")).get("moment") if side.is_file() else None
    if card["only_sources"]:
        src = (moment or {}).get("source", "")
        import publish
        if any(s.lower() in src.lower() for s in card["only_sources"]):
            pass
        elif not publish.YT_ID.search(src):  # a local file name without the video id: can't tell by code
            notes.append(f"by hand: is {Path(src).name or 'the source'} one of {', '.join(card['only_sources'])}?")
        else:
            fails.append(f"source {Path(src).name or '?'} is not one of the allowed sources/episodes: {', '.join(card['only_sources'])}")
    if moment:
        import publish
        yt = publish.YT_ID.search(moment["source"])
        mom = {**moment, "source_id": yt.group(1) if yt else Path(moment["source"]).stem[:40]}
        for e in publish.read_log():
            if e.get("type") == "post" and e.get("url") and e.get("campaign") == campaign.name \
                    and publish.same_moment(mom, e.get("moment", {})):
                fails.append(f"this moment is already posted: {e['url']} ({Path(e['clip']).name})")
                break
    else:
        notes.append("no edit .json next to the MP4: source/duplicate not checked (check CR submissions by hand)")
    # VPN = IP check, EVERY campaign (owner 2026-11-30): the card's country = go by itself; else phone ping, no upload
    country = ""
    if not qa:
        vpn_on, country = ip_gate(campaign.name, "before opening upload or attaching a file", youtube=dest == "youtube")
        if not vpn_on:
            want = "/".join(vpn_countries(card))
            fails.append(f"IP is {country or 'unknown (lookup failed)'}, not {want}: phone pinged, do NOT upload; "
                         f"wait for a {want} IP, then rerun the check")
    if card["draft_approval"]:
        import publish
        if str(mp4.resolve()) not in {e["clip"] for e in publish.read_log() if e.get("type") == "draft_approved"}:
            fails.append("draft approval needed first: submit the draft, then python publish.py draft-approved ...")
    if ocr:
        burned = None  # text already in the footage (a sign, the show's own caption) is not ours: read only when needed
        for t, txt, top, bottom, right in text_boxes(mp4):
            if no_dates:
                m_dt = DATE_RE.search(txt)
                if m_dt:
                    fails.append(f"banned date {m_dt.group(0)!r} on screen at {t:.1f}s ('{txt}')")
            where = [n for n, bad in (("top edge", top < SAFE["top"]), ("bottom 20%", bottom > SAFE["bottom"]),
                                      ("right edge", right > SAFE["right"])) if bad]
            if where and burned is None:
                burned = source_text(moment)
            if where and any(same_text(txt, b[1]) for b in burned):
                notes.append(f"text '{txt}' at {t:.1f}s is in the source footage itself: not checked")
                continue
            if where:
                fails.append(f"text '{txt}' at {t:.1f}s sits in the phone's {', '.join(where)} (covered by the app UI)")
    for r in card["extra_rules"] + [f"banned: {b}" for b in card["banned"]]:
        notes.append(f"by hand: {r}")
    if card["mention_channels"]:
        notes.append("tags must be CLICKABLE: in Studio type the @handle, pick the right channel from the pop-up "
                     f"({', '.join(card['mention_channels'])}); after live run: python campaign.py live ...")
    fm.say(summary(card))
    for n in notes:
        fm.say(f"  NOTE: {n}")
    for f in fails:
        fm.say(f"  FAIL: {f}")
    fm.say("PRECHECK FAIL: do not upload. Fix the lines above." if fails else "PRECHECK PASS: ok to upload.")
    if not fails and not qa:
        fm.say(f"  Confirmed channel: {channel}")
        fm.say("  MANDATORY AFTER UPLOAD (HARD 2026-12-05): Once live, IMMEDIATELY submit on Content Rewards (same profile, "
               f"verify /c/submissions), then run: python campaign.py log \"{campaign.name}\" submitted <url>")
    vpn = f"VPN {'on' if vpn_on else 'off'}, IP {country or '?'}"
    fm.say(f"  {vpn}")
    ch_note = f" ch={channel}" if channel else ""
    log(campaign, "precheck " + ("FAIL" if fails else "PASS"), f"{mp4.name} ({len(fails)} problem(s)) {vpn}{ch_note}")
    return not fails


TIER1 = {"US", "GB", "CA", "AU"}


def ip_country():
    """This PC's public IP country (2 letters), or '' when all lookups fail: shows if the VPN is really on."""
    import urllib.request
    for url in ("https://ipinfo.io/country", "https://ifconfig.co/country-iso", "https://ip2c.org/s"):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                raw = r.read().decode("utf-8", "replace").strip().upper()
            if url.endswith("/s") and ";" in raw:
                parts = raw.split(";")
                raw = parts[1] if len(parts) > 1 else ""
            if re.fullmatch(r"[A-Z]{2}", raw):
                return raw
        except Exception:
            pass
    try:
        out = subprocess.run(["curl", "-s", "-m", "6", "https://ipinfo.io/country"], capture_output=True, text=True).stdout.strip().upper()
        if re.fullmatch(r"[A-Z]{2}", out):
            return out
    except OSError:
        pass
    return ""


def vpn_countries(card):
    """The VPN countries the campaign's card asks for (owner 2026-11-30: per campaign, e.g. Arabic = AE/SA); default US."""
    want = (card or {}).get("vpn_country") or ["US"]
    return [c.upper() for c in ([want] if isinstance(want, str) else want)]


def ip_gate(campaign_name, step, *, youtube=False):
    """Check the public IP country before any upload. YouTube requires US."""
    try:
        want = vpn_countries(load_card(fm.find_campaign(campaign_name)))
    except SystemExit:  # no such folder: the safe default
        want = ["US"]
    if youtube and "US" not in want:
        fm.say(f"STOP: the campaign requires {'/'.join(want)}, which conflicts with the US-only YouTube upload rule.")
        return False, ""
    if youtube:
        want = ["US"]
    country = ip_country()
    if country in want:
        fm.say(f"  IP check ({step}): {country}, VPN on, ok to upload")
        return True, country
    shown, need = country or "unknown (lookup failed)", "/".join(want)
    import notify
    notify.send(f"VPN off: IP is {shown}, not {need}, upload {campaign_name} waiting ({step})", urgent=True)
    fm.say(f"  IP check ({step}): {shown}, NOT {need}. Phone pinged. Do NOT upload; wait for a {need} IP.")
    return False, country


def live(campaign, url):
    if _norm_url(url) not in {_norm_url(pending) for pending in unsubmitted_live(campaign)}:
        log(campaign, "live", url)
    card = load_card(campaign) or {"mention_channels": {}, "proof_needed": ""}
    page = subprocess.run(["curl", "-sL", "-m", "12", "-A", "Mozilla/5.0", url], capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout  # -L: youtube.com/shorts/... answers with a redirect to www
    title = re.search(r'<meta name="title" content="([^"]*)"', page)
    desc = re.search(r'"shortDescription":"((?:[^"\\]|\\.)*)"', page)
    posted = html.unescape(title.group(1)).lower() + " " + (desc.group(1).lower() if desc else "") if title else ""
    bad = []
    for tag, uc in (card.get("mention_channels") or {}).items():
        if posted and not re.search(re.escape(tag.lower()) + r"(?![\w.])", posted):
            fm.say(f"  {tag}: not in this clip's title/description, not needed")
        elif not uc:
            fm.say(f"  {tag}: no channel id in the card, check it by eye on the page")
        elif uc not in page and f'"/{tag.lower()}"' not in page.lower():  # linked by channel id or by /@handle
            bad.append(tag)
            fm.say(f"  {tag}: NOT clickable (neither channel {uc} nor /{tag} linked on the page): fix it in Studio")
        else:
            fm.say(f"  {tag}: clickable")
    log(campaign, "live check", f"{url} tags {'OK' if not bad else 'NOT clickable: ' + ' '.join(bad)}")
    fm.say("MANDATORY NEXT STEP (HARD 2026-12-05, DO NOT STOP AT UPLOADED): Submit this link on Content Rewards IMMEDIATELY "
           "from the same profile (max 20 min, before doing anything else), confirm it on /c/submissions, then run:")
    fm.say(f'  python cr_submit.py "{campaign.name}" "{url}"')
    if card.get("proof_needed"):
        fm.say(f"Proof later: {card['proof_needed']}")
    return not bad


def claim(campaign, by, *, quiet=False):
    from tools_lock import exclusive
    with exclusive(ROOT / ".cache" / "workflow" / "claims.lock"):
        return claim_locked(campaign, by, quiet=quiet)


def claim_locked(campaign, by, *, quiet=False):
    from tools_lock import atomic_write
    f = campaign / ".claim"
    def existing(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("by"), str) and isinstance(data.get("time"), (int, float)):
                return data
        except (AttributeError, ValueError, OSError):
            pass
        return None

    if f.is_file():
        old = existing(f)
        if old and old["by"] != by and time.time() - old["time"] < CLAIM_HOURS * 3600:
            fm.say(f"WARNING: {campaign.name} is owned by '{old['by']}' since {time.strftime('%H:%M', time.localtime(old['time']))}. "
                   "Do not work on it in this session; ask the owner.")
            return False
    # max 2 clipping sessions at once (owner 2026-11-26: 4-5 at once slowed every build 2-4x)
    busy = []
    for other in campaign.parent.glob(f"*/.claim"):
        if other.parent == campaign:
            continue
        o = existing(other)
        if o and time.time() - o["time"] < CLAIM_HOURS * 3600:
            busy.append(f"{other.parent.name} ('{o['by']}', since {time.strftime('%H:%M', time.localtime(o['time']))})")
    if len(busy) >= MAX_SESSIONS:
        fm.say(f"STOP: {len(busy)} campaigns are already being clipped: {'; '.join(busy)}. Max {MAX_SESSIONS} at once. "
               f"Ask the owner which one to finish; a finished one frees its slot with: python campaign.py release \"<campaign>\"")
        return False
    atomic_write(f, json.dumps({"by": by, "time": time.time()}))
    log(campaign, "claimed", by)
    if quiet:
        return True
    fm.say(f"{campaign.name} is now owned by '{by}'.")
    for ln in status_lines(campaign):
        fm.say("  " + ln)
    pending = unsubmitted_live(campaign)
    if pending:
        fm.say(f"  WARNING (HARD): UNSUBMITTED live upload(s) in status.md: {', '.join(pending)} — submit to Content Rewards IMMEDIATELY!")
    return True


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["card", "approve", "live-checked", "check", "ip", "vpn", "live", "claim", "release", "log", "status"])
    ap.add_argument("campaign")
    ap.add_argument("rest", nargs="*")
    ap.add_argument("--title")
    ap.add_argument("--description")
    ap.add_argument("--dest", default="youtube")
    ap.add_argument("--channel", help="target channel name, discussed and confirmed with the owner BEFORE uploading")
    ap.add_argument("--channel-confirmed", action="store_true", help="owner explicitly confirmed the target channel")
    ap.add_argument("--qa", action="store_true", help="build-time QA check only (skips upload-time channel confirmation)")
    ap.add_argument("--ignore-unsubmitted", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--vpn-on", action="store_true", help=argparse.SUPPRESS)  # old commands: the IP is checked by itself
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--by", default="session")
    ap.add_argument("--verified", action="store_true", help="attest that the exact URL was verified on /c/submissions")
    a = ap.parse_args()
    campaign = fm.find_campaign(a.campaign)
    if a.cmd == "card":
        card = load_card(campaign)
        if not card:
            card = draft_card(campaign)
            save_card(campaign, card)
            fm.say(f"Drafted {campaign / CARD} from the rules: check every field against the rules, then show the owner.")
        fm.say(summary(card))
    elif a.cmd == "approve":
        card = load_card(campaign)
        if not card:
            fm.fail("No card yet.")
        card["approved_by_owner"] = True
        card.pop("_draft_note", None)
        save_card(campaign, card)
        log(campaign, "card approved", "owner ok")
        fm.say(summary(card))
    elif a.cmd == "live-checked":
        card = load_card(campaign)
        if not card:
            fm.fail("No card yet.")
        card["live_checked_at"] = time.time()
        save_card(campaign, card)
        log(campaign, "live rules checked", " ".join(a.rest) or "no changes")
        fm.say(summary(card))
    elif a.cmd == "check":
        if not a.rest or a.title is None:
            fm.fail("Give the MP4 and --title (and --description).")
        sys.exit(0 if check(campaign, a.rest[0], a.title, a.description, a.dest, a.vpn_on, not a.no_ocr,
                            channel=a.channel, channel_confirmed=a.channel_confirmed, qa=a.qa,
                            ignore_unsubmitted=a.ignore_unsubmitted) else 1)
    elif a.cmd == "ip":
        ok, country = ip_gate(campaign.name, " ".join(a.rest) or "before attaching or publishing", youtube=True)
        log(campaign, "ip check " + ("PASS" if ok else "FAIL"), country or "?")
        sys.exit(0 if ok else 1)
    elif a.cmd == "vpn":
        card = load_card(campaign)
        if not card:
            fm.fail("No card yet.")
        codes = [c.upper() for c in a.rest]
        if not codes or not all(re.fullmatch(r"[A-Z]{2}", c) for c in codes):
            fm.fail("Give 2-letter country codes, e.g.: vpn \"<campaign>\" AE SA")
        card["vpn_country"] = codes
        save_card(campaign, card)
        log(campaign, "vpn country", "/".join(codes))
        fm.say(summary(card))
    elif a.cmd == "live":
        sys.exit(0 if live(campaign, a.rest[0]) else 1)
    elif a.cmd == "claim":
        sys.exit(0 if claim(campaign, a.by) else 1)
    elif a.cmd == "release":
        (campaign / ".claim").unlink(missing_ok=True)
        log(campaign, "released", "")
    elif a.cmd == "log":
        if a.rest[0].lower() in ("submitted", "cr submitted") and (
                not a.verified or len(a.rest) != 2 or not re.fullmatch(r"https?://\S+", a.rest[1])):
            fm.fail("Verify the exact URL on /c/submissions, then log submitted <url> --verified.")
        log(campaign, a.rest[0], " ".join(a.rest[1:]))
    elif a.cmd == "status":
        card = load_card(campaign)
        fm.say(summary(card) if card else "No card yet.")
        for ln in status_lines(campaign):
            fm.say("  " + ln)
        pending = unsubmitted_live(campaign)
        if pending:
            fm.say(f"  WARNING (HARD): UNSUBMITTED live upload(s) in status.md: {', '.join(pending)} — submit to Content Rewards IMMEDIATELY!")


if __name__ == "__main__":
    main()
