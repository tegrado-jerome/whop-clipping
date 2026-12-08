"""Edit clips in the style of a reference YouTube Short, as editable Concat projects.

Usage:
    python edit_from_reference.py "<campaign>" <short-url> <clip> [<clip> ...]
        <clip> = a pick number from the shortlist (1, 2, ...) or a path to an .mp4
    --no-open     save the MP4s without opening them
    --plan F      rebuild from a saved plan (no new Gemini plan)
    --rounds N    review-and-fix rounds after the first build (default 2, 0 = none)

1. reference_analysis.py breaks the reference down: code measures layout, cuts, zooms, flashes, pop-ups and sound
   hits; Gemini logs every edit (one picture pass, one sound pass) and re-checks every moment it missed.
   Cached in reference_<id>/timeline.json, so each reference is read once and every new reference is read fresh.
2. Gemini plans the same edits for each clip from that breakdown and the campaign rules (10-20 s edits).
3. The script builds one Concat project per clip: framing, hook, captions, zoom punches, smooth zooms, shakes,
   transitions (never flashes), emoji and text pop-ups, cut-aways from the creator's own source video, sounds.
4. Review loop: the edit is measured the same way as the reference and Gemini compares the two side by side; the
   gaps it finds are fixed and the edit rebuilt until it matches (score 85+) or the rounds run out.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import find_moments as fm
import emoji_align as ea
import reference_analysis as ra
import template

CONCAT = Path(os.environ.get("CONCAT_EXE", r"C:\Program Files\Concat\concat.exe"))
W, H, FPS = 1080, 1920, 30
MAX_UPSCALE = 1.35  # output px per source px: above it the speaker goes soft (the slow push-in stops here too)
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
FONTS = ["Anton", "Impact", "Arial Black", "Arial", "Hanken Grotesk", "Segoe UI"]
EMOJI_FONT = r"C:\Windows\Fonts\seguiemj.ttf"
EDITS_ROOT = Path(os.environ.get("EDITS_DIR", Path.home() / "Videos" / "whop-clipping"))  # Concat only writes under the user folder
EMOJI_RE = re.compile("[🀀-🫿⌀-⏿☀-➿⬀-⯿️‍]+")  # 2300-23FF: stopwatch/alarm emoji (owner 12-02)
PICK_FILE_RE = re.compile(r"pick(\d+)_.*_(\d{6})-(\d{6})$")
LIBRARY = fm.ROOT / "audio-library"  # shared sounds; sound-cards.json (sound_cards.py) says what each is and when to use it
TARGET_S = (10, 20)  # edit length the owner wants
PASS_SCORE = 85
SFX_MIN_VS_VOICE_DB = -6.0  # sounds never softer than this against the voice: the owner wants to hear them
# The owner wants no flashing at all: no colour flashes, and only transitions that never light up or black out.
TRANSITIONS = ["concat.whip-pan", "concat.zoom-blur-transition", "concat.dissolve"]
BUILD_TYPES = ["zoom_punch", "zoom_smooth", "shake", "transition", "emoji_popup", "text_popup", "cutaway_video", "circle",
               "fx", "label", "photo_card", "news_card", "counter", "name_tag"]
# fx events: a Concat effect layer for a beat (content = the effect id). Only these: none of them flashes.
FX_OK = {"concat.chromatic-aberration": {"shift": 8}, "concat.zoom-blur": {"amount": 8}, "concat.motion-blur": {"length": 12},
         "concat.fisheye": {}, "concat.vhs": {"bleed": 35, "lines": 40}, "concat.pixelate": {},
         "concat.high-contrast-mono": {}, "concat.film-grain": {},
         "concat.exposure": {"stops": 1.0}}  # light settings: on the picture only, never the text
REWIND = Path(__file__).parent / "audio-library" / "sfx" / "videoeditingsfx" / "cinematic" / "cinematic_whoosh_reverse.mp3"
MAX_UPLOAD_MB = 45  # finals stay under the 50 MB upload limit
SFX_MAX_S = 2.5  # longest a sound plays (a build-up before a word: 4 s)
LOUDNESS_DB = {"soft": -1.5, "medium": 1.5, "loud": 5.0}  # a sound's role, on top of its level against the voice

TEXT_LOOK = {
    "type": "object",
    "properties": {
        "font": {"type": "string", "enum": FONTS},
        "weight": {"type": "integer", "description": "100-900"},
        "size": {"type": "number", "description": "cap height as a fraction of frame height, 0.02-0.08"},
        "color": {"type": "string", "description": "#rrggbb"},
        "stroke_color": {"type": "string", "description": "#rrggbb"},
        "stroke_width": {"type": "number", "description": "outline as a fraction of frame height, 0 for none, max 0.008"},
        "background": {"type": "string", "description": "#rrggbbaa box behind the text, empty for none"},
        "uppercase": {"type": "boolean"},
        "position_y": {"type": "number", "description": "fraction of frame height from the centre, -0.4 top to 0.4 bottom"},
    },
    "required": ["font", "weight", "size", "color", "stroke_color", "stroke_width", "background", "uppercase", "position_y"],
}

SFX_ITEM_SCHEMA = {"type": "object", "properties": {
    "time": {"type": "number", "description": "seconds into the clip file"},
    "file": {"type": "string", "description": "a file name from the sound list, exactly"},
    "sync_word": {"type": "string", "description": "the exact transcript word it syncs to, or '' for a visual beat"},
    "position": {"type": "string", "enum": ["before", "on", "after"],
                 "description": "before = builds up and ENDS on the start of sync_word (risers); "
                                "on = starts with sync_word; after = right after it ends"},
    "max_s": {"type": "number", "description": "how long it plays, seconds (cut with a fade)"},
    "loudness": {"type": "string", "enum": ["soft", "medium", "loud"],
                 "description": "how much it stands out: soft = glue under the edit, "
                                "medium = a normal accent, loud = the big moment, in a gap in the voice"},
    "why": {"type": "string"}},
    "required": ["time", "file", "sync_word", "position", "max_s", "loudness", "why"]}

STYLE_SCHEMA = {
    "type": "object",
    "properties": {
        "framing": {"type": "string", "enum": ["band", "fill", "fit_blur"],
                    "description": "band = picture in a horizontal band with black above and below; fill = picture covers "
                                   "the whole 9:16 frame; fit_blur = whole picture over a blurred copy of itself"},
        "music_under_speech": {"type": "boolean", "description": "true if any music plays under the voice, even quietly"},
        "cut_pauses_over_s": {"type": ["number", "null"], "description": "jump-cut silences longer than this; null keeps pauses"},
        "caption": {**TEXT_LOOK, "properties": {**TEXT_LOOK["properties"],
                    "highlight_color": {"type": "string", "description": "#rrggbb for key words"},
                    "word_colors": {"type": "array", "items": {"type": "string"},
                                    "description": "the colours successive captions cycle through, in order (one entry if they never change)"},
                    "words_per_caption": {"type": "integer", "description": "1-6"}},
                    "required": TEXT_LOOK["required"] + ["highlight_color", "word_colors", "words_per_caption"]},
        "hook": {**TEXT_LOOK, "properties": {**TEXT_LOOK["properties"],
                 "duration_s": {"type": "number", "description": "how long the hook text stays"},
                 "highlight_color": {"type": "string", "description": "#rrggbb of coloured words in the hook (e.g. a price)"}},
                 "required": TEXT_LOOK["required"] + ["duration_s", "highlight_color"]},
        "music_cue": {"type": "string", "description": "the reference's music (mood, level) or 'none'"},
        "sfx_cues": {"type": "string", "description": "the reference's sound effects and where, or 'none'"},
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "clip_number": {"type": "integer"},
                    "trim_start": {"type": "number", "description": "seconds into the clip file where the edit starts"},
                    "trim_end": {"type": "number", "description": "seconds into the clip file where the edit ends"},
                    "subject_x": {"type": "number", "description": "speaker's face position across the picture, 0 left to 1 right"},
                    "cut_out": {"type": "array", "description": "stumbles, false starts and repeated lines to remove "
                                                                "inside the trim (seconds into the clip file)",
                                "items": {"type": "object", "properties": {
                                    "start": {"type": "number"}, "end": {"type": "number"}, "why": {"type": "string"}},
                                    "required": ["start", "end", "why"]}},
                    "hook_text": {"type": "string"},
                    "hook_highlight_words": {"type": "array", "items": {"type": "string"},
                                             "description": "words of hook_text shown in the hook highlight colour"},
                    "in_app_song": {"type": "string", "description": "the kind of trending song to add in the app when posting "
                                                                     "(mood and tempo), or 'none'"},
                    "highlight_words": {"type": "array", "items": {"type": "string"}},
                    "events": {"type": "array", "description": "every picture edit of this clip, copying the reference's",
                               "items": {"type": "object", "properties": {
                        "type": {"type": "string", "enum": BUILD_TYPES},
                        "time": {"type": "number", "description": "seconds into the clip file"},
                        "sync_word": {"type": "string", "description": "the exact transcript word it lands on, '' for none"},
                        "position": {"type": "string", "enum": ["on", "after"]},
                        "duration_s": {"type": "number", "description": "how long it lasts (punch held, pop-up shown, "
                                                                        "cut-away length, shake ~0.4)"},
                        "content": {"type": "string", "description": "emoji_popup: one emoji; text_popup: 1-4 words; "
                                                                     "transition: one of " + ", ".join(TRANSITIONS) +
                                                                     "; zoom_punch / zoom_smooth: scale like 1.15; else ''"},
                        "source_time": {"type": "number", "description": "cutaway_video only: seconds into the SOURCE video "
                                                                         "where the cut-away footage starts; else -1"},
                        "screen_x": {"type": "number", "description": "pop-ups and circle (a red 'look here' ring): -0.4 left .. 0.4 right of centre"},
                        "screen_y": {"type": "number", "description": "pop-ups: -0.4 top .. 0.4 bottom of centre"},
                        "sfx_file": {"type": "string", "description": "a sound from the list that goes with it, '' for none"},
                        "copies": {"type": "string", "description": "which reference rule/event this copies"}},
                        "required": ["type", "time", "sync_word", "position", "duration_s", "content", "source_time",
                                     "screen_x", "screen_y", "sfx_file", "copies"]}},
                    "music_file": {"type": ["string", "null"]},
                    "music_volume": {"type": "number", "description": "0.03-0.3 under the dialogue"},
                    "sfx": {"type": "array", "items": SFX_ITEM_SCHEMA},
                    "title": {"type": "string", "description": "post title, under 90 characters"},
                    "caption": {"type": "string", "description": "post caption with every hashtag the rules require"},
                    "skipped_for_rules": {"type": "array", "items": {"type": "string"},
                                          "description": "reference elements left out because a rule forbids them"},
                },
                "required": ["clip_number", "trim_start", "trim_end", "subject_x", "cut_out", "hook_text", "hook_highlight_words", "in_app_song",
                             "highlight_words", "events", "music_file", "music_volume", "sfx", "title", "caption", "skipped_for_rules"],
            },
        },
    },
    "required": ["framing", "music_under_speech", "cut_pauses_over_s", "caption", "hook",
                 "music_cue", "sfx_cues", "clips"],
}

PROMPT = """You are a short-form editor. The REFERENCE Short above was broken down edit by edit (code measured it,
every item was checked on its frames). Copy its editing onto each numbered CLIP.
REFERENCE BREAKDOWN:
{breakdown}

Fill the style fields (framing, captions, hook, music) from the breakdown; the MEASURED framing wins.

Then plan each CLIP:
- Length: the edit is {lo}-{hi} s after pauses and cut_out are removed. trim_start/trim_end on word boundaries
  (seconds into that clip file). Open on the strongest line (the hook of what he says), never mid-sentence or on a
  stumble. ALWAYS end on the payoff line (the punchline / conclusion) - shorten the middle instead of losing it.
- cut_out: every false start, stumble and repeated line inside the trim (keep the better take), so it plays tight.
- events: apply EVERY rule of the recipe to what THIS clip says, at the same density as the reference (about as many
  edits per 10 s, of the same types). Land each on this clip's own matching BEAT: a word that carries meaning (a
  number, a name, a place, an object, the punchline, a reveal, a topic change) - never on filler words (the, you, to,
  that, just...) and never at the reference's timestamps. Each edit must have a reason a viewer would feel.
  Types you can build: {types}.
  * Reference logos -> a fitting emoji_popup or text_popup instead (logos are not allowed).
  * Reference cut-away pictures/footage -> cutaway_video from the clip's SOURCE VIDEO (TJR's own footage) showing
    what is talked about, 0.8-2 s, never over the punchline; source_time = where that footage starts in the source.
    No source video given = use emoji/text pop-ups instead.
  * No flashes ever (no colour flashes, no flash/white/black/glitch transitions), even when the reference has them.
  * A pop-up's place and size: as in the reference. Pop-ups and captions never cover the face.
  * sfx_file: the sound the reference pairs with that kind of edit (pop for pop-ups, whoosh for transitions and
    cut-aways, hit for punches...), from the list below.
- sfx: sound effects on words, beyond those paired with events. Give every strong beat a sound that MEANS
  something there: a notification ding on "Instagram story", ice crack on "cold", alarm on a wake-up time, cash
  sound on money, a hard boom or vine boom on a hard rejection or flex punchline, record scratch on a flip.
  Match the reference's sound density (its sound effects per 10 s).
  Sounds only from this list (file: when to use it): {sfx}
  Pick them like a Gen-Z editor who gets the clip: match its tone (serious flex = hard hit or confident sound, never a
  cute or ironic one; goofy = goofy) and the meaning of the exact words; meme sounds the way the meme is used.
  Never a sound that mocks the creator, never over a word that must be heard.
- Obey every campaign rule above. Leave out anything a rule forbids (logos, watermarks, AI-generated pictures,
  anything that makes the creator look bad) and list it in skipped_for_rules.
- Keep the clip's own dialogue. Music only from: {music}. With none, music_file is null and in_app_song names the
  kind of trending song to add in the app when posting.
- Captions and hook never cover a face. Pick the font from the enum that looks closest.
- hook_text: short, in the reference's wording style, true to what is said, English, emoji only if the reference has one.
- title and caption: English, in the campaign's voice, with every hashtag the rules require."""


# ---------- Concat over MCP ----------

class ConcatError(RuntimeError):
    pass


