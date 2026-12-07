"""Deterministic CLI plan patcher for cheap/low-intelligence models and fast human tweaks.

Replaces hand-editing plan JSON or writing one-off tmp_*.py scripts. Every edit:
  1. Loads the plan as UTF-8 and validates it through plan_schema.validate_or_die().
  2. Applies exact, typed mutations (never invents keys, never garbles UTF-8/emoji).
  3. Saves a .bak copy, bumps the plan version, validates again, and prints readback.
  4. Optionally runs prebuild.py --autofix so camera cuts/timings/SFX snap automatically.

Examples:
  python plan_edit.py <plan.json> --show
  python plan_edit.py <plan.json> --hook "Why he quit at 22 🔥"
  python plan_edit.py <plan.json> --word-fix "4.2:yeah=he had"
  python plan_edit.py <plan.json> --drop-broll 2 --fill-sfx
  python plan_edit.py <plan.json> --no-broll
  python plan_edit.py <plan.json> --music "<path/to/song.m4a>" --music-start 30
  python plan_edit.py <plan.json> --keep-pause 4.1-4.5 --cut-out 7.9-8.56:filler
  python plan_edit.py <plan.json> --reframe 1:subject_x=0.45,scale=1.15,offset_y=-0.04
  python plan_edit.py <plan.json> --hook-y 0.14 --caption-y 0.72 --autofix "<campaign>" <clip.mp4>
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import music_presets
import plan_schema

ROOT = Path(__file__).resolve().parent
RHYTHM_SFX = [
    "sfx/videoeditingsfx/impacts/deep_hit_3.mp3",
    "sfx/videoeditingsfx/whoosh-transitions/simple_whoosh_1.mp3",
    "sfx/videoeditingsfx/impacts/deep_hit_2.mp3",
    "sfx/videoeditingsfx/whoosh-transitions/swish_1.mp3",
    "sfx/videoeditingsfx/impacts/deep_hit_3.mp3",
    "sfx/videoeditingsfx/whoosh-transitions/simple_whoosh_2.mp3",
]


def _clean_text(text):
    """Strip literal escape sequences (\\n, \\r, \\t) so raw code tokens never leak into titles/hooks/captions."""
    s = str(text or "")
    s = s.replace("\\r\\n", " ").replace("\\n", " ").replace("\\r", " ").replace("\\t", " ")
    return " ".join(s.split()).strip()


def _parse_reframe_set(spec):
    """Parse semicolon-separated reframes: '0-3.36:0.62:1.0;3.36-8.0:0.34:1.18[:offset_y]'."""
    segs = []
    for raw in str(spec or "").split(";"):
        part = raw.strip()
        if not part:
            continue
        pieces = [p.strip() for p in part.split(":")]
        if len(pieces) < 2 or "-" not in pieces[0]:
            raise ValueError(f"bad --reframe-set item {part!r} (expected START-END:SUBJECT_X[:SCALE[:OFFSET_Y]])")
        a_s, b_s = [float(x.strip()) for x in pieces[0].split("-", 1)]
        if b_s <= a_s:
            raise ValueError(f"reframe end must be > start: {part!r}")
        seg = {
            "start": round(a_s, 3),
            "end": round(b_s, 3),
            "subject_x": round(float(pieces[1]), 3),
            "scale": round(float(pieces[2]), 3) if len(pieces) >= 3 and pieces[2] else 1.0,
            "adjust": {},
        }
        if len(pieces) >= 4 and pieces[3]:
            seg["offset_y"] = round(float(pieces[3]), 4)
        segs.append(seg)
    if not segs:
        raise ValueError("empty --reframe-set")
    return segs


def _split_hook(hook):
    if " / " in hook:
        return hook
    words = hook.split()
    if len(words) < 3:
        return hook
    best = min(
        range(1, len(words)),
        key=lambda i: (
            abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))),
            len(" ".join(words[:i])) < len(" ".join(words[i:])),
        ),
    )
    return " ".join(words[:best]) + " / " + " ".join(words[best:])


def _fix_emoji(hook):
    try:
        import make_clip
        return make_clip.emoji_fix(hook)
    except Exception:
        return hook, ""


def _parse_range(spec):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)(?::(.*))?$", spec)
    if not m:
        raise ValueError(f"bad range {spec!r} (expected START-END or START-END:why)")
    a, b, why = float(m.group(1)), float(m.group(2)), (m.group(3) or "").strip()
    if b <= a:
        raise ValueError(f"range end must be > start: {spec!r}")
    return a, b, why


def _parse_word_fix(spec):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*:\s*([^=]+?)\s*=\s*(.+?)\s*$", spec)
    if not m:
        raise ValueError(f"bad --word-fix {spec!r} (expected START:heard=said, e.g. 4.2:yeah=he had)")
    return {"start": float(m.group(1)), "heard": m.group(2).strip(), "said": m.group(3).strip()}


def _parse_reframe(spec):
    m = re.match(r"^\s*(\d+)\s*:\s*(.+)$", spec)
    if not m:
        raise ValueError(f"bad --reframe {spec!r} (expected IDX:key=val,key=val e.g. 1:subject_x=0.5,scale=1.15)")
    idx = int(m.group(1))
    updates = {}
    for pair in m.group(2).split(","):
        if "=" not in pair:
            raise ValueError(f"bad reframe assignment {pair!r} in {spec!r}")
        k, v = [x.strip() for x in pair.split("=", 1)]
        if k not in plan_schema.REFRAME_KEYS:
            raise ValueError(f"unknown reframe key {k!r} (valid: {', '.join(sorted(plan_schema.REFRAME_KEYS))})")
        if k in ("start", "end", "subject_x", "scale", "offset_y", "crop_bottom", "sharpen"):
            updates[k] = float(v)
        elif k in ("checked", "no_push"):
            updates[k] = v.lower() in ("1", "true", "yes")
        else:
            updates[k] = v
    return idx, updates


def _parse_words(values):
    out = []
    for raw in values:
        for part in str(raw).split(","):
            w = part.strip()
            if w and w not in out:
                out.append(w)
    return out


def _parse_zoom_punch(spec):
    parts = [p.strip() for p in spec.split(":")]
    if not parts or not parts[0]:
        raise ValueError(f"bad --zoom-punch {spec!r} (expected TIME[:WORD[:DUR[:SCALE]]], e.g. 4.2:million:0.8:1.08)")
    try:
        t = float(parts[0])
        dur = float(parts[2]) if len(parts) >= 3 and parts[2] else 0.8
        scale = str(float(parts[3])) if len(parts) >= 4 and parts[3] else "1.08"
    except ValueError:
        raise ValueError(f"bad numeric value in --zoom-punch {spec!r}")
    word = parts[1] if len(parts) >= 2 else ""
    return {
        "type": "zoom_punch",
        "time": round(t, 2),
        "sync_word": word,
        "position": "on",
        "duration_s": round(dur, 2),
        "content": scale,
        "source_time": -1,
        "screen_x": 0,
        "screen_y": 0,
        "sfx_file": "",
        "copies": f"punch-in on '{word}' (plan_edit)" if word else "punch-in (plan_edit)",
    }


def _parse_emoji_popup(spec):
    parts = [p.strip() for p in spec.split(":")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError(f"bad --emoji-popup {spec!r} (expected TIME:EMOJI[:WORD[:DUR]], e.g. 4.2:🔥:million:1.0)")
    try:
        t = float(parts[0])
        dur = float(parts[3]) if len(parts) >= 4 and parts[3] else 1.0
    except ValueError:
        raise ValueError(f"bad numeric value in --emoji-popup {spec!r}")
    emoji = parts[1]
    word = parts[2] if len(parts) >= 3 else ""
    return {
        "type": "emoji_popup",
        "time": round(t, 2),
        "sync_word": word,
        "position": "on",
        "duration_s": round(dur, 2),
        "content": emoji,
        "source_time": -1,
        "screen_x": 0.3,
        "screen_y": -0.02,
        "sfx_file": "sfx/videoeditingsfx/ui/pop_sound.mp3",
        "copies": f"emoji popup {emoji} on '{word}' (plan_edit)" if word else f"emoji popup {emoji} (plan_edit)",
    }


def apply_fill_sfx(clip, max_gap=2.4):
    """Fill silent SFX gaps (> max_gap s) with soft rhythm hits/whooshes."""
    end = float(clip.get("trim_end") or 15.0)
    start = float(clip.get("trim_start") or 0.0)
    times = sorted(
        [float(s["time"]) for s in (clip.get("sfx") or []) if s.get("time") is not None]
        + [float(e["time"]) for e in (clip.get("events") or []) if e.get("sfx_file") and e.get("time") is not None]
    )
    added = []
    for i in range(12):
        pts = sorted(set([start] + [t for t in times if start <= t <= end] + [end]))
        gaps = [(a, b) for a, b in zip(pts, pts[1:]) if b - a > max_gap]
        if not gaps:
            break
        a, b = max(gaps, key=lambda g: g[1] - g[0])
        t = round((a + b) / 2, 2)
        clip.setdefault("sfx", []).append({
            "time": t,
            "file": RHYTHM_SFX[i % len(RHYTHM_SFX)],
            "sync_word": "",
            "position": "on",
            "max_s": 0.5,
            "loudness": "soft",
            "why": "rhythm beat (plan_edit --fill-sfx)",
        })
        times.append(t)
        added.append(t)
    return added


def apply_no_broll(clip):
    """Remove all cutaway_video events, add up to 2 non-clashing zoom_punch events, and fill SFX rhythm."""
    events = clip.get("events") or []
    removed = [e for e in events if e.get("type") == "cutaway_video"]
    keep = [e for e in events if e.get("type") != "cutaway_video"]
    existing_punches = [float(e["time"]) for e in keep if e.get("type") == "zoom_punch" and e.get("time") is not None]
    added_punches = 0
    for e in removed:
        if added_punches >= 2:
            break
        t = float(e.get("time") or 0.0)
        if any(abs(t - pt) < 1.5 for pt in existing_punches):
            continue
        keep.append({
            "type": "zoom_punch",
            "time": round(t, 2),
            "sync_word": e.get("sync_word", ""),
            "position": "on",
            "duration_s": 0.8,
            "content": "1.08",
            "source_time": -1,
            "screen_x": 0,
            "screen_y": 0,
            "sfx_file": "",
            "copies": f"punch-in replacing b-roll on '{e.get('sync_word', '')}' (no-broll mode)",
        })
        existing_punches.append(t)
        added_punches += 1
    if len(existing_punches) < 2:
        start = float(clip.get("trim_start") or 0.0)
        end = float(clip.get("trim_end") or 15.0)
        dur = max(0.0, end - start)
        for frac in (0.28, 0.62):
            if len(existing_punches) >= 2 or dur < 5.0:
                break
            t = round(start + dur * frac, 2)
            if any(abs(t - pt) < 1.5 for pt in existing_punches):
                continue
            keep.append({
                "type": "zoom_punch",
                "time": t,
                "sync_word": "",
                "position": "on",
                "duration_s": 0.8,
                "content": "1.08",
                "source_time": -1,
                "screen_x": 0,
                "screen_y": 0,
                "sfx_file": "",
                "copies": "rhythm punch-in (no-broll mode)",
            })
            existing_punches.append(t)
            added_punches += 1
    clip["events"] = keep
    sfx_added = apply_fill_sfx(clip)
    notes = clip.setdefault("skipped_for_rules", [])
    note = "no b-roll (no-broll preset: zoom punches + rhythm sfx)"
    if note not in notes:
        notes.append(note)
    return len(removed), added_punches, sfx_added


def summarize_plan(plan, path):
    """Compact human/low-model-readable summary of a plan (replaces reading raw 400-line JSON)."""
    c = plan["clips"][0]
    lines = [
        f"Plan: {path} (v{plan_schema.version(plan)}, {plan.get('template', '?')}/{plan.get('style', '?')})",
        f"  Hook:  {c.get('hook_text', '')}",
        f"  Title: {c.get('title', '')} ({len(c.get('title', ''))} chars)",
        f"  Trim:  {c.get('trim_start', 0)}s -> {c.get('trim_end', '?')}s",
    ]
    if c.get("no_music") and not c.get("preview_song"):
        lines.append("  Music: none (no_music=true)")
    elif c.get("preview_song"):
        ps = c["preview_song"]
        lines.append(f"  Music: preview_song={ps.get('file')} (start={ps.get('start_s', 0)}s, vs_voice={ps.get('vs_voice_db', -10)}dB)")
    elif c.get("music_file"):
        lines.append(f"  Music: baked={c.get('music_file')} (start={c.get('music_start_s', 0)}s)")
    if c.get("hook_y") is not None or c.get("caption_y") is not None:
        lines.append(f"  Layout: hook_y={c.get('hook_y')} caption_y={c.get('caption_y')}")
    brolls = [e for e in (c.get("events") or []) if e.get("type") == "cutaway_video"]
    cards = [e for e in (c.get("events") or []) if e.get("type") == "photo_card"]
    punches = [e for e in (c.get("events") or []) if e.get("type") == "zoom_punch"]
    emojis = [e for e in (c.get("events") or []) if e.get("type") == "emoji_popup"]
    lines.append(
        f"  Highlights: hook={c.get('hook_highlight_words') or []} hook2={c.get('hook_highlight_words2') or []} "
        f"captions={c.get('highlight_words') or []}"
    )
    lines.append(
        f"  Look: sharpen={c.get('sharpen')} vivid_colour={c.get('vivid_colour')} denoise={c.get('denoise')}"
    )
    lines.append(
        f"  Events: {len(cards)} photo_card, {len(brolls)} b-roll, {len(punches)} zoom_punch, "
        f"{len(emojis)} emoji_popup, {len(c.get('sfx') or [])} sfx"
    )
    for i, e in enumerate(brolls, 1):
        lines.append(f"    b-roll #{i}: {e.get('time')}s ({e.get('duration_s')}s) word='{e.get('sync_word', '')}' file={Path(str(e.get('file', ''))).name}")
    for i, r in enumerate(c.get("reframe") or [], 1):
        lines.append(f"    reframe #{i}: {r.get('start')}-{r.get('end')}s x={r.get('subject_x')} scale={r.get('scale')} oy={r.get('offset_y')}")
    if c.get("word_fixes"):
        lines.append("  Word fixes: " + "; ".join(f"{w.get('start')}s '{w.get('heard')}'->'{w.get('said')}'" for w in c["word_fixes"]))
    if c.get("keep_pauses"):
        lines.append("  Keep pauses: " + ", ".join(f"{p['start']}-{p['end']}s" for p in c["keep_pauses"]))
    if c.get("cut_out"):
        lines.append("  Cut out: " + ", ".join(f"{p['start']}-{p['end']}s" for p in c["cut_out"]))
    return "\n".join(lines)


def patch_plan(plan, a):
    """Apply CLI mutations in-place to a loaded, validated plan dict. Returns list of change notes."""
    c = plan["clips"][0]
    changes = []

    if a.hook is not None:
        clean_hook = _clean_text(a.hook)
        fixed_hook, emoji_note = _fix_emoji(clean_hook)
        old_hook_flat = c.get("hook_text", "").replace(" / ", " ").strip()
        c["hook_text"] = _split_hook(fixed_hook)
        changes.append(f"hook_text -> {c['hook_text']!r}" + (f" ({emoji_note})" if emoji_note else ""))
        # Keep title synced if no explicit --title was passed and title began with old hook
        if a.title is None and old_hook_flat and c.get("title", "").startswith(old_hook_flat):
            c["title"] = fixed_hook + c["title"][len(old_hook_flat):]
            changes.append(f"title synced -> {c['title']!r} ({len(c['title'])} chars)")

    if a.title is not None:
        c["title"] = _clean_text(a.title)
        warn = " [WARNING: >100 chars!]" if len(c["title"]) > 100 else ""
        changes.append(f"title -> {c['title']!r} ({len(c['title'])} chars){warn}")

    if a.caption is not None:
        c["caption"] = _clean_text(a.caption)
        changes.append("caption updated")

    if a.l3vel3_labels:
        start = a.trim_start if a.trim_start is not None else float(c["trim_start"])
        end = a.trim_end if a.trim_end is not None else float(c["trim_end"])
        duration = end - start
        cta_y = a.l3vel3_cta_y if a.l3vel3_cta_y is not None else (0.15 if a.caption_y is not None else 0.205)
        layout = (
            ("Shop LV3.com", "pole", 48, 0.0, cta_y),
            ("Ad", "chip", 42, -0.419, -0.297),
        )
        texts = {label[0] for label in layout}
        events = [event for event in c.get("events", [])
                  if event.get("type") != "label" or event.get("content") not in texts]
        for content, box, size, x, y in layout:
            events.append({
                "type": "label", "time": start, "duration_s": duration, "max_s": duration,
                "content": content, "position": "on", "screen_x": x, "screen_y": y,
                "label_look": {"box": box, "line_px": [size]}, "pop": False, "visual": True,
            })
        c["events"] = events
        changes.append("added separate Shop LV3.com and Ad labels")

    for spec in a.word_fix:
        wf = _parse_word_fix(spec)
        fixes = c.setdefault("word_fixes", [])
        fixes[:] = [x for x in fixes if abs(float(x.get("start", -99)) - wf["start"]) > 0.15]
        fixes.append(wf)
        changes.append(f"word_fix {wf['start']}s: '{wf['heard']}' -> '{wf['said']}'")

    if a.no_broll:
        n_rem, n_punch, sfx_t = apply_no_broll(c)
        c["broll_optional"] = True
        changes.append(f"no_broll: removed {n_rem} cutaway_video, added {n_punch} zoom_punch, added {len(sfx_t)} sfx")
    elif a.drop_broll:
        brolls = [e for e in (c.get("events") or []) if e.get("type") == "cutaway_video"]
        to_drop = set()
        for target in a.drop_broll:
            if target.isdigit():
                idx = int(target) - 1
                if 0 <= idx < len(brolls):
                    to_drop.add(id(brolls[idx]))
                else:
                    raise ValueError(f"--drop-broll {target}: only {len(brolls)} b-roll piece(s) in plan")
            else:
                low = target.lower()
                matched = [e for e in brolls if low in str(e.get("sync_word", "")).lower() or low in str(e.get("file", "")).lower()]
                if not matched:
                    raise ValueError(f"--drop-broll {target!r}: no matching b-roll piece")
                for e in matched:
                    to_drop.add(id(e))
        c["events"] = [e for e in (c.get("events") or []) if id(e) not in to_drop]
        changes.append(f"dropped {len(to_drop)} b-roll piece(s)")

    if a.drop_card:
        before = len(c.get("events") or [])
        c["events"] = [e for e in (c.get("events") or []) if e.get("type") != "photo_card"]
        changes.append(f"dropped {before - len(c['events'])} photo_card event(s)")

    if a.card_y is not None or a.card_size is not None:
        cards = [e for e in (c.get("events") or []) if e.get("type") == "photo_card"]
        if not cards:
            raise ValueError("no photo_card event in plan to adjust")
        for card in cards:
            if a.card_y is not None:
                card["screen_y"] = a.card_y
            if a.card_size is not None:
                card["size"] = a.card_size
        changes.append(f"photo_card updated (screen_y={cards[0].get('screen_y')}, size={cards[0].get('size')})")

    if a.no_music:
        c["no_music"] = True
        c.pop("preview_song", None)
        c["music_file"] = None
        changes.append("music removed (no_music=true)")
    elif a.music is not None:
        resolved = music_presets.resolve_music(a.music, start_s=a.music_start, vs_voice_db=a.music_vs_original)
        song_path = resolved["file"]
        start_s = resolved["start_s"]
        if a.baked_music:
            c["no_music"] = False
            c["music_file"] = song_path
            c["music_start_s"] = start_s
            changes.append(f"music_file -> {song_path} (start={start_s}s)")
        else:
            ps = c.setdefault("preview_song", {})
            ps["file"] = song_path
            ps["start_s"] = start_s
            ps["vs_voice_db"] = resolved["vs_voice_db"]
            if a.music_vs_original is not None:
                ps["vs_voice_lufs"] = a.music_vs_original
            ps["loop"] = True
            ps["duck"] = False
            ps.pop("hush", None)
            c["in_app_song"] = resolved["in_app_song"]
            tag = f" [preset:{resolved['preset']}]" if resolved.get("preset") else ""
            changes.append(f"preview_song -> {song_path} (start={ps['start_s']}s){tag}")

    if a.logo is not None:
        parts = a.logo.split(":")
        # Handle Windows drive paths like C:\foo\bar.png:0.04:0.205:0.26
        if len(parts) >= 2 and len(parts[0]) == 1 and parts[0].isalpha():
            fpath = parts[0] + ":" + parts[1]
            rest = parts[2:]
        else:
            fpath = parts[0]
            rest = parts[1:]
        lb = dict(c.get("logo_badge") or {})
        if fpath:
            lb["file"] = Path(fpath).resolve().as_posix()
        if len(rest) >= 1 and rest[0]:
            lb["left"] = float(rest[0])
        if len(rest) >= 2 and rest[1]:
            lb["top"] = float(rest[1])
        if len(rest) >= 3 and rest[2]:
            lb["width"] = float(rest[2])
        lb.setdefault("shadow", True)
        c["logo_badge"] = lb
        changes.append(f"logo_badge -> {Path(lb['file']).name} (left={lb.get('left', 0.04)}, top={lb.get('top', 0.205)}, width={lb.get('width', 0.26)})")

    for flag, key in [
        (a.hook_y, "hook_y"), (a.caption_y, "caption_y"),
        (a.hook_size, "hook_size"), (a.caption_size, "caption_size"),
        (a.trim_start, "trim_start"), (a.trim_end, "trim_end"),
        (a.band_bottom, "band_bottom"),
        (a.band_top, "band_top"),
    ]:
        if flag is not None:
            c[key] = flag
            changes.append(f"{key} -> {flag}")

    for spec in a.keep_pause:
        s, e, _ = _parse_range(spec)
        c.setdefault("keep_pauses", []).append({"start": s, "end": e})
        changes.append(f"keep_pauses += {s}-{e}s")

    for spec in a.cut_out:
        s, e, why = _parse_range(spec)
        c.setdefault("cut_out", []).append({"start": s, "end": e, "why": why or "owner tweak (plan_edit)"})
        changes.append(f"cut_out += {s}-{e}s")

    if a.reframe_set is not None:
        c["reframe"] = _parse_reframe_set(a.reframe_set)
        changes.append(f"reframe replaced with {len(c['reframe'])} shot segment(s)")

    for spec in a.reframe:
        idx, updates = _parse_reframe(spec)
        reframes = c.get("reframe") or []
        if not (1 <= idx <= len(reframes)):
            raise ValueError(f"--reframe {idx}: plan has {len(reframes)} reframe segment(s)")
        reframes[idx - 1].update(updates)
        changes.append(f"reframe #{idx} updated: {updates}")

    if a.highlight:
        c["highlight_words"] = _parse_words(a.highlight)
        changes.append(f"highlight_words -> {c['highlight_words']}")

    if a.hook_highlight:
        c["hook_highlight_words"] = _parse_words(a.hook_highlight)
        changes.append(f"hook_highlight_words -> {c['hook_highlight_words']}")

    if a.hook_highlight2:
        c["hook_highlight_words2"] = _parse_words(a.hook_highlight2)
        changes.append(f"hook_highlight_words2 -> {c['hook_highlight_words2']}")

    for spec in a.zoom_punch:
        ev = _parse_zoom_punch(spec)
        c.setdefault("events", []).append(ev)
        changes.append(f"zoom_punch += {ev['time']}s ({ev['duration_s']}s, x{ev['content']}, word='{ev['sync_word']}')")

    for spec in a.emoji_popup:
        ev = _parse_emoji_popup(spec)
        c.setdefault("events", []).append(ev)
        changes.append(f"emoji_popup += {ev['time']}s {ev['content']} ({ev['duration_s']}s, word='{ev['sync_word']}')")

    if a.clean_look:
        c["sharpen"] = 1.0
        c["vivid_colour"] = 0
        c["denoise"] = False
        if isinstance(c.get("preview_song"), dict):
            c["preview_song"].pop("hush", None)
        changes.append("clean_look applied (sharpen=1.0, vivid_colour=0, denoise=False, no music hush)")

    if a.fill_sfx and not a.no_broll:
        sfx_t = apply_fill_sfx(c)
        changes.append(f"fill_sfx: added {len(sfx_t)} beat(s) at {sfx_t}")

    return changes


def build_parser():
    ap = argparse.ArgumentParser(description="Deterministic CLI plan patcher (UTF-8, schema-validated, versioned)")
    ap.add_argument("plan", help="Path to plan JSON file")
    ap.add_argument("--show", action="store_true", help="Print a concise summary of the plan")
    ap.add_argument("--hook", help="Set hook_text (auto-splits lines & checks emoji)")
    ap.add_argument("--title", help="Set YouTube title")
    ap.add_argument("--caption", help="Set platform description")
    ap.add_argument("--l3vel3-labels", action="store_true", help="Add the campaign's pole CTA and Ad chip")
    ap.add_argument("--l3vel3-cta-y", type=float, help="Set the pole CTA's vertical center relative to the frame center")
    ap.add_argument("--band-bottom", type=float, help="Set the picture's lower edge as a fraction of frame height")
    ap.add_argument("--band-top", type=float, help="Set the picture's upper edge as a fraction of frame height")
    ap.add_argument("--word-fix", action="append", default=[], help="START:heard=said (repeatable)")
    ap.add_argument("--drop-broll", action="append", default=[], help="1-based b-roll index or word/filename substring (repeatable)")
    ap.add_argument("--no-broll", action="store_true", help="Remove all cutaway_video, add zoom punches + rhythm SFX")
    ap.add_argument("--drop-card", action="store_true", help="Remove photo_card event")
    ap.add_argument("--card-y", type=float, help="Set photo_card screen_y")
    ap.add_argument("--card-size", type=float, help="Set photo_card size")
    ap.add_argument("--music", help="Set preview_song audio file path (or music_file with --baked-music)")
    ap.add_argument("--music-start", type=float, help="Music start_s in seconds")
    ap.add_argument("--music-vs-original", type=float, help="Preview music level in dB relative to the original edit audio")
    ap.add_argument("--baked-music", action="store_true", help="Write --music to music_file instead of preview_song")
    ap.add_argument("--no-music", action="store_true", help="Disable music completely")
    ap.add_argument("--hook-y", type=float, help="Set hook_y")
    ap.add_argument("--caption-y", type=float, help="Set caption_y")
    ap.add_argument("--hook-size", type=float, help="Set hook_size")
    ap.add_argument("--caption-size", type=float, help="Set caption_size")
    ap.add_argument("--trim-start", type=float, help="Set trim_start (seconds)")
    ap.add_argument("--trim-end", type=float, help="Set trim_end (seconds)")
    ap.add_argument("--keep-pause", action="append", default=[], help="Protect pause/word tail: START-END (repeatable)")
    ap.add_argument("--cut-out", action="append", default=[], help="Cut range: START-END[:why] (repeatable)")
    ap.add_argument("--reframe", action="append", default=[], help="IDX:key=val,key=val (1-based segment, repeatable)")
    ap.add_argument("--reframe-set", help="Replace all reframe segments: '0-3.36:0.62:1.0;3.36-8.0:0.34:1.18'")
    ap.add_argument("--highlight", "--highlight-words", dest="highlight", action="append", default=[],
                    help="Caption red highlight word(s), comma-separated or repeatable")
    ap.add_argument("--hook-highlight", action="append", default=[], help="Primary colored hook word(s), comma-separated or repeatable")
    ap.add_argument("--hook-highlight2", action="append", default=[], help="Secondary colored hook word(s), comma-separated or repeatable")
    ap.add_argument("--zoom-punch", action="append", default=[], help="Add zoom_punch: TIME[:WORD[:DUR[:SCALE]]] (repeatable)")
    ap.add_argument("--emoji-popup", action="append", default=[], help="Add emoji_popup: TIME:EMOJI[:WORD[:DUR]] (repeatable)")
    ap.add_argument("--logo", help="Set logo_badge: FILE[:LEFT:TOP:WIDTH] (e.g. aspire-ishowspeed/brand/aspire-logo-white.png:0.04:0.205:0.26)")
    ap.add_argument("--clean-look", action="store_true", help="Apply clean Epiphany look (sharpen=1.0, vivid_colour=0, denoise=False, no music hush)")
    ap.add_argument("--fill-sfx", action="store_true", help="Fill silent SFX gaps (>2.4s) with soft rhythm hits")
    ap.add_argument("--autofix", nargs=2, metavar=("CAMPAIGN", "CLIP"),
                    help="After saving, run prebuild.py <campaign> <clip> --plan <plan> --autofix")
    return ap


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = build_parser().parse_args(argv)
    plan_path = Path(a.plan).resolve()
    if not plan_path.is_file():
        print(f"ERROR: plan not found: {plan_path}", file=sys.stderr)
        sys.exit(1)
    import tools_lock
    if plan_path.parent.name == "clips" and plan_path.parent.parent.name == "previews":
        campaign = plan_path.parent.parent.parent.name
        with tools_lock.exclusive(ROOT / ".cache" / "workflow" / campaign / "edit.lock"):
            return edit(a, plan_path)
    return edit(a, plan_path)


def edit(a, plan_path):
    from tools_lock import atomic_write
    raw = plan_path.read_text(encoding="utf-8")
    plan = plan_schema.validate_or_die(json.loads(raw), plan_path, raw)

    try:
        changes = patch_plan(plan, a)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    if changes:
        plan_schema.validate_or_die(plan, plan_path)
        bak = plan_path.with_suffix(plan_path.suffix + ".bak")
        shutil.copy2(plan_path, bak)
        v = plan_schema.bump(plan)
        atomic_write(plan_path, json.dumps(plan, indent=2, ensure_ascii=False))
        print(f"plan v{v} saved: {plan_path} (backup: {bak.name})")
        for ch in changes:
            print(f"  - {ch}")
        if a.autofix:
            camp, clip = a.autofix
            cmd = [sys.executable, "-X", "utf8", str(ROOT / "prebuild.py"), camp, clip, "--plan", str(plan_path), "--autofix"]
            print("Running:", " ".join(cmd))
            r = subprocess.run(cmd, cwd=ROOT)
            if r.returncode != 0:
                sys.exit(r.returncode)
    elif not a.show:
        print("No edits requested. Pass --show to inspect or -h for options.")

    if a.show:
        print(summarize_plan(plan, plan_path))


if __name__ == "__main__":
    main()
