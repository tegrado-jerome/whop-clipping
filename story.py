"""The context a viewer needs: what the whole source video is about, and who the creator is.

story_map(): Gemini watches the clip's whole source video once (cached in <campaign>/story/) and writes who is who,
what happens and why, what is at stake, the running jokes and the tone. Facts about the creator go in
<campaign>/creator.md, kept across videos and clips. context(): both as text for the summary and the plan.
"""
import json
import re
from pathlib import Path

import find_moments as fm

STORY_SCHEMA = {"type": "object", "properties": {
    "about": {"type": "string", "description": "what the whole video is about and how it unfolds, 3-5 plain sentences"},
    "people": {"type": "array", "items": {"type": "string"},
               "description": "who appears, how to tell them apart, what they are to the creator"},
    "stakes": {"type": "string", "description": "what is on the line in this video (money, a challenge, a lesson...)"},
    "running_jokes": {"type": "array", "items": {"type": "string"}},
    "tone": {"type": "string"},
    "creator_facts": {"type": "array", "items": {"type": "string"},
                      "description": "lasting facts about the creator a viewer may not know (who he is, his job, his style, catchphrases)"}},
    "required": ["about", "people", "stakes", "running_jokes", "tone", "creator_facts"]}

STORY_PROMPT = """Watch this whole video like a viewer who will explain it to a friend who has never seen this creator.
Understand it by meaning and context, not word by word: who is who, what happens and why, what is at stake, what is
funny or surprising and why, sarcasm and jokes, what came before and what it leads to. Write it plainly."""


def _key(source):
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{6,})", source or "")
    return m.group(1) if m else re.sub(r"\W+", "_", Path(source or "clip").stem)[:60]


def creator_file(campaign):
    return Path(campaign) / "creator.md"


def story_map(gem, campaign, clip, t0):
    """The source video's story, cached per video; adds new creator facts to creator.md."""
    folder = Path(campaign) / "story"
    folder.mkdir(exist_ok=True)
    cache = folder / f"{_key(clip['source'])}.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    if not str(clip["source"]).startswith("http"):  # a local file: the clip itself is all there is
        video = fm.upload(gem, Path(clip["path"]), "video/mp4")
        part, cleanup = {"type": "video", "uri": video.uri, "mime_type": video.mime_type, "resolution": "low",
                         "processing": "static"}, video
    else:
        part, cleanup = {"type": "video", "uri": clip["source"], "resolution": "low", "processing": "static"}, None
    f = creator_file(campaign)
    known = f.read_text(encoding="utf-8") if f.is_file() else ""
    hint = f"\nWHAT WE ALREADY KNOW (trust these names; never guess who someone is):\n{known}" if known.strip() else ""
    try:
        story = fm.ask(gem, [part, {"type": "text", "text": STORY_PROMPT + hint}], STORY_SCHEMA,
                       "Gemini watches the whole video", t0)
    finally:
        if cleanup:
            gem.files.delete(name=cleanup.name)
    cache.write_text(json.dumps(story, indent=1, ensure_ascii=False), encoding="utf-8")
    known = known or "# What we know about this creator\n"
    new = [x for x in story["creator_facts"] if x.lower() not in known.lower()]
    if new:
        f.write_text(known.rstrip() + "\n" + "".join(f"- {x}\n" for x in new), encoding="utf-8")
    return story


def context(campaign, story, clip):
    """The story and the creator, as text for a prompt."""
    f = creator_file(campaign)
    creator = f.read_text(encoding="utf-8") if f.is_file() else ""
    at = clip.get("offset", 0)
    return (f"{creator}\nTHE WHOLE SOURCE VIDEO (this clip starts {at:.0f} s into it): {story['about']}\n"
            f"People: {'; '.join(story['people'])}\nStakes: {story['stakes']}\n"
            f"Running jokes: {'; '.join(story['running_jokes']) or 'none'}\nTone: {story['tone']}")