class Concat:
    """Concat's own MCP server in headless mode, spoken to over stdio."""

    def __init__(self):
        if not CONCAT.is_file():
            fm.fail(f"Concat not found at {CONCAT}. Set CONCAT_EXE to concat.exe.")
        self.proc = subprocess.Popen([str(CONCAT), "--mcp", "headless"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.next_id = 0
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "whop-clipping", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _rpc(self, method, params):
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise ConcatError("Concat stopped answering")
            msg = json.loads(line)
            if msg.get("id") == self.next_id:
                if "error" in msg:
                    raise ConcatError(msg["error"].get("message", str(msg["error"])))
                return msg["result"]

    def __call__(self, tool, **args):
        res = self._rpc("tools/call", {"name": tool, "arguments": args})
        if res.get("isError"):
            raise ConcatError(f"{tool}: " + " ".join(c.get("text", "") for c in res.get("content", [])))
        return res.get("structuredContent") or {}

    def close(self):
        self.proc.kill()


# ---------- inputs ----------

def rules_parts(gem, campaign, uploaded):
    parts, text = [], ""
    for p in fm.files_in(campaign / "campaign-rules"):
        ext = p.suffix.lower()
        if ext in fm.TEXT_EXT:
            body = p.read_text(encoding="utf-8", errors="replace")
            text += body + "\n"
            parts.append({"type": "text", "text": f"--- CAMPAIGN RULE FILE: {p.name} ---\n{body}"})
        elif ext in fm.DOC_MIME or ext in fm.IMAGE_MIME:
            f, part = fm.file_part(gem, p, "document" if ext in fm.DOC_MIME else "image",
                                   fm.DOC_MIME.get(ext) or fm.IMAGE_MIME[ext])
            uploaded.append(f)
            parts += [{"type": "text", "text": f"--- CAMPAIGN RULE FILE: {p.name} ---"}, part]
    if not parts:
        fm.fail(f"No campaign rules in {campaign / 'campaign-rules'}.")
    return parts, text


def required_hashtags(rules_text):
    tags = set()
    for line in rules_text.splitlines():
        if re.search(r"\b(must|required|use the hashtag|include)\b", line, re.I):
            tags.update(re.findall(r"#\w+", line))
    return sorted(tags)


def resolve_clips(campaign, specs, t0):
    """Each clip: path, plus the moment it shows in the original footage (for duplicate checks later)."""
    shortlist = None
    clips = []
    for spec in specs:
        if spec.isdigit():
            shortlist = shortlist or fm.load_shortlist(campaign)
            n = int(spec)
            if not 1 <= n <= len(shortlist["picks"]):
                fm.fail(f"Pick {n} does not exist. Shortlist has {len(shortlist['picks'])} pick(s).")
            pick = shortlist["picks"][n - 1]
            stamp = f"{fm.hms(pick['start']).replace(':', '')}-{fm.hms(pick['end']).replace(':', '')}"
            found = sorted((campaign / "previews").glob(f"pick{n}_*_{stamp}.mp4"))
            path = found[0] if found else fm.cut(campaign, pick, n, t0, open_it=False)
            clips.append({"path": Path(path), "source": pick["source"], "file": pick["file"],
                          "offset": max(0.0, pick["start"] - fm.PAD_SECONDS)})
            continue
        path = Path(spec).expanduser()
        if not path.is_absolute():
            path = (campaign / spec) if (campaign / spec).is_file() else Path.cwd() / spec
        if not path.is_file():
            fm.fail(f"Clip not found: {spec}")
        clip = {"path": path.resolve(), "source": str(path.resolve()), "file": path.name, "offset": 0.0}
        m = PICK_FILE_RE.search(path.stem)
        if m and (campaign / "previews" / "shortlist.json").is_file():
            shortlist = shortlist or fm.load_shortlist(campaign)
            start = fm.parse_time(":".join(re.findall("..", m.group(2))))
            for pick in shortlist["picks"]:
                if abs(pick["start"] - start) < 1:
                    clip.update(source=pick["source"], file=pick["file"], offset=max(0.0, pick["start"] - fm.PAD_SECONDS))
        clips.append(clip)
    for c in clips:
        c["dur"] = fm.probe_duration(c["path"]) or fm.fail(f"FFprobe could not read {c['path']}")
    return clips


def sound_catalog(campaign):
    """{file name shown to Gemini: (path, when to use)}; the campaign's own approved files first."""
    out = {}
    own = campaign / "approved-audio"
    for p in sorted(own.glob("*")) if own.is_dir() else []:
        if p.suffix.lower() in AUDIO_EXT:
            out[p.name] = (p, "campaign-approved file")
    def load(name):
        f = LIBRARY / name
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    notes, cards = load("sounds.json"), load("sound-cards.json")
    for p in sorted(LIBRARY.rglob("*")):  # every pack file, described by its card (what Gemini heard), else its name
        if p.suffix.lower() in AUDIO_EXT:
            rel = p.relative_to(LIBRARY).as_posix()
            c = cards.get(rel)
            why = (f"{c['sounds_like']}; {c['feeling']}; use: {c['use_when']}; not: {c['avoid_when']}; "
                   f"{c['strength']}, {c['length_s']:.1f} s" if c else
                   f"{p.parent.name.replace('-', ' ')}: {p.stem.replace('_', ' ')}")
            out[rel] = (p, why + (f"; owner: {notes[rel]}" if rel in notes else ""))
    return out


# ---------- timeline maths ----------

def keep_spans(words, a, b, pause, cut_out=(), keep=()):
    """Spans of the clip file to keep: [a, b] minus silences longer than `pause` (0.1 s air left each side) and
    minus the cut-out ranges (stumbles, repeated lines), snapped to word edges. A silence inside a `keep` range
    (the plan's keep_pauses: a silent payoff like a card being dealt) stays."""
    def dropped(w):
        return any(c["start"] <= (w["s"] + w["e"]) / 2 <= c["end"] for c in cut_out)  # a word on the edge stays
    inside = [w for w in words if w["s"] >= a - 0.05 and w["e"] <= b + 0.05]
    if not inside:  # no talking at all (a red-carpet pose): the whole range minus the cut-outs
        spans, t = [], a
        for c in sorted((c for c in cut_out if c["end"] > a and c["start"] < b), key=lambda c: c["start"]):
            if c["start"] > t:
                spans.append((t, c["start"]))
            t = max(t, c["end"])
        return spans + [(t, b)] * (b > t)
    def wordless(t, end):
        """Keep [t, end] minus the cut-outs inside it (wordless reactions between cuts); returns where it stops."""
        for k in sorted((k for k in cut_out if t < k["start"] < end), key=lambda k: k["start"]):
            spans.append((t, k["start"]))
            t = max(t, k["end"])
        return t

    spans, cur, prev, resume = [], None, None, None
    for w in inside:
        if dropped(w):
            c = min((c for c in cut_out if c["start"] <= (w["s"] + w["e"]) / 2 <= c["end"]), key=lambda c: c["start"])
            if cur is None and resume is not None and c["start"] > resume + 0.15:  # kept wordless part between cuts
                spans.append((wordless(resume, c["start"]), c["start"]))
            if cur is None and not spans and resume is None and c["start"] > a:
                cur = a  # the first word is cut: the wordless part before the cut (a reaction) still stays
            if cur is not None:  # the silence before the cut stays (a wordless reaction), up to the cut
                end = max(prev["e"] + 0.08, min(c["start"], w["s"])) if prev else max(cur, c["start"])
                spans.append((wordless(cur, end), end))
                cur = None
            resume = max(c["end"] for c in cut_out if c["start"] <= (w["s"] + w["e"]) / 2 <= c["end"])
            prev = w
            continue
        if cur is None:
            if not spans and resume is None:
                cur = a
                for c in sorted((c for c in cut_out if a < c["start"] and c["end"] < w["s"]), key=lambda c: c["start"]):
                    spans.append((cur, c["start"]))  # a cut in the wordless part before the first word
                    cur = c["end"]
            else:  # after a cut, the silence from the cut's end to this word stays
                cur = min(w["s"] - 0.08, max(resume, prev["e"])) if resume is not None else w["s"] - 0.08
                cur = wordless(cur, w["s"])
            resume = None
        elif any(c["start"] < w["s"] and c["end"] > prev["e"] for c in cut_out):  # cuts inside the gap: only they go
            for c in sorted((c for c in cut_out if c["start"] < w["s"] and c["end"] > prev["e"]), key=lambda c: c["start"]):
                spans.append((cur, max(prev["e"] + 0.08, c["start"])))
                cur = min(w["s"] - 0.08, max(c["end"], spans[-1][1]))
        elif pause and w["s"] - prev["e"] > pause and not any(k["start"] < w["s"] and k["end"] > prev["e"] for k in keep):
            spans.append((cur, prev["e"] + 0.1))
            cur = w["s"] - 0.1
        prev = w
    if cur is not None:
        spans.append((wordless(cur, b), b))  # cuts after the last word (a wordless stretch) still go
    elif resume is not None and resume < b:  # the clip ends after a cut: its last silent part stays
        spans.append((resume, b))
    return [(s, e) for s, e in spans if e - s > 0.15]


def to_timeline(t, spans):
    """Clip-file time -> timeline time, or None when that moment was cut. A moment shown twice (a flash-forward
    teaser first, then in its place) maps to its place in the story, so edits and sounds land there."""
    pos, starts = 0.0, []
    for s, e in spans:
        starts.append(pos)
        pos += e - s
    for (s, e), at in reversed(list(zip(spans, starts))):
        if s <= t <= e:
            return at + t - s
    return None


def from_timeline(t, spans):
    """Timeline time -> clip-file time (the inverse of to_timeline)."""
    pos = 0.0
    for s, e in spans:
        if t <= pos + (e - s) + 1e-6:
            return s + max(0.0, t - pos)
        pos += e - s
    return spans[-1][1] if spans else t


def caption_lines(words, spans, per, end_limit=1e9, breaks=(), fits=None, solo_s=None, exact=False):
    """Caption lines of 2-3 words (4 when they fit on one line, `per` at most), split by phrase: a pause over 0.5 s,
    a cut or a sentence end starts a new one. A word whose start is in `breaks` always ends its line, `fits(words)`
    (when given) keeps every line to one line on screen, and a lone word joins its neighbour when it fits.
    solo_s (plan caption_solo_s): a word said for at least that long may stand alone (Epiphany's 1-2 word beats)."""
    fits = fits or (lambda ws, emoji: True)
    timed = []
    for w in words:
        t = w["t0"] if "t0" in w else to_timeline((w["s"] + w["e"]) / 2, spans)
        if t is None or not w["w"]:
            continue
        timed.append(dict(w) if "t0" in w else
                     {**w, "t0": to_timeline(w["s"], spans) or t, "t1": to_timeline(w["e"], spans) or t})
    phrases, cur = [], []
    for w in timed:  # a pause, a cut or a sentence end ends the phrase
        if cur and (w["t0"] - cur[-1]["t1"] > 0.5 or w.get("piece") != cur[-1].get("piece")):
            phrases.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.!?]$", w["w"]) or w["s"] in breaks:
            phrases.append(cur)
            cur = []
    if cur:
        phrases.append(cur)

    def fit(ln):
        return fits([x["w"] for x in ln], ln[-1]["s"] in breaks)

    def split(ph):  # the best split of a phrase: lines that fit, about 3 words, no lone word, no filler line end
        n, best = len(ph), {0: (0, [])}
        for j in range(1, n + 1):
            for size in range(1, min(per, j) + 1):
                if j - size not in best:
                    continue
                ln = ph[j - size:j]
                if size > 1 and not fit(ln):
                    continue
                end_filler = j < n and re.sub(r"\W", "", ln[-1]["w"]).lower() in FILLER
                solo = size == 1 and solo_s and ln[0]["t1"] - ln[0]["t0"] >= solo_s
                cost = best[j - size][0] + (0.5 if solo else {1: 10, 2: 1, 3: 0}.get(size, 0.5)) + 2 * end_filler
                if j not in best or cost < best[j][0]:
                    best[j] = (cost, best[j - size][1] + [ln])
        return best[n][1]

    lines = [ln for ph in phrases for ln in split(ph)]
    if per > 1:  # a lone word joins the closer neighbour in the same piece, when the two still fit on one line
        i = 0
        while i < len(lines):
            ln = lines[i]
            if len(ln) == 1:
                opts = []
                if i > 0:
                    p = lines[i - 1]
                    if (p[-1]["s"] not in breaks and p[-1].get("piece") == ln[0].get("piece") and len(p) < per
                            and ln[0]["t0"] - p[-1]["t1"] < 1.0 and fit(p + ln)):
                        opts.append((ln[0]["t0"] - p[-1]["t1"], i - 1))
                if i + 1 < len(lines):
                    q = lines[i + 1]
                    if (ln[0]["s"] not in breaks and q[0].get("piece") == ln[0].get("piece") and len(q) < per
                            and q[0]["t0"] - ln[0]["t1"] < 1.0 and fit(ln + q)):
                        opts.append((q[0]["t0"] - ln[0]["t1"], i))
                if opts:
                    j = min(opts)[1]
                    lines[j:j + 2] = [lines[j] + lines[j + 1]]
                    i = max(j - 1, 0)
                    continue
            i += 1
    out = []
    for i, ln in enumerate(lines):
        start = ln[0]["t0"]
        max_hold = max(1.2, 0.9 * len(ln))  # never freeze a single word (e.g. "I'll") for 3s on a Whisper glitch
        if exact:
            end = min(ln[-1]["t1"], start + max_hold)
            min_end = start + 1 / FPS
        else:
            raw_end = lines[i + 1][0]["t0"] if i + 1 < len(lines) and lines[i + 1][0]["t0"] - ln[-1]["t1"] < 0.6 else ln[-1]["t1"] + 0.25
            end = min(raw_end, start + max_hold)
            min_end = start + 0.3
        out.append({"start": start, "end": max(end, min_end), "text": " ".join(w["w"] for w in ln),
                    "starts": [w["t0"] for w in ln], "ends": [w["t1"] for w in ln], "last_s": ln[-1]["s"]})
    for c in out:
        c["end"] = min(c["end"], end_limit)
    gap_bridge = (2 / FPS + 1e-6) if exact else 0.1
    for a, b in zip(out, out[1:]):  # never two captions on screen at once; close tiny blink gaps only
        a["end"] = b["start"] if b["start"] - a["end"] < gap_bridge else min(a["end"], b["start"])
    merged = []
    for c in out:  # a caption shorter than 0.15 s (one-word style: 2 frames) joins the next, when both fit on one line
        joined = f"{merged[-1]['text']} {c['text']}".split() if merged else []
        if merged and merged[-1]["end"] - merged[-1]["start"] < (0.15 if per > 1 else 0.0) and (not fits or fits(joined, False)):
            merged[-1] = {"start": merged[-1]["start"], "end": c["end"], "text": f"{merged[-1]['text']} {c['text']}",
                          "starts": merged[-1]["starts"] + c["starts"], "ends": merged[-1]["ends"] + c["ends"],
                          "last_s": c["last_s"]}
        else:
            merged.append(c)
    return [{**c, "start": round(c["start"], 3), "end": round(c["end"], 3)} for c in merged if c["end"] > c["start"]]


LOOK = [{"id": "concat.vivid", "params": {"colour": 40, "punch": 50}}, {"id": "concat.sharpen", "params": {"amount": 1.0}},
        {"id": "concat.vignette", "params": {"strength": 25}}]  # owner 2026-11-18, matched on the benchmark Shorts


FONT_FILES = {"Arial Black": "ariblk.ttf", "Arial": "arialbd.ttf", "Impact": "impact.ttf", "Segoe UI": "segoeuib.ttf",
              "Anton": "Anton-Regular.ttf", "Montserrat": "Montserrat-Black.ttf", "Poppins": "Poppins-ExtraBold.ttf",
              "Luckiest Guy": "LuckiestGuy-Regular.ttf", "Bebas Neue": "BebasNeue-Regular.ttf",
              "Lilita One": "LilitaOne-Regular.ttf"}


def text_width(text, look):
    """Width of one line of a title as a frame-width fraction, measured with the font file (a close bold font when
    the exact one is not installed)."""
    from PIL import ImageFont
    name = FONT_FILES.get(look["font"], "arialbd.ttf" if look["weight"] < 800 else "ariblk.ttf")
    for folder in (Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
                   Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"):
        if (folder / name).is_file():
            font = ImageFont.truetype(str(folder / name), max(8, round(look["size"] * H)))
            case = "upper" if look.get("uppercase") else look.get("case")
            return font.getlength(text.upper() if case == "upper" else text.lower() if case == "lower" else text) / W
    return len(text) * look["size"] * 0.6 * H / W


def hook_lines(text, look, max_width=0.86):
    """How a title wraps: (number of lines, width of the last line as a frame-width fraction)."""
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and text_width(trial, look) > max_width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    lines.append(cur)
    return len(lines), text_width(lines[-1], look)


def text_style(look, content):
    return {"content": content, "fontFamily": look["font"], "fontWeight": max(100, min(900, look["weight"])),
            "fontSize": max(0.02, min(0.1, look["size"])), "color": look["color"],
            "strokeColor": look["stroke_color"], "strokeWidth": max(0.0, min(0.008, look["stroke_width"])),
            "background": look["background"], "shadow": True, "maxWidth": look.get("max_width", 0.86),
            "lineHeight": look.get("line_height", 1.2),
            "textCase": "upper" if look["uppercase"] else look.get("case", "original")}


def word_runs(text, words, patch):
    """(start, end, patch) character runs of `text` for each of `words`, as title_style_words takes them."""
    keys, runs, at = {re.sub(r"\W", "", w).lower() for w in words}, [], 0
    for word in text.split(" "):
        if keys and re.sub(r"\W", "", word).lower() in keys:
            runs.append((at, at + len(word), patch))
        at += len(word) + 1
    return runs


def emoji_png(emoji, folder):
    from PIL import Image, ImageDraw, ImageFont
    out = folder / f"emoji_{'-'.join(f'{ord(c):x}' for c in emoji)}.png"
    if not out.exists():
        font = ImageFont.truetype(EMOJI_FONT, 109)
        img = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(img).text((80, 80), emoji, font=font, embedded_color=True, anchor="mm")
        img.crop(img.getbbox() or (0, 0, 160, 160)).save(out)
    return out


# ---------- build one project ----------

def import_media(cc, path, file):
    """Bin id for a file; importing a file already in the bin returns no new id, so look it up."""
    res = cc("media_import", path=path, file=str(file))
    if res.get("createdId"):
        return res["createdId"]
    return next(m["id"] for m in res["media"] if Path(m["path"]) == Path(file))


def edits_dir(campaign):
    return EDITS_ROOT / campaign.name


FILLER = set("a an the to of and or but so i you he she it we they me my your is are was be am that this these "
              "those in on at for with as do did does not just like um uh yeah oh okay ok its it's im i'm that's thats "
              "you're youre we're there's theres what's whats he's she's they're".split())


def beat_word(cue, words):
    """The cue's word, moved to the nearest meaningful word when Gemini put it on filler ('the', 'you', 'to')."""
    key = re.sub(r"[^\w']", "", cue.get("sync_word", "")).lower()
    if not key or (key not in FILLER and key.replace("'", "") not in FILLER):
        return cue
    near = [w for w in words if abs(w["s"] - cue["time"]) < 0.8 and re.sub(r"\W", "", w["w"]).lower() not in FILLER
            and re.sub(r"\W", "", w["w"])]
    if not near:
        return cue
    w = min(near, key=lambda w: abs(w["s"] - cue["time"]))
    return {**cue, "sync_word": w["w"], "time": w["s"]}


def sync_time(cue, words, spans):
    """Timeline time for a sound: on the start of (or right after) its sync word, the occurrence nearest the time
    Gemini gave; a visual beat (no word) plays at that time. None when the word or beat was cut out."""
    key = re.sub(r"\W", "", cue.get("sync_word", "")).lower()
    hits = [w for w in words if key and re.sub(r"\W", "", w["w"]).lower() == key and abs(w["s"] - cue["time"]) < 3]
    if not hits:
        return to_timeline(cue["time"], spans)
    w = min(hits, key=lambda w: abs(w["s"] - cue["time"]))
    return to_timeline(w["e"] if cue.get("position") == "after" else w["s"], spans)


def peak_db(f):
    """A sound file's peak level, measured once and kept in audio-library/levels.json."""
    cache_file = LIBRARY / "levels.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.is_file() else {}
    key = f.resolve().as_posix()
    if key not in cache:
        log = subprocess.run(["ffmpeg", "-i", str(f), "-af", "volumedetect", "-f", "null", "-"],
                             capture_output=True, text=True, errors="replace").stderr
        m = re.search(r"max_volume: (-?[\d.]+) dB", log)
        cache[key] = float(m.group(1)) if m else -3.0
        cache_file.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return cache[key]


def rms_db(x):
    import numpy as np
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9)) if len(x) else -90.0


def pcm16k(f):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def body_db(f):
    """A sound file's loudness over its loud part (the first 0.5 s from its onset), kept in levels.json."""
    cache_file = LIBRARY / "levels.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.is_file() else {}
    key = "body:" + f.resolve().as_posix()
    if key not in cache:
        import numpy as np
        x = pcm16k(f)
        start = int(np.argmax(np.abs(x) > 0.05 * (np.abs(x).max() + 1e-9))) if len(x) else 0
        cache[key] = rms_db(x[start:start + 8000])
        cache_file.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return cache[key]


def sound_peak_s(f, within):
    """Seconds from a sound file's start to its loudest 10 ms (a hit or whoosh often has a lead-in before it)."""
    import numpy as np
    x = pcm16k(f)[:int(16000 * max(0.05, within))]
    if len(x) < 320:
        return 0.0
    env = np.sqrt(np.convolve(x.astype(np.float64) ** 2, np.ones(160) / 160, mode="valid"))
    return float(np.argmax(env)) / 16000


def place_sounds(cc, path, cues, sounds, words, spans, length, notes, voice=None, sfx_vs_voice_db=0.0, on_peak=False):
    """Every planned sound on its word: before (ends on the word), on, or after it; cut to its length with a fade;
    as loud as its role asks, against the voice right there. No cap: the sound design decides how many.
    on_peak (plan sfx_on_peak): an 'on' sound starts early by its own lead-in, so its loudest moment lands on the
    frame of its cut, punch or hit (a cue's own on_peak wins)."""
    lanes, placed, chosen = [], [], []  # chosen = (timeline time, file, length, cue); the first cue on a beat wins it
    for cue in cues:
        f = sounds.get(cue["file"], (None,))[0]
        t = sync_time(cue, words, spans)
        if not f or t is None or t > length + 1.0:
            notes.append(f"sound {cue['file']} left out (not in the sound list, or its word/beat was cut)")
            continue
        dur = fm.probe_duration(f) or SFX_MAX_S
        keep = min(dur, cue.get("max_s") or SFX_MAX_S, SFX_MAX_S if cue.get("position") != "before" else 4.0)
        if cue.get("full"):  # the owner wants this sound heard whole (a closer laugh)
            keep = dur
        beat = t  # where it is heard (its peak): two sounds on one beat are judged here
        if cue.get("on_peak", on_peak) and cue.get("position", "on") == "on":
            t = max(0.0, t - sound_peak_s(f, keep))
        if cue.get("position") == "before":  # a build-up ends where the word starts
            t = max(0.0, t - keep)
        if t > length - 0.2:  # a closer after the last word: it still plays, in the last moment of the clip
            t = max(0.0, length - min(keep, 0.6))
        keep = min(keep, length - t)
        if cue.get("layer") or not any(abs(beat - cu.get("_beat", u)) < (0.06 if g == f else 0.25) for u, g, _, cu in chosen
                                       if not cu.get("layer")):  # a same-sound series may be quick; a bed (layer) sits under hits
            chosen.append((t, f, keep, dict(cue, _beat=beat)))
        else:
            notes.append(f"sound {cue['file']} left out (lands on the same beat as another sound)")
    for t, f, keep, cue in sorted(chosen, key=lambda x: x[0]):
        mid = import_media(cc, path, str(f))
        dur = next(m["duration"] for m in cc("timeline_read", path=path)["media"] if m["id"] == mid)
        keep = min(keep, dur)
        lane = next((ln for ln, end in lanes if end <= t), None)  # overlapping sounds get their own lane
        if lane is None:
            lane = cc("track_add", path=path, bottom=True)["createdId"]
            lanes.append([lane, 0.0])
        cid = cc("clip_add", path=path, mediaId=mid, trackId=lane, start=t)["createdId"]
        skip = min(float(cue.get("from_s") or 0.0), max(0.0, dur - keep))  # start inside the file (past a slow build)
        if skip:
            cc("clip_trim", path=path, clipId=cid, edge="start", delta=skip)
            cc("clips_move", path=path, moves=[{"clipId": cid, "start": t, "trackId": lane}])
        if keep < dur - skip:
            cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(dur - skip - keep))
        role = LOUDNESS_DB.get(cue.get("loudness") or "medium", 0.0)
        if voice is not None:  # against the voice right there
            here = voice[int(max(0, t - 0.3) * 16000):int((t + 0.6) * 16000)]
            if cue.get("loudness") == "loud" and rms_db(voice[int(t * 16000):int((t + 0.5) * 16000)]) > rms_db(voice) - 10:
                role = 1.0  # a big sound over talking would cover his words: a bit above medium only
            target = max(rms_db(here), rms_db(voice) - 6) + sfx_vs_voice_db + role + cue.get("gain_db", 0)
            gain = 10 ** ((target - body_db(f)) / 20)
            gain = min(gain, 10 ** ((-2.0 - peak_db(f)) / 20))  # never past -2 dBFS on its own
        else:
            target = (-6.0 if "/meme/" in f.as_posix() else -8.0) + role + cue.get("gain_db", 0)
            gain = 10 ** ((target - peak_db(f)) / 20)
        gain = max(0.05, min(4.0, gain))
        cc("clip_update", path=path, clipId=cid, patch={"opacity": 0.0, "volume": round(gain, 3),
                                                        "fadeOut": min(0.3, keep / 3) if keep < dur else 0.0,
                                                        **({"fadeIn": 0.06} if skip else {})})
        for item in lanes:
            if item[0] == lane:
                item[1] = t + keep
        beat = cue.get("_beat", t)  # where it is heard: the label names the word really there, not the plan's guess
        heard = next((w["w"] for w in words if (wt := to_timeline(w["s"], spans)) is not None and abs(wt - beat) < 0.07), None)
        label = heard or (f"{cue['sync_word']}? not found, at its time" if cue.get("sync_word") else "visual beat")
        placed.append(f"{beat:5.1f}s {Path(cue['file']).name} {cue.get('position', 'on')} "
                      f"'{label}', {keep:.1f} s, {cue.get('loudness', 'medium')} ({cue['why']})")
    return placed


