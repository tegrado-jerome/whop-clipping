"""Edit clips with a saved template (layout + edit recipe) and a text style; no reference Short needed.

    python edit_template.py "<campaign>" summary <clip> [<clip> ...]         (main point of each clip, for the hook)
    python edit_template.py "<campaign>" T2 <clip> [<clip> ...] [--hook "<owner's hook>" ...] [--style S2] [--plan <json>]

Templates are in templates/layouts.json (T1-T8), text styles in templates/text-styles.json (S1-S5); a template
brings its usual text style unless --style names another. Gemini plans each clip (trim, hook, emojis, zooms, word-tied
sounds) from the transcript, the template's recipe and the campaign rules; a sound design pass decides every sound
(which, when, how long, how loud, why) and a listening check on the finished MP4 fixes what sounds off.
edit_from_reference.build makes the Concat project and the MP4. --plan rebuilds from a saved plan.
"""
import argparse
import copy
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import edit_from_reference as ed
import lowcpu
import find_moments as fm
import plan_schema
import reference_analysis as ra
import story as st
import prep_clips
import progress
import progress
import word_check as wc

ROOT = Path(__file__).resolve().parent
LAYOUTS = json.loads((ROOT / "templates" / "layouts.json").read_text(encoding="utf-8"))
STYLES = json.loads((ROOT / "templates" / "text-styles.json").read_text(encoding="utf-8"))

CLIP_ITEM = copy.deepcopy(ed.STYLE_SCHEMA["properties"]["clips"]["items"])
CLIP_ITEM["properties"]["flash_forward"] = {"type": ["object", "null"], "properties": {
    "start": {"type": "number", "description": "seconds into the clip file"}, "end": {"type": "number"},
    "why": {"type": "string"}}, "required": ["start", "end", "why"],
    "description": "the 1-2.5 s peak (payoff or best reaction) shown first as a teaser, inside the trim; null if the "
                   "opening line already hooks"}
CLIP_ITEM["properties"]["context_tag"] = {"type": "string", "description": "2-6 words a stranger needs (who/where/what "
                                          "is at stake), shown small under the hook; '' if the hook already says it"}
CLIP_ITEM["required"] = CLIP_ITEM["required"] + ["flash_forward", "context_tag"]
SCHEMA = {"type": "object", "properties": {"clips": {"type": "array", "items": CLIP_ITEM}}, "required": ["clips"]}

PROMPT = """You are a Gen-Z short-form editor. Plan an edit of each numbered CLIP with the {name} template.
Understand each clip like a viewer who watched the whole video (its STORY above): who is who, what is really going on,
why it is funny or interesting, sarcasm and jokes - by meaning and context, not word by word.
- Keep the whole scene: the line that explains it and the payoff/reactions (e.g. a stranger turning the money down).
  Keep 2-3 s of setup before the payoff (the calm before a win lands, the line before the punchline): trim_start is
  never on the payoff itself. A reaction without words (screaming, jumping, running, falling) is content, not dead air.
- flash_forward: the 1-2.5 s peak a scroller must see (the payoff or best reaction), shown first, then the story from
  its start; null when the opening line already hooks hard.
- context_tag: 2-6 words a stranger needs to get it (who / where / what is at stake), '' if the hook already says it.
- Stranger test: someone who never saw this creator must understand the clip and want to share it.
- Length {lo}-{hi} s. trim_start/trim_end on word boundaries (seconds into that clip file). Open on the strongest line,
  never mid-sentence or on a stumble; ALWAYS end on the payoff line, shortening the middle instead.
- The first 2 s must stop the scroll: the edit opens on the line or moment that makes the viewer need the rest (no
  greeting, no setup), with a zoom_punch or emoji_popup and a sound inside the first 0.5 s.
- From 3 s to the end keep them watching: something new every 2-3 s (a zoom, an emoji, a sound on a meaningful word),
  no stretch over 3 s with nothing happening, cut_out dead air, and end the moment the payoff lands.
- cut_out: false starts, stumbles and repeated takes inside the trim - never the payoff, the moment it lands on
  screen, or the first reaction to it. Shorten a long reaction only by cutting its repeated middle.
- events, this template's recipe: {recipe}
  Land every edit on a word that carries meaning (a number, a name, an object, a feeling, the punchline) - never on
  filler words. emoji_popup: content = one plain single emoji that means that word (it shows right after the word in the caption).
  Types you can build: {types}. No flashes ever. screen_x/screen_y 0, source_time -1, sfx_file '' unless the edit
  wants its own sound.
- sfx: a first draft of the sound effects (a sound design pass refines them), each tied to the moment's context.
  Sounds only from this list: {sfx}
- hook_text: {hook_rule} 3-7 words, true to what he says, English, ending with ONE fitting single emoji (one plain symbol: no skin tones, genders or joined emojis). hook_highlight_words: the ONE
  word of it that matters most. highlight_words: [].
- music_file null, music_volume 0.1; in_app_song: the kind of trending song to add in the app when posting.
- Obey every campaign rule above; list anything left out for a rule in skipped_for_rules.
- title and caption: English, in the campaign's voice, with every hashtag the rules require."""


