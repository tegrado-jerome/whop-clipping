"""Self-test of the plan mutation rails: python tests/test_plan.py

Checks what has actually broken before (audit 2026-12-05): invented plan keys silently ignored
(the caption_pos / no_sfx loops), cp1252-garbled emoji in hand edits, edits silently dropped by
--accept regeneration, and the narrow hook-emoji glyph fallback. Prints PASS or FAIL.

Run it after any change to plan_schema.py, make_clip.py (plan/accept/cut paths), prebuild.py or
edit_template.py, together with tests/test_edit.py.
"""
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import plan_schema  # noqa: E402

fails = []


def check(name, cond, why=""):
    print(("OK   " if cond else "FAIL ") + name + (f" - {why}" if why and not cond else ""))
    if not cond:
        fails.append(name)


BASE = json.loads((ROOT / "templates" / "standard-plan-T15.json").read_text(encoding="utf-8"))

# --- validation -------------------------------------------------------------
check("the shipped reference plan validates", not plan_schema.validate(BASE))

p_real = copy.deepcopy(BASE)
p_real["clips"][0]["make_clip_notes"] = ["note from make_clip"]
p_real["clips"][0]["events"] = [dict(type="cutaway_video", time=2.0, duration_s=1.5, max_dur_s=1.8)]
check("make_clip_notes and prebuild max_dur_s validate", not plan_schema.validate(p_real),
      str(plan_schema.validate(p_real))[:120])

p = copy.deepcopy(BASE)
p["clips"][0]["caption_pos"] = 0.2  # the invented key from the usage analysis
check("invented clip key is caught", any("caption_pos" in x for x in plan_schema.validate(p)),
      str(plan_schema.validate(p))[:120])

p = copy.deepcopy(BASE)
p["clips"][0]["events"] = [dict(type="pop_up", time=1.0, nonsense_key=1)]
v = plan_schema.validate(p)
check("invented event type is caught", any("type 'pop_up'" in x for x in v), str(v)[:120])
check("invented event key is caught", any("nonsense_key" in x for x in v), str(v)[:120])

p = copy.deepcopy(BASE)
p["clips"][0]["reframe"] = [dict(start=0, end=2, crop_left=0.1)]
check("invented reframe key is caught", any("crop_left" in x for x in plan_schema.validate(p)))

check("mojibake text is caught", bool(plan_schema.text_problems("f\u00fcr \u00e2\u20ac\u02dc hook")),
      "cp1252-through-latin1 pairs must fail")
check("U+FFFD is caught", bool(plan_schema.text_problems("hook \ufffd")))
check("clean UTF-8 passes", not plan_schema.text_problems("Why he quit \U0001F525 caf\u00e9"))

try:
    plan_schema.validate_or_die(p, "test.json")  # p still invalid from the reframe check
    check("validate_or_die exits on an invalid plan", False, "no SystemExit raised")
except SystemExit as e:
    check("validate_or_die exits on an invalid plan", e.code == 1)

# --- version stamping / readback --------------------------------------------
p = copy.deepcopy(BASE)
v0 = plan_schema.version(p)
v1 = plan_schema.bump(p)
v2 = plan_schema.bump(p)
check("bump increments the version", v1 == v0 + 1 and v2 == v1 + 1, f"{v0} {v1} {v2}")
plan_schema.stamp(p)
check("stamp never decreases the version", p["version"] == v2)

# --- the --accept state rule (a hand-edited plan must survive an accept run) --
# make_clip clears steps from "checks" (not "plan") when only --accept changed:
# the exact block lives in main(); this guards the step table it depends on.
import make_clip  # noqa: E402
check("checks sits after plan in STEPS", make_clip.STEPS.index("plan") < make_clip.STEPS.index("checks")
      < make_clip.STEPS.index("build"))

# --- hook emoji fallback ------------------------------------------------------
hook_note = make_clip.emoji_fix("This fade is different \u3030")  # 〰 wavy dash: no emoji font glyph or narrow
check("emoji_fix returns (hook, note) with a broken glyph",
      isinstance(hook_note, tuple) and len(hook_note) == 2, str(hook_note)[:120])
hook, note = make_clip.emoji_fix("He really said this \U0001F525")  # wide emoji
check("a wide emoji hook is left alone", hook == "He really said this \U0001F525" and note == "")
hook2, note2 = make_clip.emoji_fix("no emoji here")
check("a hook with no emoji is left alone", hook2 == "no emoji here" and note2 == "")

print()
if fails:
    print(f"FAIL: {len(fails)} problem(s): " + ", ".join(fails))
    sys.exit(1)
print("PASS: plan mutation rails (validation, versions, accept-order, emoji fallback)")
