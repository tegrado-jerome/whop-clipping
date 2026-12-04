"""Give every library sound a card: Gemini listens to it once and says what it is and when an editor uses it.

    python sound_cards.py [--redo] [--limit N]

Cards go to audio-library/sound-cards.json ({file: card}); files that already have one are skipped (--redo = all).
The owner's hand notes in audio-library/sounds.json are given to Gemini as a hint and always win.
"""

import argparse
import json
import sys
import time

import find_moments as fm
from edit_from_reference import AUDIO_EXT, LIBRARY

CARDS = LIBRARY / "sound-cards.json"
BATCH = 10
MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
        ".flac": "audio/flac"}

SCHEMA = {"type": "object", "properties": {"cards": {"type": "array", "items": {"type": "object", "properties": {
    "index": {"type": "integer"},
    "sounds_like": {"type": "string", "description": "what you really hear, in a few words"},
    "feeling": {"type": "string", "description": "the feeling or meaning it gives a viewer"},
    "use_when": {"type": "string", "description": "the moments a short-form editor uses it for"},
    "avoid_when": {"type": "string", "description": "moments it would feel wrong, random or cringe"},
    "strength": {"type": "string", "enum": ["soft", "medium", "big"], "description": "how much it stands out"},
    "kind": {"type": "string", "enum": ["whoosh", "hit", "riser", "pop", "ui", "real-world", "meme", "voice", "music-sting"]}},
    "required": ["index", "sounds_like", "feeling", "use_when", "avoid_when", "strength", "kind"]}}},
    "required": ["cards"]}

PROMPT = """You are a short-form video editor building your sound library. LISTEN to each numbered sound above
(do not trust its file name: it can be wrong). For each one, write its card: what it really sounds like, the feeling
it gives, the moments you would use it for in a clip (a cut, a reveal, a joke, a flex, a fail, money, an object...)
and the moments it would feel wrong. Where an owner note is given, it is how the owner uses that sound: follow it."""


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Gemini listens to every library sound and writes its card.")
    ap.add_argument("--redo", action="store_true", help="write every card again")
    ap.add_argument("--limit", type=int, help="only this many files (for a test)")
    args = ap.parse_args()
    t0 = time.time()
    cards = {} if args.redo or not CARDS.is_file() else json.loads(CARDS.read_text(encoding="utf-8"))
    notes_file = LIBRARY / "sounds.json"
    notes = json.loads(notes_file.read_text(encoding="utf-8")) if notes_file.is_file() else {}
    todo = [p for p in sorted((LIBRARY / "sfx").rglob("*")) if p.suffix.lower() in AUDIO_EXT
            and p.relative_to(LIBRARY).as_posix() not in cards][:args.limit]
    fm.say(f"{len(cards)} card(s) already, {len(todo)} sound(s) to listen to")
    gem = fm.client()
    for b in range(0, len(todo), BATCH):
        batch, parts, uploaded = todo[b:b + BATCH], [], []
        try:
            for i, p in enumerate(batch):
                f, part = fm.file_part(gem, p, "audio", MIME[p.suffix.lower()])
                uploaded.append(f)
                note = notes.get(p.relative_to(LIBRARY).as_posix())
                parts += [{"type": "text", "text": f"SOUND {i}: {p.parent.name}/{p.name}"
                                                   + (f" (owner note: {note})" if note else "")}, part]
            parts.append({"type": "text", "text": PROMPT})
            res = fm.ask(gem, parts, SCHEMA, f"Gemini is listening to sounds {b + 1}-{b + len(batch)}", t0)
        finally:
            for f in uploaded:
                try:
                    gem.files.delete(name=f.name)
                except Exception:
                    pass
        for c in res["cards"]:
            if 0 <= c["index"] < len(batch):
                p = batch[c.pop("index")]
                c["length_s"] = round(fm.probe_duration(p) or 0, 2)
                cards[p.relative_to(LIBRARY).as_posix()] = c
        CARDS.write_text(json.dumps(cards, indent=1, ensure_ascii=False), encoding="utf-8")
        fm.say(f"  {len(cards)} card(s) saved ({fm.elapsed(t0)})")
    fm.say(f"Done: {CARDS}")


if __name__ == "__main__":
    main()
