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

# 5. Portable handoff, scan identity, and verification (local fixtures only)
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
import time
import ops
import topic_scan
import tools_lock


def capture(fn, *args):
    buf = StringIO()
    with redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


with tempfile.TemporaryDirectory() as td:
    campaign = Path(td) / "demo-camp"
    topics = campaign / "previews" / "topics"
    topics.mkdir(parents=True)
    resource = campaign / "resource-materials"
    resource.mkdir()
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    (resource / "videos.txt").write_text(url, encoding="utf-8")
    check("start stops when the rules are missing", "save and read the full campaign rules" in
          capture(ops.cmd_next, campaign, "clip-job"))
    rules = campaign / "campaign-rules"
    rules.mkdir()
    (rules / "rules.md").write_text("YouTube Shorts. Episode footage only.", encoding="utf-8")
    first_action = capture(ops.cmd_next, campaign, "clip-job")
    check("start records the claim and drafts the card before showing one scan command",
          "ops.py scan" in first_action and ops.read_claim(campaign)["by"] == "clip-job" and camp_mod.load_card(campaign))
    card = {"approved_by_owner": True, "live_checked_at": time.time()}
    card_file = campaign / "card.json"
    card_file.write_text(json.dumps(card), encoding="utf-8")
    check("dispatcher has a single scan command", "ops.py scan" in capture(ops.cmd_next, campaign, "clip-job"))

    pick = {"name": "Approved", "rank": 1, "hook": "Original hook", "source_url": url, "lines": []}
    first = topics / "01.json"
    first.write_text(json.dumps({"scripts": [pick]}), encoding="utf-8")
    presented = capture(ops.cmd_next, campaign, "clip-job")
    check("one moment with hooks and dialogue is presented before edit approval",
          all(x in presented for x in ('--scan "01.json"', "Moment 1 of 1", "Hooks:", "Dialogue:")))
    a = SimpleNamespace(by="clip-job", scan=first.name, pick=1, hook='A "literal" hook', title=None,
                        accept=[], rest=[], broll=None)
    with patch.object(ops.fm, "find_campaign", return_value=campaign), patch.object(ops, "run_tool") as run:
        with patch.object(sys, "argv", ["ops.py", "task", campaign.name, "--by", a.by, "--scan", a.scan,
                                       "--pick", str(a.pick), "--hook", a.hook, "--build"]):
            ops.main()
        check("one approved edit action records the exact pick and starts the build",
              run.call_args.args[2] == first and a.hook in run.call_args.args)
    t = ops.load_task(campaign)
    (topics / "02.json").write_text(json.dumps({"scripts": [dict(pick, name="Wrong pick")]}), encoding="utf-8")
    with patch.object(ops, "run_tool") as run:
        ops.cmd_build(campaign)
        args = run.call_args.args
        check("a second agent resumes the exact approved scan", args[2] == first and a.hook in args)
        check("normal builds do not opt into B-roll", "--broll" not in args)

    clips = campaign / "previews" / "clips"
    clips.mkdir()
    plan = clips / "plan.json"
    plan.write_text(json.dumps({"clips": [{"title": "Approved title", "caption": "Approved description"}]}), encoding="utf-8")
    report = clips / "review.md"
    report.write_text("review", encoding="utf-8")
    export = clips / "upload.mp4"
    export.write_bytes(b"fixture")
    steps = {"plan": {"plan": str(plan)}, "build": {"upload": str(export)},
             "report": {"done": True, "report": str(report)}}
    (clips / f'clip_{t["job"]}_state.json').write_text(json.dumps(
        {"steps": steps, "plan_digest": ops.fingerprint(plan)}), encoding="utf-8")
    check("completed build waits for final approval", "show the owner" in capture(ops.cmd_next, campaign, "clip-job"))
    ops.mutate_approval(campaign, SimpleNamespace(cmd="final", file=None))
    check("approved final moves directly to channel choice", "ops.py channels" in capture(ops.cmd_next, campaign, "clip-job"))
    ops.mutate_approval(campaign, SimpleNamespace(cmd="final", file=None, channel="Fade Room Daily"))
    check("approved channel moves to upload check", "jeromeclipping03" in capture(ops.cmd_next, campaign, "clip-job"))

    with patch.object(camp_mod, "live"), patch.object(ops, "run_tool") as mock_submit:
        ops.mutate_approval(campaign, SimpleNamespace(cmd="live", url=url))
        check("recording live immediately attempts submission", mock_submit.call_args.args == ("cr_submit.py", campaign.name, url))
    camp_mod.log(campaign, "submitted", f"{url} failed")
    for i in range(31):
        camp_mod.log(campaign, "note", i)
    card_file.write_text(json.dumps(dict(card, live_checked_at=0)), encoding="utf-8")
    check("failed submission stays pending after newer rows", camp_mod.unsubmitted_live(campaign) == [url])
    other = Path(td) / "other-campaign"
    other.mkdir()
    (other / "campaign-rules").mkdir()
    (other / "campaign-rules" / "rules.md").write_text("YouTube Shorts.", encoding="utf-8")
    check("same campaign immediately recovers its pending submission",
          "cr_submit.py" in capture(ops.cmd_next, campaign, "clip-job"))
    capture(ops.cmd_next, other, "different-agent")
    check("pending upload blocks upload gates without blocking another campaign's claim",
          camp_mod.pending_uploads(other.parent) == [(campaign.name, url)]
          and ops.read_claim(other)["by"] == "different-agent")
    check("completion is blocked while verification is pending",
          "CANNOT finish" in capture(ops.cmd_done, campaign, "clip-job"))
    camp_mod.log(campaign, "submitted", "https://youtu.be/dQw4w9WgXcQ (verified)")
    check("a verified alternate URL clears the same upload", not camp_mod.unsubmitted_live(campaign))
    check("verified task archives the approved job and releases its claim",
          "Scope card cleared" in capture(ops.cmd_next, campaign, "clip-job")
          and (clips / f'{t["job"]}_completed.json').is_file() and not (campaign / ".claim").exists())

    second = dict(t, job="second")
    ops.save_task(campaign, second)
    def verify_upload(*args):
        camp_mod.log(campaign, "submitted", f"{args[-1]} (verified)")
    with patch.object(camp_mod, "live"), patch.object(ops, "run_tool", side_effect=verify_upload):
        ops.mutate_approval(campaign, SimpleNamespace(cmd="live", url="https://youtu.be/01234567890", by="clip-job"))
    check("verified immediate submission closes its task in the same command",
          not ops.task_file(campaign).exists() and (clips / "second_completed.json").is_file())

    lock = Path(td) / "edit.lock"
    with tools_lock.exclusive(lock):
        try:
            with tools_lock.exclusive(lock):
                raise AssertionError("duplicate lock succeeded")
        except SystemExit as exc:
            check("second agent cannot take the edit lock", "busy" in str(exc))

    media = Path(td) / "source.mp4"
    media.write_bytes(b"test")
    file = Path(td) / "moments.json"
    file.write_text(json.dumps({"source": str(media), "url": url, "size": media.stat().st_size,
                                "mtime_ns": media.stat().st_mtime_ns, "moments": [
        {"verified": True, "real_start_s": 30, "real_end_s": 36},
        {"verified": False, "real_start_s": 100, "real_end_s": 110}]}), encoding="utf-8")
    _, docs, _, ranges = topic_scan.verified_windows(file, [(file, "episode", url, [(25, "near"), (105, "far")])])
    check("topic scan only receives captions around verified video moments", docs[0][3] == [(25, "near")])
    check("unverified ranges cannot become picks",
          not topic_scan.inside_moment(dict(pick, lines=[{"source_start_s": 105, "source_end_s": 108}]), url, ranges))

    mock_layout = {"broll_check": {"piece": [1.2, 1.9]}, "density_per_10s": {"cuts": 5}}
    with patch.object(prebuild, "timeline", return_value=({"broll_optional": True}, [], 15, [], [], [])), \
            patch("context_clip.frame_gaps", return_value=[]):
        groups, _ = prebuild.run({}, {"path": media, "words": [], "dur": 15}, mock_layout, listen=False)
        check("source-only edits do not fail for missing optional cutaways or effects",
              groups["B-ROLL CHECK"] == [] and "DENSITY CHECK" not in groups)
        required, _ = prebuild.run({}, {"path": media, "words": [], "dur": 15}, mock_layout, listen=False,
                                   card={"edit_preset": {"require_broll": True}})
        check("campaign-required cutaways still fail if missing", bool(required["B-ROLL CHECK"]))

    with patch.object(camp_mod.fm, "find_campaign", return_value=campaign), patch("notify.send"):
        card_file.write_text(json.dumps(dict(card, vpn_country=["US", "GB"])), encoding="utf-8")
        for country in ("US", "GB", ""):
            with patch.object(camp_mod, "ip_country", return_value=country):
                check(f"YouTube IP check handles {country or 'lookup failure'}",
                      camp_mod.ip_gate(campaign.name, "before attaching", youtube=True)[0] == (country == "US"))

print()
if fails:
    print(f"FAIL: {len(fails)} problem(s): " + ", ".join(fails))
    sys.exit(1)
print("PASS: low-model workflow acceptance criteria (plan_edit, card presets, ops exact cmds, prebuild merge, context diet)")
