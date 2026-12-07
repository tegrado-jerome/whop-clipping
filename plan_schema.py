"""Plan validation: a hallucinated or garbled plan key fails HERE, clearly, instead of being
silently ignored and burning a render loop (owner 2026-12-05; the audit found agents inventing
keys like caption_pos / no_sfx, cp1252-garbled emoji, and edits silently dropped).

Every door that loads a plan (make_clip, prebuild, edit_template) calls validate_or_die(),
so a hand edit is checked the moment it is read, with the valid keys printed next to the error.

    import plan_schema
    plan_schema.validate_or_die(plan_dict, plan_path)   # unknown key / bad type / mojibake = exit 1

Key lists come from docs/tools-cheatsheet.md (written from the code), templates/layouts.json
plan_defaults, and every real plan in the repo at the time of writing (see tests/test_plan.py).
A key that is missing here but real = a bug in THIS file: add it (the test fails loudly on it).
"""
import json
import re
import sys

TOP_KEYS = {"template", "style", "clips", "look", "version"}
CLIP_KEYS = {
    # cheatsheet (code-read, 12-03)
    "clip_number", "trim_start", "trim_end", "cut_out", "keep_pauses", "subject_x", "reframe", "band_top", "band_bottom",
    "no_auto_zoom", "speaker_push", "events", "sfx", "sfx_on_peak", "hook_text",
    "hook_highlight_words", "hook_highlight_words2", "hook_y", "hook_size", "hook_max_lines",
    "hook_max_w", "hook_line_height", "hook_emoji_line", "highlight_words", "caption_on_word",
    "caption_y", "caption_size", "caption_solo_s", "caption_pop_curve", "words_per_caption", "captions_on",
    "captions_off", "context_tag", "title", "caption", "skipped_for_rules", "word_fixes",
    "word_replace", "word_doubts", "flash_forward", "in_app_song", "music_file", "no_music",
    "music_volume", "music_start_s", "music_stop_at", "music_vs_voice_db", "preview_song",
    "song_only", "sharpen", "vivid_colour", "vignette", "auto_look", "denoise", "background",
    "montage", "speed", "replay", "logo_badge", "lower_shots", "gameplay", "style",
    # layouts.json plan_defaults (merged into the plan at build)
    "captions", "cut_pauses_over_s", "punch_scale", "hook_stays", "density_per_10s",
    # seen in real plans / written by make_clip.py
    "level_note", "fade_out_s", "make_clip_notes", "broll_optional", "movie_mode",
}
EVENT_KEYS = {
    "type", "time", "duration_s", "sync_word", "why", "copies", "file", "source_time", "subject_x",
    "punches", "punch_scale", "shake", "fx", "fx_in", "fx_out", "fx_s", "sfx_file", "sfx_out",
    "sfx_max_s", "size", "screen_x", "screen_y", "color", "border", "pop", "pop_s", "max_s",
    "content", "highlight_words", "text_size", "max_dur", "max_dur_s", "keep_y", "label_look", "width_px",
    "value", "label", "source", "outlet", "prefix", "suffix", "decimals", "count_s", "steps",
    # seen in real plans
    "adjust", "from", "to", "headline", "name", "position", "role", "visual", "end_word", "text",
}
EVENT_TYPES = {"cutaway_video", "photo_card", "news_card", "name_tag", "counter", "zoom_punch",
               "zoom_smooth", "shake", "label", "text_popup", "fx", "transition", "emoji_popup"}
REFRAME_KEYS = {"start", "end", "subject_x", "scale", "offset_y", "crop_bottom", "adjust",
                "sharpen", "checked", "why", "no_push"}
NUMERIC_CLIP = {"caption_y", "hook_y", "hook_size", "caption_size", "caption_solo_s", "words_per_caption", "trim_start",
                "trim_end", "music_volume", "music_start_s", "music_stop_s", "music_vs_voice_db",
                "fade_out_s", "band_top", "band_bottom"}