def broll(clip, source_time, dur, folder):
    """A piece of the clip's own source video (the creator's footage), cut once and kept."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"broll_{int(source_time * 10)}_{int(dur * 10)}.mp4"
    if out.is_file():
        return out
    src = clip["source"]
    inputs = [src]
    if src.startswith("http"):
        got = subprocess.run(["yt-dlp", "--no-playlist", "-g", "-f", "bv*[height<=2160]/b[height<=2160]/b", src],
                             capture_output=True, text=True)
        inputs = got.stdout.split()[:1]
        if not inputs:
            return None
    elif not Path(src).is_file():
        return None
    wide = folder / f"wide_{int(source_time * 10)}.mp4"  # a few seconds around it, to find one clean shot
    if not wide.is_file():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0, source_time - 1):.2f}", "-i", inputs[0], "-t",
                        f"{dur + 4:.2f}", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt",
                        "yuv420p", str(wide)])
    if not wide.is_file():
        return None
    log = subprocess.run(["ffmpeg", "-i", str(wide), "-vf", "select='gt(scene,0.3)',showinfo", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace").stderr
    total = fm.probe_duration(wide) or dur + 4
    edges = [0.0] + [float(t) for t in re.findall(r"pts_time:([\d.]+)", log)] + [total]
    shots = [(a, b) for a, b in zip(edges, edges[1:]) if b - a >= min(dur, 0.8)]
    if not shots:
        return None
    a, b = min(shots, key=lambda ab: abs(ab[0] - 1.0))  # the clean shot nearest the asked moment
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a + 0.05:.2f}", "-i", str(wide), "-t",
                    f"{min(dur, b - a - 0.1):.2f}", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", str(out)])
    return out if out.is_file() else None


def still_clip(image, dur, folder, aspect, subject_x=0.5):
    """A photo as a short muted video, cropped to the picture's aspect (width/height; faces sit high in a photo, so
    the crop leans to the top) around subject_x, with a slow push-in (1.0 -> 1.06) so it is never a frozen frame."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"still_{Path(image).stem}_{int(dur * 100)}_{int(aspect * 1000)}_{int(subject_x * 100)}_push.mp4"
    if not out.is_file():
        n = max(1, round((dur + 0.2) * FPS))
        oh = 2 * round(1080 / aspect / 2)
        crop = (f"crop='min(iw,ih*{aspect:.4f})':'min(ih,iw/{aspect:.4f})':"
                f"'max(0,min(iw-ow,iw*{subject_x:.3f}-ow/2))':'(ih-oh)*0.3'")
        push = (f"zoompan=z='1+0.06*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x{oh}:fps={FPS}")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(image), "-frames:v", str(n), "-vf",
                        f"{crop},scale=2160:-2,{push},format=yuv420p", "-c:v", "libx264", "-crf", "16", "-preset",
                        "fast", str(out)], check=True)
    return out


def export(cc, path, out, name):
    job = cc("export_start", path=path, output=str(out), crf=18)["job"]
    while True:
        st = cc("export_wait", job=job, timeoutSeconds=120)
        if st.get("state") != "running":
            break
        fm.say(f"  rendering {name}: {int(100 * (st.get('fraction') or 0))}%")
    if st.get("state") != "done":
        raise ConcatError(f"export {st.get('state')}: {st.get('error') or st}")


def pause_limit(plan, pause):
    """The pause length the build cuts: none on a song_only plan (the song plays whole, never cut inside)."""
    if plan.get("song_only"):
        return None
    if "cut_pauses_over_s" in plan:
        return plan["cut_pauses_over_s"]
    return pause


def linear_loudnorm(mp4, target=-14.0, tp=-1.0, seek=()):
    """A loudnorm filter that only turns the whole sound up or down (measured first, linear=true): the mix stays as
    it was (a song keeps its own dynamics; no limiter). seek = input options for a part of the file (-ss/-t)."""
    err = subprocess.run(["ffmpeg", "-hide_banner", *seek, "-i", str(mp4), "-vn", "-af",
                          f"loudnorm=I={target}:TP={tp}:LRA=20:print_format=json", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    m = json.loads(err[err.rindex("{"):err.rindex("}") + 1])
    return (f"loudnorm=I={target}:TP={tp}:LRA=20:linear=true:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
            f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}")


def finish_mp4(mp4, linear=False, fade_s=0.0, song=None):
    """Bring the sound to Shorts level (-14 LUFS, the voice clearly heard, owner 2026-11-18), limit it to -1.9 dBFS so the AAC encode stays under -0.8 (stacked sounds on the voice would clip; Concat has no limiter) and cut black frames
    off the end (frames before them are not black)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-vf", "scale=54:96", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    lum = np.frombuffer(raw, np.uint8).reshape(-1, 96 * 54).mean(axis=1)
    keep = len(lum)
    while keep > 1 and lum[keep - 1] < 8 and lum[:keep - 1].max() > 20 and len(lum) - keep < 3:
        keep -= 1
    video = ["-c:v", "copy"] if keep == len(lum) else ["-frames:v", str(keep), "-c:v", "libx264", "-crf", "18",
                                                        "-pix_fmt", "yuv420p"]
    tmp = mp4.with_name(mp4.stem + "_cut.mp4")
    # song = (clip file, start s): the sound is the clip's own song from start, sample for sample (Concat re-joins
    # the audio at every shot/punch edge with up to ~0.6 ms jumps: tiny cuts inside the song)
    seek = ["-ss", f"{song[1]:.4f}", "-t", f"{keep / FPS:.4f}"] if song else []
    inputs = ["-i", str(mp4)] + ([*seek, "-i", str(song[0]), "-map", "0:v:0", "-map", "1:a:0"] if song else [])
    af = f"{linear_loudnorm(song[0] if song else mp4, seek=seek)},aresample=48000" if linear or song else         "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,alimiter=limit=0.8:level=false"
    if fade_s > 0:  # a short fade on the last note (a song never stops dead)
        af += f",afade=t=out:st={max(0.0, keep / FPS - fade_s):.3f}:d={fade_s:.3f}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, *video, "-t", f"{keep / FPS:.4f}",
                    "-af", af, "-c:a", "aac", "-b:a", "192k", str(tmp)], check=True)
    tmp.replace(mp4)
    if mp4.stat().st_size > MAX_UPLOAD_MB * 1e6:  # the upload limit is 50 MB: two-pass x264 slow to fit, audio kept as is
        dur = fm.probe_duration(mp4) or keep / FPS
        kbps = int((MAX_UPLOAD_MB - 1) * 8e3 / dur - 200)
        log = mp4.with_name(mp4.stem + "_2pass")
        for n, out in ((1, "NUL" if os.name == "nt" else "/dev/null"), (2, str(tmp))):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-c:v", "libx264", "-preset", "medium", "-b:v",
                            f"{kbps}k", "-pass", str(n), "-passlogfile", str(log), "-pix_fmt", "yuv420p",
                            *(["-an", "-f", "mp4"] if n == 1 else ["-c:a", "copy", "-movflags", "+faststart"]), out], check=True)
        tmp.replace(mp4)
        for f in mp4.parent.glob(log.name + "*"):
            f.unlink(missing_ok=True)


def blinks(mp4, band=None):
    """[(time, 'black' | 'bright')]: a 1-2 frame dark or bright flash, darker/brighter than the shots on BOTH sides of
    it (a plain cut from a dark shot into bright b-roll is not one), in the whole picture, each half and the clip's
    band on its own (on a split screen the gameplay keeps the whole frame bright when the clip half goes black)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-vf", "scale=54:96", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 96, 54).astype(np.float32)
    areas = [frames, frames[:, :48], frames[:, 48:]]  # each half too: a split screen's other half stays bright
    if band:
        top = int(max(0.0, 0.5 + band["center_y"] - band["height"] / 2) * 96)
        bottom = int(min(1.0, 0.5 + band["center_y"] + band["height"] / 2) * 96)
        areas.append(frames[:, top:bottom])
    found = {}
    for area in areas:
        lum = area.mean(axis=(1, 2))
        for i in range(1, len(lum) - 1):
            # each side on its own (median of 3: a 2-frame flash still reads as the shot beside it)
            lo, hi = sorted((np.median(lum[max(0, i - 3):i]), np.median(lum[i + 1:i + 4])))
            # dark footage (a night stoop) sits near 24, so also a big drop against the darker side
            if (lum[i] < 12 and lo > 30) or (lum[i] < 0.6 * lo and lo - lum[i] > 8):
                found.setdefault(round(i / FPS, 2), "black")
            elif lum[i] > 1.4 * hi and lum[i] - hi > 40:
                found.setdefault(round(i / FPS, 2), "bright")
    return sorted(found.items())


def pop_in(cc, path, clip_id, length, end=1.0, around=None, small=False, snap_s=None, curve=None):
    """Scale in from small, overshoot, settle - the usual sticker pop (small=True: the light caption bounce).
    around=(cx, cy, x, y): the clip sits at (x, y) and grows from the point (cx, cy) instead of its own centre,
    so an emoji after a pop-up's last word scales with its text as one piece. snap_s: a quick snap in that many
    seconds from 2/3 size, no overshoot (Epiphany's photo card: full size on its 2nd frame)."""
    first = min(0.25, 0.12 / max(length, 0.2))
    steps = ((0.0, 0.85 if small else 0.35), (first, 1.06 if small else 1.15), (min(0.5, first * 1.8), 1.0))
    if snap_s:
        steps = ((0.0, 0.67), (min(0.25, snap_s / max(length, 0.2)), 1.0))
    if curve:  # (from, peak, seconds): e.g. a caption 80% -> 110% -> 100% over 5 frames
        k0, k1, secs = curve
        span = min(0.5, secs / max(length, 0.05))
        steps = ((0.0, k0), (span * 0.6, k1), (span, 1.0))
    for at, k in steps:
        cc("keyframe_set", path=path, clipId=clip_id, property="scale", at=at, value=k * end, ease=[0.2, 0.8, 0.3, 1.0])
        if around:
            cx, cy, x, y = around
            cc("keyframe_set", path=path, clipId=clip_id, property="offsetX", at=at, value=cx + k * (x - cx),
               ease=[0.2, 0.8, 0.3, 1.0])
            cc("keyframe_set", path=path, clipId=clip_id, property="offsetY", at=at, value=cy + k * (y - cy),
               ease=[0.2, 0.8, 0.3, 1.0])


def event_times(plan, words, spans, length):
    """Each planned event with its timeline time and length; dropped when its word or moment was cut."""
    out = []
    for e in plan.get("events", []):
        if e["type"] not in BUILD_TYPES:
            continue
        e = beat_word(e, words)
        t = sync_time(e, words, spans)
        if t is None or t > length - 0.3:
            continue
        dur = max(0.15, min(e.get("duration_s") or 1.0, length - t))
        if any(o["type"] == e["type"] and abs(o["t"] - t) < 0.3 and (e["type"] not in ("label", "text_popup")
               or o.get("content") == e.get("content")) for o in out):
            continue  # the same edit planned twice (two different labels at once, e.g. 'Ad' + 'Shop LV3.com', both stay)
        out.append({**e, "t": round(t, 3), "dur": round(dur, 3)})
    return sorted(out, key=lambda e: e["t"])


def zoom_factor(e, default):
    """The punch scale: the plan's, but never weaker than the reference's own punches."""
    try:
        value = float(e.get("content") or default)
    except ValueError:
        return default
    return 1.0 if value < 1.05 else max(default, min(1.6, value))


def at_edit_fps(src, edits):
    """The clip at the edit's frame rate (a 24 fps picture cut on a 30 fps timeline gives black frames); a copy in
    the edits folder, made once."""
    rate = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate",
                           "-of", "csv=p=0", str(src)], capture_output=True, text=True).stdout.strip()
    rate = rate.splitlines()[0].strip().rstrip(",") if rate else ""  # some files list extra lines (or a trailing comma) after the rate
    num, _, den = rate.partition("/")
    if rate and abs(float(num) / float(den or 1) - FPS) < 0.01:
        return src
    out = edits / "_30fps" / f"{src.stem}.mp4"
    if not out.is_file() or out.stat().st_mtime < src.stat().st_mtime:  # redo when the source was re-made
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"fps={FPS}", "-c:v", "libx264", "-crf", "16",
                        "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "copy", str(out)], check=True)
    return out


def atempo(speed):
    """An atempo chain for any speed (one atempo takes 0.5-2)."""
    parts = []
    while speed < 0.5:
        parts.append(0.5)
        speed /= 0.5
    while speed > 2.0:
        parts.append(2.0)
        speed /= 2.0
    return ",".join(f"atempo={p:.4f}" for p in parts + [speed])


def retime(clip, plan, folder):
    """The plan's `speed` parts ([{start, end, speed}]: 0.5 = slow-mo, 3 = fast-forward) and `replay`
    ({start, end, speed}: that moment shown again right after it, with a rewind sound) baked into a new clip file.
    Every time in the plan and every word moves onto the new file, so the rest of the build is unchanged.
    Returns (clip, plan, replay_start) - the same clip and plan when there is nothing to retime."""
    speeds = sorted((s for s in plan.get("speed") or [] if s["end"] > s["start"] and s.get("speed", 1) != 1),
                    key=lambda s: s["start"])
    rep = plan.get("replay") or None
    if not speeds and not rep:
        return clip, plan, None, []
    dur = clip["dur"]
    segs, pos = [], 0.0  # source parts in play order: (start, end, speed)
    for s in speeds:
        a, b = max(pos, s["start"]), min(dur, s["end"])
        if a > pos:
            segs.append((pos, a, 1.0))
        if b > a:
            segs.append((a, b, max(0.0625, min(16.0, s["speed"]))))
        pos = max(pos, b)
    if pos < dur:
        segs.append((pos, dur, 1.0))
    rep_at = None
    if rep and 0 <= rep["start"] < rep["end"] <= dur:
        k = next(i for i, (a, b, _) in enumerate(segs) if a <= rep["end"] <= b + 1e-6)
        a, b, sp = segs[k]
        if rep["end"] < b:  # split so the replay goes right after its moment
            segs[k:k + 1] = [(a, rep["end"], sp), (rep["end"], b, sp)]
        segs.insert(k + 1, (rep["start"], rep["end"], max(0.25, min(2.0, rep.get("speed", 1.0)))))
        rep_at = k + 1
    starts, t = [], 0.0
    for a, b, sp in segs:
        starts.append(t)
        t += (b - a) / sp
    new_dur = t

    def move(x, skip=None):  # source time -> new time, its first showing (not the replay)
        for i, ((a, b, sp), at) in enumerate(zip(segs, starts)):
            if i != skip and i != rep_at and a - 1e-6 <= x <= b + 1e-6:
                return at + (min(max(x, a), b) - a) / sp
        return min(new_dur, max(0.0, x))

    words = [dict(w, s=move(w["s"]), e=move(w["e"])) for w in clip["words"]]
    if rep_at is not None:
        a, b, sp = segs[rep_at]
        words += [dict(w, s=starts[rep_at] + (w["s"] - a) / sp, e=starts[rep_at] + (w["e"] - a) / sp)
                  for w in clip["words"] if a <= w["s"] and w["e"] <= b + 0.05]
    words.sort(key=lambda w: w["s"])

    key = json.dumps([clip["path"].name, segs])
    import hashlib
    out = folder / f"{clip['path'].stem[:40]}_rt{hashlib.md5(key.encode()).hexdigest()[:8]}.mp4"
    if not out.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        parts, labels = [], []
        for i, (a, b, sp) in enumerate(segs):
            v = f"[0:v]trim={a:.4f}:{b:.4f},setpts=(PTS-STARTPTS)/{sp:.4f}"
            v += f",minterpolate=fps={FPS}:mi_mode=mci:mc_mode=aobmc:vsbmc=1" if sp < 1 else f",fps={FPS}"
            parts.append(v + f"[v{i}]")
            parts.append(f"[0:a]atrim={a:.4f}:{b:.4f},asetpts=PTS-STARTPTS,{atempo(sp)}[a{i}]")
            labels.append(f"[v{i}][a{i}]")
        parts.append("".join(labels) + f"concat=n={len(segs)}:v=1:a=1[v][a]")
        fm.say(f"  Retiming the clip ({len(segs)} parts: speed changes / replay)")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip["path"]), "-filter_complex", ";".join(parts),
                        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "16", "-preset", "fast",
                        "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "256k", str(out)], check=True)

    p = json.loads(json.dumps(plan))
    p["trim_start"], p["trim_end"] = move(plan["trim_start"]), move(plan["trim_end"])
    if rep_at is not None and plan["trim_end"] >= rep["end"] - 0.05:  # the replay plays inside the edit
        p["trim_end"] += (segs[rep_at][1] - segs[rep_at][0]) / segs[rep_at][2]
    for k in ("cut_out", "keep_pauses", "captions_off", "reframe"):
        p[k] = [dict(c, start=move(c["start"]), end=move(c["end"])) for c in plan.get(k) or []]
    # A slowed or sped-up part and the replay are kept whole: the pause cutter must not drop them as dead air.
    p["keep_pauses"] += [{"start": starts[i], "end": starts[i] + (b - a) / sp}
                         for i, (a, b, sp) in enumerate(segs) if sp != 1.0 or i == rep_at]
    for k in ("events", "sfx"):
        p[k] = [dict(e, time=move(e["time"])) for e in plan.get(k) or []]
    if plan.get("flash_forward"):
        ff = plan["flash_forward"]
        p["flash_forward"] = dict(ff, start=move(ff.get("start", 0)), end=move(ff.get("end", 0)))
    fast = [(starts[i], starts[i] + (b - a) / sp, sp) for i, (a, b, sp) in enumerate(segs) if sp > 1]
    return dict(clip, path=out, words=words, dur=new_dur), p, (starts[rep_at] if rep_at is not None else None), fast


def montage_clip(clip, plan, band, folder):
    """A beat montage (plan "montage": {"source": file, "audio_offset": the clip file's start in it, "shots": [...]})
    as a new clip file: the picture = the shots cut end to end from trim_start, each the band's size and framed on
    its subject (shot keys: src, dur, subject_x/subject_y 0-1, scale = tighter crop, speed >= 1 only, punch = zoom on
    the cut, push = slow push per s, shake = a 3-frame shake (the big hit), fx_in "whip" | "zoom_blur" = a 4-frame
    blur into the shot, file = this shot from another video, e.g. a CGI asset); the sound = the clip's own, untouched. Before trim_start the first shot stands in (never
    shown). Returns the clip pointing at the new file."""
    import hashlib
    m = plan["montage"]
    src = Path(m["source"])
    bw, bh = W, 2 * round(band["height"] * H / 2)
    key = json.dumps([str(src), m["shots"], plan["trim_start"], bw, bh], sort_keys=True)
    out = folder / f"{clip['path'].stem[:40]}_mt{hashlib.md5(key.encode()).hexdigest()[:8]}.mp4"
    if out.is_file():
        return dict(clip, path=out)
    folder.mkdir(parents=True, exist_ok=True)
    size = lambda f: tuple(int(x) for x in subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                                           "-show_entries", "stream=width,height", "-of", "csv=p=0", str(f)],
                                                          capture_output=True, text=True).stdout.split()[0].split(",")[:2])  # a .mov lists extra lines
    shots = [dict(m["shots"][0], src=max(0.0, m["shots"][0]["src"] - plan["trim_start"]), dur=plan["trim_start"],
                  punch=0, shake=False, fx_in="")] if plan["trim_start"] >= 1 / FPS else []
    shots += m["shots"]
    parts, done = [], 0
    for i, s in enumerate(shots):
        done_after = done + round(float(s["dur"]) * FPS)
        frames, done = done_after - done, done_after
        if frames <= 0:
            continue
        speed = max(1.0, float(s.get("speed", 1.0)))  # speed-ups only: never slow-mo
        shot_src = Path(s["file"]) if s.get("file") else src
        sw, sh_ = size(shot_src)
        ch = min(sh_, sh_ / max(1.0, float(s.get("scale", 1.0))))
        cw = min(sw, ch * bw / bh)
        cx = max(0.0, min(sw - cw, float(s.get("subject_x", 0.5)) * sw - cw / 2))
        cy = max(0.0, min(sh_ - ch, float(s.get("subject_y", 0.5)) * sh_ - ch / 2))
        z = f"(1.03+{float(s.get('punch', 0.1)):.3f}*pow(max(0\\,1-t/0.3)\\,2)+{float(s.get('push', 0.02)):.3f}*t)"
        dx = "if(lt(t\\,0.1)\\,14*sin(t*95)\\,0)" if s.get("shake") else "0"
        dy = "if(lt(t\\,0.1)\\,10*cos(t*80)\\,0)" if s.get("shake") else "0"
        fx = s.get("fx_in") or ""
        if fx == "whip":  # a sideways smear that settles over 4 frames, the picture sliding in
            dx = f"{dx}+if(lt(t\\,0.133)\\,90*(1-t/0.133)\\,0)"
            blur = ",dblur=angle=0:radius=45:enable='lt(t\\,0.067)',dblur=angle=0:radius=18:enable='between(t\\,0.067\\,0.133)'"
        elif fx == "zoom_blur":  # a deep punch with a soft blur on its first 4 frames
            z = z[:-1] + "+0.15*pow(max(0\\,1-t/0.133)\\,2))"
            blur = ",gblur=sigma=14:enable='lt(t\\,0.067)',gblur=sigma=6:enable='between(t\\,0.067\\,0.133)'"
        else:
            blur = ""
        vf = (f"crop={cw:.0f}:{ch:.0f}:{cx:.0f}:{cy:.0f},setpts=(PTS-STARTPTS)/{speed:.4f},fps={FPS},"
              f"scale={2 * bw}:{2 * bh}:flags=lanczos,scale=w='{bw}*{z}':h='{bh}*{z}':eval=frame:flags=lanczos,"
              f"crop={bw}:{bh}:x='(iw-{bw})/2+{dx}':y='(ih-{bh})/2+{dy}'{blur},setsar=1,format=yuv420p")
        p = folder / f"{out.stem}_shot{i}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{float(s['src']):.3f}", "-t",
                        f"{frames / FPS * speed + 0.5:.3f}", "-i", str(shot_src), "-vf", vf, "-an", "-frames:v", str(frames),
                        "-c:v", "libx264", "-crf", "14", "-preset", "fast", str(p)], check=True)
        parts.append(p)
    rest = round(clip["dur"] * FPS) - done  # after the last shot: its last frames held off-screen (trimmed away)
    lst = folder / f"{out.stem}_list.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(clip["path"]),
                    "-filter_complex", f"[0:v]tpad=stop={max(0, rest)}:stop_mode=clone[v]", "-map", "[v]", "-map", "1:a:0",
                    "-c:v", "libx264", "-crf", "14", "-preset", "fast", "-r", str(FPS), "-c:a", "copy", str(out)], check=True)
    for p in parts + [lst]:
        p.unlink(missing_ok=True)
    return dict(clip, path=out)


