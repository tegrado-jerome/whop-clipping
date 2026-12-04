"""Study why another clipper channel's Shorts work: Gemini watches each one, then compares hits vs misses.

    python channel_study.py <folder with <id>.mp4 + <id>.info.json from yt-dlp> [<id> ...]

Gemini watches each Short at 24 fps with its sound and logs every beat. Writes per_short_24fps.json (cached, one entry per Short) and study.json + study.md (the shared habits, hits vs misses,
and what we should change) in the same folder.
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import find_moments as fm
from google.genai import types

SHORT_SCHEMA = {"type": "object", "properties": {
    "content_type": {"type": "string", "description": "podcast talk / interview / sports / gaming / reaction ..."},
    "topic_and_angle": {"type": "string", "description": "what it is about and the angle (celebrity secret, money fact ...)"},
    "first_2s": {"type": "string", "description": "exactly what is seen, heard and read in the first 2 s"},
    "opening_line": {"type": "string", "description": "the first spoken line, word for word"},
    "hook_text": {"type": "string", "description": "on-screen hook text word for word, where, how long it stays"},
    "title_vs_hook": {"type": "string", "description": "how the YouTube title relates to the on-screen hook"},
    "layout": {"type": "string", "description": "frame layout: full screen crop, black bars, split, blur ... and where the speaker sits"},
    "captions": {"type": "string", "description": "caption style: words at a time, font, colours, size, place, animation"},
    "b_roll": {"type": "string", "description": "every cut-away/b-roll/photo/sticker: what and when, where it comes from"},
    "visual_fx": {"type": "string", "description": "zooms, shakes, transitions, colour look, pop-ups; how often"},
    "music": {"type": "string", "description": "music: mood, genre, loudness vs voice, does it change"},
    "sound_fx": {"type": "string", "description": "every sound effect: what and when; count"},
    "pace": {"type": "string", "description": "cuts per 10 s, pauses removed, speed of talk"},
    "story_arc": {"type": "string", "description": "setup -> moment -> payoff; is there a payoff; how it ends (loop?)"},
    "curiosity": {"type": "string", "description": "what open question keeps a stranger watching, and when it is answered"},
    "length_s": {"type": "number"},
    "why_it_did_this_well_or_badly": {"type": "string", "description": "given its views, the real reasons, most important first"}}}
SHORT_SCHEMA["properties"]["beats"] = {"type": "array", "description": "every beat start to end, in sync", "items": {
    "type": "object", "properties": {
        "t": {"type": "string", "description": "start-end seconds, e.g. 2.4-3.8"},
        "picture": {"type": "string", "description": "what is on screen: shot, b-roll, photo card, layout"},
        "spoken": {"type": "string", "description": "the words said in this beat"},
        "text_on_screen": {"type": "string", "description": "hook/caption/pop-up text and its look"},
        "edit": {"type": "string", "description": "cut, zoom, shake, transition, filter, effect at this moment, or none"},
        "sound_fx": {"type": "string", "description": "each sound effect heard and the exact moment it lands on, or none"},
        "music": {"type": "string", "description": "music at this moment: mood, loudness, change, or none"}},
    "required": ["t", "picture", "spoken", "text_on_screen", "edit", "sound_fx", "music"]}}
SHORT_SCHEMA["required"] = list(SHORT_SCHEMA["properties"])
FPS = 24  # Gemini watches every frame of a 24 fps picture with the sound (default is 1 frame a second)

STUDY_SCHEMA = {"type": "object", "properties": {
    "shared_style": {"type": "string", "description": "the channel's fixed recipe: layout, captions, music, sfx, b-roll, length"},
    "hits_vs_misses": {"type": "array", "items": {"type": "string"},
                       "description": "what the top-view Shorts do that the low-view ones don't, with ids as proof"},
    "factor_ranking": {"type": "array", "items": {"type": "object", "properties": {
        "factor": {"type": "string"}, "weight": {"type": "string", "description": "high / medium / low"},
        "evidence": {"type": "string"}}, "required": ["factor", "weight", "evidence"]},
        "description": "content, topic, opening line, hook, title, editing, b-roll, music, sfx, length ranked by how much they drive views here"},
    "vs_our_channel": {"type": "array", "items": {"type": "string"},
                       "description": "where this channel's approach differs from OUR recipe below and what we should change"},
    "copy_these": {"type": "array", "items": {"type": "string"}, "description": "concrete changes we can apply to the next clip"},
    "dont_copy": {"type": "array", "items": {"type": "string"}, "description": "things that don't matter or hurt"}},
    "required": ["shared_style", "hits_vs_misses", "factor_ranking", "vs_our_channel", "copy_these", "dont_copy"]}

SHORT_PROMPT = """You are a top YouTube Shorts strategist. Watch and LISTEN to this Short from the clipper channel
"{channel}" start to end. Facts: title "{title}", {views} views, {length:.0f} s, posted {date}.
Watch it like a person: picture and sound together, every frame. First log every beat in "beats" (a new shot,
line, sound or edit = a new beat). Then describe exactly what the editor did (fill every field from what you really see and hear, no guesses), then explain
why it got these views compared with a typical Short on this channel (views range {lo}-{hi}, median {med})."""

STUDY_PROMPT = """You are a top YouTube Shorts strategist. Below is a breakdown of every Short on the clipper channel
"{channel}" ({subs} subscribers), sorted by views. This channel beats ours even though we post far more clips.
Find what really drives their views: compare the hits with the misses, rank the factors, and tell us what to change.
Be concrete and honest: if the topic/content matters more than the editing, say so.

