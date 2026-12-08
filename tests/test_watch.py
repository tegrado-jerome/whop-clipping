"""Regression tests for gemini_watch.py moment-finding & Anti-Jail Judge rails."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gemini_watch as gw


def test_prompts_wire_taste_and_no_quota():
    assert "{taste}" in gw.SPOKEN_TEXT_PROMPT, "SPOKEN_TEXT_PROMPT must inject my-taste.md"
    assert "Pull 0 to 6" in gw.SPOKEN_TEXT_PROMPT, "SPOKEN_TEXT_PROMPT must allow 0 picks"
    assert "retell" in gw.JUDGE_PROMPT, "JUDGE_PROMPT must require a 1-sentence retell"
    assert "Corporate PR" in gw.JUDGE_PROMPT, "JUDGE_PROMPT must ban corporate PR"
    assert "corporate PR" in gw.UNIVERSAL_WATCH_PROMPT, "UNIVERSAL_WATCH_PROMPT must ban corporate PR"


def test_dedupe_prefers_visually_watched():
    unwatched = {"real_start_s": 100.0, "real_end_s": 114.0, "score": 9.5, "quote": "unwatched"}
    watched = {"real_start_s": 101.0, "real_end_s": 115.0, "score": 8.0, "visual_watched": True, "quote": "watched"}
    out = gw.dedupe_candidates([unwatched, watched])
    assert len(out) == 1
    assert out[0]["quote"] == "watched", "visual_watched candidate must beat unwatched guess"


def test_attach_context():
    lines = [
        {"start": 218.0, "end": 225.0, "text": "How is the pizza in New York?"},
        {"start": 232.0, "end": 244.0, "text": "It shook me to my core."},
        {"start": 245.0, "end": 255.0, "text": "We started as an open source startup."},
    ]
    cands = [{"real_start_s": 232.0, "real_end_s": 244.0, "quote": "It shook me to my core."}]
    gw.attach_context(cands, lines, window_s=15.0)
    assert "pizza" in cands[0]["context_before"]
    assert "open source startup" in cands[0]["context_after"]


def test_judge_hard_drops_vague_retell_and_api_failure():
    cands = [{"real_start_s": 10.0, "real_end_s": 22.0, "score": 9.0, "quote": "some quote", "question": "Hook?"}]
    with mock.patch.object(gw, "bump_usage", return_value=1):
        # Empty/vague retell must hard-DROP even if LLM gave 8.8
        with mock.patch.object(gw, "call", return_value=[{"idx": 0, "judge_score": 8.8, "tier": "S", "retell": "vague", "hook": "Hook?", "judge_reason": "ok"}]):
            kept = gw.judge_moments(list(cands), "taste", "auto")
            assert kept == [], f"Expected hard-DROP for vague retell, got {kept}"

        # Judge API failure must DROP, never promote to Tier A
        with mock.patch.object(gw, "call", return_value={"error": "503", "status": 503}):
            kept = gw.judge_moments(list(cands), "taste", "auto")
            assert kept == [], f"Expected DROP on judge API failure, got {kept}"

        # Corporate PR must hard-DROP even if LLM gave 9.0 + long retell
        pr_cands = [{"real_start_s": 10.0, "real_end_s": 24.0, "score": 9.0,
                     "quote": "We continue to build a good company culture with good salaries.", "question": "Hook?"}]
        with mock.patch.object(gw, "call", return_value=[{"idx": 0, "judge_score": 9.0, "tier": "S",
                                                           "retell": "Founder talks about how nobody quit their company.", "hook": "Hook?", "judge_reason": "ok"}]):
            kept = gw.judge_moments(pr_cands, "taste", "auto")
            assert kept == [], f"Expected hard-DROP for corporate PR, got {kept}"

        # <10s fragment must hard-DROP even if LLM gave 9.0
        short_cands = [{"real_start_s": 10.0, "real_end_s": 17.5, "score": 9.0, "quote": "real short fragment", "question": "Hook?"}]
        with mock.patch.object(gw, "call", return_value=[{"idx": 0, "judge_score": 9.0, "tier": "S",
                                                           "retell": "A founder says a short sentence about work.", "hook": "Hook?", "judge_reason": "ok"}]):
            kept = gw.judge_moments(short_cands, "taste", "auto")
            assert kept == [], f"Expected hard-DROP for <10s fragment, got {kept}"


if __name__ == "__main__":
    test_prompts_wire_taste_and_no_quota()
    test_dedupe_prefers_visually_watched()
    test_attach_context()
    test_judge_hard_drops_vague_retell_and_api_failure()
    print("PASS: gemini_watch moment-finding & Anti-Jail Judge rails")