def ff_badge_png(folder, speed):
    """The fast-forward badge: two white play triangles and the speed ("4X"), outlined in black."""
    out = folder / f"ff_{speed:g}.png"
    if not out.is_file():
        from PIL import Image, ImageDraw, ImageFont
        folder.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGBA", (520, 200), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        for x0 in (20, 110):
            d.polygon([(x0, 40), (x0 + 95, 100), (x0, 160)], fill="white", outline="black", width=10)
        font = next((ImageFont.truetype(f, 130) for f in (r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\arial.ttf")
                     if Path(f).is_file()), ImageFont.load_default())
        d.text((235, 100), f"{speed:g}X", font=font, fill="white", anchor="lm", stroke_width=10, stroke_fill="black")
        img.save(out)
    return out


def label_png(folder, text, n, look=None):
    """A context label (who someone is) as a picture: lines split on ' / ', the first in yellow, the rest white,
    Montserrat Black with a black outline. A picture, not a title, so it never reads as a second caption.
    look (the event's label_look) = a title block drawn at frame pixels: font (path), line_px, colors, outline_px per
    line, gap_px between lines; the picture is then shown 1:1 (scale = its width / W).
    look box = a shop label instead: "pole" (black rounded box, barber-pole stripe tab on its left, white text) or
    "chip" (a small dark rounded chip, e.g. a paid-ad "Ad"); font, line_px set the text."""
    out = folder / f"label_{n}.png"
    from PIL import Image, ImageDraw, ImageFont
    folder.mkdir(parents=True, exist_ok=True)
    if look and look.get("box") in ("pole", "chip"):
        return box_label_png(out, text.strip(), look)
    lines = [x.strip() for x in text.split(" / ") if x.strip()]
    if look:
        font_file = Path(look.get("font") or "fonts/Anton-Regular.ttf")
        font_file = font_file if font_file.is_absolute() else Path(__file__).resolve().parent / font_file
        def each(key, default):  # one value per line; a short list repeats its last value
            v = look.get(key) or [default]
            return [v[min(i, len(v) - 1)] for i in range(len(lines))]
        fonts = [ImageFont.truetype(str(font_file), int(px)) for px in each("line_px", 100)]
        colors, strokes = each("colors", "#FFFFFF"), [int(x) for x in each("outline_px", 6)]
        pad, gap = max(strokes) + 2, int(look.get("gap_px", 8))
    else:
        fonts = [ImageFont.truetype(str(Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts" / "Montserrat-Black.ttf"), 92 if i == 0 else 64) for i in range(len(lines))]
        colors, strokes = ["#FFE600"] + ["white"] * (len(lines) - 1), [12] * len(lines)
        pad, gap = 24, 14
    sizes = [f.getbbox(t, stroke_width=s) for f, t, s in zip(fonts, lines, strokes)]
    w = max(b[2] - b[0] for b in sizes) + 2 * pad
    h = sum(b[3] - b[1] for b in sizes) + gap * (len(lines) - 1) + 2 * pad
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = pad
    for f, t, b, c, s in zip(fonts, lines, sizes, colors, strokes):
        d.text(((w - (b[2] - b[0])) / 2 - b[0], y - b[1]), t, font=f, fill=c, stroke_width=s, stroke_fill="black")
        y += b[3] - b[1] + gap
    img.save(out)
    return out


def box_label_png(out, text, look):
    """A one-line label in its own box, drawn at frame pixels (L3VEL3 owner 2026-12-02: 'Shop LV3.com' in a
    barber-pole box, 'Ad' alone in a tiny chip)."""
    from PIL import Image, ImageDraw, ImageFont
    pole = look["box"] == "pole"
    font_file = Path(look.get("font") or ("fonts/Montserrat-ExtraBold.ttf" if pole else "fonts/Montserrat-Bold.ttf"))
    font_file = font_file if font_file.is_absolute() else Path(__file__).resolve().parent / font_file
    f = ImageFont.truetype(str(font_file), int((look.get("line_px") or [48 if pole else 30])[0]))
    b = f.getbbox(text)
    tw, th = b[2] - b[0], b[3] - b[1]
    pad_y, pad_x, tab = (20, 20, 70) if pole else (8, 13, 0)  # the pole's text starts 20 px after its stripes
    w, h = tab + tw + 2 * pad_x, th + 2 * pad_y
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, w - 1, h - 1), 12 if pole else 10,
                                          fill=(10, 10, 10, 235) if pole else (0, 0, 0, 150))
    if pole:  # red / white / blue diagonal stripes, rounded on the box's left side
        stripes = Image.new("RGBA", (tab, h), (255, 255, 255, 255))
        sd = ImageDraw.Draw(stripes)
        for i in range(-h, tab + h, 36):
            sd.polygon([(i, 0), (i + 14, 0), (i + 14 - h, h), (i - h, h)], fill=(225, 30, 40))
            sd.polygon([(i + 18, 0), (i + 28, 0), (i + 28 - h, h), (i + 18 - h, h)], fill=(30, 70, 200))
        mask = Image.new("L", (tab, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, tab + 12, h - 1), 12, fill=255)
        img.paste(stripes, (0, 0), mask)
    ImageDraw.Draw(img).text((tab + pad_x - b[0], pad_y - b[1]), text,
                             font=f, fill=look.get("color") or "white")
    img.save(out)
    return out


def label_scale(png, e):
    """A label's width as a frame-width fraction: a label_look block or a ready PNG (file) is shown at its own pixels."""
    if e.get("label_look") or e.get("file"):
        from PIL import Image
        return Image.open(png).size[0] / W
    return float(e.get("size") or 0.8)


def card_png(folder, image, color, n, border=None):
    """A photo card (Epiphany style): the photo cropped square, inside a coloured border (border = its width as a
    share of the card side; default 22 of 900)."""
    from PIL import Image, ImageOps
    out = folder / f"card_{n}.png"
    folder.mkdir(parents=True, exist_ok=True)
    side = 900
    line = max(2, round(side * float(border))) if border else 22
    photo = ImageOps.fit(Image.open(image).convert("RGB"), (side - 2 * line, side - 2 * line), centering=(0.5, 0.3))
    card = Image.new("RGB", (side, side), color)
    card.paste(photo, (line, line))
    card.save(out)
    return out


def auto_adjust(src, r, target):
    """A grade for one speaker shot (source times r start-end) that brings its brightness and saturation into
    target {y: [lo, hi], sat: [lo, hi]} (signalstats on the middle 60%, 608 px wide, like the measured Shorts)."""
    a, b = float(r.get("start", 0)), float(r.get("end", 0))
    out = subprocess.run(["ffmpeg", "-v", "info", "-ss", f"{a + 0.2:.2f}", "-t", f"{max(0.3, min(2.0, b - a - 0.4)):.2f}",
                          "-i", str(src), "-vf", "fps=3,scale=608:-2,crop=iw*0.6:ih*0.6,signalstats,metadata=print",
                          "-an", "-f", "null", "-"], capture_output=True, text=True, errors="replace").stderr
    avg = lambda k: (lambda xs: sum(xs) / len(xs) if xs else None)([float(x) for x in re.findall(rf"signalstats\.{k}=([\d.]+)", out)])
    y, sat = avg("YAVG"), avg("SATAVG")
    adj = {}
    if y is not None and not target["y"][0] <= y <= target["y"][1]:
        adj["brightness"] = round(max(-30.0, min(30.0, (min(max(y, target["y"][0]), target["y"][1]) - y) / 0.7)), 1)
    if sat and not target["sat"][0] <= sat <= target["sat"][1]:
        adj["saturation"] = round(max(-40.0, min(60.0, (min(max(sat, target["sat"][0]), target["sat"][1]) / sat - 1) * 100)), 1)
    return adj or None


def broll_check(events, length, rules):
    """Epiphany's b-roll habits (16 Shorts measured): b-roll assists, the speaker carries the clip. rules =
    {share: [lo, hi], piece: [lo, hi], first: [lo, hi], end_speaker_s}. Returns the numbers, then any warnings."""
    cuts = sorted((e["t"], e["t"] + e["dur"]) for e in events if e["type"] == "cutaway_video")
    if not cuts:
        return ["no b-roll at all (his Shorts: 25-53% b-roll)"]
    share = sum(b - a for a, b in cuts) / length
    pieces = [round(b - a, 2) for a, b in cuts]
    out = [f"b-roll {100 * share:.0f}% of {length:.1f} s, {len(cuts)} pieces {pieces}, first at {cuts[0][0]:.2f} s, "
           f"speaker for the last {length - cuts[-1][1]:.2f} s"]
    lo, hi = rules.get("share", [0.30, 0.50])
    if not lo <= share <= hi:
        out.append(f"WARN b-roll share {100 * share:.0f}% outside {100 * lo:.0f}-{100 * hi:.0f}% (aim ~40%, speaker 50-70%)")
    plo, phi = rules.get("piece", [0.8, 2.2])
    out += [f"WARN piece at {a:.2f} s is {b - a:.2f} s (keep {plo}-{phi} s)" for a, b in cuts if not plo <= b - a <= phi]
    flo, fhi = rules.get("first", [2.0, 5.0])
    if not flo <= cuts[0][0] <= fhi:
        out.append(f"WARN first b-roll at {cuts[0][0]:.2f} s (his: {flo}-{fhi} s, photo card over the speaker before it)")
    if length - cuts[-1][1] < rules.get("end_speaker_s", 1.5):
        out.append("WARN the clip ends on b-roll: the last line belongs on the speaker's face")
    return out


def logo_png(folder, logo):
    """The frame see-through with the logo at its place: plan logo_badge {file, left, top, width, shadow} as frame fractions
    (default top-left inside the picture band, under the hook: left 0.04, top 0.205, width 0.26, shadow True)."""
    from PIL import Image, ImageFilter
    out = folder / "logo_badge.png"
    folder.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mark = Image.open(logo["file"]).convert("RGBA")
    w = max(8, round(float(logo.get("width", 0.24)) * W))
    mark = mark.resize((w, max(1, round(w * mark.height / mark.width))), Image.LANCZOS)
    x = round(float(logo.get("left", 0.04)) * W)
    y = round(float(logo.get("top", 0.205)) * H)
    if logo.get("shadow", True):
        alpha = mark.getchannel("A")
        sh = Image.new("RGBA", mark.size, (0, 0, 0, 175))
        sh.putalpha(alpha.point(lambda a: int(a * 0.72)))
        pad = 12
        sh_canvas = Image.new("RGBA", (mark.width + pad * 2, mark.height + pad * 2), (0, 0, 0, 0))
        sh_canvas.paste(sh, (pad, pad))
        sh_canvas = sh_canvas.filter(ImageFilter.GaussianBlur(radius=4))
        img.alpha_composite(sh_canvas, (max(0, x - pad + 2), max(0, y - pad + 3)))
    img.alpha_composite(mark, (x, y))
    img.save(out)
    return out


def bars_png(folder, band):
    """The frame in black with the picture band see-through (bars over the picture lanes)."""
    from PIL import Image
    out = folder / "bars.png"
    folder.mkdir(parents=True, exist_ok=True)
    top = round((0.5 + band["center_y"] - band["height"] / 2) * H)
    bot = round((0.5 + band["center_y"] + band["height"] / 2) * H)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    img.paste((0, 0, 0, 0), (0, top, W, bot))
    img.save(out)
    return out


def info_card_png(folder, e, n):
    """A clean white card, rounded, soft shadow: news_card = red NEWS tag + outlet/date + the headline; name_tag = red
    bar + name + who they are; counter = small label, the big number in red, the source small."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    fdir = Path(__file__).parent / "fonts"
    font = lambda w, size: ImageFont.truetype(str(fdir / f"Montserrat-{w}.ttf"), size)
    kind, wpx, pad = e["type"], int(e.get("width_px") or 1000), 44
    d0 = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

    def wrap(text, fnt, width):
        lines, cur = [], ""
        for word in text.split():
            test = (cur + " " + word).strip()
            if cur and d0.textlength(test, font=fnt) > width:
                lines.append(cur)
                cur = word
            else:
                cur = test
        return lines + ([cur] if cur else [])
    if kind == "news_card":
        head = font("ExtraBold", 54)
        items = [("TAG", font("Bold", 40), None, 26)] + [(ln, head, (17, 17, 17), 10) for ln in wrap(e["headline"], head, wpx - 2 * pad)]
    elif kind == "name_tag":
        items = [(e["name"], font("ExtraBold", 58), (17, 17, 17), 10), (e["role"], font("Bold", 38), (110, 110, 110), 0)]
    else:
        items = [(e.get("label", ""), font("Bold", 38), (110, 110, 110), 8), (e["value"], font("Black", 120), (226, 27, 27), 8),
                 (e.get("source", ""), font("Bold", 30), (130, 130, 130), 0)]
    hs = [it[1].getbbox("Ag")[3] - it[1].getbbox("Ag")[1] for it in items]
    hpx = int(2 * pad + sum(hs) + sum(it[3] for it in items))
    sh = 24
    img = Image.new("RGBA", (wpx + 2 * sh, hpx + 2 * sh), (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([sh, sh + 8, sh + wpx, sh + hpx + 8], 30, fill=(0, 0, 0, 110))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(12)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([sh, sh, sh + wpx, sh + hpx], 30, fill=(255, 255, 255, 255))
    if kind == "name_tag":
        d.rounded_rectangle([sh, sh, sh + 16, sh + hpx], 8, fill=(226, 27, 27, 255))
    y = sh + pad
    for (text, fnt, colour, gap), h in zip(items, hs):
        top = fnt.getbbox("Ag")[1]
        x = sh + pad + (16 if kind == "name_tag" else 0)
        if text == "TAG":
            tf = font("ExtraBold", 34)
            tw = d.textlength("NEWS", font=tf)
            d.rounded_rectangle([x, y - 8, x + tw + 28, y + h + 8], 10, fill=(226, 27, 27, 255))
            d.text((x + 14, y - top), "NEWS", font=tf, fill=(255, 255, 255))
            d.text((x + tw + 50, y - top), e.get("outlet", ""), font=fnt, fill=(110, 110, 110))
        else:
            if kind == "counter":
                x = sh + (wpx - d.textlength(text, font=fnt)) / 2
            d.text((x, y - top), text, font=fnt, fill=colour)
        y += h + gap
    out = folder / f"{kind}_{n}.png"
    folder.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out


def circle_png(folder, color=(235, 30, 30)):
    """A hand-drawn-looking red ring (the meme 'look here' circle), transparent inside."""
    out = folder / "circle.png"
    if not out.is_file():
        from PIL import Image, ImageDraw
        folder.mkdir(parents=True, exist_ok=True)
        size, line = 600, 34
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([line, line + 30, size - line, size - line - 30], outline=(0, 0, 0, 160), width=line + 10)
        d.ellipse([line, line + 30, size - line, size - line - 30], outline=(*color, 255), width=line)
        img.save(out)
    return out


def fill_lower(cc, path, cid, info, band, subject_x=0.5):
    """Frame a muted clip so it fills the part of the frame under the clip's band (split screen)."""
    top = band["center_y"] + band["height"] / 2  # from the band's lower edge to the frame's bottom
    area_h, center = 0.5 - top, (top + 0.5) / 2
    fw = min(W, H * info["width"] / info["height"])
    fh = fw * info["height"] / info["width"]
    scale = max(area_h * H / fh, W / fw)
    crop = max(0.0, (1 - area_h * H / (fh * scale)) / 2)
    overhang = max(0.0, (scale * fw - W) / 2 / W)
    shift = max(-overhang, min(overhang, (0.5 - subject_x) * scale * fw / W))
    cc("clip_frame", path=path, clipId=cid, framing="fit")
    cc("clip_update", path=path, clipId=cid, patch={"muted": True, "crop": {"top": crop, "bottom": crop,
                                                                              "left": 0.0, "right": 0.0}})
    cc("clip_transform", path=path, clipId=cid, scale=scale, offsetX=shift, offsetY=center)


def add_gameplay(cc, path, folder, length, band, seed):
    """Split screen: muted gameplay fills the part of the frame under the clip's band, from a random file and start
    (the same for a rebuild of the same clip)."""
    import random
    files = sorted(folder.rglob("*.mp4")) or fm.fail(f"No gameplay .mp4 files in {folder}")
    rng = random.Random(seed)
    file = rng.choice(files)
    fm.say(f"  Gameplay: {file.name} (credit for the post description: gameplay-library/sources.md)")
    mid = import_media(cc, path, str(file))
    info = next(m for m in cc("timeline_read", path=path)["media"] if m["id"] == mid)
    lane = cc("track_add", path=path)["createdId"]
    pos, start = 0.0, rng.uniform(0, max(0.0, info["duration"] - length - 1))
    while pos < length - 0.05:  # loop the file when it is shorter than the edit
        keep = min(length - pos, info["duration"] - start)
        cid = cc("clip_add", path=path, mediaId=mid, trackId=lane, start=pos + 10_000)["createdId"]
        cc("clip_trim", path=path, clipId=cid, edge="start", delta=start)
        cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(info["duration"] - start - keep))
        cc("clips_move", path=path, moves=[{"clipId": cid, "start": pos, "trackId": lane}])
        fill_lower(cc, path, cid, info, band)
        pos, start = pos + keep, 0.0


def add_lower_shots(cc, path, clip, shots, length, band, folder):
    """Split screen (T7 screen share, T8 the other person): clean shots from the creator's own source video, end to
    end under the clip's band, muted, looped when they run out. Returns how many shots were used."""
    got = []
    for s in shots:
        f = broll(clip, s["source_time"], s["duration_s"], folder)
        if f:
            got.append((f, s.get("subject_x", 0.5)))
    if not got:
        return 0
    media = []
    for f, x in got:
        mid = import_media(cc, path, str(f))
        media.append((next(m for m in cc("timeline_read", path=path)["media"] if m["id"] == mid), x))
    lane = cc("track_add", path=path)["createdId"]
    pos, i = 0.0, 0
    while pos < length - 0.05:
        info, x = media[i % len(media)]
        keep = min(length - pos, info["duration"])
        cid = cc("clip_add", path=path, mediaId=info["id"], trackId=lane, start=pos)["createdId"]
        if info["duration"] > keep:
            cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(info["duration"] - keep))
        fill_lower(cc, path, cid, info, band, x)
        pos, i = pos + keep, i + 1
    return len(got)


def picture_band(band, plan):
    """Fit the picture between the requested frame edges."""
    if not band or (plan.get("band_top") is None and plan.get("band_bottom") is None):
        return band
    center = 0.5 + band["center_y"]
    top = float(plan.get("band_top", center - band["height"] / 2))
    bottom = float(plan.get("band_bottom", center + band["height"] / 2))
    if not 0 <= top < bottom <= 1:
        raise ValueError("Picture edges must be ordered fractions between 0 and 1")
    return dict(band, height=bottom - top, center_y=(top + bottom) / 2 - 0.5)


