"""Study how clippers use sound effects: Gemini watches several Shorts together, with each one's measured sound hits.

    python sfx_study.py <folder with one sub-folder per Short (from reference_analysis.py --out)>

Each sub-folder name is the YouTube id; its timeline.json gives the measured hits and the checked sound log.
Writes study.json and prints the shared habits as rules the sound picker can follow.
"""

import json
import sys
import time
from pathlib import Path

import find_moments as fm

SCHEMA = {"type": "object", "properties": {
    "per_short": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"},
        "style": {"type": "string", "description": "meme / podcast-business / hype / calm ..."},
        "sounds_per_10s": {"type": "number"},
        "every_line": {"type": "boolean", "description": "does almost every sentence get a sound"},
        "what_gets_a_sound": {"type": "array", "items": {"type": "string"},
                              "description": "kinds of words/beats that got a sound, with an example word -> sound"},
        "left_silent": {"type": "string", "description": "where the editor chose no sound, and why"},
        "meme_vs_literal": {"type": "string", "description": "meme/reaction sounds vs real-world sounds vs edit whooshes, rough share"},
        "loudness": {"type": "string", "description": "how loud sounds are against the voice; do they ever cover words"},
        "hook_and_ending": {"type": "string", "description": "sound in the first 2 s and on the last beat"}},
        "required": ["id", "style", "sounds_per_10s", "every_line", "what_gets_a_sound", "left_silent",
                     "meme_vs_literal", "loudness", "hook_and_ending"]}},
    "shared_rules": {"type": "array", "items": {"type": "string"},
                     "description": "rules 'WHEN <moment> -> SOUND <kind>' that all or most of these Shorts follow"},
    "density_by_style": {"type": "string", "description": "how many sounds per 10 s for which kind of clip"},
    "never": {"type": "array", "items": {"type": "string"}, "description": "what these editors avoid"}},
    "required": ["per_short", "shared_rules", "density_by_style", "never"]}

PROMPT = """You are a top short-form editor studying how other clippers use SOUND EFFECTS. Watch and LISTEN to each Short
above, start to end. For each one, the code already measured every sound hit on the effects track (voice removed) and
an earlier pass logged the sounds; use those as facts, and correct them only by what you really hear.
Explain the editor's thinking: which words or beats get a sound and why, which sound fits which meaning (meme/reaction
vs real-world vs edit whoosh), where they leave it quiet, how loud, and what happens on the hook and the last beat.
Then write the habits they share as rules another editor can apply to any clip, and how dense to go per clip style.
{facts}"""


def facts_for(sid, tl):
    m = tl["measured"]
    hits = ", ".join(f"{h['t']:.1f}s({h['vs_voice_db']:+.0f}dB)" for h in m["sound_hits"])
    log = "; ".join(f"{e['start']:.1f}s on '{e['trigger_word']}': {e['what']}" for e in tl["events"]
                    if e["type"] == "sound_effect")
    return (f"\nSHORT {sid} ({m['length_s']:.0f} s, sound vs voice {m['sound']}):\n  measured hits (time, level vs voice): "
            f"{hits}\n  sound log: {log or '-'}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(sys.argv[1])
    shorts = sorted(p for p in root.iterdir() if (p / "timeline.json").is_file())
    if not shorts:
        fm.fail(f"No timeline.json under {root}")
    parts, facts = [], ""
    for p in shorts:
        tl = json.loads((p / "timeline.json").read_text(encoding="utf-8"))
        parts += [{"type": "text", "text": f"SHORT {p.name}:"},
                  {"type": "video", "uri": f"https://www.youtube.com/shorts/{p.name}", "resolution": "low",
                   "processing": "static"}]
        facts += facts_for(p.name, tl)
    parts.append({"type": "text", "text": PROMPT.format(facts=facts)})
    out = fm.ask(fm.client(), parts, SCHEMA, "Gemini is studying the sounds", time.time())
    (root / "study.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
