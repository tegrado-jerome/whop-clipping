"""Edit templates: a reference Short broken down once and saved by name, so later edits skip reading it again.

    python template.py save "Template 1" <short-url> [--style <plan_*.json>] [--fresh]
    python template.py list

A template is templates/<slug>/ holding template.json (name, link), timeline.json (the edit breakdown),
reference.mp4, and style.json (caption, hook and layout look, taken from a plan made with this reference).
Use it with: python edit_from_reference.py "<campaign>" "Template 1" <clip> ...
"""

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

import find_moments as fm
import reference_analysis as ra

TEMPLATES = fm.ROOT / "templates"
STYLE_KEYS = ["framing", "music_under_speech", "cut_pauses_over_s", "caption", "hook", "music_cue", "sfx_cues", "band"]


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def find(name):
    """The template folder for a name ("Template 1", "template-1", "1"), or None."""
    if not TEMPLATES.is_dir():
        return None
    for d in TEMPLATES.iterdir():
        info = d / "template.json"
        if info.is_file():
            data = json.loads(info.read_text(encoding="utf-8"))
            if slug(name) in (d.name, slug(data["name"])) or slug(name) == d.name.rsplit("-", 1)[-1]:
                return d
    return None


def load(folder):
    info = json.loads((folder / "template.json").read_text(encoding="utf-8"))
    timeline = json.loads((folder / ra.TIMELINE_FILE).read_text(encoding="utf-8"))
    style_file = folder / "style.json"
    style = json.loads(style_file.read_text(encoding="utf-8")) if style_file.is_file() else None
    return info, timeline, style


def ref_id(url):
    return re.sub(r"\W", "", url.rstrip("/").split("/")[-1].split("=")[-1])[:20]


def save(name, url, style_plan=None, fresh=False):
    folder = TEMPLATES / slug(name)
    folder.mkdir(parents=True, exist_ok=True)
    rid = ref_id(url)
    if fresh and (folder / ra.TIMELINE_FILE).is_file():
        (folder / ra.TIMELINE_FILE).unlink()
    # Reuse a breakdown already made for this reference (an edit run or the test set), else read it now.
    for old in [*fm.ROOT.glob(f"tests/references/{rid}"), *Path.home().glob(f"Videos/whop-clipping/*/reference_{rid}")]:
        for f in ("reference.mp4", ra.TIMELINE_FILE):
            if (old / f).is_file() and not (folder / f).is_file() and not (fresh and f == ra.TIMELINE_FILE):
                shutil.copy2(old / f, folder / f)
    video = ra.download(url, folder)
    if not (folder / ra.TIMELINE_FILE).is_file():
        ra.read(fm.client(), video, url, folder, time.time())
    if style_plan:
        plan = json.loads(Path(style_plan).read_text(encoding="utf-8"))
        style = {k: plan[k] for k in STYLE_KEYS if k in plan}
        (folder / "style.json").write_text(json.dumps(style, indent=1, ensure_ascii=False), encoding="utf-8")
    (folder / "template.json").write_text(json.dumps({"name": name, "url": url, "created": time.strftime("%Y-%m-%d")},
                                                     indent=1, ensure_ascii=False), encoding="utf-8")
    return folder


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Save or list edit templates.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("save")
    s.add_argument("name")
    s.add_argument("url")
    s.add_argument("--style", help="a plan_*.json made with this reference: its caption/hook look is kept too")
    s.add_argument("--fresh", action="store_true", help="read the reference again (after the breakdown tools improved)")
    sub.add_parser("list")
    args = ap.parse_args()
    if args.cmd == "save":
        folder = save(args.name, args.url, args.style, args.fresh)
        fm.say(f"Saved {args.name}: {folder}")
        return
    for d in sorted(TEMPLATES.glob("*/template.json")) if TEMPLATES.is_dir() else []:
        info, tl, style = load(d.parent)
        used = ", ".join(k for k, v in tl["checklist"].items() if v["used"])
        fm.say(f"{info['name']}  ({info['url']})\n  uses: {used}\n  look saved: {'yes' if style else 'no'}")


if __name__ == "__main__":
    main()