def build(cc, campaign, clip, plan, style, sounds, stamp):
    plan = {**(style.get("plan_defaults") or {}), **plan}  # the template's defaults (T15: Epiphany's look and moves)
    style = dict(style, band=picture_band(style.get("band"), plan))
    if plan.get("auto_look") and not plan.get("song_only"):  # a speaker shot with no grade of its own is brought into Epiphany's measured range
        plan["reframe"] = [r if r.get("adjust") else dict(r, adjust=auto_adjust(clip["path"], r, plan["auto_look"]))
                           for r in plan.get("reframe") or []]
    edits = edits_dir(campaign)
    edits.mkdir(parents=True, exist_ok=True)
    name = f"{stamp}_{re.sub(r'[^A-Za-z0-9_-]+', '_', clip['path'].stem)[:50]}"
    proj = edits / name
    moment_src = (clip["offset"] + plan["trim_start"], clip["offset"] + plan["trim_end"])
    clip, plan, replay_at, fast = retime(clip, plan, edits / "_retimed")
    if plan.get("montage"):  # a beat montage: the picture from the shots, the clip's own song under it
        fm.say(f"  Montage: {len(plan['montage']['shots'])} shots from {Path(plan['montage']['source']).name}")
        clip = montage_clip(clip, plan, style.get("band") or {"height": 0.56, "center_y": 0.0}, edits / "_montage")
    a = max(0.0, min(plan["trim_start"], clip["dur"] - 1))
    b = max(a + 1, min(plan["trim_end"], clip["dur"]))
    spans = keep_spans(clip["words"], a, b, pause_limit(plan, style["cut_pauses_over_s"]), plan.get("cut_out", []),
                       plan.get("keep_pauses", []))
    ff_len = 0.0
    ff = plan.get("flash_forward") or {}
    inside_ff = [w for w in clip["words"] if ff and ff.get("start", 0) - 0.05 <= w["s"] and w["e"] <= ff.get("end", 0) + 0.05]
    if inside_ff and 0.6 <= inside_ff[-1]["e"] - inside_ff[0]["s"] <= 3.0:  # the peak, shown first as a teaser
        ff_span = (inside_ff[0]["s"] - 0.05, min(inside_ff[-1]["e"] + 0.15, clip["dur"] - 1 / FPS))  # never past the file end (black frame)
        spans = [ff_span] + spans
        ff_len = ff_span[1] - ff_span[0]
    # Every cut on a whole frame of the edit and of the (30 fps) picture: a cut between frames renders a black frame.
    spans = [(round(s * FPS) / FPS, round(e * FPS) / FPS) for s, e in spans if round(e * FPS) > round(s * FPS)]
    ff_len = spans[0][1] - spans[0][0] if ff_len else 0.0
    length = sum(e - s for s, e in spans)
    events = event_times(plan, clip["words"], spans, length)
    notes = []

    cc("project_create", location=str(edits), name=name, video={"width": W, "height": H, "rateNum": FPS, "rateDen": 1})
    path = str(proj)
    tl = cc("timeline_read", path=path)["timeline"]
    video_lane = tl["tracks"][-1]["id"]
    media = import_media(cc, path, str(at_edit_fps(clip["path"], edits)))
    # The placed file's own length (the 30 fps copy can be longer than the source): trimming by the source length
    # leaves every cut off a whole frame, and Concat renders a black frame at such a join.
    media_dur = next(m["duration"] for m in cc("timeline_read", path=path)["media"] if m["id"] == media)

    # Lay each kept span as its own clip, end to end.
    pos = 0.0
    for s, e in spans:
        cid = cc("clip_add", path=path, mediaId=media, trackId=video_lane, start=pos + 10_000)["createdId"]
        cc("clip_trim", path=path, clipId=cid, edge="start", delta=s)
        cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(media_dur - e))
        cc("clips_move", path=path, moves=[{"clipId": cid, "start": pos, "trackId": video_lane}])
        pos += e - s

    # Split where a zoom starts or ends and where a transition goes.
    framing = style["framing"]
    zooms = [e for e in events if e["type"] in ("zoom_punch", "zoom_smooth")]
    if framing == "band" and not style.get("bars_overlay"):  # a slow push inside a fixed band without overlay bars would show its edges: punch instead
        for e in zooms:
            e["type"] = "zoom_punch"
    on_frame = lambda t: round(round(t * FPS) / FPS, 4)  # cuts between frames render a black frame
    # Picture-only looks (fx events, the fast-forward VHS) and reframed parts (plan reframe, clip-file times): their
    # own pieces, so the look sits in the picture's effect chain and never touches the hook or captions.
    looks = [(e["t"], e["t"] + max(0.2, e["dur"] if e["content"] == "concat.exposure" else min(1.5, e["dur"])), e["content"])
             for e in events
             if e["type"] == "fx" and e.get("content") in FX_OK]
    for a_, b_, sp in fast:
        t_a, t_b = to_timeline(a_ + 0.01, spans), to_timeline(b_ - 0.01, spans)
        if t_a is not None and t_b is not None and t_b - t_a >= 0.3:
            looks.append((t_a, t_b, "concat.vhs"))
    reframes = []
    for r in plan.get("reframe") or []:
        inside = [x for x in (to_timeline(t, spans) for t in (r["start"], r["end"])) if x is not None]
        ts = [to_timeline(t, spans) for t in (r["start"], r["end"])]
        a_ = ts[0] if ts[0] is not None else min((sa for sa in (to_timeline(sp_[0] + 1e-3, spans) for sp_ in spans
                                                                 if sp_[0] >= r["start"]) if sa is not None), default=None)
        ends = [to_timeline(sp_[1] - 1e-3, spans) for sp_ in spans if sp_[1] <= r["end"] + 1e-6]  # its end was cut: its last kept moment
        b_ = ts[1] if ts[1] is not None else (max(ends) if ends else length)
        if a_ is not None and b_ > a_:
            reframes.append((a_, b_, r))
    reframe_splits = {on_frame(t) for a_, b_, _ in reframes for t in (a_, b_)}
    splits = sorted({on_frame(t) for e in zooms for t in (e["t"], e["t"] + e["dur"])} |
                    {on_frame(e["t"]) for e in events if e["type"] == "transition"} |
                    {on_frame(t) for a_, b_, _ in looks for t in (a_, b_)} | reframe_splits)
    for t in splits:
        pad = 1 / FPS if t in reframe_splits else 0.2
        for c in cc("timeline_read", path=path)["timeline"]["clips"]:
            if c["track"] == video_lane and c["start"] + pad < t < c["start"] + c["duration"] - pad:
                cc("clips_split", path=path, clipIds=[c["id"]], time=t)

    # Framing and zoom per piece.
    if framing == "fit_blur":  # plan background "black": the blurred copy turns white when a light shirt fills the shot
        cc("timeline_background", path=path, timelineId=tl["id"],
           background={"kind": "none"} if plan.get("background") == "black" else {"kind": "blur", "amount": 0.8})
    state = cc("timeline_read", path=path)
    item = next(m for m in state["media"] if m["id"] == media)
    band = style.get("band") or {"height": 0.56, "center_y": 0.0}

    def place(clip_id, width, height, zoom=1.0, smooth=None, subject_x=plan["subject_x"], extra=(), refr=None, adjust=None,
              push=False, return_smooth=False):
        """Frame a picture of width x height like the reference (band or full screen), punched in by `zoom`; `extra`
        = picture-only effect ids for this piece; `refr` = a plan reframe {crop_bottom, scale, offset_y}."""
        cc("clip_frame", path=path, clipId=clip_id, framing="fill" if framing == "fill" else "fit")
        fw = min(W, H * width / height)  # picture size at scale 1 ("fit")
        fh = fw * height / width
        base = (max(1.0, band["height"] * H / fh) if framing == "band" else 1.0 if framing == "fit_blur"
                else max(W / fw, H / fh))
        scale = base * zoom * (refr.get("scale", 1.0) if refr else 1.0)
        if refr and refr.get("subject_x") is not None:  # this part frames on its own subject (e.g. the one talking)
            subject_x = refr["subject_x"]
        overhang = max(0.0, (scale * fw - W) / 2 / W)
        shift = max(-overhang, min(overhang, (0.5 - subject_x) * scale * fw / W))
        oy = refr.get("offset_y", 0.0) if refr else 0.0
        full = framing == "band" and "picture_y" in band  # a 9:16 source fills the frame: offset_y simply moves it
        tight = framing == "band" and refr and (refr.get("scale", 1.0) > 1 or oy) and not full
        if tight:
            # a reframe tighter than the band (or moved up/down) stays inside the band: crop what spills over; Concat
            # shows the kept part centred on the clip, so an uneven crop moves the picture (offset_y) inside the band
            k = scale / base  # picture height in band heights
            ct = max(0.0, (k / 2 - 0.5 - oy * H / (band["height"] * H)) / k)
            cb = max(0.0, (k / 2 - 0.5 + oy * H / (band["height"] * H)) / k)
            cc("clip_update", path=path, clipId=clip_id, patch={"crop": {"top": ct, "bottom": max(cb, refr.get("crop_bottom", 0.0)),
                                                                         "left": 0.0, "right": 0.0}})
        elif framing == "band" and zoom > 1 and not full:  # punch in without spilling over the black band
            c = (1 - 1 / zoom) / 2
            cc("clip_update", path=path, clipId=clip_id, patch={"crop": {"top": c, "bottom": c, "left": 0.0, "right": 0.0}})
        if refr and refr.get("crop_bottom") and not tight:  # hides the footage's own burned-in captions
            cc("clip_update", path=path, clipId=clip_id, patch={"crop": {"top": 0.0, "bottom": refr["crop_bottom"],
                                                                         "left": 0.0, "right": 0.0}})
        cc("clip_transform", path=path, clipId=clip_id, scale=scale, offsetX=shift,  # a tight reframe moves its picture by the crop
           offsetY=(band.get("picture_y", band["center_y"]) if framing == "band" else 0.0) + (oy if not tight else 0.0))  # picture_y: a
        # 9:16 source keeps its own place (the film's burned-in subtitles stay put) and the top bar simply covers its top
        look = [dict(x, params=dict(x["params"], colour=plan["vivid_colour"], punch=min(x["params"]["punch"], plan["vivid_colour"]))) if x["id"] == "concat.vivid" else x for x in LOOK]             if plan.get("vivid_colour") is not None else LOOK  # the plan can calm the colour boost (skin tones)
        amt = refr.get("sharpen") if refr and refr.get("sharpen") is not None else plan.get("sharpen")
        if amt is not None:  # the plan (or one reframed shot) can sharpen more or less (Epiphany's picture is crisper);
            amt = float(amt)                   # over Concat's max of 3 = one more sharpen pass on top
            passes = [{"id": "concat.sharpen", "params": {"amount": min(3.0, amt - 3.0 * k)}} for k in range(int((amt - 1e-6) // 3) + 1)]
            look = [y for x in look for y in (passes if x["id"] == "concat.sharpen" else [x])]
        fx_first = [{"id": x, "params": FX_OK[x]} for x in extra if x == "concat.zoom-blur"]  # blur before the look: a
        # sharpened, colour-boosted blur lights up (a soft flash); blurring first keeps the light as it was
        adjust = adjust or (refr.get("adjust") if refr else None)  # this shot's own grade (brightness, saturation,
        grade = [{"id": "concat.adjust", "params": {k: float(v) for k, v in adjust.items()}}] if adjust else []  # contrast, warmth)
        if plan.get("vignette") is not None:  # the plan can set the vignette (0 = none: no-darkening look)
            look = [dict(x, params={"strength": float(plan["vignette"])}) if x["id"] == "concat.vignette" else x
                    for x in look if x["id"] != "concat.vignette" or plan["vignette"]]
        if plan.get("song_only"):  # a music video: its own colours, light sharpen only (no colour boost, no vignette)
            look = [x for x in look if x["id"] == "concat.sharpen"]
        chain = fx_first + (look if style.get("look", True) else [x for x in look if x["id"] == "concat.sharpen"]) + grade + [{"id": x, "params": FX_OK[x]} for x in extra
                                                                               if x != "concat.zoom-blur"]
        if chain:  # the benchmark clipper look (more colour, crisper, light vignette) + this piece's own looks
            cc("clip_update", path=path, clipId=clip_id, patch={"videoEffects": chain})
        if smooth and push:  # the slow push-in ends at the upscale cap (a tight crop pushes less, never past it)
            smooth = max(1.0, min(smooth, MAX_UPSCALE / max(1e-6, scale * fw / width)))
        if smooth and smooth > 1.0005:
            cc("keyframe_set", path=path, clipId=clip_id, property="scale", at=0, value=scale)
            if not push and return_smooth:
                cc("keyframe_set", path=path, clipId=clip_id, property="scale", at=0.45, value=scale * smooth,
                   ease=[0.4, 0.0, 0.6, 1.0])
                cc("keyframe_set", path=path, clipId=clip_id, property="scale", at=1, value=scale,
                   ease=[0.4, 0.0, 0.6, 1.0])
            else:
                cc("keyframe_set", path=path, clipId=clip_id, property="scale", at=1, value=scale * smooth,
                   ease=[0.4, 0.0, 0.6, 1.0])

    for c in sorted((c for c in state["timeline"]["clips"] if c["track"] == video_lane), key=lambda c: c["start"]):
        z = next((e for e in reversed(zooms) if e["t"] - 0.05 <= c["start"] < e["t"] + e["dur"] - 0.05), None)
        mid_t = c["start"] + c["duration"] / 2
        extra = [x for a_, b_, x in looks if a_ <= mid_t < b_]
        refr = next((r for a_, b_, r in reframes if a_ <= mid_t < b_), None)
        if z and z["type"] == "zoom_smooth":
            at_end = (c["start"] + c["duration"]) >= length - 0.15
            place(c["id"], item["width"], item["height"], smooth=zoom_factor(z, 1.1), extra=extra, refr=refr,
                  return_smooth=not at_end)
        elif not z and plan.get("speaker_push") and style.get("bars_overlay") and not (refr or {}).get("no_push"):  # a slow push on the speaker (the bars
            place(c["id"], item["width"], item["height"], smooth=float(plan["speaker_push"]), extra=extra, refr=refr,  # hide the spill)
                  push=True)
        else:
            place(c["id"], item["width"], item["height"], zoom=zoom_factor(z, style.get("punch_scale", 1.25)) if z else 1.0,
                  extra=extra, refr=refr)
        tr = next((e for e in events if e["type"] == "transition" and abs(e["t"] - c["start"]) < 0.05), None)
        if tr and c["start"] > 0.1:
            tid = tr["content"] if tr["content"] in TRANSITIONS else TRANSITIONS[0]
            cc("clip_update", path=path, clipId=c["id"], patch={"transitionIn": {"id": tid, "duration": min(0.5, tr["dur"])}})

    # Cut-aways from the creator's own source video, framed like the main picture, sound muted.
    over_lane = None
    for e in (e for e in events if e["type"] == "cutaway_video"):
        if e.get("file"):  # a B-roll file the campaign allows (e.g. moody stock over a splice)
            f = Path(e["file"]) if Path(e["file"]).is_file() else None
            if f and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                f = still_clip(f, e["dur"], proj / "broll",
                               W / (band["height"] * H) if framing == "band" else W / H, float(e.get("subject_x", 0.5)))
        else:
            f = broll(clip, e["source_time"], e["dur"], proj / "broll") if e.get("source_time", -1) >= 0 else None
        if not f:
            notes.append(f"cut-away at {e['t']:.1f}s left out (no source footage)")
            continue
        over_lane = over_lane or cc("track_add", path=path)["createdId"]
        mid = import_media(cc, path, str(f))
        info = next(m for m in cc("timeline_read", path=path)["media"] if m["id"] == mid)
        later = [o["t"] for o in events if o["type"] == "cutaway_video" and o["t"] > e["t"] + 0.05]
        dur = min(e["dur"], info["duration"], *([on_frame(min(later)) - on_frame(e["t"])] if later else []))  # never onto the next
        e["dur"] = dur
        # punches: seconds into the cut-away where it steps in once more (quick punches on one picture); each step
        # is its own piece, so the band crop holds at every zoom. fx: a picture effect on its first 0.2 s (e.g.
        # concat.zoom-blur: the quick blur into the b-roll, kept inside the band, unlike a transition)
        punches = sorted(p for p in e.get("punches") or [] if 0.25 < p < dur - 0.1)
        fx_in = e.get("fx") if e.get("fx") in FX_OK else None
        fx_out = e.get("fx_out") if e.get("fx_out") in FX_OK and dur > 0.6 else None  # e.g. the blur back to the speaker
        shakes = [x for x in e.get("shake") or [] if 0 < x < dur - 0.12]  # a 3-frame picture shake (an on-screen hit)
        fx_s = float(e.get("fx_s") or 0.2)  # how long the blur lasts (the reference's own frames, e.g. 4 / 30)
        edges = sorted({0.0, dur, *punches, *([fx_s] if fx_in else []), *([round(dur - fx_s, 3)] if fx_out else []),
                        *shakes, *[x + 3 / FPS for x in shakes]})
        for a_, b_ in zip(edges, edges[1:]):
            a_, b_ = on_frame(a_), on_frame(b_)
            cid = cc("clip_add", path=path, mediaId=mid, trackId=over_lane, start=on_frame(e["t"]) + a_)["createdId"]
            if a_:
                cc("clip_trim", path=path, clipId=cid, edge="start", delta=a_)
            if info["duration"] > b_:
                cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(info["duration"] - b_))
            if a_:  # trimming the start moved it along the timeline: back to its place
                cc("clips_move", path=path, moves=[{"clipId": cid, "start": on_frame(e["t"]) + a_, "trackId": over_lane}])
            cc("clip_update", path=path, clipId=cid, patch={"muted": True})
            steps = sum(p <= a_ + 1e-3 for p in punches)
            place(cid, info["width"], info["height"], zoom=float(e.get("punch_scale") or 1.08) ** steps,
                  subject_x=e.get("subject_x", 0.5), adjust=e.get("adjust"),
                  extra=[fx_in] if fx_in and a_ < fx_s - 1e-3 else [fx_out] if fx_out and a_ >= on_frame(dur - fx_s) - 1e-3 else ())
            if any(abs(a_ - on_frame(x)) < 1e-3 for x in shakes):  # picture only: the hook and captions never move
                cl = next(c_ for c_ in cc("timeline_read", path=path)["timeline"]["clips"] if c_["id"] == cid)
                bx, by = cl.get("offsetX", 0.0), cl.get("offsetY", 0.0)
                for at, dx, dy in ((0.0, 0.012, -0.006), (0.34, -0.010, 0.005), (0.67, 0.006, -0.003), (1.0, 0.0, 0.0)):
                    cc("keyframe_set", path=path, clipId=cid, property="offsetX", at=at, value=bx + dx)
                    cc("keyframe_set", path=path, clipId=cid, property="offsetY", at=at, value=by + dy)

    if style.get("broll_check"):
        for line in broll_check(events, length, style["broll_check"]):
            fm.say(f"  B-ROLL CHECK: {line}")
    if framing == "band" and style.get("bars_overlay"):  # black bars over the picture lanes, under every text and
        bars_lane = cc("track_add", path=path)["createdId"]  # sticker: a push, punch or shake never shows past the band
        bid = import_media(cc, path, str(bars_png(proj, band)))
        t_ = 0.0
        while t_ < length - 1e-3:
            cid = cc("clip_add", path=path, mediaId=bid, trackId=bars_lane, start=t_)["createdId"]
            piece = min(5.0, length - t_)
            if piece < 5.0:
                cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(5.0 - piece))
            cc("clip_transform", path=path, clipId=cid, scale=1.0, offsetX=0.0, offsetY=0.0)
            t_ += piece
    logo = plan.get("logo_badge") or {}
    if logo.get("file") and Path(logo["file"]).is_file():  # a campaign's corner logo, the whole clip (e.g. Patricia top-left)
        logo_lane = cc("track_add", path=path)["createdId"]
        lid = import_media(cc, path, str(logo_png(proj, logo)))
        t_ = 0.0
        while t_ < length - 1e-3:
            cid = cc("clip_add", path=path, mediaId=lid, trackId=logo_lane, start=t_)["createdId"]
            piece = min(5.0, length - t_)
            if piece < 5.0:
                cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(5.0 - piece))
            cc("clip_transform", path=path, clipId=cid, scale=1.0, offsetX=0.0, offsetY=0.0)
            t_ += piece
    elif logo:
        notes.append(f"logo badge left out (no file: {logo.get('file')})")
    if style.get("gameplay"):
        add_gameplay(cc, path, Path(__file__).parent / style["gameplay"], length, band, clip["path"].name)
    if style.get("lower"):
        used = add_lower_shots(cc, path, clip, plan.get("lower_shots") or [], length, band, proj / "lower")
        used or fm.fail(f"No {style['lower']} footage could be cut from the source video for the bottom half")
        fm.say(f"  Bottom half: {used} {style['lower']} shot(s) from the source video")

    # Caption words: the clip's own transcript (already corrected and aligned on the voice), placed on the edit's
    # timeline: every word heard whole in the edit (inside a kept piece); a word a cut runs through is not heard
    # whole and is left out. Times only move forward, so a word never starts before the one before it.
    key = lambda text: re.sub(r"[^a-z0-9']", "", text.lower())

    def heard(w, a, b):  # the share of the word inside the kept piece [a, b]
        return max(0.0, min(w["e"], b) - max(w["s"], a)) / max(w["e"] - w["s"], 0.01)

    def kept(w):  # most of the word is heard in the edit
        return w["w"] and any(heard(w, a, b) > 0.5 for a, b in spans)
    import numpy as np
    src_pcm = pcm16k(clip["path"])
    voice_tl = np.concatenate([src_pcm[int(a * 16000):int(b * 16000)] for a, b in spans]).astype(np.float32)
    onsets = ra.voice_starts(voice_tl)
    # Second opinion on each word's start: Whisper's own times on the edit's clean voice track.
    whisper_tl = [(key(h["w"]), h["s"]) for h in ra.transcribe_audio(voice_tl, align=False)]
    to_onset = lambda t: min((abs(t - o) for o in onsets), default=9.0)
    cap_words, last, last_end = [], 0.0, 0.0
    for w in (w for w in clip["words"] if kept(w)):
        a, b = max(spans, key=lambda sp: heard(w, *sp))
        inside = lambda t: to_timeline(min(max(t, a), b - 1e-3), spans)  # its kept piece holds it (edges allowed)
        # The aligner marks a word where its sound is clearest, about 0.08 s after it starts: start it that much
        # earlier. Whisper on the edit's own voice track is a second opinion: close = the middle of the two; far
        # apart = the one on a real voice start. A soft first sound ("s", "f") can start before both.
        t0 = inside(w["s"]) - 0.08
        near = [s for k, s in whisper_tl if k == key(w["w"]) and abs(s - t0) < 0.8 and s >= last]  # never the same word said earlier
        if near:
            s2 = min(near, key=lambda s: abs(s - t0))
            t0 = (t0 + s2) / 2 if abs(s2 - t0) <= 0.25 else min((t0, s2), key=to_onset)
        early = [o for o in onsets if t0 - 0.3 <= o < t0 and o >= last_end - 0.02]
        t0 = max(early[0] if early else t0, last, 0.0)
        if plan.get("caption_on_word"):  # T15: exact aligned word start (never early/advanced)
            t0 = max(inside(w["s"]), last, 0.0)
        t1 = max(inside(w["e"]), t0 + 0.05)
        last_end = t1
        cap_words.append(dict(w, s=t0, e=t1, t0=t0, t1=t1, piece=spans.index((a, b)), src=w["s"]))
        last = t0
    if ff_len:  # the teaser's own captions, before the story starts: the same corrected times as in the story
        delta = to_timeline(spans[0][0], spans)  # where the teaser's first moment sits in the story
        timed = {c["src"]: c for c in cap_words}
        teaser = []
        for w in inside_ff:
            c = timed.get(w["s"])
            t0 = (c["t0"] - delta) if c else (w["s"] - spans[0][0] - 0.08)
            t1 = (c["t1"] - delta) if c else (w["e"] - spans[0][0])
            t0 = max(0.0, t0, teaser[-1]["t0"] if teaser else 0.0)
            teaser.append(dict(w, s=t0, e=min(ff_len, t1), t0=t0, t1=min(ff_len, max(t1, t0 + 0.05)), piece=-1))
        cap_words = teaser + [w for w in cap_words if w["t0"] >= ff_len - 0.01]

    # Hook, captions with highlighted key words.
    hook, cap = dict(style["hook"]), dict(style["caption"])
    if plan.get("hook_y") is not None:  # the plan's own hook height (phone safe zone: below the top ~10%)
        hook["position_y"] = plan["hook_y"]
    if plan.get("hook_size"):  # the plan's own hook size (frame-height fraction)
        hook["size"] = plan["hook_size"]
    if plan.get("caption_y") is not None:  # the plan's own caption height (e.g. on the picture's lower part)
        cap["position_y"] = plan["caption_y"]
    if plan.get("hook_size"):  # the plan's own hook size (frame-height fraction)
        hook["size"] = plan["hook_size"]
    if plan.get("caption_size"):  # the plan's own caption size (frame-height fraction)
        cap["size"] = plan["caption_size"]
    after =bool(cap.get("emoji_after"))  # text style: emojis sit right after their word, measured from Concat's drawing
    meas = ea.Measurer(cc, proj / "measure") if after else None
    hook_emoji_y = hook["position_y"] + 0.085
    if framing == "band" and not style.get("measured_text") and not after:  # no OCR: hook in the top bar, captions in the band
        top, bottom = band["center_y"] - band["height"] / 2, band["center_y"] + band["height"] / 2
        hook["size"] = min(hook["size"], 0.026)
        hook["position_y"] = top - 0.045
        hook_emoji_y = hook["position_y"] - 0.075
        cap["position_y"] = max(band["center_y"] - 0.05, min(cap["position_y"], bottom - 0.08))
    elif style.get("measured_text"):
        hook_emoji_y = hook["position_y"] - hook["size"] * 2.2
    hook_s = min(length, max(1.0, hook["duration_s"]))
    hook_text = EMOJI_RE.sub("", plan["hook_text"]).strip()
    hook_emojis = EMOJI_RE.findall(plan["hook_text"])[:2]
    emoji_lane = cc("track_add", path=path)["createdId"]

    def sticker_for(style_, y, runs, emoji):
        """The emoji a gap after the title's last letter, as tall as the letters and outlined like them, and how far
        the title moves left so the words and the emoji together sit centred: (png, scale, x, y, shift)."""
        emoji = emoji.split("\u200d")[0].replace("\ufe0f", "")  # one plain emoji: joined ones draw in pieces
        box = meas.last_line(style_, y, runs)
        tall = (box[3] - box[2]) * 1.5 * H
        png = ea.sticker(emoji, style_["strokeColor"], round(style_["strokeWidth"] * H * 160 / tall), proj)
        scale, x, ey = ea.place(box, png, W, H)
        shift = (x + scale / 2 - box[1]) / 2  # half the room the emoji takes on the right
        return png, scale, x - shift, ey, shift

    def add_sticker(png, scale, x, y, start, dur, pop=False, snap_s=None):
        mid = import_media(cc, path, str(png))
        lane = cc("track_add", path=path)["createdId"]  # its own lane: a shared one shifts clips that overlap
        cid = cc("clip_add", path=path, mediaId=mid, trackId=lane, start=start)["createdId"]
        cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(5 - dur))
        cc("clip_transform", path=path, clipId=cid, scale=scale, offsetX=x, offsetY=y)
        if pop:
            pop_in(cc, path, cid, dur, end=scale, snap_s=snap_s)

    if after:  # text style: every hook line its own centred title; the last one and its emoji centred together
        def hook_split():
            if " / " in hook_text:  # the hook's own line break
                return [p.strip() for p in hook_text.split(" / ")]
            out, cur = [], []
            for w in hook_text.split():
                width = meas.one_line_width(text_style(hook, " ".join(cur + [w])))
                if cur and (width is None or width > 0.86):
                    out.append(" ".join(cur))
                    cur = []
                cur.append(w)
            if out and len(cur) == 1 and len(cur[0]) <= 3 and " " in out[-1]:  # no lone "VI" on the last line
                first, moved = out[-1].rsplit(" ", 1)
                out[-1], cur = first, [moved] + cur
            return out + [" ".join(cur)]
        for _ in range(10):  # at most 2 lines, and the last line with its emoji inside the frame: smaller until so
            hook_parts = hook_split()
            emoji_line = min(plan.get("hook_emoji_line", -1) % len(hook_parts), len(hook_parts) - 1)  # plan can put the emoji on line 1
            room = 1.3 * hook["size"] * H / W if hook_emojis else 0.0  # the emoji takes about 1.3 x the font size
            widest = max((meas.one_line_width(text_style(hook, p)) or 1.0) + (room if k == emoji_line else 0.0)
                         for k, p in enumerate(hook_parts))
            if len(hook_parts) <= plan.get("hook_max_lines", 2) and widest <= plan.get("hook_max_w", 0.9):  # plan can keep it off the right-edge buttons
                break
            hook["size"] *= 0.9
        pitch = hook["size"] * plan.get("hook_line_height", hook.get("line_height", 1.2))  # plan can open up a tight 2-line hook
        for k, part in enumerate(hook_parts):
            y = hook["position_y"] + (k - (len(hook_parts) - 1) / 2) * pitch
            hs = text_style(hook, part)
            runs = word_runs(part, plan["hook_highlight_words"][:1], {"color": hook["highlight_color"]})  # one coloured word
            if hook.get("accent2"):  # a style with a second hook colour (Epiphany: the name blue, the key word red)
                runs += word_runs(part, plan.get("hook_highlight_words2") or [], {"color": hook["accent2"]})
            cid = cc("title_add", path=path, start=0, duration=hook_s, above=True, offsetY=y, style=hs)["createdId"]
            for a, b, patch in runs:
                cc("title_style_words", path=path, clipId=cid, start=a, end=b, patch=patch)
            if k == emoji_line and hook_emojis:
                png, scale, x, ey, shift = sticker_for(hs, y, runs, hook_emojis[0])
                cc("clip_transform", path=path, clipId=cid, offsetX=-shift)
                add_sticker(png, scale, x, ey, 0, hook_s)
        hook_emojis = []
        tag = re.sub(r"[,.;:]+(?=\s|$)", "", EMOJI_RE.sub("", plan.get("context_tag") or "")).strip()
        if tag and style.get("context_tag"):  # only when the owner asks: small, under the hook, as the story starts
            look = {**hook, "size": hook["size"] * 0.62}
            for _ in range(8):
                width = meas.one_line_width(text_style(look, tag))
                if width is not None and width <= 0.84:
                    break
                look["size"] *= 0.9
            y = hook["position_y"] + (len(hook_parts) - 1) / 2 * pitch + pitch * 0.55 + look["size"] * 0.9
            cc("title_add", path=path, start=ff_len, duration=min(2.2, max(0.5, length - ff_len)), above=True,
               offsetY=y, style=text_style(look, tag))
    else:
        hook_id = cc("title_add", path=path, start=0, duration=hook_s, above=True,
                     offsetY=hook["position_y"], style=text_style(hook, hook_text))["createdId"]
        for a, b, patch in word_runs(hook_text, plan["hook_highlight_words"], {"color": hook["highlight_color"]}):
            cc("title_style_words", path=path, clipId=hook_id, start=a, end=b, patch=patch)

    if cap.get("off") and not plan.get("captions_on"):  # (plan captions_on = our own subtitles over a cropped-clean picture)
        # the footage already carries its own burned-in captions: ours would make two at once
        cap_words = []
    # Parts of the footage with their own burned-in captions (plan captions_off, clip-file times): none of ours there.
    off = plan.get("captions_off") or []
    cap_words = [w for w in cap_words if not any(r["start"] <= w["src"] < r["end"] for r in off)]
    if cap.get("no_emojis"):  # benchmark Shorts: emojis only at the hook's end, never on caption words
        events = [e for e in events if e["type"] != "emoji_popup"]
    word_emojis, line_breaks = {}, set()  # source start of a word -> its emoji event (the emoji ends that word's line)
    if after:
        for e in (e for e in events if e["type"] == "emoji_popup" and e["content"].strip() and cap_words):
            want = key(e.get("sync_word") or "")  # its own word first, else the nearest one
            near = lambda k: abs(cap_words[k]["s"] - e["t"])
            same = [k for k, w in enumerate(cap_words) if want and key(w["w"]) == want and near(k) < 1.5]
            k = min(same or range(len(cap_words)), key=near)
            word_emojis[cap_words[k]["s"]] = e
    cycle = [c for c in cap["word_colors"] if re.fullmatch(r"#[0-9a-fA-F]{6}", c)] or [cap["color"]]
    last_end = None  # where the previous caption ended
    active = {"color": cap.get("active_color")} | ({"fontScale": cap["active_scale"]} if cap.get("active_scale") else {})
    def one_line(ws, ends_on_emoji):  # text style: one line, checked on Concat's own drawing, with room for its emoji
        text = re.sub(r"[,.;:]+(?=\s|$)", "", " ".join(ws))
        st = text_style(cap, text)
        width = meas.one_line_width(st)
        if width is not None and ends_on_emoji:  # its emoji: a gap and an emoji as tall as the letters (ea.place)
            width += (1.5 + ea.GAP) * meas.cap_height(st) / meas.h * H / W
        return width is not None and width <= 0.84
    for i, line in enumerate(caption_lines(cap_words, spans, max(1, min(6, int(plan.get("words_per_caption") or cap["words_per_caption"]))), length - 0.04,
                                           breaks=set(word_emojis) | line_breaks, fits=one_line if after else None,
                                           solo_s=plan.get("caption_solo_s"), exact=bool(plan.get("caption_on_word")))):
        line["text"] = re.sub(r"[,.;:]+(?=\s|$)", "", EMOJI_RE.sub("", line["text"])).strip()  # captions carry no commas
        look = {**cap, "color": cycle[i % len(cycle)]}
        if after:  # one line always: a word too long for the frame gets a smaller font for this caption only
            for _ in range(8):
                width = meas.one_line_width(text_style(look, line["text"]))
                if width is not None and width <= 0.84:  # with a margin each side, never touching the edge
                    break
                look["size"] *= 0.9
        words_in = line["text"].split(" ")
        pieces = [(line["start"], line["end"], None)]
        if cap.get("active_color") and len(words_in) == len(line["starts"]):  # karaoke: the spoken word lights up
            # The word being said is coloured from the moment it starts; in a pause the last word said stays
            # coloured until the next one starts (as clippers do). Every piece stays inside its caption's own time
            # and times only move forward, so two captions never show at once and the colour never jumps back.
            lo, hi = line["start"], line["end"]
            ts = []
            for t in line["starts"]:
                ts.append(min(hi, max(lo, t, ts[-1] if ts else lo)))
            ts[0] = lo
            pieces = [(ts[j], ts[j + 1] if j + 1 < len(ts) else hi, j) for j in range(len(ts))]
            pieces = [(a, b, j) for a, b, j in pieces if b - a > 0.02]
        # Whole frames, so a piece ends on the frame the next begins: off-grid edges leave a blank frame (a blink).
        snapped, prev = [], None
        for a, b, j in pieces:  # each piece starts where the last ended; one too short for a frame is skipped
            a, b = (on_frame(a) if prev is None else prev), on_frame(b)
            if prev is None and last_end is not None and 0 < a - last_end <= 2 / FPS + 1e-6:
                a = last_end  # a gap of a frame or two between captions reads as a blink: close it
            if b > a:
                snapped.append((a, b, j))
            prev = max(a, b)
        pieces = snapped
        if not pieces:
            continue
        last_end = pieces[-1][1]
        # Spoken-word colour: that one word is the only one coloured; else key words wear the highlight colour.
        base_runs = [] if len(cycle) > 1 or cap.get("active_color") else word_runs(
            line["text"], plan["highlight_words"], {"color": cap["highlight_color"]})
        cs = text_style(look, line["text"])
        e = word_emojis.get(line.get("last_s"))
        shift = 0.0
        if e:  # the emoji shows with its line, and the words and the emoji together sit centred
            png, scale, x, ey, shift = sticker_for(cs, cap["position_y"], base_runs, e["content"].strip()[:4])
            add_sticker(png, scale, x, ey, pieces[0][0], pieces[-1][1] - pieces[0][0], pop=True)
        for a, b, j in pieces:
            cid = cc("title_add", path=path, start=a, duration=b - a, above=True, offsetY=cap["position_y"], style=cs)["createdId"]
            if shift:
                cc("clip_transform", path=path, clipId=cid, offsetX=-shift)
            runs = list(base_runs)
            if j is not None:
                at = sum(len(w) + 1 for w in words_in[:j])
                runs.append((at, at + len(words_in[j]), active))
            for r0, r1, patch in runs:
                cc("title_style_words", path=path, clipId=cid, start=r0, end=r1, patch=patch)
            if cap.get("pop") and j in (None, 0):  # a style's light bounce as each caption comes in
                pop_in(cc, path, cid, b - a, small=True, curve=plan.get("caption_pop_curve"))

    # Emoji and text pop-ups (titles draw emoji in one colour, so emojis are pictures).
    lines, line_w = hook_lines(hook_text, hook)
    for k, emoji in enumerate(hook_emojis):
        mid = import_media(cc, path, str(emoji_png(emoji, proj)))
        cid = cc("clip_add", path=path, mediaId=mid, trackId=emoji_lane, start=0)["createdId"]
        cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(5 - hook_s))
        em = hook["size"] * 1.3 * H / W  # emoji width as a frame-width fraction
        x = line_w / 2 + em * (0.75 + k * 1.1)
        y = hook["position_y"] + (lines - 1) / 2 * hook["size"] * 1.25
        if x + em / 2 > 0.48:  # no room at the line's end: sit above the hook instead
            x, y = (k - (len(hook_emojis) - 1) / 2) * 0.12, hook_emoji_y
        cc("clip_transform", path=path, clipId=cid, scale=em, offsetX=x, offsetY=y)
    pop_lane = None
    lo_y, hi_y = (band["center_y"] - band["height"] / 2 + 0.04, band["center_y"] + band["height"] / 2 - 0.04) \
        if framing == "band" else (-0.38, 0.38)
    hook_bottom = hook["position_y"] + 0.1  # pop-ups never sit on the hook
    for n, e in enumerate(e for e in events if e["type"] == "label"):  # who someone is, over the picture
        png = Path(e["file"]) if e.get("file") else label_png(proj, e["content"], n, e.get("label_look"))  # or a ready PNG
        add_sticker(png, label_scale(png, e), e.get("screen_x", 0.0), e.get("screen_y", 0.05), e["t"],
                    min(e["dur"], float(e.get("max_s") or 4.0)), pop=e.get("pop", True))  # a song credit can stay all clip
    for n, e in enumerate(e for e in events if e["type"] == "photo_card"):  # the famous person's photo, popped in
        if not Path(e.get("file") or "").is_file():
            notes.append(f"photo card at {e['t']:.1f}s left out (no image file)")
            continue
        png = card_png(proj, e["file"], e.get("color") or "#e01b1b", n, e.get("border"))
        add_sticker(png, float(e.get("size") or 0.55), e.get("screen_x", 0.0), e.get("screen_y", 0.24), e["t"],
                    min(e["dur"], 3.0), pop=True, snap_s=e.get("pop_s"))
    for n, e in enumerate(e for e in events if e["type"] in ("news_card", "name_tag")):  # a headline card / a name tag
        add_sticker(info_card_png(proj, e, n), float(e.get("size") or 0.76), e.get("screen_x", 0.0), e.get("screen_y", -0.12),
                    e["t"], min(e["dur"], 4.0), pop=True, snap_s=e.get("pop_s") or 0.1)
    for n, e in enumerate(e for e in events if e["type"] == "counter"):  # a real figure counting to its value
        a0, a1 = float(e["from"]), float(e["to"])
        count_s = float(e.get("count_s") or 0.6)
        steps = max(1, min(int(e.get("steps") or 12), int(count_s * FPS)))  # one number per frame at most: no blank frame
        at = [round((e["t"] + count_s * k / steps) * FPS) / FPS for k in range(steps + 1)]
        for k in range(steps + 1):
            v = a0 + (a1 - a0) * (k / steps) ** 0.6
            card = dict(e, value=f"{e.get('prefix', '')}{v:.{int(e.get('decimals', 1))}f}{e.get('suffix', '')}")
            add_sticker(info_card_png(proj, card, f"{n}_{k}"), float(e.get("size") or 0.6), e.get("screen_x", 0.0),
                        e.get("screen_y", -0.12), at[k],
                        (at[k + 1] - at[k]) if k < steps else max(0.2, e["t"] + e["dur"] - at[k]), pop=(k == 0), snap_s=0.1)
    for e in (e for e in events if e["type"] == "circle"):  # the meme 'look here' ring, popped in on its beat
        size = float(e.get("size") or 0) or 0.3  # ring width as a frame-width fraction
        x = max(-0.5 + size / 2, min(0.5 - size / 2, e.get("screen_x", 0.0)))
        y = max(lo_y + size * W / H / 2, min(hi_y - size * W / H / 2, e.get("screen_y", 0.0)))
        add_sticker(circle_png(proj), size, x, y, e["t"], min(e["dur"], 2.5), pop=True)
    for e in (e for e in events if e["type"] in ("emoji_popup", "text_popup")):
        x = max(-0.38, min(0.38, e.get("screen_x", 0.3)))
        y = max(lo_y, min(hi_y, e.get("screen_y", 0.1)))
        if e["type"] == "text_popup" and y < hook_bottom + 0.06 and e["t"] < hook_s and not e.get("keep_y"):  # only while the hook is up
            y = min(hi_y, hook_bottom + 0.12)
        dur = min(e["dur"], float(e.get("max_dur") or 2.5))  # a story line the owner approved can hold longer
        content = e["content"].strip()
        if e["type"] == "emoji_popup" and after:
            continue  # placed after its word above
        if e["type"] == "emoji_popup" and content:
            pop_lane = pop_lane or cc("track_add", path=path)["createdId"]
            mid = import_media(cc, path, str(emoji_png(content[:4], proj)))
            cid = cc("clip_add", path=path, mediaId=mid, trackId=pop_lane, start=e["t"])["createdId"]
            cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(5 - dur))
            size = e.get("size") or 0.13  # emoji width as a frame-width fraction
            cc("clip_transform", path=path, clipId=cid, scale=size, offsetX=x, offsetY=y)
            pop_in(cc, path, cid, dur, end=size)
        elif e["type"] == "text_popup" and EMOJI_RE.sub("", content).strip():
            text = EMOJI_RE.sub("", content).strip()[:40]
            keys = e.get("highlight_words") or []  # white line with one coloured keyword, like the creator's own Shorts
            look = {**cap, "size": e.get("text_size") or min(0.075, cap["size"] * 1.5),
                    "color": "#FFFFFF" if keys else cap["highlight_color"]}
            half = min(0.45, text_width(text, look) / 2)  # half its width, as a frame fraction
            st = text_style(look, text)
            cid = cc("title_add", path=path, start=e["t"], duration=dur, above=True, offsetY=y, style=st)["createdId"]
            for a, b, patch in word_runs(text, keys[:1], {"color": cap["highlight_color"]}):
                cc("title_style_words", path=path, clipId=cid, start=a, end=b, patch=patch)
            emo = EMOJI_RE.findall(content)
            if emo:  # "LOSING HIS MIND💀": the emoji right after the last letter, outlined like the hook's (one line)
                meas = meas or ea.Measurer(cc, proj / "measure")
                png, scale, ex, ey, shift = sticker_for(st, y, (), emo[0])
                if "\n" in text:  # 2 story lines: both stay centred, the emoji sits after the last one
                    ex, shift = ex + shift, 0.0
                cc("clip_transform", path=path, clipId=cid, offsetX=x - shift)
                pop_in(cc, path, cid, dur)
                # its own lane: a later pop-up's title can land on a shared lane and push this emoji 2.5 s late
                eid = cc("clip_add", path=path, mediaId=import_media(cc, path, str(png)),
                         trackId=cc("track_add", path=path)["createdId"], start=e["t"])["createdId"]
                cc("clip_trim", path=path, clipId=eid, edge="end", delta=-(5 - dur))
                cc("clip_transform", path=path, clipId=eid, scale=scale, offsetX=x + ex, offsetY=ey)
                pop_in(cc, path, eid, dur, end=scale, around=(x - shift, y, x + ex, ey))  # grows with its text, as one
            else:
                cc("clip_transform", path=path, clipId=cid, offsetX=max(half - 0.47, min(0.47 - half, x)))
                pop_in(cc, path, cid, dur)

    # Fast-forward parts look fast-forwarded: a VHS look and a ">> 4X" badge in the picture's top corner.
    for a_, b_, sp in fast:
        t_a, t_b = to_timeline(a_ + 0.01, spans), to_timeline(b_ - 0.01, spans)
        if t_a is None or t_b is None or t_b - t_a < 0.3:
            continue
        pic_top = (-band["height"] / 2 if framing == "band" else -0.3 if framing == "fill"
                   else -W * 9 / 16 / H / 2)
        add_sticker(ff_badge_png(proj, sp), 0.26, 0.33, pic_top + 0.045, t_a, t_b - t_a)

    # Impact shakes over everything.
    for e in (e for e in events if e["type"] == "shake"):
        cc("effect_layer_add", path=path, start=e["t"], duration=min(0.6, max(0.25, e["dur"])), effectId="concat.impact",
           name="impact")

    # Music and sound effects only from the catalog, as loud against the voice as the reference's.
    import numpy as np
    src = pcm16k(clip["path"])
    voice = np.concatenate([src[int(s * 16000):int(e * 16000)] for s, e in spans])
    if plan["music_file"]:
        f = sounds.get(plan["music_file"], (None,))[0]
        if f and f.is_file():
            lane = cc("track_add", path=path, bottom=True)["createdId"]
            mid = import_media(cc, path, str(f))
            cid = cc("clip_add", path=path, mediaId=mid, trackId=lane, start=0)["createdId"]
            mdur = next(m["duration"] for m in cc("timeline_read", path=path)["media"] if m["id"] == mid)
            start = plan.get("music_start_s")
            if start is None:
                start = (music_cards().get(plan["music_file"]) or {}).get("beat_start_s", 0.0)
            skip = max(0.0, min(mdur - length, start))  # past a quiet intro, onto the beat
            stop = to_timeline(plan["music_stop_at"], spans) if plan.get("music_stop_at") is not None else None
            music_len = min(length, stop) if stop else length  # the plan can end the music just before the punchline
            if skip:
                cc("clip_trim", path=path, clipId=cid, edge="start", delta=skip)
            if mdur - skip > music_len:
                cc("clip_trim", path=path, clipId=cid, edge="end", delta=-(mdur - skip - music_len))
            if skip:  # trimming the start moved it along the timeline: back to 0
                cc("clips_move", path=path, moves=[{"clipId": cid, "start": 0.0, "trackId": lane}])
            volume = max(0.03, min(0.3, plan["music_volume"]))
            music_db = plan.get("music_vs_voice_db", style.get("music_vs_voice_db"))  # the plan's own level wins
            if music_db is not None:
                talk = voice[np.abs(voice) > 0.01]
                volume = 10 ** ((rms_db(talk) + music_db - rms_db(pcm16k(f)[int(16000 * skip):int(16000 * (skip + 30))])) / 20)
                volume = max(0.02, min(1.0, volume))
            cc("clip_update", path=path, clipId=cid, patch={"opacity": 0.0, "volume": round(volume, 3), "fadeOut": 1.0})
        else:
            notes.append(f"music {plan['music_file']} is not in the sound list, left out")
    back = [{"time": from_timeline(e["t"] + e["dur"], spans), "file": e["sfx_out"], "sync_word": "", "position": "on",
             "why": "the cut back from the b-roll", "max_s": e.get("sfx_max_s") or 0.6} for e in events if e.get("sfx_out") and e["t"] + e["dur"] < length - 0.3]
    placed = place_sounds(cc, path, all_cues(plan, events, clip["words"], notes) + back, sounds, clip["words"], spans, length, notes, voice,
                          style.get("sfx_vs_voice_db", SFX_MIN_VS_VOICE_DB), on_peak=bool(plan.get("sfx_on_peak")))
    rewind = LIBRARY / "sfx" / "videoeditingsfx" / "cinematic" / "cinematic_whoosh_reverse.mp3"
    if ff_len and rewind.is_file():  # the teaser cuts back to the start of the story
        lane = cc("track_add", path=path, bottom=True)["createdId"]
        mid = import_media(cc, path, str(rewind))
        rdur = next(m["duration"] for m in cc("timeline_read", path=path)["media"] if m["id"] == mid)
        cid = cc("clip_add", path=path, mediaId=mid, trackId=lane, start=max(0.0, ff_len - min(0.6, rdur)))["createdId"]
        if rdur > 0.6:
            cc("clip_trim", path=path, clipId=cid, edge="start", delta=rdur - 0.6)
        cc("clip_update", path=path, clipId=cid, patch={"opacity": 0.0, "volume": 0.6})  # 0.8 pushed loud teasers over -0.8 dBFS
        placed.insert(0, f"{ff_len:5.1f}s {rewind.name} (the flash-forward cuts back to the start)")
    if replay_at is not None and REWIND.is_file():  # the instant replay opens with a rewind sound
        t_rep = to_timeline(replay_at + 0.01, spans)
        if t_rep is not None:
            lane = cc("track_add", path=path, bottom=True)["createdId"]
            mid = import_media(cc, path, str(REWIND))
            rdur = next(m["duration"] for m in cc("timeline_read", path=path)["media"] if m["id"] == mid)
            cid = cc("clip_add", path=path, mediaId=mid, trackId=lane, start=max(0.0, t_rep - min(0.6, rdur)))["createdId"]
            if rdur > 0.6:
                cc("clip_trim", path=path, clipId=cid, edge="start", delta=rdur - 0.6)
            cc("clip_update", path=path, clipId=cid, patch={"opacity": 0.0, "volume": 0.6})
            placed.append(f"{t_rep:5.1f}s {REWIND.name} (rewind into the instant replay)")
    hit = LIBRARY / "sfx" / "meme" / "vine-boom.mp3"
    if ff_len and hit.is_file():  # the teaser opens with a hit: something happens in the first half second
        lane = cc("track_add", path=path, bottom=True)["createdId"]
        cid = cc("clip_add", path=path, mediaId=import_media(cc, path, str(hit)), trackId=lane, start=0.05)["createdId"]
        cc("clip_update", path=path, clipId=cid, patch={"opacity": 0.0, "volume": 0.2})  # light: the teaser is often a scream already near 0 dB
        placed.insert(0, f"  0.1s {hit.name} (the flash-forward opens with a light hit, under his first word)")
    # Nothing may outlast the picture; Concat can still export a black last frame (a blink at the end), so a black
    # last frame is cut off the MP4.
    out = edits / f"{name}.mp4"
    end = math.floor(length * FPS) / FPS
    for c in cc("timeline_read", path=path)["timeline"]["clips"]:
        over = c["start"] + c["duration"] - end
        if over > 1e-3 and c["start"] < end:
            cc("clip_trim", path=path, clipId=c["id"], edge="end", delta=-over)
    cc("project_save", path=path)
    export(cc, path, out, name)
    finish_mp4(out, linear=bool(plan.get("song_only")), fade_s=float(plan.get("fade_out_s") or 0),
               song=((Path(plan["montage"]["source"]), plan["montage"]["audio_offset"] + spans[0][0]) if plan.get("montage")
                     else (clip["path"], spans[0][0])) if plan.get("song_only") and len(spans) == 1 else None)
    for t, kind in blinks(out, band if framing == "band" else None):
        what = "a black frame" if kind == "black" else "a bright flash frame"
        fm.say(f"  BLINK: {what} at {t:.2f}s of the edit")
        notes.append(f"BLINK: {what} at {t:.2f}s (fix before showing)")
    cc("project_close", path=path, save=True)

    moment = {"source": clip["source"], "file": clip["file"],
              "start": round(clip["offset"] + spans[0][0], 2), "end": round(clip["offset"] + spans[-1][1], 2)}
    if plan.get("montage"):  # the song's place in the official video
        off = plan["montage"]["audio_offset"]
        moment.update(source=plan["montage"]["source"], file=Path(plan["montage"]["source"]).name,
                      start=round(off + spans[0][0], 2), end=round(off + spans[-1][1], 2))
    elif clip["path"].stem.rsplit("_rt", 1)[-1] != clip["path"].stem:  # retimed: the moment in the source's own time
        moment.update(start=round(moment_src[0], 2), end=round(moment_src[1], 2))
    built = [f"{e['t']:5.1f}s {e['type']} {e.get('content') or ''} on '{e.get('sync_word') or '-'}'" for e in events]
    sidecar = {"campaign": campaign.name, "mp4": str(out), "project": path, "moment": moment,
               "title": plan["title"], "caption": plan["caption"], "hook": plan["hook_text"],
               "length_s": round(length, 2), "edits": built, "sounds": placed, "in_app_song": plan["in_app_song"],
               "skipped_for_rules": plan["skipped_for_rules"], "notes": notes}
    (edits / f"{name}.json").write_text(json.dumps(sidecar, indent=2, ensure_ascii=False), encoding="utf-8")
    return sidecar


