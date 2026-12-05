"""Acceptance tests for the low-model-safe workflow (plan_edit, card presets, ops channels, prebuild merge, context diet).

Run: python tests/test_low_model_workflow.py
"""
import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import campaign as camp_mod  # noqa: E402
import make_clip  # noqa: E402
import plan_edit  # noqa: E402
import plan_schema  # noqa: E402
import prebuild  # noqa: E402

PY = [sys.executable, "-X", "utf8"]
BASE = json.loads((ROOT / "templates" / "standard-plan-T15.json").read_text(encoding="utf-8"))
fails = []


def check(name, cond, why=""):
    print(("OK   " if cond else "FAIL ") + name + (f" - {why}" if why and not cond else ""))
    if not cond:
        fails.append(name)


def run_py(*args):
    return subprocess.run([*PY, *map(str, args)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")


# 1. Context diet
agents_sz = (ROOT / "AGENTS.md").stat().st_size
ref_sz = (ROOT / "docs" / "rules-reference.md").stat().st_size
check("AGENTS.md slimmed to Operator Card (<=4.5 KB)", agents_sz <= 4500, f"{agents_sz} bytes")
check("docs/rules-reference.md preserves full rulebook (>=35 KB)", ref_sz >= 35000, f"{ref_sz} bytes")

# 2. plan_edit.py end-to-end CLI tests
with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    pf = td / "plan_test.json"
    pf.write_text(json.dumps(BASE, indent=2, ensure_ascii=False), encoding="utf-8")

    r = run_py("plan_edit.py", pf, "--show")
    check("plan_edit --show succeeds", r.returncode == 0 and "Hook:" in r.stdout and "b-roll #1" in r.stdout, r.stderr or r.stdout[:120])

    r = run_py(
        "plan_edit.py", pf,
        "--hook", "Why Prime sales actually crashed 🔥",
        "--word-fix", "4.2:yeah=he had",
        "--drop-broll", "1",
        "--hook-y", "0.14",
        "--caption-y", "0.72",
        "--keep-pause", "4.1-4.5",
        "--cut-out", "12.0-12.4:filler",
        "--reframe", "1:subject_x=0.52,scale=1.18",
        "--music", "songs/custom.m4a", "--music-start", "12.5",
    )
    check("plan_edit multi-flag patch succeeds", r.returncode == 0 and "plan v1 saved" in r.stdout, r.stderr or r.stdout[:200])
    check("plan_edit creates .bak backup", (td / "plan_test.json.bak").is_file())

    edited = json.loads(pf.read_text(encoding="utf-8"))
    check("edited plan validates clean with plan_schema", not plan_schema.validate(edited), str(plan_schema.validate(edited)))
    c0 = edited["clips"][0]
    check("hook auto-split and UTF-8 emoji intact", " / " in c0["hook_text"] and "🔥" in c0["hook_text"], c0["hook_text"])
    check("word_fix matches word_check schema", c0["word_fixes"][-1] == {"start": 4.2, "heard": "yeah", "said": "he had"}, str(c0["word_fixes"]))
    check("keep_pause and cut_out typed floats", c0["keep_pauses"][-1] == {"start": 4.1, "end": 4.5} and c0["cut_out"][-1]["start"] == 12.0)
    check("reframe #1 updated with floats", c0["reframe"][0]["subject_x"] == 0.52 and c0["reframe"][0]["scale"] == 1.18)
    check("preview_song updated without hush", c0["preview_song"]["file"] == "songs/custom.m4a" and "hush" not in c0["preview_song"])

    # --no-broll + --no-music
    r2 = run_py("plan_edit.py", pf, "--no-broll", "--no-music")
    check("plan_edit --no-broll --no-music succeeds", r2.returncode == 0 and "plan v2 saved" in r2.stdout, r2.stderr or r2.stdout[:200])
    edited2 = json.loads(pf.read_text(encoding="utf-8"))
    check("no-broll plan validates clean", not plan_schema.validate(edited2), str(plan_schema.validate(edited2)))
    c2 = edited2["clips"][0]
    check("all cutaway_video removed", not any(e["type"] == "cutaway_video" for e in c2["events"]))
    check("zoom_punch events present after --no-broll", any(e["type"] == "zoom_punch" for e in c2["events"]))
    check("no_music removes preview_song", c2["no_music"] is True and "preview_song" not in c2)

    # Bad key / bad index fails cleanly without corrupting
    v_before = edited2["version"]
    r_bad = run_py("plan_edit.py", pf, "--reframe", "1:crop_left=0.2")
    check("invalid reframe key exits 1", r_bad.returncode == 1 and "unknown reframe key" in r_bad.stderr)
    check("plan unchanged after error", json.loads(pf.read_text(encoding="utf-8"))["version"] == v_before)

# 3. card.json edit_preset + make_clip.card_preset
with tempfile.TemporaryDirectory() as td:
    fake_camp = Path(td) / "test-camp"
    (fake_camp / "campaign-rules").mkdir(parents=True)
    (fake_camp / "campaign-rules" / "rules.md").write_text("YouTube Shorts only. Episode footage only. Include #test.", encoding="utf-8")
    draft = camp_mod.draft_card(fake_camp)
    check("draft_card detects no_broll from 'episode footage only'", draft["edit_preset"]["no_broll"] is True)
    p = make_clip.card_preset({"edit_preset": {"no_broll": True, "default_music": "track.m4a", "music_start_s": 5}})
    check("make_clip.card_preset parses edit_preset", p["no_broll"] and p["default_music"] == "track.m4a" and p["music_start_s"] == 5.0)
    p2 = make_clip.card_preset({"no_broll": True, "no_music": True})
    check("make_clip.card_preset supports top-level shorthands", p2["no_broll"] and p2["no_music"])

# 4. prebuild.apply_fixes reframe_merge across non-cut switch
p_merge = copy.deepcopy(BASE)["clips"][0]
p_merge["reframe"] = [
    {"start": 0.0, "end": 5.0, "subject_x": 0.5, "scale": 1.1},
    {"start": 5.0, "end": 12.0, "subject_x": 0.5, "scale": 1.1},
]
done = prebuild.apply_fixes(p_merge, [("reframe_merge", (0, 1), "merge", 5.0)])
check("prebuild.apply_fixes merges non-cut reframe segments",
      len(p_merge["reframe"]) == 1 and p_merge["reframe"][0]["end"] == 12.0 and any("merged" in d for d in done),
      f"{p_merge['reframe']} {done}")

# 5. ops.py exact commands (yt-dlp & channels)
with tempfile.TemporaryDirectory() as td:
    # Use an existing campaign if present, else test cmd_channels directly on a temp dir
    fake_camp = Path(td) / "demo-camp"
    (fake_camp / "resource-materials").mkdir(parents=True)
    (fake_camp / "resource-materials" / "videos.txt").write_text("https://www.youtube.com/watch?v=dQw4w9WgXcQ\n", encoding="utf-8")
    import io
    import contextlib
    import ops
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ops.cmd_channels(fake_camp)
    ch_out = buf.getvalue()
    check("ops.cmd_channels lists Chrome profiles and exact post-confirm cmds",
          "jeromeclipping01" in ch_out and "jeromeclipping03" in ch_out
          and "campaign.py ip" in ch_out and "campaign.py check" in ch_out and "cr_submit.py" in ch_out,
          ch_out[:200])
    check("ops.cmd_channels never prints secrets", "access_token" not in ch_out and "refresh_token" not in ch_out)

    # Test ops.cmd_next prints exact yt-dlp when claimed + card approved + live-checked + no topics
    import time
    (fake_camp / ".claim").write_text(json.dumps({"by": "test", "time": time.time()}), encoding="utf-8")
    (fake_camp / "card.json").write_text(json.dumps({
        "campaign": "demo-camp", "approved_by_owner": True, "live_checked_at": time.time(),
    }), encoding="utf-8")
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        ops.cmd_next(fake_camp, "test")
    nxt_out = buf2.getvalue()
    check("ops.cmd_next prints exact yt-dlp download command when no scan yet",
          "yt-dlp -f" in nxt_out and "gemini_watch.py" in nxt_out and "topic_scan.py" in nxt_out,
          nxt_out[:200])

    # Test ops.cmd_done HARD-BLOCKS when a live upload is unsubmitted on Content Rewards
    (fake_camp / ".task").write_text(json.dumps({"pick": 1}), encoding="utf-8")
    camp_mod.log(fake_camp, "live", "https://www.youtube.com/shorts/dQw4w9WgXcQ")
    buf3 = io.StringIO()
    with contextlib.redirect_stdout(buf3):
        ops.cmd_done(fake_camp, by="test")
    done_blocked = buf3.getvalue()
    check("ops.cmd_done BLOCKS clearing task when a live upload is unsubmitted on CR",
          "STOP: CANNOT finish" in done_blocked and "cr_submit.py" in done_blocked and (fake_camp / ".task").is_file(),
          done_blocked[:200])

    # Once submitted is logged, ops.cmd_done clears the task cleanly
    camp_mod.log(fake_camp, "submitted", "https://www.youtube.com/shorts/dQw4w9WgXcQ")
    buf4 = io.StringIO()
    with contextlib.redirect_stdout(buf4):
        ops.cmd_done(fake_camp, by="test")
    check("ops.cmd_done clears task once live upload is submitted on CR",
          "Scope card cleared" in buf4.getvalue() and not (fake_camp / ".task").is_file(),
          buf4.getvalue()[:200])

print()
if fails:
    print(f"FAIL: {len(fails)} problem(s): " + ", ".join(fails))
    sys.exit(1)
print("PASS: low-model workflow acceptance criteria (plan_edit, card presets, ops exact cmds, prebuild merge, context diet)")