NUMERIC_EVENT = {"time", "duration_s", "size", "screen_x", "screen_y", "max_s", "pop_s", "source_time",
                 "count_s", "text_size", "max_dur_s"}
MOJIBAKE = re.compile("\ufffd|Ã[\u0080-\u00bf]|â€|Â[\u00a0-\u00bf]")  # U+FFFD or cp1252-through-a-second-codepage pairs


def validate(plan):
    """[problem, ...] for one loaded plan dict. Empty list = the plan is well-formed."""
    out = []
    for k in plan:
        if k not in TOP_KEYS:
            out.append(f"unknown key '{k}' at the plan top level (valid: {', '.join(sorted(TOP_KEYS))})")
    clips = plan.get("clips")
    if not isinstance(clips, list) or not clips:
        return out + ["'clips' must be a non-empty list"]
    for i, c in enumerate(clips, 1):
        if not isinstance(c, dict):
            out.append(f"clip {i} is not an object")
            continue
        for k in c:
            if k not in CLIP_KEYS:
                out.append(f"unknown key '{k}' in clip {i} (valid clip keys: {', '.join(sorted(CLIP_KEYS))})")
        if "broll_optional" in c and not isinstance(c["broll_optional"], bool):
            out.append("'broll_optional' must be true or false")
        for k in NUMERIC_CLIP & set(c):
            if isinstance(c[k], (str, bool)) and not isinstance(c[k], (int, float)):
                out.append(f"'{k}' must be a number, got {c[k]!r} (a hand edit wrote a string)")
        for j, e in enumerate(c.get("events") or [], 1):
            if not isinstance(e, dict):
                out.append(f"event {j} of clip {i} is not an object")
                continue
            t = e.get("type")
            if t not in EVENT_TYPES:
                out.append(f"event {j} of clip {i} has type {t!r} (valid types: {', '.join(sorted(EVENT_TYPES))})")
            for k in e:
                if k not in EVENT_KEYS:
                    out.append(f"unknown key '{k}' in event {j} (type {t}) of clip {i} "
                               f"(valid event keys: {', '.join(sorted(EVENT_KEYS))})")
            for k in NUMERIC_EVENT & set(e):
                if isinstance(e[k], (str, bool)) and not isinstance(e[k], (int, float)):
                    out.append(f"'{k}' must be a number, got {e[k]!r} in event {j} (a hand edit wrote a string)")
        for j, r in enumerate(c.get("reframe") or [], 1):
            if isinstance(r, dict):
                for k in r:
                    if k not in REFRAME_KEYS:
                        out.append(f"unknown key '{k}' in reframe {j} of clip {i} "
                                   f"(valid: {', '.join(sorted(REFRAME_KEYS))})")
    return out


def text_problems(text):
    """Garbled encoding from a hand edit (the cp1252-heredoc emoji bug): caught here, not in a render."""
    m = MOJIBAKE.search(text)
    return [f"garbled text in the plan ({m.group(0)!r}): write plans with Python "
            f"open(p, 'w', encoding='utf-8'), never a shell heredoc"] if m else []


def validate_or_die(plan, path, text=None):
    """Exit 1 with the problems and the plan path if the plan (or its raw text) is invalid."""
    problems = text_problems(text if text is not None else json.dumps(plan, ensure_ascii=False)) + validate(plan)
    if problems:
        print(f"PLAN INVALID: {path}")
        for p in problems:
            print(f"  - {p}")
        print("  Fix these keys (docs/tools-cheatsheet.md lists every real one), or delete them. "
              "Nothing was built or checked.")
        sys.exit(1)
    return plan


def stamp(plan):
    """Give the plan a version number (readback: every save prints it, so a dropped edit is visible)."""
    plan.setdefault("version", 1)
    return plan


def bump(plan):
    """Increment the version on every save; returns the new version (tools print it after writing)."""
    plan["version"] = int(plan.get("version", 0)) + 1
    return plan["version"]


def version(plan):
    return plan.get("version", 0)