def all_cues(plan, events, words, notes=None):
    """The word-level sounds (moved off filler words) plus the sound paired with each built picture edit; never two
    sounds on one beat - the word's own sound wins (a dropped word sound is noted)."""
    cues = [beat_word(c, words) for c in plan["sfx"]]  # sounds picked for the words win a shared beat
    picked = len(cues)
    cues += [{"time": e["time"], "file": e["sfx_file"], "sync_word": e["sync_word"], "position": e["position"],
              "why": f"with the {e['type'].replace('_', ' ')}", **({"max_s": e["sfx_max_s"]} if e.get("sfx_max_s") else {})}
             for e in events if e.get("sfx_file")]
    out = []
    for i, c in enumerate(cues):
        clash = None if c.get("layer") else next((o for o in out if abs(o["time"] - c["time"]) < 0.25 and not o.get("layer")), None)  # a bed (layer) never clashes
        if not clash:
            out.append(c)
        elif notes is not None and i < picked:
            notes.append(f"sound {c['file']} left out (same beat as {Path(clash['file']).name} on '{clash.get('sync_word')}')")
    return out


# ---------- main ----------

SOUND_GUIDE = """How a real editor chooses sounds:
1. Get the clip: its tone (serious flex, funny, hype, calm advice...) and each moment's CONTEXT - what is really
   happening and how it feels (a real win, a sarcastic 'winning', a fail, a joke, a reveal, a shock, money, an object,
   a cut, a pop-up). Context, not the literal word: 'winning' said after losing money is a joke, not a win.
2. For each moment that deserves one, decide like a real editor:
   - which sound: by its card (what it really sounds like, when it is used), fitting the clip's tone and the moment;
   - when: before (a build-up that ENDS on the word, e.g. a riser into a reveal), on (hits with the word or the
     edit), after (reactions and meme sounds right after the line, never over it);
   - how long (max_s): just long enough for its job, so it never runs into the next line;
   - loudness: soft (glue under the edit), medium (a normal accent), loud (the moment that matters most);
   - repeat a sound only when that helps (a running joke, a series of numbers, the same kind of cut); else vary;
   - or no sound, when quiet helps (a beat of silence before a reveal makes it hit).
   Like the top clipper Shorts: about 5-9 sounds per 20 s, each on a real moment - a whoosh on a cut-away, a pop on a
   pop-up, a boom on the reveal, a reaction sound on a real reaction, and moments without words (a win landing, a jump)
   when they matter. Quiet stretches between them are fine. A sound that only roughly fits sounds awkward: choose the
   one a sharp editor would pick for exactly this moment.
   Every sound needs a reason a viewer would feel.
   The last beat gets a closer (a reaction right after the final line, or the payoff hit).
3. Every picture edit (cut-away, zoom, pop-up, transition) wants its fitting edit sound (whoosh, pop, hit) unless a
   word sound already sits on that beat.
Ideas seen in successful clipper Shorts (ideas, not rules): whoosh on cuts and b-roll; a deep boom or sub-drop on the
big claim or reveal; quiet + a riser, then one boom on a reveal; small pops or a chime on text, logos and numbers
(rising on a series, a chime on the final number); a sound matching the topic (money flutter, a car pass-by); meme
sounds only on real jokes.
Never a sound that mocks the creator; never a sound over a word that must be heard.
OWNER'S TASTE (follow it):
{taste}"""

