"""Unit tests for quality gates in gemini_watch, music_presets, plan_edit, and make_clip.

Run: python tests/test_quality_gates.py
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import gemini_watch as gw  # noqa: E402
import make_clip as mc  # noqa: E402
import music_presets as mp  # noqa: E402
import plan_edit as pe  # noqa: E402
import plan_schema as ps  # noqa: E402

REF_PLAN = ROOT / "templates" / "standard-plan-T15.json"


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"OK   {msg}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # 1. Music presets: viral drop timestamps never guessed
    mr = mp.resolve_music("memory-reboot")
    check(mr["preset"] == "memory-reboot" and mr["start_s"] == 145.0, "memory-reboot resolves to 145.0s drop")
    mr_alias = mp.resolve_music("emotional")
    check(mr_alias["preset"] == "memory-reboot" and mr_alias["start_s"] == 145.0, "mood alias 'emotional' resolves to memory-reboot 145.0s")
    mr_path = mp.resolve_music("C:/Users/tegra/Videos/whop-clipping/benchmarks/broll/song-memory-reboot/BX7exLYSEy8.m4a")
    check(mr_path["start_s"] == 145.0, "raw BX7exLYSEy8.m4a path auto-fills 145.0s drop")
    mr_override = mp.resolve_music("memory-reboot", start_s=150.5)
    check(mr_override["start_s"] == 150.5, "explicit start_s overrides preset default")

    rw = mp.resolve_music("runway")
    check(rw["preset"] == "runway" and rw["start_s"] == 15.0, "runway resolves to 15.0s drop")
    rw_alias = mp.resolve_music("funny")
    check(rw_alias["preset"] == "runway" and rw_alias["start_s"] == 15.0, "mood alias 'funny' resolves to runway 15.0s")

    lib = mp.resolve_music("misdirection")
    check("Misdirection" in lib["file"] and lib["start_s"] == 16.0, "audio-library track resolves beat_start_s from music.json")

    # 2. gemini_watch: multilingual whisper spec + strict Python Anti-Jail tier + dedup
    check(gw.whisper_spec("en") == ("base.en", "en"), "lang=en uses ultra-fast base.en")
    check(gw.whisper_spec("auto") == ("small", None), "lang=auto uses multilingual small")
    check(gw.whisper_spec("fr") == ("small", "fr"), "lang=fr uses multilingual small with language='fr'")

    check(gw.enforce_tier(9.0) == "S", "score 9.0 -> Tier S")
    check(gw.enforce_tier(8.5) == "S", "score 8.5 -> Tier S")
    check(gw.enforce_tier(8.4) == "A", "score 8.4 -> Tier A (not S)")
    check(gw.enforce_tier(7.5) == "A", "score 7.5 -> Tier A")
    check(gw.enforce_tier(7.4) == "DROP", "score 7.4 -> DROP")

    deduped = gw.dedupe_candidates([
        {"start_s": 100.0, "end_s": 114.0, "score": 8.0, "quote": "a"},
        {"start_s": 102.0, "end_s": 115.0, "score": 9.1, "quote": "b"},
        {"start_s": 220.0, "end_s": 233.0, "score": 8.7, "quote": "c"},
    ])
    check(len(deduped) == 2 and deduped[0]["quote"] == "b", "dedupe_candidates collapses overlap keeping higher score")

    # 3. plan_edit: viral music preset, --highlight-words alias, --reframe-set, literal \n sanitization
    plan = json.loads(REF_PLAN.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        pfile = Path(tmp) / "test_plan.json"
        pfile.write_text(json.dumps(plan, indent=2), encoding="utf-8")

        args = pe.build_parser().parse_args([
            str(pfile),
            "--hook", "Line one\\nLine two 🔥",
            "--title", "Clean title\\nNo escapes #shorts",
            "--music", "memory-reboot",
            "--highlight-words", "calm,memory,take",
            "--reframe-set", "0-3.36:0.62:1.0;3.36-8.0:0.34:1.18:-0.04",
            "--logo", "aspire-ishowspeed/brand/aspire-logo-white.png:0.04:0.205:0.26",
            "--no-broll",
            "--clean-look",
        ])
        patched = copy.deepcopy(plan)
        changes = pe.patch_plan(patched, args)
        c = patched["clips"][0]
        check("\\n" not in c["hook_text"] and "\\n" not in c["title"], "literal \\n stripped from hook and title")
        check(c["preview_song"]["start_s"] == 145.0, "plan_edit --music memory-reboot sets 145.0s drop")
        check(c["highlight_words"] == ["calm", "memory", "take"], "--highlight-words alias works")
        check(c["logo_badge"]["width"] == 0.26 and c["logo_badge"]["shadow"] is True, "plan_edit --logo sets crisp logo_badge")
        check(len(c["reframe"]) == 2 and c["reframe"][1]["subject_x"] == 0.34 and c["reframe"][1]["offset_y"] == -0.04,
              "--reframe-set replaces reframe segments cleanly")
        check(not any(e.get("type") == "cutaway_video" for e in c["events"]), "--no-broll removes all cutaway_video")
        check(c["sharpen"] == 1.0 and c["vivid_colour"] == 0 and c["denoise"] is False, "--clean-look enforces HD natural look")
        check(len(ps.validate(patched)) == 0, "patched plan passes plan_schema.validate()")

    # 4. make_clip: B-roll off by default, clean look, viral music preset wiring, universal adaptive pacing
    check(mc.clip_pacing([], 12.0)[0] == "visual", "0 words / 12s -> adaptive visual pacing")
    check(mc.clip_pacing([{"w": "hi"}] * 15, 14.0)[0] == "cinematic", "15 words / 14s (1.07 w/s) -> adaptive cinematic pacing")
    check(mc.clip_pacing([{"w": "hi"}] * 36, 14.0)[0] == "fast_talk", "36 words / 14s (2.57 w/s) -> adaptive fast_talk pacing")

    card = {"campaign": "test", "on_screen_must_have": [], "title_must_have": ["#shorts"], "edit_preset": {"no_broll": True, "no_photo_card": True, "default_music": "runway"}}
    draft = copy.deepcopy(plan["clips"][0])
    fast_words = {
        "path": ROOT / "templates" / "standard-plan-T15.json",
        "dur": 2.5,
        "words": [
            {"w": "Never", "s": 0.1, "e": 0.4, "p": 0.99},
            {"w": "underestimate", "s": 0.5, "e": 1.1, "p": 0.99},
            {"w": "quiet", "s": 1.2, "e": 1.6, "p": 0.99},
            {"w": "people", "s": 1.7, "e": 2.0, "p": 0.99},
            {"w": "ever.", "s": 2.1, "e": 2.4, "p": 0.99},
        ],
    }
    script = {"name": "test", "rank": 1, "hook": "Test hook", "lines": []}
    cut = {"pieces": [(0.0, 2.5)]}
    built_plan = mc.make_plan(ROOT, card, script, cut, {"events": [{"type": "cutaway_video", "file": "x.mp4", "sync_word": "quiet", "duration_s": 2.0}], "pieces": []}, draft, fast_words, "Test hook 🔥", None, "Test")
    check(not any(e.get("type") == "cutaway_video" for e in built_plan["events"]), "make_plan skips b-roll when no_broll=True")
    check(not any(e.get("type") == "photo_card" for e in built_plan["events"]), "make_plan skips photo_card when no_photo_card=True")
    check(built_plan["preview_song"]["start_s"] == 15.0, "make_plan resolves card default_music='runway' to 15.0s drop")
    check(built_plan["sharpen"] == 1.0 and built_plan["vivid_colour"] == 0 and built_plan["denoise"] is False, "make_plan enforces clean look")
    check(built_plan["words_per_caption"] == 1 and built_plan["caption_on_word"] is True, "fast_talk pacing enforces 1-word synced captions")
    check(all(r.get("adjust") == {} and "sharpen" not in r for r in built_plan.get("reframe") or []), "make_plan clears reframe sharpen/adjust")

    # 5. Universal adaptive cinematic & visual pacing (ZERO --movie flag or genre keywords needed!)
    import edit_from_reference as ed
    generic_card = {
        "campaign": "any-niche",
        "on_screen_must_have": [],
        "title_must_have": ["Blade Runner 2099 is now streaming on Prime Video #PrimeVideoPartner #BladeRunner2099"],
        "edit_preset": {"no_broll": True, "no_photo_card": True, "default_music": "memory-reboot"},
    }
    slow_words = {
        "path": ROOT / "templates" / "standard-plan-T15.json",
        "dur": 12.0,
        "words": [
            {"w": "Because", "s": 2.4, "e": 2.9, "p": 0.99},
            {"w": "you", "s": 3.0, "e": 3.2, "p": 0.99},
            {"w": "lost", "s": 3.3, "e": 3.7, "p": 0.99},
            {"w": "your", "s": 3.8, "e": 4.0, "p": 0.99},
            {"w": "family", "s": 4.1, "e": 4.6, "p": 0.99},
            {"w": "your", "s": 5.5, "e": 5.8, "p": 0.99},
            {"w": "home", "s": 5.9, "e": 6.4, "p": 0.99},
            {"w": "and", "s": 7.5, "e": 7.8, "p": 0.99},
            {"w": "everything.", "s": 7.9, "e": 8.6, "p": 0.99},
        ],
    }
    slow_draft = copy.deepcopy(draft)
    slow_draft["trim_start"] = 0.0
    mplan = mc.make_plan(ROOT, generic_card, script, cut, None, slow_draft, slow_words, "Hunter Schafer's acting here is unreal 💔", None, "Ep8")
    check(mplan["movie_mode"] is True and mplan["events"] == [] and mplan["sfx"] == [], "slow pacing auto-disables podcast zooms & SFX with zero flags")
    check(mplan["trim_start"] == 2.2, "universal 0.0s hook auto-trims leading 2.4s dead silence to 2.2s")
    check(mplan["words_per_caption"] == 3 and mplan["caption_y"] == 0.14 and mplan["cut_pauses_over_s"] == 2.0,
          "cinematic pacing auto-sets 3-word captions below chin and 2.0s pause cap")
    check(len(mplan["title"]) <= 100 and "#BladeRunner2099" in mplan["title"] and not mplan["title"].startswith("Hunter "),
          "texts_for auto-fits title <= 100 chars without 1-word chop or cutting tags")
    check("here" not in mplan["hook_highlight_words"], "hook_colours skips filler word 'here'")

    silent_words = {"path": ROOT / "templates" / "standard-plan-T15.json", "dur": 14.0, "words": []}
    vplan = mc.make_plan(ROOT, generic_card, script, cut, None, copy.deepcopy(slow_draft), silent_words, "Would you get this cut? 👀", None, "Barber")
    check(vplan.get("captions_off") is True and vplan["events"] == [], "visual pacing (<0.6 w/s) sets captions_off=True and no podcast zooms")

    glitched = [{"w": "I'll", "s": 1.0, "e": 5.0, "t0": 1.0, "t1": 5.0, "piece": 0}]
    clines = ed.caption_lines(glitched, [(0.0, 10.0)], 1, 10.0, exact=True)
    check(len(clines) == 1 and (clines[0]["end"] - clines[0]["start"]) <= 1.25, "caption_lines caps glitched single-word hold <= 1.2s")

    # 6. Regression tests from 22-run stress test:
    # (a) 0.0 start_s never treated as falsy null in dedupe/judge
    zero_dedup = gw.dedupe_candidates([{"real_start_s": 0.0, "real_end_s": 12.0, "score": 9.0, "quote": "start at zero"}])
    check(len(zero_dedup) == 1 and zero_dedup[0]["real_start_s"] == 0.0, "0.0 real_start_s preserved (never falsy null)")
    # (b) make_plan never puts two SFX on the same beat (<0.35s apart)
    sfx_times = sorted(s["time"] for s in built_plan.get("sfx") or [])
    check(all(b - a >= 0.35 for a, b in zip(sfx_times, sfx_times[1:])), "make_plan has zero SFX beat collisions (<0.35s)")
    # (c) multilingual hook_colours skips French/Spanish filler stopwords ('du', 'sa', 'le', 'para')
    fr_hi, _ = mc.hook_colours("Ses chiens ont dévoré le buffet du maire 😂", "test")
    check(all(w.lower() not in ("ses", "ont", "le", "du") for w in fr_hi), f"French hook_colours skips stopwords (got {fr_hi})")
    es_hi, _ = mc.hook_colours("Quítate esa gorra para ver el cambio 😳", "test")
    check(all(w.lower() not in ("para", "el") for w in es_hi), f"Spanish hook_colours skips stopwords (got {es_hi})")

    print("\nPASS: all quality gates verified (universal signal routing, music presets, multilingual watch, strict judge, plan_edit, make_clip)")


if __name__ == "__main__":
    main()