def gemini_prep(gem, campaign, clips, uploaded, t0):
    """Each clip's upload, word check (2 listens) and story, all clips at the same time: [(video part, story text)].
    Clips from the same source video share one story read (a lock per source), so creator.md is written once."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    locks = {str(c["source"]): threading.Lock() for c in clips}

    def one(c):
        f = fm.upload(gem, c["path"], "video/mp4")
        uploaded.append(f)
        video = {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "low", "processing": "static"}
        c["word_fixes"], c["word_doubts"] = wc.check(gem, campaign, c, video, t0)
        for fix in wc.apply(c, c["word_fixes"]):
            fm.say(f"  Word fixed in {c['path'].name} (both listens agree): {fix}")
        with locks[str(c["source"])]:
            story = st.story_map(gem, campaign, c, t0)
        return video, st.context(campaign, story, c)

    with ThreadPoolExecutor(min(len(clips), 4)) as pool:
        return list(pool.map(one, clips))


def with_doubts(lines, doubts):
    """The timed lines with each unsure word's CHECK WORD line right under the line it is in (the owner settles it
    with the text sequence, not after the build)."""
    out = []
    for ln in lines:
        out.append(ln)
        a, b = (float(x) for x in re.match(r"\s*([\d.]+)-\s*([\d.]+)", ln).groups())
        out += [f"    CHECK WORD at {d['start']:.1f}s: '{d['heard']}' = " + " / ".join(f"'{o}'" for o in d["options"])
                for d in doubts if a - 0.05 <= d["start"] <= b + 0.05]
    return out


def transcript_lines(words):
    """The words as timed lines ("12.3-15.1  text"), split at pauses and sentence ends; ~word = Whisper unsure."""
    lines, cur = [], []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] > 0.35 or len(cur) >= 12):
            lines.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.?!]$", w["w"]):
            lines.append(cur)
            cur = []
    lines += [cur] if cur else []
    return [f"{ln[0]['s']:6.2f}-{ln[-1]['e']:6.2f}  " + " ".join(("~" if w.get("p", 1) < wc.UNSURE else "") + w["w"] for w in ln)
            for ln in lines]


def frame_sheet(clip, out):
    """One frame per second of the clip, with its time, in one picture for visual review."""
    from PIL import Image, ImageDraw
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip["path"]), "-vf", "fps=1,scale=180:-2",
                        str(Path(tmp) / "f%03d.jpg")], check=True)
        frames = sorted(Path(tmp).glob("f*.jpg"))
        tiles = [Image.open(f).convert("RGB") for f in frames]
    if not tiles:
        return None
    w, h, cols = tiles[0].width, tiles[0].height, 8
    sheet = Image.new("RGB", (w * cols, h * -(-len(tiles) // cols)), "black")
    for i, t in enumerate(tiles):
        x, y = (i % cols) * w, (i // cols) * h
        sheet.paste(t, (x, y))
        ImageDraw.Draw(sheet).text((x + 4, y + 4), f"{i + 0.5:.1f}s", fill="yellow", stroke_width=2, stroke_fill="black")
    sheet.save(out)
    return out


def brief(campaign, clips, layout_code, style_code, t0, quick=False):
    """Everything the active agent needs to write the summary, hook and plan itself (owner 2026-11-16: each AI does what it is
    best at; Gemini only watches): Gemini's first word listen + OpenAI's second listen + the story (cached), all clips
    at once; then per clip the timed transcript, a 1-frame-a-second sheet, and a draft plan for the active agent to fill in."""
    if quick:  # suggesting picks (owner 2026-11-26, speed): no listens; the story only when it is already cached
        ctxs = []
        for c in clips:
            c["word_fixes"], c["word_doubts"] = [], []
            cache = Path(campaign) / "story" / f"{st._key(c['source'])}.json"
            ctxs.append(st.context(campaign, json.loads(cache.read_text(encoding="utf-8")), c)
                        if cache.is_file() else "(story not read yet: the full brief reads it)")
    else:
        gem, uploaded = fm.client(), []
        try:
            ctxs = [ctx for _, ctx in gemini_prep(gem, campaign, clips, uploaded, t0)]
        finally:
            for f in uploaded:
                try:
                    gem.files.delete(name=f.name)
                except Exception:
                    pass
    out = campaign / "previews" / "brief"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rules = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                      if p.suffix.lower() in fm.TEXT_EXT)
    text, drafts = [f"# Brief {stamp} ({layout_code} {style_code})", "", "## Required hashtags",
                    " ".join(ed.required_hashtags(rules)) or "none", ""], []
    import campaign as card_tool  # the campaign card: posting rules + the approved style every clip copies
    card = card_tool.load_card(campaign)
    text += ["## Campaign card", card_tool.summary(card) if card else
             f'NO CARD YET: python campaign.py card "{campaign.name}", check it, get the owner ok', ""]
    look = {}
    if layout_code != "T15" and card and card.get("approved_plan") and Path(card["approved_plan"]).is_file():
        first = json.loads(Path(card["approved_plan"]).read_text(encoding="utf-8"))["clips"][0]
        look = {k: first[k] for k in ("music_file", "music_start_s", "music_volume") if k in first}
        text += [f"Copy the approved plan's style (sound density, effects, music): {card['approved_plan']}",
                 f"  it has {len(first.get('sfx', []))} sfx and {len(first.get('events', []))} events in "
                 f"{first.get('trim_end', 0) - first.get('trim_start', 0):.0f} s", ""]
    for i, (c, ctx) in enumerate(zip(clips, ctxs), 1):
        sheet = frame_sheet(c, out / f"{stamp}_clip{i}_frames.png")
        text += [f"## Clip {i}: {c['path'].name} ({c['dur']:.1f} s)", f"Frames (1 a second): {sheet}", "", "### Story", ctx, "",
                 "### Words fixed (both listens agree)", *([f"- {f['heard']} -> {f['said']} at {f['start']:.1f}s"
                                                            for f in c["word_fixes"]] or ["- none"]),
                 "### Unsure words (pick the one that fits the scene; put it in word_fixes)",
                 *([f"- {d['start']:.1f}s '{d['heard']}': " + " / ".join(d["options"]) for d in c["word_doubts"]] or ["- none"]),
                 "", "### Transcript (seconds into the clip file; CHECK WORD lines sit under their line: settle them "
                 "with the text sequence)", *with_doubts(transcript_lines(c["words"]), c["word_doubts"]), ""]
        clip_part = {"clip_number": i, "trim_start": 0.0, "trim_end": round(c["dur"], 2), "subject_x": 0.5, "cut_out": [],
                     "keep_pauses": [], "hook_text": "", "hook_highlight_words": [], "highlight_words": [], "events": [],
                     "sfx": [], "title": "", "caption": "", "skipped_for_rules": [], "flash_forward": None, "context_tag": "",
                     "word_fixes": c["word_fixes"], "word_doubts": c["word_doubts"]}
        if layout_code == "T15":  # the standard edit: its look, song and sound settings from the locked reference plan
            ref = json.loads((ROOT / "templates" / "standard-plan-T15.json").read_text(encoding="utf-8"))["clips"][0]
            t15_draft = {**{k: v for k, v in ref.items() if k not in ("reframe", "word_replace", "hook_highlight_words2")},
                         **clip_part, "reframe": [], "word_replace": [], "hook_highlight_words2": [],
                         "denoise": False, "vivid_colour": 0, "sharpen": 1.0,
                         "caption_on_word": True, "words_per_caption": 1}
            if isinstance(t15_draft.get("preview_song"), dict):
                t15_draft["preview_song"] = {k: v for k, v in t15_draft["preview_song"].items() if k != "hush"}
            drafts.append(t15_draft)
        else:
            drafts.append({**clip_part, "in_app_song": "", "music_file": None, "music_volume": 0.1, **look})
    md = out / f"{stamp}.md"
    md.write_text("\n".join(text), encoding="utf-8")
    plan = out / f"plan_{stamp}_{layout_code}-{style_code}.json"
    plan.write_text(json.dumps({"template": layout_code, "style": style_code, "clips": drafts}, indent=2, ensure_ascii=False),
                    encoding="utf-8")
    return md, plan


QA_SCHEMA = {"type": "object", "properties": {
    "checklist": {"type": "object", "properties": {k: {"type": "string", "description": "one plain line: what works, what doesn't"}
                                                   for k in ("hook", "context", "engagement", "payoff")},
                  "required": ["hook", "context", "engagement", "payoff"]},
    "would_swipe_at_s": {"type": ["number", "null"], "description": "when a cold viewer would scroll away, null if never"},
    "confusing": {"type": "string", "description": "what a stranger would not get, or ''"},
    "fixes": {"type": "array", "items": {"type": "string"},
              "description": "concrete changes the editor can make (cut, move, re-trim, a punch/emoji/sound on a word)"}},
    "required": ["checklist", "would_swipe_at_s", "confusing", "fixes"]}

QA_PROMPT = """You are a cold viewer scrolling Shorts who has never seen this creator, and a sharp editor. Watch and listen
to the whole edit and review it by the clip-content flow: hook (do the first 2 s stop the scroll?), context (do you get
who / what / why it matters?), engagement (anything that makes you want to leave, any dead stretch?), payoff (does the
ending land?). Judge only what the edit controls (moment, trim, order, text, captions, zooms, sounds); never the
creator's camera or mic, never new footage. Say when you would swipe away, what is confusing, and the concrete fixes
that would make it better - only real improvements, none if it already works."""
WEAK_BEFORE_S = 5.0  # a cold viewer gone this early = a weak moment: suggest another


def qa(gem, mp4, t0):
    """Cold-viewer review of a finished edit: the checklist and the fixes (no score)."""
    f = fm.upload(gem, Path(mp4), "video/mp4")
    try:
        return fm.ask(gem, [{"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "high",
                             "processing": "static"}, {"type": "text", "text": QA_PROMPT}], QA_SCHEMA, "Review watches the edit", t0)
    finally:
        gem.files.delete(name=f.name)


FILLER_WORDS = {"the", "a", "an", "and", "to", "of", "it", "is", "i", "you", "that", "so", "like", "but", "just", "um",
                "uh", "in", "on", "at", "for", "with", "was", "be", "we", "he", "they", "this", "my", "me", "your", "it's"}


def _phrases(words, a, b):
    """Words between a and b, split where he pauses over 0.3 s."""
    out, cur = [], []
    for w in (w for w in words if a <= w["s"] and w["e"] <= b + 0.05):
        if cur and w["s"] - cur[-1]["e"] > 0.3:
            out.append(cur)
            cur = []
        cur.append(w)
    return out + ([cur] if cur else [])


TEASER = False  # --teaser: the flash-forward confused viewers (TJR 2026-11-16), so it is opt-in


def teaser(plan, clip):
    """With --teaser the edit opens on its peak (the plan's flash-forward, else the payoff line); without it the
    story plays in order and any flash-forward from Gemini is dropped."""
    if not TEASER:
        plan["flash_forward"] = None
        return
    ff = plan.get("flash_forward")
    if ff and 0.6 <= ff["end"] - ff["start"] <= 3.0:
        return
    last = (_phrases(clip["words"], plan["trim_start"], plan["trim_end"]) or [[]])[-1]
    while len(last) > 1 and last[-1]["e"] - last[0]["s"] > 2.5:
        last = last[1:]
    if last and last[-1]["e"] - last[0]["s"] >= 0.6:
        plan["flash_forward"] = {"start": last[0]["s"], "end": last[-1]["e"], "why": "the payoff line, shown first"}


FIT_SCHEMA = {"type": "object", "properties": {"sounds": {"type": "array", "items": {"type": "object", "properties": {
    "edit_s": {"type": "number"}, "file": {"type": "string"},
    "verdict": {"type": "string", "enum": ["fits", "misfit"]},
    "reason": {"type": "string", "description": "one plain line: what is happening there and why the sound fits or not"}},
    "required": ["edit_s", "file", "verdict", "reason"]}}}, "required": ["sounds"]}

FIT_PROMPT = """You are a sharp Shorts editor watching and LISTENING to this finished edit. Judge every sound effect below
by the SCENE: what is really happening on screen at that moment and how it feels (tone, mood, the joke). Never by the
literal word it lands on.
A sound is a MISFIT when: it illustrates a word for something that is not happening (a wish, a plan, a story, a
maybe: a chime on "fix" when nothing gets fixed); it clashes with the mood (a sad or magic or happy sound on a deadpan
complaint); it says the same thing as the sound just before it (a fail trumpet right after a wrong buzzer); it shows
an action nobody does (typing when nobody types); it covers a word; it feels random or cheesy.
It FITS when a viewer would feel it matches the moment: the pain, the bad news landing, the flip, the punchline, a
real action, a pop-up appearing. Only call a misfit you are sure of. Do not suggest new sounds.
Owner's taste: {taste}
SOUNDS (edit time, file, what it sounds like): {placed}"""


def fit_check(gem, side, sounds, t0):
    """Gemini watches the finished MP4 and judges each sound by the scene (report only): returns the misfit lines."""
    import re
    cards = {Path(str(p)).name: why for p, why in sounds.values()}
    placed = []
    for s in side["sounds"]:
        m = re.match(r"\s*([\d.]+)s (\S+)", s)
        if m:
            placed.append(f"{m[1]}s {m[2]}: {str(cards.get(m[2], ''))[:120]}")
    if not placed:
        return []
    import hashlib
    key = hashlib.sha1(("|".join(placed) + str(side.get("length_s"))).encode()).hexdigest()[:16]
    seen = fm.ROOT / ".cache" / "fit" / f"{key}.ok"
    if seen.is_file():  # the same sounds at the same times already passed: no new Gemini run (saves ~45 s)
        return []
    from concurrent.futures import ThreadPoolExecutor
    f = fm.upload(gem, Path(side["mp4"]), "video/mp4")
    parts = [{"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "high", "processing": "static"},
             {"type": "text", "text": FIT_PROMPT.format(taste=ed.taste(), placed="; ".join(placed))}]
    try:  # two separate opinions; a sound is a misfit only when both say so (one opinion swings run to run)
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(lambda _: fm.ask(gem, parts, FIT_SCHEMA, "Gemini checks each sound against the scene", t0),
                            range(2))
    finally:
        gem.files.delete(name=f.name)
    second = [s for s in b["sounds"] if s["verdict"] == "misfit"]
    misfits = [f"SOUND MISFIT at {s['edit_s']:.1f}s {s['file']}: {s['reason']}" for s in a["sounds"]
            if s["verdict"] == "misfit" and any(o["file"] == s["file"] and abs(o["edit_s"] - s["edit_s"]) < 0.5
                                                for o in second)]
    if not misfits:
        seen.parent.mkdir(parents=True, exist_ok=True)
        seen.write_text("ok")
    return misfits


def fill_gaps(plan, clip, layout):
    """Something new every 3 s: a gap with no edit and no sound gets a punch (or a hit sound) on its strongest word."""
    if plan.get("no_auto_zoom"):
        return []
    beats = sorted([e["time"] for e in plan.get("events", [])] + [c["time"] for c in plan.get("sfx", [])])
    edges = [plan["trim_start"]] + [t for t in beats if plan["trim_start"] <= t <= plan["trim_end"]] + [plan["trim_end"]]
    notes = []
    for a, b in zip(edges, edges[1:]):
        if b - a <= 2.0:
            continue
        inside = [w for w in clip["words"] if a + 0.6 < w["s"] < b - 0.6 and w["w"].lower().strip(".,!?") not in FILLER_WORDS]
        if not inside:  # a wordless stretch: the top-up gives it a sound that fits its moment
            continue
        w = max(inside, key=lambda w: len(w["w"]))
        if "zoom_punch" in layout["recipe"] and "No zooms" not in layout["recipe"] and "No punches" not in layout["recipe"]:
            plan["events"].append({"type": "zoom_punch", "time": w["s"], "sync_word": w["w"], "position": "on",
                                   "duration_s": 0.7, "content": str(layout["punch_scale"]), "source_time": -1,
                                   "screen_x": 0, "screen_y": 0, "sfx_file": "", "copies": "retention: gap over 3 s"})
            notes.append(f"{b - a:.1f} s gap: a zoom (no sound) on '{w['w']}'")
        else:  # no random hit sound: I add one only if a sound truly fits the scene there
            notes.append(f"{b - a:.1f} s gap with nothing new around '{w['w']}': add a fitting beat or leave it quiet")
    return notes


FIX_PROMPT = """A cold-viewer review of the finished edit of this CLIP (plan below) asked for fixes. Apply the ones the editor can
build, keeping the clip-content logic: the first 2 s stop the scroll (flash_forward on the peak, a punch/emoji and a
sound at once), clear context (context_tag), something new every 2-3 s, end on the payoff. Keep hook_text,
hook_highlight_words and word_fixes exactly; never cut or trim away the payoff, the moment it lands or the reaction
to it, and keep 2-3 s of setup before it; change trim, cut_out, flash_forward, context_tag, events and sfx as
needed (times are seconds into the clip file, sounds only from the list). Return the whole revised plan.
QA fixes: {fixes}
QA confusing: {confusing}
PLAN: {plan}
SOUNDS: {library}"""


def fix_plan(gem, plan, res, clip, video, library, t0):
    """One revision of the plan from the QA's fixes."""
    text = FIX_PROMPT.format(fixes="; ".join(res["fixes"]) or "none",
                             confusing=res["confusing"] or "none", plan=json.dumps(plan, ensure_ascii=False),
                             library=library)
    new = fm.ask(gem, [{"type": "text", "text": f"Transcript words: {json.dumps(clip['words'])}"}, video,
                       {"type": "text", "text": text}], CLIP_ITEM, "Gemini applies the QA fixes", t0)
    for k in ("hook_text", "hook_highlight_words", "word_fixes", "clip_number", "caption", "title"):
        if k in plan:
            new[k] = plan[k]
    return new


MIN_SOUNDS_PER_20S = 5  # benchmark clipper Shorts (2026-11-18): ~5-9 sounds per 20 s, each on a real moment
MAX_SOUND_GAP_S = 6.0  # they leave quiet stretches; only a long one gets a sound
TOPUP_SCHEMA = {"type": "object", "properties": {"sfx": {"type": "array",
                                                         "items": ed.STYLE_SCHEMA["properties"]["clips"]["items"]["properties"]["sfx"]["items"]}},
                "required": ["sfx"]}
TOPUP_PROMPT = """This edit has {have} sound effects in {secs:.0f} s; the owner wants at least {want}. Add exactly {need} more,
each on a moment that deserves one - a line, or a moment with no words (the win landing on screen, a jump, a fall,
a run past the camera: sync_word '') - where the clip has no sound yet (at least 0.8 s from the sounds it has),
first in these silent gaps: {gaps}. Pick each by what is really happening and what it means in context (a real
win, a joke, a shock, sarcasm), never by the literal word, the way a sharp Gen-Z editor would. Clearly audible over the voice (a loud clip needs punchy sounds, not soft ones), quiet stretches are fine, each one picked for what really happens at that moment (would a sharp editor pick exactly this one here? a
sound that only roughly fits sounds awkward), never covering a word that must be heard,
never mocking the creator. Times are seconds into the clip file; files only from the list.
SOUNDS IT HAS: {placed}
OWNER'S TASTE: {taste}
LIBRARY: {library}"""


def sound_count(plan):
    """Sounds planned inside the trim: word sounds plus the sounds paired with picture edits."""
    a, b = plan["trim_start"], plan["trim_end"]
    times = [c["time"] for c in plan.get("sfx", [])] + [e["time"] for e in plan.get("events", []) if e.get("sfx_file")]
    return len({round(t, 1) for t in times if a <= t <= b})


def top_up(gem, plan, clip, video, library, t0):
    """When the plan has fewer than MIN_SOUNDS_PER_20S sounds per 20 s, Gemini adds meaningful moment-tied ones."""
    secs = plan["trim_end"] - plan["trim_start"]
    want = max(1, round(MIN_SOUNDS_PER_20S * secs / 20))
    have = sound_count(plan)
    times = sorted(t for t in [c["time"] for c in plan.get("sfx", [])] + [e["time"] for e in plan.get("events", [])
                                                                       if e.get("sfx_file")]
                   if plan["trim_start"] <= t <= plan["trim_end"])
    edges = [plan["trim_start"]] + times + [plan["trim_end"]]
    cuts = plan.get("cut_out", [])
    gaps = [(x, y) for x, y in zip(edges, edges[1:]) if y - x > MAX_SOUND_GAP_S
            and not any(c["start"] <= x and c["end"] >= y for c in cuts)]
    if have >= want and not gaps:
        return []
    want = max(want, have + len(gaps))
    taste_file = ROOT / "audio-library" / "sound-taste.md"
    text = TOPUP_PROMPT.format(have=have, secs=secs, want=want, need=want - have, library=library,
                               gaps=", ".join(f"{x:.1f}-{y:.1f}s" for x, y in gaps) or "none",
                               placed="; ".join(f"{c['file']} at {c['time']:.1f}s on '{c['sync_word']}'" for c in plan["sfx"]) or "none",
                               taste=taste_file.read_text(encoding="utf-8") if taste_file.is_file() else "")
    words = [w for w in clip["words"] if plan["trim_start"] - 0.2 <= w["s"] <= plan["trim_end"]]
    new = fm.ask(gem, [{"type": "text", "text": f"Transcript words: {json.dumps(words)}"}, video,
                       {"type": "text", "text": text}], TOPUP_SCHEMA, "Gemini adds sounds", t0)["sfx"]
    taken = [c["time"] for c in plan["sfx"]]
    added = [c for c in new if all(abs(c["time"] - t) >= 0.5 for t in taken)][:want - have]
    plan["sfx"] += added
    return [f"{c['file'].split('/')[-1]} on '{c['sync_word']}'" for c in added]


MUSIC_CARDS = ROOT / "audio-library" / "music" / "music.json"


def music_check(plan, layout=None):
    """Every clip gets a fitting beat (owner 2026-11-18): a track marked "use" in music.json, started on its beat.
    "none" skips music on purpose (sponsor promo, a campaign that bans added music). Returns the problems."""
    cards = {k: v for k, v in json.loads(MUSIC_CARDS.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    good = [f"{k} ({v['mood']})" for k, v in cards.items() if v.get("use")]
    pick = plan.get("music_file")
    if (layout or {}).get("music") == "in_app" and not pick and plan.get("in_app_song"):
        plan["music_file"], plan["no_music"] = None, True  # T15: the song is added in the YouTube app
    if pick == "none" or plan.get("no_music"):
        plan["music_file"], plan["no_music"] = None, True  # kept in the saved plan, so a rebuild stays without music
        return []
    if not pick:
        return ["no music picked: set music_file to one that fits the clip's mood (or \"none\" on purpose): "
                + "; ".join(good)]
    if pick not in cards:
        path = Path(pick)
        if not path.is_absolute():
            path = ROOT / path
        if not path.is_file():
            return [f"music file not found: {pick}"]
        return []
    if not cards[pick].get("use"):
        return [f"music {pick} is not a 'use' track: pick one of " + "; ".join(good)]
    plan.setdefault("music_start_s", cards[pick].get("beat_start_s", 0))
    return []


def sound_precheck(plan, catalog, layout=None):
    """Before a --plan build (no Gemini, instant): enough sounds, no long silent gap, each with its reason, real files.
    A template with its own sfx_per_10s (T15) has its count checked by prebuild's DENSITY CHECK instead."""
    a, b = plan["trim_start"], plan["trim_end"]
    cuts = plan.get("cut_out", [])

    def kept(t):  # seconds of the finished clip before source time t (cut_out parts don't play; speed parts scale)
        t_ = t - a - sum(max(0.0, min(t, c["end"]) - c["start"]) for c in cuts if c["start"] < t)
        return t_ + sum((max(0.0, min(t, s["end"]) - max(a, s["start"]))) * (1 / s["speed"] - 1)
                        for s in plan.get("speed") or [] if s["start"] < t and s.get("speed"))

    want = max(1, round(MIN_SOUNDS_PER_20S * kept(b) / 20))
    have = sound_count(plan)
    out = [] if have >= want or (layout or {}).get("sfx_per_10s") else [f"only {have} sounds, need {want}+ ({MIN_SOUNDS_PER_20S} per 20 s)"]
    times = sorted(t for t in [c["time"] for c in plan.get("sfx", [])] + [e["time"] for e in plan.get("events", [])
                                                                       if e.get("sfx_file")] if a <= t <= b)
    edges = [a] + times + [b]
    if not plan.get("broll_optional"):
        out += [f"no sound {x:.1f}-{y:.1f}s (over {MAX_SOUND_GAP_S:.0f} s)" for x, y in zip(edges, edges[1:])
                if kept(y) - kept(x) > MAX_SOUND_GAP_S]
    for c in plan.get("sfx", []):
        if not c.get("why", "").strip():
            out.append(f"{c['file']} at {c['time']:.1f}s has no 'why' (what is on screen + why this sound fits)")
        if c["file"] not in catalog:
            out.append(f"{c['file']} at {c['time']:.1f}s is not in the sound library")
    return out


def edge_precheck(plan, clip):
    """Before a --plan build, instant (owner 2026-11-26: these sent clips back): no word cut in half at the trim
    or a cut_out edge. Returns the problems."""
    out = []
    edges = [("start", plan["trim_start"]), ("end", plan["trim_end"])]
    edges += [(f"cut_out {c['start']:.2f}-{c['end']:.2f}", t) for c in plan.get("cut_out", []) for t in (c["start"], c["end"])]
    for name, t in edges:
        for w in clip["words"]:
            if w["s"] + 0.05 < t < w["e"] - 0.05:
                out.append(f"{name} at {t:.2f}s cuts '{w['w']}' ({w['s']:.2f}-{w['e']:.2f}): move it to {w['s']:.2f} or {w['e']:.2f}")
    return out


def length_s(plan):
    cut = sum(max(0.0, min(c["end"], plan["trim_end"]) - max(c["start"], plan["trim_start"])) for c in plan.get("cut_out", []))
    return plan["trim_end"] - plan["trim_start"] - cut


def sound_report(side, plan, layout=None):
    """Sounds that really play vs. planned, per 20 s (target 5-9; T15: per 10 s, a warning outside its range), and
    every planned sound that got dropped."""
    placed = [x for x in side["sounds"] if x.strip()]
    rng = (layout or {}).get("sfx_per_10s")
    if rng:
        per10 = len(placed) / max(side["length_s"], 1) * 10
        out = [f"Sounds placed: {len(placed)} of {len(plan.get('sfx', []))} planned = {per10:.1f} per 10 s"
               + ("" if rng[0] <= per10 <= rng[1] else f"  (WARN: outside {rng[0]}-{rng[1]} per 10 s)")]
        return out + [f"SOUND DROPPED: {n}" for n in side["notes"] if "sound" in n and "left out" in n]
    per20 = len(placed) / max(side["length_s"], 1) * 20
    out = [f"Sounds placed: {len(placed)} of {len(plan.get('sfx', []))} planned = {per20:.0f} per 20 s"
           + ("" if per20 >= MIN_SOUNDS_PER_20S else f"  SOUNDS THIN: add more (target {MIN_SOUNDS_PER_20S}+ per 20 s)")]
    out += [f"SOUND DROPPED: {n}" for n in side["notes"] if "sound" in n and "left out" in n]
    return out


def say_qa(res):
    for k, v in res["checklist"].items():
        fm.say(f"  Review {k}: {v}")
    if res["would_swipe_at_s"] is not None:
        fm.say(f"  Review: a cold viewer would swipe at {res['would_swipe_at_s']:.1f}s")
    if res["confusing"]:
        fm.say(f"  Review confusing: {res['confusing']}")
    for fix in res["fixes"]:
        fm.say(f"  Review fix: {fix}")


def captions_clean(mp4):
    """True when caption_check finds nothing wrong (one line, centred, no overlap...)."""
    out = subprocess.run([sys.executable, str(ROOT / "caption_check.py"), str(mp4)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout
    return " 0 problem(s)" in out


def auto_checks(mp4):
    """The quick checks on every finished edit (~20 s; the owner is the QA for the rest, 2026-11-16): the caption
    check, black frames, flashes (a frame far brighter than both neighbours) and sound peaks. Problem lines, or []."""
    import numpy as np
    out = subprocess.run([sys.executable, str(ROOT / "caption_check.py"), str(mp4)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout
    problems = [] if " 0 problem(s)" in out else ["captions: " + line.strip() for line in out.splitlines()[1:]
                                                 if line.strip() and not line.strip().startswith("CHECK:")]
    problems += [line.strip() for line in out.splitlines() if line.strip().startswith("CHECK:")]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-vf", "fps=30,scale=54:96", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    lum = np.frombuffer(raw, np.uint8).reshape(-1, 96 * 54).mean(axis=1)
    black = [round(i / 30, 2) for i in range(len(lum)) if lum[i] < 8]
    flash = [round(i / 30, 2) for i in range(1, len(lum) - 1) if lum[i] - max(lum[i - 1], lum[i + 1]) > 40]
    problems += [f"black frames at {black[:8]}"] * bool(black) + [f"flash at {flash[:8]}"] * bool(flash)
    peak = peak_db(mp4)
    if peak > -0.8:
        problems.append(f"sound peaks at {peak:.1f} dBFS (limit -0.8)")
    lufs = loudness(mp4)
    if lufs < QUIET_LUFS:
        problems.append(f"TOO QUIET: {lufs:.1f} LUFS (limit {QUIET_LUFS:.0f}); the voice is lost: rebuild with --no-clean")
    return list(dict.fromkeys(problems))


VOICE_CHAIN = "highpass=f=80,dynaudnorm=f=200:g=15:p=0.9:m=10,acompressor=threshold=-20dB:ratio=3:attack=5:release=80"


def clean_voice(clip, deep=False):
    """The clip with a levelled voice, cached next to the clip; the original stays untouched.
    Default (owner 2026-11-26, speed): one ffmpeg pass, ~1 s: hum cut, light denoise, quiet parts levelled.
    deep=True (--deep-clean, loud crowd/music behind the voice): Bandit's speech stem with a little room left in,
    ~5 s of CPU per second of clip."""
    src = Path(clip["path"])
    out = src.parent / "clean" / f"{src.stem}_{'dv' if deep else 'lv'}.mp4"  # _lv: voice levelled, _dv: Bandit
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:  # a re-cut clip of the same name is cleaned again
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    if not deep:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-af", "afftdn=nf=-25," + VOICE_CHAIN,
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out)], check=True)
        return out
    import sound_split
    stems = sound_split.split(src, src.parent / "clean" / src.stem)
    if not stems:
        return None
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-i", str(stems["speech"]), "-i", str(stems["music"]),
                    "-i", str(stems["effects"]), "-filter_complex",
                    f"[1:a]{VOICE_CHAIN}[v];"
                    "[2:a][3:a]amix=inputs=2:normalize=0,volume=0.18[room];"
                    "[v][room]amix=inputs=2:normalize=0[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out)], check=True)
    return out


DENOISE_VF = "hqdn3d=2:1.5:4:3,unsharp=5:5:0.6:5:5:0"  # light: grain and compression noise out, edges back


def denoise(path):
    """The clip's picture denoised and lightly sharpened (plan "denoise": true, set by the pre-build QUALITY CHECK on a
    1080p source); the sound is copied. Cached next to it, redone when the clip is newer."""
    src = Path(path)
    out = (src.parent if src.parent.name == "clean" else src.parent / "clean") / f"{src.stem}_dn.mp4"
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", DENOISE_VF, "-c:v", "libx264", "-crf", "16",
                    "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "copy", str(out)], check=True)
    return out


def clean_drop(clip, deep=False):
    """The cleaned clip and how many dB quieter cleaning made it, measured once per clip (kept next to the cleaned
    file): a rebuild never re-measures, and a cleaning that was too quiet is never redone just to be thrown away."""
    cleaned = clean_voice(clip, deep)
    if not cleaned:
        return None, 0.0
    memo = cleaned.with_suffix(".drop.json")
    src = Path(clip["path"])
    key = [src.stat().st_size, src.stat().st_mtime, cleaned.stat().st_mtime]
    if memo.is_file():
        saved = json.loads(memo.read_text(encoding="utf-8"))
        if saved.get("key") == key:
            return cleaned, saved["drop"]
    drop = loudness(src) - loudness(cleaned)
    memo.write_text(json.dumps({"key": key, "drop": round(drop, 2)}), encoding="utf-8")
    return cleaned, drop


def end_card(campaign):
    """The campaign's own end CTA video (resource-materials/cta/), the 9:16 one first, or None."""
    cards = [f for f in sorted((campaign / "resource-materials" / "cta").glob("*")) if f.suffix.lower() in (".mp4", ".mov")]
    return next((f for f in cards if "9x16" in f.name.lower() or "9;16" in f.name), cards[0] if cards else None)


def loudness(path):
    """Integrated loudness in LUFS (the whole file)."""
    out = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "ebur128", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", out)
    return float(m[-1]) if m else -70.0


QUIET_LUFS = -30.0  # an edit quieter than this has a lost voice (Brenduh pick 9 came out at -38.6, owner 2026-11-18)
CLEAN_MAX_DROP = 4.0  # voice cleaning that lowers the clip more than this took the voice for music (singing): keep raw


def peak_db(path):
    out = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    m = re.search(r"max_volume: (-?[\d.]+) dB", out)
    return float(m.group(1)) if m else 0.0


def add_end_card(mp4, card):
    """The edit with the campaign's CTA video after it (a new file next to it), the CTA's peak held under -3 dB."""
    out = Path(mp4).with_name(f"{Path(mp4).stem}_CTA.mp4")
    gain = min(0.0, -3.0 - peak_db(card))
    v = "fps=30,scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    a = "aresample=48000,aformat=channel_layouts=stereo"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-i", str(card), "-filter_complex",
                    f"[0:v]{v}[v0];[1:v]{v}[v1];[0:a]{a}[a0];[1:a]{a},volume={gain:.1f}dB[a1];"
                    "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]", "-c:v", "libx264",
                    "-crf", "18", "-preset", "medium", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
                   check=True)
    return out


def song_preview(mp4, cfg):
    """A copy of the edit with a song under the voice, as the song added in the app would sound (owner review only):
    cfg = {file, start_s, vs_voice_db}; the song sits vs_voice_db under the edit's talking level and fades out."""
    import edit_from_reference as ed_
    import numpy as np
    song_file = str(cfg["file"])
    if "<edits dir>/" in song_file or "<edits dir>\\" in song_file:
        rel = song_file.split("<edits dir>", 1)[1].lstrip("/\\")
        edits_dir = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping"))
        song_file = str(next((p for p in (ROOT / rel, edits_dir / rel) if p.is_file()), ROOT / rel))
    cfg = {**cfg, "file": song_file}
    out = Path(mp4).with_name(f"{Path(mp4).stem}_PREVIEW_song.mp4")
    voice = ed_.pcm16k(mp4)
    song = ed_.pcm16k(cfg["file"])[int(16000 * cfg.get("start_s", 0)):][:len(voice)]
    gain = ed_.rms_db(voice[np.abs(voice) > 0.01]) + cfg.get("vs_voice_db", -10.0) - ed_.rms_db(song)
    dur = len(voice) / 16000
    if cfg.get("vs_voice_lufs") is not None:  # perceived level: the song's LUFS this far under the edit's (a benchmark's stems)
        def lufs(*inp):
            m = re.findall(r"I:\s+(-?[\d.]+) LUFS", subprocess.run(
                ["ffmpeg", "-v", "info", *inp, "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True, errors="replace").stderr)
            return float(m[-1]) if m else None
        lv, ls = lufs("-i", str(mp4)), lufs("-ss", f"{cfg.get('start_s', 0):.2f}", "-t", f"{dur:.2f}", "-i", str(cfg["file"]))
        if lv is not None and ls is not None:
            gain = lv + float(cfg["vs_voice_lufs"]) - ls
    fade = "" if cfg.get("loop") else f",afade=t=out:st={max(0, dur - 1):.2f}:d=1"  # a loop never fades out
    if cfg.get("hush"):  # the music dips just before the last line (hush = {at, len, db})
        h = cfg["hush"]
        fade += (f",volume=enable='between(t,{h['at']:.2f},{h['at'] + h.get('len', 0.5):.2f})':volume={10 ** (h.get('db', -10) / 20):.3f}")
    if cfg.get("swell"):  # the music rises for the ending (swell = {at, db, len}): a ramp up, then held
        sw = cfg["swell"]
        at_, len_, g = float(sw["at"]), max(0.1, float(sw.get("len", 1.5))), 10 ** (float(sw.get("db", 4)) / 20)
        fade += f",volume='if(lt(t,{at_:.2f}),1,1+({g:.3f}-1)*min(1,(t-{at_:.2f})/{len_:.2f}))':eval=frame"
    duck = cfg.get("duck")  # the music dips under each spoken word and comes back in the gaps
    mix = ("[0:a]asplit[v1][v2];[m][v2]sidechaincompress=threshold=0.03:ratio=4:attack=15:release=180[md];"
           "[v1][md]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.89:level=false[a]") if duck else         "[0:a][m]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.89:level=false[a]"
    if duck and cfg.get("vs_voice_lufs") is None:
        gain += 3.0  # the ducked bed sits at its level in the gaps, under the voice while he talks
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-ss", f"{cfg.get('start_s', 0):.2f}", "-i", str(cfg["file"]),
                    "-filter_complex", f"[1:a]atrim=0:{dur:.2f},volume={gain:.1f}dB{fade}[m];" + mix,
                    "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out)], check=True)
    return out


def retention(side):
    """Short notes on the first 2 s and on stretches over 3 s where nothing new happens."""
    times = sorted(float(x.split("s ")[0]) for x in side["edits"] + side["sounds"] if x.strip() and x.split("s ")[0].strip()
                   .replace(".", "", 1).isdigit())
    notes = [] if times and times[0] <= 0.6 else ["nothing happens in the first 0.6 s"]
    for a, b in zip([0.0] + times, times + [side["length_s"]]):
        if b - a > 3.0:
            notes.append(f"{a:.1f}-{b:.1f}s: {b - a:.1f} s with nothing new")
    return notes


def style_for(layout, text):
    """The editor's style dict: the template's layout with the text style's hook and captions."""
    common = dict(font=text["font"], weight=text["weight"], color=text["color"], stroke_color=text["stroke_color"],
                  stroke_width=text["stroke_width"], background="", uppercase=text["case"] == "upper",
                  case=text["case"], highlight_color=text["accent"])
    style = {"framing": layout["framing"], "band": layout.get("band"), "gameplay": layout.get("gameplay"),
             "lower": layout.get("lower"),
             "cut_pauses_over_s": layout.get("cut_pauses_over_s", 1.2),  # dead air goes (null keeps pauses: silent reactions)
             "punch_scale": layout["punch_scale"], "music_under_speech": True, "music_cue": "none", "music_vs_voice_db": -10.0,  # under the voice but heard (owner 2026-11-26 "I still can't hear music" at -16; approved edits used -9)
              "sfx_cues": "",
             **({"sfx_vs_voice_db": layout["sfx_vs_voice_db"]} if "sfx_vs_voice_db" in layout else {}),  # T15: -12 like Epiphany
             "bars_overlay": layout.get("bars_overlay", False), "plan_defaults": layout.get("plan_defaults") or {},
             "broll_check": layout.get("broll_check"),
             "caption": dict(common, size=text["caption_size"], position_y=layout["caption_y"],
                             uppercase=text.get("caption_case", text["case"]) == "upper",
                             case=text.get("caption_case", text["case"]), no_emojis=text.get("caption_emojis") is False,
                             word_colors=text.get("word_colors") or [text["color"]], words_per_caption=text["words"],
                             emoji_after=True,  # one word at a time in turning colours (owner 2026-11-18), else karaoke
                             active_color=None if text.get("word_colors") else text["accent"], off=layout.get("captions") is False,
                             pop=bool(text.get("caption_pop"))),
             "hook": dict(common, size=text["hook_size"], position_y=layout["hook_y"], line_height=1.25,
                          uppercase=text.get("hook_case", text["case"]) == "upper", case=text.get("hook_case", text["case"]),
                          duration_s=60.0 if layout["hook_stays"] else 3.5, accent2=text.get("hook_accent2"))}
    return style


LOWER_SCHEMA = {"type": "object", "properties": {"shots": {"type": "array", "items": {"type": "object", "properties": {
    "source_time": {"type": "number", "description": "seconds into the SOURCE video where the shot starts"},
    "duration_s": {"type": "number", "description": "2-8 s"},
    "subject_x": {"type": "number", "description": "where the thing to show is across the picture, 0 left to 1 right"},
    "what": {"type": "string", "description": "what the shot shows, a few words"}},
    "required": ["source_time", "duration_s", "subject_x", "what"]}}}, "required": ["shots"]}


def find_lower(gem, layout, clip, t0):
    """T7/T8: shots from the creator's own source video for the bottom half of the split screen."""
    f = None
    if clip["source"].startswith("http"):
        src = ed.source_part(clip)
    else:
        f = fm.upload(gem, Path(clip["source"]), "video/mp4")
        src = [{"type": "text", "text": f"SOURCE VIDEO (the clip file starts at {clip['offset']:.1f} s of it):"},
               {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "low", "processing": "static"}]
    a, b = clip["offset"], clip["offset"] + clip["dur"]
    said = " ".join(w["w"] for w in clip["words"])
    prompt = (f"A split-screen Short: the top half shows the creator at {a:.0f}-{b:.0f} s of this source video, saying: "
              f"\"{said}\". Find 2-6 shots for the BOTTOM half: {layout['lower_find']}. Each shot is one clean camera "
              f"shot (no cut inside), 2-8 s, as close to {a:.0f}-{b:.0f} s as possible, never a shot of the creator "
              f"alone talking to the camera, never a sponsor or ad read. Empty list when the video has none.")
    try:
        shots = fm.ask(gem, src + [{"type": "text", "text": prompt}], LOWER_SCHEMA, "Gemini finds the bottom-half shots",
                       t0)["shots"]
    finally:
        if f:
            gem.files.delete(name=f.name)
    for x in shots:
        fm.say(f"  Bottom shot {x['source_time']:.1f}s +{x['duration_s']:.1f}s: {x['what']}")
    return shots or fm.fail(f"{layout['name']}: no {layout['lower']} shots in the source video of {clip['path'].name}; "
                            "pick another template")


def plan_clips(campaign, clips, sounds, layout, t0, hooks=(), design=True):
    gem, uploaded = fm.client(), []
    try:
        fm.say(f"\nGemini plans {len(clips)} clip(s) with the {layout['name']} template")
        parts, _ = ed.rules_parts(gem, campaign, uploaded)
        videos = []
        for i, (c, (video, ctx)) in enumerate(zip(clips, gemini_prep(gem, campaign, clips, uploaded, t0)), 1):
            videos.append(video)
            parts += [{"type": "text", "text": f"CLIP {i} STORY:\n{ctx}"},
                      {"type": "text", "text": f"CLIP {i}: {c['path'].name} ({c['dur']:.1f} s). Transcript words "
                                               f"(s/e = seconds into this file): {json.dumps(c['words'])}"}, video]
        _, sfx = ed.library_text(sounds)
        parts.append({"type": "text", "text": PROMPT.format(
            name=layout["name"], lo=ed.TARGET_S[0], hi=ed.TARGET_S[1], recipe=layout["recipe"],
            types=", ".join(ed.BUILD_TYPES), sfx=sfx,
            hook_rule=("the owner's own hooks, word for word: " + "; ".join(f"CLIP {i}: {h}" for i, h in enumerate(hooks, 1))
                       + ". Only add ONE fitting single emoji at the end when the owner's hook has none; otherwise")
            if hooks else "")})
        plans = fm.ask(gem, parts, SCHEMA, "Gemini is planning", t0)["clips"]
        for plan in plans:
            n = plan["clip_number"]
            if 1 <= n <= len(clips):
                plan["word_fixes"] = clips[n - 1]["word_fixes"]  # saved, so a rebuild keeps the corrected words
                plan["word_doubts"] = clips[n - 1]["word_doubts"]  # the listens disagreed: the owner decides
                if design:
                    plan["sfx"] = ed.design_sounds(gem, plan, clips[n - 1], videos[n - 1], sfx, t0)
                    for note in top_up(gem, plan, clips[n - 1], videos[n - 1], sfx, t0):
                        fm.say(f"  Sound added (busy with sound): {note}")
                if layout.get("lower"):
                    plan["lower_shots"] = find_lower(gem, layout, clips[n - 1], t0)
        return plans
    finally:
        for f in uploaded:
            try:
                gem.files.delete(name=f.name)
            except Exception:
                pass


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Edit clips with a saved template and text style, in Concat.")
    ap.add_argument("campaign")
    ap.add_argument("template", help="T1-T9 (see templates/layouts.json), or 'brief' (alias summary): word check + story + transcript + frames + draft plan for agent review")
    ap.add_argument("clips", nargs="+", help="pick numbers or .mp4 paths")
    ap.add_argument("--style", help="S1-S5 text style (default: the template's own)")
    ap.add_argument("--brief-template", help="brief: the template the draft plan is for (default T2)")
    ap.add_argument("--plan", help="rebuild from a saved plan json (no Gemini run); give the clips in the same order")
    ap.add_argument("--hook", action="append", default=[], help="the owner's hook, one per clip in order")
    ap.add_argument("--redesign-sounds", action="store_true", help="with --plan: run the sound design pass again")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--no-listen", action="store_true", help="skip Gemini's listening check of the sounds")
    ap.add_argument("--listen", action="store_true", help="T15: run Gemini's listening check of the sounds (off by default: "
                    "it rewrote a hand-made sound list with doubled whooshes, Jobs v3)")
    ap.add_argument("--context-tag", action="store_true", help="show the plan's small context line under the hook")
    ap.add_argument("--hook-stays", action="store_true", help="keep the hook on screen the whole clip")
    ap.add_argument("--gameplay", help="T6: one game folder in gameplay-library/ (e.g. subway-surfers); default: any")
    ap.add_argument("--no-clean", action="store_true", help="keep the clip's own sound (no voice cleaning)")
    ap.add_argument("--deep-clean", action="store_true", help="Bandit voice split (slow, ~5 s per clip second): only for "
                    "a loud crowd or music behind the voice; default is the 1 s ffmpeg clean")
    ap.add_argument("--quick", action="store_true", help="brief: Whisper + frames + cached story only, no Gemini/OpenAI "
                    "listens (~20 s): for suggesting picks; run the full brief on the owner's pick")
    ap.add_argument("--teaser", action="store_true", help="open on the peak (flash-forward); default: the story in order")
    ap.add_argument("--review", action="store_true", help="run Gemini's cold-viewer story review (off by default: "
                    "the active agent does the story check; earlier automated reviews missed scene jumps and added fake facts)")
    ap.add_argument("--skip-sound-check", action="store_true", help="with --plan: build even if the sounds are thin")
    ap.add_argument("--check-only", action="store_true", help="with --plan: run every pre-build check, print them all, "
                    "build nothing (seconds; the join listen is one Gemini call)")
    ap.add_argument("--skip-join-listen", action="store_true", help="T15: skip the Gemini listen at the cut_out joins")
    ap.add_argument("--skip-prebuild", action="store_true", help="build even when the pre-build checks (SAFE ZONE, TITLE, "
                    "LENGTH; T15: B-ROLL, TIMING, DENSITY, JOIN LISTEN) fail (only when the owner says so)")
    ap.add_argument("--fit", action="store_true", help="run Gemini's sound fit check (off by default on T15: ~2 min, "
                    "rarely finds anything)")
    ap.add_argument("--no-fit", action="store_true", help="skip Gemini's check that each sound fits its scene")
    ap.add_argument("--no-review", action="store_true", help=argparse.SUPPRESS)  # the default now; kept for old commands
    ap.add_argument("--apply-review", action="store_true",
                    help="rebuild with the review's fixes (default: only report them; its fixes once added fake facts)")
    ap.add_argument("--plan-only", action="store_true",
                    help="save Gemini's plan (words checked, no sound design) and stop for the active agent to write the sounds")
    args = ap.parse_args()
    global TEASER
    TEASER = args.teaser
    args.review = args.review or args.apply_review
    t0 = time.time()
    if args.template.lower() in ("brief", "summary"):  # the active agent writes the summary, hook and plan from this
        campaign = fm.find_campaign(args.campaign)
        prep_clips.wait(campaign, fm.say)
        progress.log(campaign, f"brief {' '.join(args.clips)} start")
        clips = ed.resolve_clips(campaign, args.clips, t0)
        for c in clips:
            c["words"] = ra.transcribe(c["path"], wc.load_hints(campaign))
        from concurrent.futures import ThreadPoolExecutor  # the voice cleaning runs while Gemini listens
        pool = ThreadPoolExecutor(1)
        cleaning = [] if args.no_clean or args.quick else [pool.submit(clean_voice, c, args.deep_clean) for c in clips]
        pool.shutdown(wait=False)
        import campaign as card_tool
        look = (card_tool.load_card(campaign) or {}).get("style", {})
        code = (args.brief_template or "T15").upper()  # T15 is the standard edit; an old card style only by --brief-template
        md, plan = brief(campaign, clips, code, (args.style or ("S8" if code == "T15" else look.get("text_style") or "S1")).upper(),
                         t0, args.quick)
        for job in cleaning:
            job.result()
        progress.log(campaign, f"brief done ({fm.elapsed(t0)})")
        fm.say(f"\nBrief: {md}\nDraft plan (fill in, then build with --plan): {plan}\nDone in {fm.elapsed(t0)}")
        return
    layout = LAYOUTS.get(args.template.upper()) or fm.fail(f"No template {args.template}. Templates: {', '.join(LAYOUTS)}")
    if args.hook_stays:
        layout = dict(layout, hook_stays=True)
    code = (args.style or layout["style"]).upper()
    text = STYLES.get(code) or fm.fail(f"No text style {code}. Styles: {', '.join(STYLES)}")
    campaign = fm.find_campaign(args.campaign)
    prep_clips.wait(campaign, fm.say)
    fm.say(f"Campaign: {campaign.name}   Template: {args.template.upper()} {layout['name']}   Text: {code} {text['name']}")
    clips = ed.resolve_clips(campaign, args.clips, t0)
    sounds = ed.sound_catalog(campaign)
    for c in clips:
        c["words"] = ra.transcribe(c["path"], wc.load_hints(campaign))
        fm.say(f"  {c['path'].name}: {len(c['words'])} words ({fm.elapsed(t0)})")
    out_dir = ed.edits_dir(campaign)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if args.plan:
        plan_text = Path(args.plan).read_text(encoding="utf-8")
        saved = plan_schema.validate_or_die(json.loads(plan_text), args.plan, plan_text)  # hallucinated key = FAIL, not a silent no-op
        fm.say(f"Plan: {Path(args.plan).name} (v{plan_schema.version(saved)})")
        plans = saved["clips"]
        for plan in plans:  # the real words first, so the retention beats land on them
            if 1 <= plan["clip_number"] <= len(clips):
                clip = clips[plan["clip_number"] - 1]
                for r in plan.get("word_replace", []):  # hand-timed words for a stretch (song lyrics, missed lines)
                    clip["words"] = sorted([w for w in clip["words"] if not r["start"] <= w["s"] < r["end"]] +
                                           [dict(w, p=1.0) for w in r["words"]], key=lambda w: w["s"])
                    fm.say(f"  Words set by hand: {r['start']}-{r['end']} s")
                for fix in wc.apply(clip, plan.get("word_fixes", [])):
                    fm.say(f"  Word fixed: {fix}")
        for plan in plans:  # older plans get the teaser and the retention beats too
            if 1 <= plan["clip_number"] <= len(clips):
                teaser(plan, clips[plan["clip_number"] - 1])
                for note in fill_gaps(plan, clips[plan["clip_number"] - 1], layout):
                    fm.say(f"  Retention fix: {note}")
        checks = [("MUSIC CHECK", lambda p, c: music_check(p, layout), "Music not ready: set each clip's music_file in the plan"),
                  ("CUT CHECK", edge_precheck, "A cut takes a word in half: move the trim/cut_out edges, then build")]
        if not args.redesign_sounds and not args.skip_sound_check:  # stop in seconds, not after a wasted build
            checks.append(("SOUND CHECK", lambda p, c: sound_precheck(p, sounds, layout),
                           "Sounds not ready: fix the plan's sfx (more sounds, each with a 'why' that matches the moment)"))
        failed = []
        for name, check, why in checks:
            bad = [f"  {name} clip {p['clip_number']}: {n}" for p in plans if 1 <= p["clip_number"] <= len(clips)
                   for n in check(p, clips[p["clip_number"] - 1])]
            if bad:
                fm.say("\n".join(bad))
                failed.append(why)
                if not args.check_only:
                    fm.fail(why)
        for p in plans:
            n = length_s(p)
            if not 10 <= n <= 20:
                fm.say(f"  LENGTH clip {p['clip_number']}: {n:.1f} s (target 10-20 s; fine only when the moment needs it)")
        if not args.skip_prebuild:  # every template: safe zone, title, length; T15 adds b-roll, timing, density, join listen
            import prebuild
            import campaign as card_tool
            card = card_tool.load_card(campaign)
            gem_j = None if args.skip_join_listen or not layout.get("broll_check") else fm.client()
            for p in plans:
                if not 1 <= p["clip_number"] <= len(clips):
                    continue
                progress.log(campaign, f"pre-build checks clip {p['clip_number']}", p["clip_number"], len(plans))
                res, numbers = prebuild.run(p, clips[p["clip_number"] - 1], layout, gem_j, t0, card=card,
                                            caption_size=text["caption_size"])
                fm.say(f"  Pre-build clip {p['clip_number']}: {numbers['length_s']:.1f} s, per 10 s: {numbers['cuts']} cuts, "
                       f"{numbers['zooms']} zooms, {numbers['sounds']} sounds" + (" (T15 reference " + ", ".join(
                           f"{v} {k}" for k, v in layout["density_per_10s"].items()) + ")" if layout.get("density_per_10s") else ""))
                for name, lines in res.items():
                    fm.say(f"  {name} clip {p['clip_number']}: " + ("OK" if not lines else ""))
                    for line in lines:
                        fm.say(f"    {line}")
                progress.log(campaign, f"pre-build checks done clip {p['clip_number']}: {prebuild.problems(res)} problem(s)")
                if prebuild.problems(res):  # CHECK BY EAR lines (one ear only) are listened to, not a fail
                    failed.append("pre-build checks: fix the lines above in the plan (exact values; "
                                  "python prebuild.py ... --autofix applies the mechanical ones)")
            if failed and not args.check_only:
                fm.fail("Pre-build checks failed: fix the plan (or --skip-prebuild when the owner says so)")
        if args.check_only:
            fm.say("\nCheck only: " + ("ALL CHECKS OK, ready to build" if not failed else f"{len(failed)} check group(s) failed"))
            return
        if layout.get("lower") and any(not p.get("lower_shots") for p in plans):
            gem_l = fm.client()
            for plan in plans:
                if not plan.get("lower_shots") and 1 <= plan["clip_number"] <= len(clips):
                    plan["lower_shots"] = find_lower(gem_l, layout, clips[plan["clip_number"] - 1], t0)
        if args.redesign_sounds:  # the latest sound workflow on a saved plan: the design pass decides every sound
            gem_d = fm.client()
            _, lib = ed.library_text(sounds)
            for plan in plans:
                c = clips[plan["clip_number"] - 1]
                f = fm.upload(gem_d, c["path"], "video/mp4")
                try:
                    video = {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "low", "processing": "static"}
                    plan["sfx"] = ed.design_sounds(gem_d, plan, c, video, lib, t0)
                finally:
                    gem_d.files.delete(name=f.name)
    else:
        from concurrent.futures import ThreadPoolExecutor  # the voice cleaning runs while Gemini plans
        pool = ThreadPoolExecutor(1)
        cleaning = [] if args.no_clean else [pool.submit(clean_voice, c, args.deep_clean) for c in clips]
        pool.shutdown(wait=False)
        plans = plan_clips(campaign, clips, sounds, layout, t0, args.hook, design=not args.plan_only)
        for job in cleaning:
            job.result()
        for plan in plans:
            if 1 <= plan["clip_number"] <= len(clips):
                c = clips[plan["clip_number"] - 1]
                teaser(plan, c)
                for note in fill_gaps(plan, c, layout):
                    fm.say(f"  Retention fix: {note}")
    style = style_for(layout, text)
    style["context_tag"] = args.context_tag
    if args.gameplay and style.get("gameplay"):
        game = ROOT / style["gameplay"] / args.gameplay
        game.is_dir() or fm.fail(f"No gameplay folder {game}")
        style["gameplay"] = str(game.relative_to(ROOT))
    rules_text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                           if p.suffix.lower() in fm.TEXT_EXT)
    tags = ed.required_hashtags(rules_text)
    plan_file = Path(args.plan) if args.plan else out_dir / f"plan_{stamp}_{args.template.upper()}-{code}.json"
    plan_file.write_text(json.dumps({"template": args.template.upper(), "style": code, "clips": plans}, indent=2,
                                    ensure_ascii=False), encoding="utf-8")
    if args.plan_only:
        for plan in plans:
            for d in plan.get("word_doubts", []):
                fm.say(f"  CHECK WORD (ask the owner before building) clip {plan['clip_number']} at {d['start']:.1f}s: "
                       f"'{d['heard']}' - " + " / ".join(f"'{o}'" for o in d["options"]))
        fm.say(f"\nPlan saved (no sounds yet): {plan_file}")
        return
    _, sfx_lib = ed.library_text(sounds)
    if layout.get("fit_check") is False and not args.fit:
        args.no_fit = True
    if layout.get("broll_check") and not args.listen:  # T15: the plan's sounds are built as written
        args.no_listen = True
    gem = None if args.no_listen and not args.review and args.no_fit else fm.client()
    cc, done = ed.Concat(), []
    from concurrent.futures import ThreadPoolExecutor
    fit_pool = ThreadPoolExecutor(1)
    try:
        for i, c in enumerate(clips, 1):
            plan = next((p for p in plans if p["clip_number"] == i), None)
            if plan is None:
                fm.say(f"  No plan for clip {i} ({c['path'].name}); skipped")
                continue
            for tag in tags:
                if tag.lower() not in plan["caption"].lower():
                    plan["caption"] = f"{plan['caption'].rstrip()} {tag}"
            if not args.no_clean and not plan.get("song_only"):  # a song: never cleaned (it crushes singing)
                cleaned, drop = clean_drop(c, args.deep_clean)
                if cleaned and drop > CLEAN_MAX_DROP:
                    fm.say(f"  Voice cleaning skipped: it made the voice {drop:.0f} dB quieter (singing taken for music)")
                elif cleaned:
                    c = dict(c, path=cleaned)
                    fm.say(f"  Voice cleaned (echo and crowd lowered): {cleaned.name}")
            if plan.get("denoise"):  # a 1080p source: denoise + sharpen once before the build (Concat has no denoise)
                c = dict(c, path=denoise(c["path"]))
                fm.say(f"  Picture denoised + sharpened (1080p source): {c['path'].name}")
            progress.log(campaign, f"build {args.template.upper()} clip {i}", i, len(clips))
            side = ed.build(cc, campaign, c, plan, style, sounds, f"{stamp}-{args.template.upper()}-{i}")
            if not args.no_listen:
                side, fixed = ed.listen_and_fix(cc, gem, campaign, c, plan, style, sounds, sfx_lib, side,
                                                f"{stamp}-{args.template.upper()}-{i}", t0)
                before = {(round(x["time"], 2), x["file"]) for x in plan["sfx"]}
                after = {(round(x["time"], 2), x["file"]) for x in fixed["sfx"]}
                for t_, f_ in sorted(before - after):  # never silent: every sound the pass removed or added is said
                    fm.say(f"  Listening pass REMOVED sound {Path(f_).name} at {t_} s")
                for t_, f_ in sorted(after - before):
                    fm.say(f"  Listening pass ADDED sound {Path(f_).name} at {t_} s")
                plan["sfx"] = fixed["sfx"]
                f = fm.upload(gem, c["path"], "video/mp4")
                try:  # the listening check can drop sounds and retention beats: back to the minimum, one rebuild
                    video = {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "low", "processing": "static"}
                    added = top_up(gem, plan, c, video, sfx_lib, t0)
                finally:
                    gem.files.delete(name=f.name)
                for note in added:
                    fm.say(f"  Sound added after listening: {note}")
                gaps = fill_gaps(plan, c, layout) if retention(side) else []
                for note in gaps:
                    fm.say(f"  Retention fix after listening: {note}")
                if added or gaps:
                    side = ed.build(cc, campaign, c, plan, style, sounds, f"{stamp}-{args.template.upper()}-{i}r")
            done.append(side)
            fm.say(f"\nClip {i}: {side['mp4']}\n  Concat project: {side['project']}")
            fm.say(f"  Length {side['length_s']:.1f} s   Hook: {side['hook']}")
            fm.say(f"  Title: {side['title']}\n  Caption: {side['caption']}")
            for e in side["edits"]:
                fm.say(f"  Edit: {e}")
            for snd in side["sounds"]:
                fm.say(f"  Sound: {snd}")
            fm.say(f"  Song to add in the app: {side['in_app_song']}")
            for d in plan.get("word_doubts", []):
                fm.say(f"  CHECK WORD at {d['start']:.1f}s of the clip file: '{d['heard']}' - the listens disagree: "
                       + " / ".join(f"'{o}'" for o in d["options"]))
            for note in retention(side) or ["something new at least every 3 s, from the first 0.6 s"]:
                fm.say(f"  Retention: {note}")
            sound_notes = sound_report(side, plan, layout)
            for note in sound_notes:
                fm.say(f"  {note}")
            # the scene check (does each sound fit what happens, not the word) runs while the auto checks run
            fit = None if args.no_fit else fit_pool.submit(fit_check, gem, side, sounds, t0)
            if args.review:  # the story check: a cold viewer; fixes only reported unless --apply-review
                res = qa(gem, side["mp4"], t0)
                say_qa(res)
                if res["fixes"] and args.apply_review:
                    fm.say("  Applying the review's fixes")
                    f = fm.upload(gem, c["path"], "video/mp4")
                    try:
                        video = {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "low",
                                 "processing": "static"}
                        plan2 = fix_plan(gem, plan, res, c, video, sfx_lib, t0)
                    finally:
                        gem.files.delete(name=f.name)
                    teaser(plan2, c)
                    fill_gaps(plan2, c, layout)
                    side2 = ed.build(cc, campaign, c, plan2, style, sounds, f"{stamp}-{args.template.upper()}-{i}f")
                    if captions_clean(side2["mp4"]):
                        side, plan = side2, plan2
                        plans[[p["clip_number"] for p in plans].index(i)] = plan
                        fm.say("  Fixes kept")
                    else:
                        fm.say("  Fixes not kept: the rebuild broke a caption check; the first build stays")
                if res["would_swipe_at_s"] is not None and res["would_swipe_at_s"] < WEAK_BEFORE_S:
                    fm.say(f"  WEAK MOMENT: a cold viewer leaves at {res['would_swipe_at_s']:.1f}s - consider another moment")
            for s in side["skipped_for_rules"] + side["notes"]:
                fm.say(f"  Left out: {s}")
            progress.log(campaign, f"auto checks clip {i}", i, len(clips))
            checks = auto_checks(side["mp4"])
            fm.say("  Auto checks: OK" if not checks else "  AUTO CHECK problems (fix before showing):")
            for p in checks:
                fm.say(f"    {p}")
            if fit:
                try:
                    misfits = fit.result()
                    sound_notes += misfits
                except Exception as e:  # a Gemini outage must not lose the build
                    misfits = [f"Sound fit: not checked (Gemini error: {str(e)[:80]}); rerun the build to check"]
                for note in misfits or ["Sound fit: OK (every sound matches its scene)"]:
                    fm.say(f"  {note}")
            gate = ("SOUNDS THIN", "SOUND DROPPED") + (() if layout.get("fit_check") is False else ("MISFIT",))
            sounds_ok = not any(g in n for n in sound_notes for g in gate)
            if not sounds_ok:
                fm.say("  NOT READY: sounds thin, dropped or misfit - fix the plan and rebuild with --plan before showing")
            final = side["mp4"]
            card = end_card(campaign)
            if card:  # the campaign's mandatory end CTA
                final = add_end_card(side["mp4"], card)
                fm.say(f"  With the end CTA ({card.name}), post this one: {final}")
            if plan.get("preview_song"):  # the in-app song mixed in, for the owner's review only (never uploaded)
                fm.say(f"  Review copy with the in-app song (NOT for upload): {song_preview(final, plan['preview_song'])}")
            if sounds_ok and not checks:
                import campaign as card_tool
                card_tool.log(campaign, "build", f"{Path(final).name} hook: {side['hook']}")
            # owner 2026-11-26: a build never opens a video; only the FINAL the owner should review is opened by hand
            if sounds_ok and not checks:
                fm.say("  Checks passed (not opened: open it by hand only when it is the final for the owner)")
            else:
                fm.say("  Not final yet (fix the problems above, rebuild with --plan)")
    finally:
        cc.close()
    plan_file.write_text(json.dumps({"template": args.template.upper(), "style": code, "clips": plans}, indent=2,
                                    ensure_ascii=False), encoding="utf-8")
    progress.log(campaign, f"build done: {len(done)} edit(s) ({fm.elapsed(t0)})")
    fm.say(f"\nPlan saved (rebuild with --plan): {plan_file}\nDone: {len(done)} edit(s) in {fm.elapsed(t0)}")


if __name__ == "__main__":
    if "--check-only" in sys.argv:  # nothing is built: no build slot needed (the tools lock still: code stays put)
        import tools_lock
        tools_lock.held(sys.argv[1] if len(sys.argv) > 1 else "?", "check-only " + " ".join(sys.argv[2:4]), main)
    else:
        import tools_lock  # code freeze: python tools_lock.py check says when editor code may change
        with lowcpu.build_slot(fm.say), tools_lock.building(sys.argv[1] if len(sys.argv) > 1 else "?", " ".join(sys.argv[2:4])):
            main()