DESIGN_SCHEMA = {"type": "object", "properties": {
    "tone": {"type": "string", "description": "the clip's tone in a few words"},
    "sfx": {"type": "array", "items": SFX_ITEM_SCHEMA}}, "required": ["tone", "sfx"]}

DESIGN_PROMPT = """You are a top short-form editor doing the SOUND DESIGN of the CLIP above (watch and listen to it).
Only the part from {a:.1f} s to {b:.1f} s of the clip file is used, minus these cut-outs: {cuts}.
{guide}
Design every sound effect of the edit, picture-edit sounds included. Times are seconds into the CLIP FILE, on the
words below or on a moment with no words (the win landing on screen, a jump, a fall, a run: sync_word ''); 'why'
names what is really happening at that moment and why this sound fits its meaning (never just the literal word).
DRAFT SOUNDS from the edit plan (a starting point, change freely): {draft}
PICTURE EDITS (time, type, word, the sound the plan paired with it): {events}
TRANSCRIPT (word: start-end s): {words}
LIBRARY (file: card): {library}"""

LISTEN_SCHEMA = {"type": "object", "properties": {
    "changed": {"type": "boolean"},
    "notes": {"type": "array", "items": {"type": "string"}, "description": "one short line per change, or what works"},
    "sfx": {"type": "array", "items": SFX_ITEM_SCHEMA}}, "required": ["changed", "notes", "sfx"]}

LISTEN_PROMPT = """You are the senior editor LISTENING to the finished EDIT above the way a viewer would.
{guide}
Judge every placed sound at its moment: does it fit the context and the clip's tone? Is the timing right (on the
beat, reactions after the line, never covering a word)? Too loud, too quiet, too long? Too much, too little,
repetitive? Does a strong moment miss a sound?
Fix only what is off and return the full final sound list (same fields; times in seconds into the CLIP FILE - use
the word map), with one short note per change. Nothing off = changed false and the same list.
PLACED IN THE EDIT (edit time, file, timing, length, loudness, why): {placed}
PLANNED SOUNDS: {plan}
WORD MAP (word: clip-file s -> edit s): {words}
LIBRARY (file: card): {library}"""


def taste():
    f = LIBRARY / "sound-taste.md"
    return f.read_text(encoding="utf-8").strip() if f.is_file() else "(none written yet)"


def design_sounds(gem, plan, clip, video, library, t0):
    """The sound design pass: Gemini decides every sound of the clip (which, when, how long, how loud, why); the
    picture edits' paired sounds become part of it."""
    words = [w for w in clip["words"] if plan["trim_start"] - 0.5 <= w["s"] <= plan["trim_end"] + 0.5]
    events = "; ".join(f"{e['time']:.1f}s {e['type']} on '{e['sync_word']}' ({e.get('sfx_file') or 'no sound'})"
                       for e in plan.get("events", []))
    draft = "; ".join(f"{c['file']} at {c['time']:.1f}s on '{c['sync_word']}' ({c['why']})" for c in plan["sfx"])
    cuts = ", ".join(f"{c['start']:.1f}-{c['end']:.1f}s" for c in plan.get("cut_out", [])) or "none"
    text = DESIGN_PROMPT.format(a=plan["trim_start"], b=plan["trim_end"], cuts=cuts,
                                guide=SOUND_GUIDE.format(taste=taste()), draft=draft or "none", events=events or "none",
                                words=" ".join(f"{w['w']}:{w['s']:.2f}-{w['e']:.2f}" for w in words), library=library)
    res = fm.ask(gem, [{"type": "text", "text": "CLIP:"}, video, {"type": "text", "text": text}], DESIGN_SCHEMA,
                 "Gemini is designing the sounds", t0)
    fm.say(f"  Clip tone: {res['tone']}")
    for c in res["sfx"]:
        fm.say(f"  {c['time']:5.1f}s {Path(c['file']).name} {c['position']} '{c['sync_word']}', {c['max_s']:.1f} s, "
               f"{c['loudness']}: {c['why']}")
    for e in plan.get("events", []):  # the design owns every sound now
        e["sfx_file"] = ""
    return res["sfx"]


def listen_check(gem, side, plan, words, library, t0):
    """Gemini listens to the finished MP4 and returns the fixed sound list (or the same one)."""
    f = fm.upload(gem, Path(side["mp4"]), "video/mp4")
    try:
        text = LISTEN_PROMPT.format(guide=SOUND_GUIDE.format(taste=taste()), placed="; ".join(side["sounds"]) or "none",
                                    plan=json.dumps(plan["sfx"], ensure_ascii=False), words=words, library=library)
        res = fm.ask(gem, [{"type": "text", "text": "EDIT:"},
                           {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "high",
                            "processing": "static"}, {"type": "text", "text": text}],
                     LISTEN_SCHEMA, "Gemini is listening to the edit", t0)
    finally:
        gem.files.delete(name=f.name)
    for n in res["notes"]:
        fm.say(f"  {n}")
    return res


def listen_and_fix(cc, gem, campaign, clip, plan, style, sounds, library, side, stamp, t0):
    """Step 4 of the sound workflow: Gemini listens to the built edit; when it changes the sounds, rebuild once."""
    fm.say("\n  Listening check: Gemini listens to the finished edit")
    spans = keep_spans(clip["words"], max(0.0, plan["trim_start"]), plan["trim_end"], pause_limit(plan, style["cut_pauses_over_s"]),
                       plan.get("cut_out", []), plan.get("keep_pauses", []))
    res = listen_check(gem, side, plan, word_map(clip["words"], spans), library, t0)
    if not res["changed"]:
        return side, plan
    plan = {**plan, "sfx": res["sfx"]}
    fm.say("  Rebuilding with the fixed sounds")
    return build(cc, campaign, clip, plan, style, sounds, f"{stamp}s"), plan