OUR CURRENT RECIPE: podcast/stream clips 10-20 s, black bars top and bottom (4:3 speaker in the middle), hook text in
the top bar all clip with one emoji, captions one word at a time in turning colours (white/yellow/green/cyan), 5-9
sound effects per 20 s on real moments, quiet lo-fi/dark-ambient music 10 dB under the voice, vivid colour look, 0-2
zoom punches, few b-roll cut-aways, title "@creator hook emoji #hashtags", we open on the most surprising sentence.
We post many clips over ~20 niche channels; most stall around 1K views, 44-64% stayed to watch.

SHORTS:
{shorts}"""


def info(mp4):
    j = json.loads(mp4.with_suffix(".info.json").read_text(encoding="utf-8"))
    return {"id": j["id"], "title": j.get("title", ""), "views": j.get("view_count") or 0,
            "length": j.get("duration") or 0, "date": j.get("upload_date", ""),
            "channel": j.get("channel", ""), "subs": j.get("channel_follower_count")}


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(sys.argv[1])
    shorts = sorted((info(p) | {"path": p} for p in root.glob("*.mp4") if p.with_suffix(".info.json").exists()),
                    key=lambda s: -s["views"])
    if not shorts:
        fm.fail(f"No <id>.mp4 + <id>.info.json in {root}")
    views = sorted(s["views"] for s in shorts)
    lo, hi, med = views[0], views[-1], views[len(views) // 2]
    channel = shorts[0]["channel"]
    cache_path = root / f"per_short_{FPS}fps.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    gem, t0 = fm.client(), time.time()

    def one(s):
        if s["id"] in cache:
            return
        f = fm.upload(gem, s["path"], "video/mp4")
        try:
            prompt = SHORT_PROMPT.format(channel=channel, title=s["title"], views=s["views"], length=s["length"],
                                         date=s["date"], lo=lo, hi=hi, med=med)
            video = types.Part(file_data=types.FileData(file_uri=f.uri, mime_type="video/mp4"),
                               video_metadata=types.VideoMetadata(fps=FPS))
            r = gem.models.generate_content(model=fm.MODEL, contents=[video, prompt], config=types.GenerateContentConfig(
                response_mime_type="application/json", response_json_schema=SHORT_SCHEMA))
            cache[s["id"]] = json.loads(r.text)
            print(f"  {s['id']} watched ({fm.elapsed(t0)})", flush=True)
            cache_path.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
        finally:
            gem.files.delete(name=f.name)

    only = sys.argv[2:]  # ids = watch just these (a test), no study
    todo = [s for s in shorts if not only or s["id"] in only]
    with ThreadPoolExecutor(4) as pool:
        for s, err in zip(todo, pool.map(lambda s: _safe(one, s), todo)):
            if err:
                print(f"  {s['id']} failed: {err}")
    if only:
        return

    def checked(sid):  # reference_analysis.py measured every frame + the split sound and checked Gemini on stills
        p = root / "deep" / sid / "timeline.json"
        if not p.exists():
            return ""
        tl = json.loads(p.read_text(encoding="utf-8"))
        log = "; ".join(f"{e['start']:.1f}s {e['type']} on '{e.get('trigger_word', '')}': {e['what']}" for e in tl["events"])
        return (f"\n  MEASURED + CHECKED (wins over the fields above): layout: {tl['layout']} | hook: {tl['hook']} | "
                f"captions: {tl['captions']} | music: {tl['music']} | edit log: {log}\n  measurements: {tl['facts']}")

    lines = "\n\n".join(f"[{s['id']}] {s['views']} views, {s['length']:.0f} s, {s['date']}, title: {s['title']}\n"
                        + json.dumps(cache[s["id"]], ensure_ascii=False) + checked(s["id"])
                        for s in shorts if s["id"] in cache)
    study = fm.ask(gem, [{"type": "text", "text": STUDY_PROMPT.format(channel=channel, subs=shorts[0]["subs"],
                                                                      shorts=lines)}], STUDY_SCHEMA, "study", t0)
    (root / "study.json").write_text(json.dumps(study, indent=1, ensure_ascii=False), encoding="utf-8")
    md = [f"# {channel}: why it works\n", "## Their recipe", study["shared_style"], "\n## Hits vs misses",
          *[f"- {x}" for x in study["hits_vs_misses"]], "\n## What drives views",
          *[f"- **{f['factor']}** ({f['weight']}): {f['evidence']}" for f in study["factor_ranking"]],
          "\n## Vs our channel", *[f"- {x}" for x in study["vs_our_channel"]], "\n## Copy these",
          *[f"- {x}" for x in study["copy_these"]], "\n## Don't copy", *[f"- {x}" for x in study["dont_copy"]]]
    (root / "study.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


def _safe(fn, arg):
    try:
        fn(arg)
    except Exception as e:
        return str(e)


if __name__ == "__main__":
    main()