def music_cards():
    f = LIBRARY / "music" / "music.json"
    return {k: v for k, v in json.loads(f.read_text(encoding="utf-8")).items() if not k.startswith("_")} if f.is_file() else {}


def library_text(sounds):
    """Music Gemini may pick (only tracks marked "use": dark ambient, chill boom bap, neo-soul like the benchmark
    Shorts; campaign-approved files too) and the sound effects with their cards."""
    cards = music_cards()
    tracks = [n for n, (p, why) in sounds.items() if "/sfx/" not in p.as_posix()]
    music = [n for n in tracks if (cards.get(n) or {}).get("use", n not in cards and not n.startswith("music/"))]
    sfx = "; ".join(f"{n}: {why}" for n, (p, why) in sounds.items() if n not in tracks)
    return music, sfx


def source_part(clip):
    """The clip's whole source video, so cut-aways can come from the creator's own footage (YouTube links only)."""
    if not clip["source"].startswith("http"):
        return []
    return [{"type": "text", "text": f"SOURCE VIDEO of this clip (the clip file starts at {clip['offset']:.1f} s of it; "
                                     f"pick cut-away footage from here, source_time = seconds into this video):"},
            {"type": "video", "uri": clip["source"], "resolution": "low", "processing": "static"}]


def analyse(reference, campaign, clips, sounds, timeline, t0):
    gem, uploaded = fm.client(), []
    try:
        fm.say("\n[3/5] Gemini plans the edits from the breakdown, the rules and the clips")
        parts, _ = rules_parts(gem, campaign, uploaded)
        parts += [{"type": "text", "text": "REFERENCE SHORT:"},
                  {"type": "video", "uri": reference, "resolution": "high", "processing": "static"}]
        for i, c in enumerate(clips, 1):
            f = fm.upload(gem, c["path"], "video/mp4")
            uploaded.append(f)
            parts += [{"type": "text", "text": f"CLIP {i}: {c['path'].name} ({c['dur']:.1f} s). Transcript words "
                                               f"(s/e = seconds into this file): {json.dumps(c['words'])}"},
                      {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "low", "processing": "static"}]
            parts += source_part(c)
        music, sfx = library_text(sounds)
        parts.append({"type": "text", "text": PROMPT.format(
            breakdown=ra.summary(timeline), lo=TARGET_S[0], hi=TARGET_S[1], types=", ".join(BUILD_TYPES),
            music=", ".join(music) or "(none)", sfx=sfx or "(none)")})
        style = fm.ask(gem, parts, STYLE_SCHEMA, "Gemini is planning", t0)
        videos = [p for p in parts if p.get("type") == "video" and p.get("uri") not in
                  [reference] + [c["source"] for c in clips]]
        for plan in style["clips"]:
            n = plan["clip_number"]
            if 1 <= n <= len(clips):
                plan["sfx"] = design_sounds(gem, plan, clips[n - 1], videos[n - 1], sfx, t0)
        return style
    finally:
        for f in uploaded:
            try:
                gem.files.delete(name=f.name)
            except Exception:
                pass


# ---------- review: compare the edit with the reference, fix, rebuild ----------

EVENT_ITEM = STYLE_SCHEMA["properties"]["clips"]["items"]["properties"]["events"]["items"]
SFX_ITEM = SFX_ITEM_SCHEMA

REVIEW_SCHEMA = {"type": "object", "properties": {
    "scores": {"type": "array", "items": {"type": "object", "properties": {
        "aspect": {"type": "string", "description": "layout, hook, captions, pacing, or an edit type"},
        "reference": {"type": "string"}, "edit": {"type": "string"},
        "score": {"type": "integer", "description": "0-10, how well the edit copies the reference here"}},
        "required": ["aspect", "reference", "edit", "score"]}},
    "overall": {"type": "integer", "description": "0-100: how closely the edit copies the reference's editing"},
    "face_covered": {"type": "boolean", "description": "a caption, hook or pop-up covers the face at any moment"},
    "caption_y": {"type": ["number", "null"], "description": "new caption position (-0.4..0.4) if they must move, else null"},
    "remove_events": {"type": "array", "items": {"type": "integer"}, "description": "indexes of planned events to drop"},
    "add_events": {"type": "array", "items": EVENT_ITEM},
    "remove_sfx": {"type": "array", "items": {"type": "integer"}},
    "add_sfx": {"type": "array", "items": SFX_ITEM},
    "notes": {"type": "array", "items": {"type": "string"}, "description": "what still differs, in short lines"}},
    "required": ["scores", "overall", "face_covered", "caption_y", "remove_events", "add_events", "remove_sfx",
                 "add_sfx", "notes"]}

REVIEW_PROMPT = """You are the senior editor checking a junior's EDIT against the REFERENCE Short it must copy.
Watch both side by side. Score each aspect (layout, hook, captions, pacing, and every edit type the reference uses)
0-10 and give an overall 0-100 for how closely the EDIT copies the REFERENCE's editing (not its content).
Then give the fixes that close the gaps: events to add (same fields as planned; times are seconds into the CLIP FILE,
use the word list below to convert), events or sounds to remove (by index), sounds to add.
For sound, trust the MEASURED numbers below over your ears (sound effects per 10 s, their level against the
voice): if the edit's sounds are fewer or much quieter than the reference's, add sounds on its strong beats.
Keep within the campaign rules: no logos, no AI-made pictures, nothing that makes the creator look bad.
Captions, hook and pop-ups must never cover the face; if they do, set face_covered and caption_y.
The edit should stay {lo}-{hi} s long.
REFERENCE BREAKDOWN:
{breakdown}
EDIT MEASURED BY CODE (same method as the reference):
{edit_facts}
COMPARISON OF MEASUREMENTS:
{compare}
PLANNED EVENTS (index: ...): {events}
PLANNED SOUNDS (index: ...): {sfx}
CLIP WORDS (word: clip-file s -> edit s): {words}
SOUND LIBRARY: {library}"""


def compare(ref_m, edit_m):
    """Plain-number differences between the reference and the edit."""
    lines = []
    rb, eb = ref_m["band"], edit_m["band"]
    lines.append(f"framing: reference {ref_m['framing']} {rb['top']:.0%}-{rb['bottom']:.0%}, "
                 f"edit {edit_m['framing']} {eb['top']:.0%}-{eb['bottom']:.0%}")
    for k, v in ref_m["per_10s"].items():
        lines.append(f"{k} per 10 s: reference {v}, edit {edit_m['per_10s'].get(k, 0)}")
    lines.append(f"length: reference {ref_m['length_s']} s, edit {edit_m['length_s']} s (target {TARGET_S[0]}-{TARGET_S[1]} s)")
    rs, es = ref_m.get("sound") or {}, edit_m.get("sound") or {}
    if rs.get("separated") and es.get("separated"):
        lines.append(f"sound effects vs voice: reference {rs['sfx_vs_voice_db']} dB, edit {es['sfx_vs_voice_db']} dB "
                     f"(more than 4 dB quieter = the edit's sounds are hard to hear)")
        lines.append(f"music vs voice: reference {rs['music_vs_voice_db']} dB, edit {es['music_vs_voice_db']} dB")
    for part in ("hook", "captions"):
        r, e = (ref_m.get("text") or {}).get(part), (edit_m.get("text") or {}).get(part)
        if r and e:
            lines.append(f"{part}: reference at {r['center_y']:+.2f}, size {r['size']:.3f}, {r['color']}/{r['highlight_color']}; "
                         f"edit at {e['center_y']:+.2f}, size {e['size']:.3f}, {e['color']}/{e['highlight_color']}")
        elif r and not e:
            lines.append(f"{part}: the reference has one, the edit shows none")
    return "\n".join(lines)


def review(gem, reference, timeline, side, plan, spans_words, sfx_lib, t0):
    """Gemini compares the rendered edit with the reference; returns its scores and fixes."""
    edit_m = ra.measure(Path(side["mp4"]))
    shutil.rmtree(Path(side["mp4"]).with_name(Path(side["mp4"]).stem + "_stems"), ignore_errors=True)
    f = fm.upload(gem, Path(side["mp4"]), "video/mp4")
    try:
        events = "; ".join(f"{i}: {e['type']} {e.get('content') or ''} at {e['time']:.1f}s on '{e['sync_word']}'"
                           for i, e in enumerate(plan.get("events", [])))
        sfx = "; ".join(f"{i}: {c['file']} at {c['time']:.1f}s on '{c['sync_word']}'" for i, c in enumerate(plan["sfx"]))
        text = REVIEW_PROMPT.format(lo=TARGET_S[0], hi=TARGET_S[1], breakdown=ra.summary(timeline),
                                    edit_facts=ra.describe_facts(edit_m), compare=compare(timeline["measured"], edit_m),
                                    events=events, sfx=sfx, words=spans_words, library=sfx_lib)
        res = fm.ask(gem, [{"type": "text", "text": "REFERENCE SHORT:"},
                           {"type": "video", "uri": reference, "resolution": "high", "processing": "static"},
                           {"type": "text", "text": "EDIT:"},
                           {"type": "video", "uri": f.uri, "mime_type": f.mime_type, "resolution": "high",
                            "processing": "static"},
                           {"type": "text", "text": text}], REVIEW_SCHEMA, "Gemini is comparing the edit with the reference", t0)
    finally:
        gem.files.delete(name=f.name)
    res["compare"] = compare(timeline["measured"], edit_m)
    return res


def apply_fixes(plan, style, res):
    plan = json.loads(json.dumps(plan))
    drop = set(res["remove_events"])
    plan["events"] = [e for i, e in enumerate(plan.get("events", [])) if i not in drop] + res["add_events"]
    plan["sfx"] = plan["sfx"] + res["add_sfx"]  # word sounds passed the vibe check: the review only adds
    if res["face_covered"] and res["caption_y"] is not None:
        style["caption"]["position_y"] = max(-0.4, min(0.4, res["caption_y"]))
    return plan


def word_map(words, spans):
    return " ".join(f"{w['w']}:{w['s']:.2f}->{to_timeline(w['s'], spans):.2f}" for w in words
                    if to_timeline(w["s"], spans) is not None)


def report_style(style):
    cap, hook = style["caption"], style["hook"]
    fm.say(f"  Framing: {style['framing']}   Pauses cut over: {style['cut_pauses_over_s'] or 'kept'}")
    fm.say(f"  Captions: {cap['font']} {cap['weight']}, {cap['color']} with {cap['highlight_color']} key words, "
           f"{cap['words_per_caption']} words, {'UPPER' if cap['uppercase'] else 'normal'} case")
    fm.say(f"  Hook: {hook['font']} {hook['color']}{' on ' + hook['background'] if hook['background'] else ''}, "
           f"{hook['duration_s']:.1f} s")
    fm.say(f"  Music under voice: {'yes' if style.get('music_under_speech') else 'no'} ({style['music_cue']})")


def apply_measured(style, timeline):
    """The reference's measured look wins over Gemini's description: text place, size and colours (OCR), sound
    levels (split audio), framing."""
    m = timeline["measured"]
    txt = m.get("text") or {}
    if txt.get("captions"):
        c = txt["captions"]
        style["caption"].update(position_y=c["center_y"], size=c["size"], uppercase=c["uppercase"],
                                words_per_caption=max(1, min(6, c["words_per_caption"])))
        if c.get("cycle"):  # whole captions rotate through colours
            style["caption"]["color"] = c["cycle"][0]
            style["caption"]["word_colors"] = c["cycle"]
        elif c["color"]:
            style["caption"]["color"] = c["color"]
            style["caption"]["word_colors"] = [c["color"]]
        if c["highlight_color"]:
            style["caption"]["highlight_color"] = c["highlight_color"]
        style["measured_text"] = True
    if txt.get("hook"):
        h = txt["hook"]
        style["hook"].update(position_y=round((h["top"] + h["bottom"]) / 2, 3), size=h["size"], uppercase=h["uppercase"],
                             duration_s=max(style["hook"]["duration_s"], 60.0))  # it stays all through, as measured
        if h["color"]:
            style["hook"]["color"] = h["color"]
        if h["highlight_color"]:
            style["hook"]["highlight_color"] = h["highlight_color"]
        style["measured_text"] = True
    snd = m.get("sound") or {}
    if snd.get("sfx_vs_voice_db") is not None:  # as the reference, but always clearly audible (owner's taste)
        style["sfx_vs_voice_db"] = max(snd["sfx_vs_voice_db"], SFX_MIN_VS_VOICE_DB)
    if snd.get("music_vs_voice_db") is not None:
        style["music_vs_voice_db"] = snd["music_vs_voice_db"]
    return style


def read_reference(ref, out_dir, t0):
    """The reference's breakdown: from a saved template by name, or read from a link (once, then cached).
    Returns (id, link, breakdown, saved look or None)."""
    tpl = None if fm.YOUTUBE_RE.match(ref) else template.find(ref)
    if tpl:
        info, timeline, look = template.load(tpl)
        url, ref_id = info["url"], tpl.name
        fm.say(f"\n[2/5] Using {info['name']} (saved breakdown, no new reading of the reference)")
    elif fm.YOUTUBE_RE.match(ref):
        url, ref_id, look = ref, template.ref_id(ref), None
        folder = out_dir / f"reference_{ref_id}"
        video = ra.download(url, folder)
        cached = (folder / ra.TIMELINE_FILE).is_file()
        fm.say(f"\n[2/5] {'Reusing the breakdown of' if cached else 'Breaking down'} the reference ({folder})")
        timeline = ra.read(fm.client(), video, url, folder, t0)
    else:
        names = [d.name for d in template.TEMPLATES.glob("*")] if template.TEMPLATES.is_dir() else []
        fm.fail(f"'{ref}' is not a YouTube link or a saved template ({', '.join(names) or 'none saved'}).")
    used = [f"{k} x{v['count']}" for k, v in timeline["checklist"].items() if v["used"]]
    fm.say(f"  Uses: {', '.join(used) or 'no edits beyond captions'}")
    fm.say("  Recipe:\n    - " + "\n    - ".join(timeline["recipe"]))
    chk = timeline.get("check", {})
    if chk.get("dropped_not_on_frames"):
        fm.say(f"  Dropped (not on the frames): {'; '.join(chk['dropped_not_on_frames'])}")
    return ref_id, url, timeline, look


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Edit clips in the style of a reference Short, in Concat.")
    ap.add_argument("campaign")
    ap.add_argument("reference", help="YouTube Short link, or a saved template name (e.g. \"Template 1\")")
    ap.add_argument("clips", nargs="+", help="pick numbers or .mp4 paths")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--plan", help="rebuild from a saved plan_*.json (no new plan); give the clips in the same order")
    ap.add_argument("--rounds", type=int, default=2, help="review-and-fix rounds after the first build (0 = none)")
    ap.add_argument("--no-listen", action="store_true", help="skip Gemini's listening check of the sounds")
    args = ap.parse_args()
    t0 = time.time()
    campaign = fm.find_campaign(args.campaign)
    fm.say(f"Campaign: {campaign.name}   Model: {fm.MODEL}")
    clips = resolve_clips(campaign, args.clips, t0)
    sounds = sound_catalog(campaign)
    fm.say(f"Sound list: {len(sounds)} file(s) (campaign approved-audio + audio-library)")

    fm.say(f"\n[1/5] Transcribing {len(clips)} clip(s)")
    for c in clips:
        c["words"] = ra.transcribe(c["path"])
        fm.say(f"  {c['path'].name}: {len(c['words'])} words ({fm.elapsed(t0)})")

    out_dir = edits_dir(campaign)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ref_id, ref_url, timeline, look = read_reference(args.reference, out_dir, t0)
    m = timeline["measured"]
    if args.plan:
        style = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    else:
        style = analyse(ref_url, campaign, clips, sounds, timeline, t0)
    own_look = {k: style[k] for k in ("framing", "band", "caption", "hook", "cut_pauses_over_s")
                if style.get("keep_look") and k in style}
    if look:  # a template keeps its caption, hook and layout look
        style.update(look)
    apply_measured(style, timeline)
    if style["framing"] == "band" and m["framing"] != "band":  # the measured layout wins
        style["framing"] = "fill"
    if m["framing"] == "band":
        style["framing"] = "band"
        style["band"] = {"height": m["band"]["bottom"] - m["band"]["top"],
                         "center_y": (m["band"]["top"] + m["band"]["bottom"]) / 2 - 0.5}
    style.update(own_look)  # a plan saved with "keep_look" keeps its own layout and text look
    plan_file = Path(args.plan) if args.plan else out_dir / f"plan_{stamp}_{ref_id}.json"
    report_style(style)

    rules_text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in fm.files_in(campaign / "campaign-rules")
                           if p.suffix.lower() in fm.TEXT_EXT)
    tags = required_hashtags(rules_text)
    _, sfx_lib = library_text(sounds)
    fm.say(f"\n[4/5] Building {len(clips)} Concat project(s)")
    cc, done = Concat(), []
    gem = fm.client() if args.rounds or not args.no_listen else None
    try:
        for i, c in enumerate(clips, 1):
            k = next((k for k, p in enumerate(style["clips"]) if p["clip_number"] == i), None)
            if k is None:
                fm.say(f"  Gemini gave no plan for clip {i} ({c['path'].name}); skipped")
                continue
            plan = style["clips"][k]
            for tag in tags:
                if tag.lower() not in plan["caption"].lower():
                    plan["caption"] = f"{plan['caption'].rstrip()} {tag}"
            side = build(cc, campaign, c, plan, style, sounds, f"{stamp}-{i}")
            if not args.no_listen:
                side, plan = listen_and_fix(cc, gem, campaign, c, plan, style, sounds, sfx_lib, side, f"{stamp}-{i}", t0)
            best = (None, side, plan)
            for r in range(1, args.rounds + 1):
                fm.say(f"\n[5/5] Review {r}: comparing clip {i} with the reference")
                spans = keep_spans(c["words"], max(0.0, plan["trim_start"]), plan["trim_end"], pause_limit(plan, style["cut_pauses_over_s"]),
                                    plan.get("cut_out", []), plan.get("keep_pauses", []))
                res = review(gem, ref_url, timeline, side, plan, word_map(c["words"], spans), sfx_lib, t0)
                fm.say(f"  Match score: {res['overall']}/100")
                for s in res["scores"]:
                    fm.say(f"    {s['score']:2}/10 {s['aspect']}: reference {s['reference']} | edit {s['edit']}")
                for n in res["notes"]:
                    fm.say(f"    gap: {n}")
                if best[0] is None or res["overall"] > best[0]:
                    best = (res["overall"], side, plan)
                if res["overall"] >= PASS_SCORE and not res["face_covered"]:
                    break
                if r == args.rounds:
                    break
                plan = apply_fixes(plan, style, res)
                fm.say(f"  Fixing: +{len(res['add_events'])} edit(s), -{len(res['remove_events'])} edit(s), "
                       f"+{len(res['add_sfx'])} sound(s), -{len(res['remove_sfx'])} sound(s); rebuilding")
                side = build(cc, campaign, c, plan, style, sounds, f"{stamp}-{i}r{r}")
            score, side, plan = best
            style["clips"][k] = plan
            for other in out_dir.glob(f"{stamp}-{i}*"):  # keep only the best build of this clip
                if other.name.split("_")[0] != Path(side["project"]).name.split("_")[0]:
                    shutil.rmtree(other) if other.is_dir() else other.unlink()
            done.append(side)
            fm.say(f"\nClip {i}: {side['mp4']}" + (f"   (match score {score}/100)" if score is not None else ""))
            fm.say(f"  Concat project: {side['project']}")
            fm.say(f"  Length {side['length_s']:.1f} s   Hook: {side['hook']}")
            fm.say(f"  Title: {side['title']}\n  Caption: {side['caption']}")
            for e in side["edits"]:
                fm.say(f"  Edit: {e}")
            for snd in side["sounds"]:
                fm.say(f"  Sound: {snd}")
            fm.say(f"  Song to add in the app: {side['in_app_song']}")
            for s in side["skipped_for_rules"] + side["notes"]:
                fm.say(f"  Left out: {s}")
            # owner 2026-11-26: a build never opens a video; only the checked FINAL is opened by hand
    finally:
        cc.close()
    plan_file.write_text(json.dumps(style, indent=2, ensure_ascii=False), encoding="utf-8")
    fm.say(f"\nPlan saved (rebuild with --plan): {plan_file}")
    fm.say(f"Done: {len(done)} edit(s) in {fm.elapsed(t0)}")


if __name__ == "__main__":
    import lowcpu
    with lowcpu.build_slot(fm.say):  # max 2 builds at once across sessions
        main()
