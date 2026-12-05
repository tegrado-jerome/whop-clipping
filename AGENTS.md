# Whop Clipping — Operator Card (Low-Model-Safe Default)

> **CRITICAL — NEVER FAIL THIS: AFTER EVERY UPLOAD, SUBMIT TO CONTENT REWARDS IMMEDIATELY.**
> An upload is **NEVER** done until you: (1) run `python campaign.py live "<campaign>" <url>`, (2) submit `<url>` to Content Rewards immediately (`python cr_submit.py "<campaign>" <url>` or Browser MCP in the same profile), (3) verify it appears on `/c/submissions`, and (4) run `python campaign.py log "<campaign>" submitted <url>`. **NEVER wait to be asked, NEVER end your turn, and NEVER start another upload while a live clip is unsubmitted.**

You are the terminal operator of a scripted pipeline. **Code enforces the rules; Gemini + the owner handle taste; you run the printed commands and relay output verbatim.**
- Full rules reference (code edits / new campaign onboarding only): `docs/rules-reference.md`
- Runbook: `docs/runbook.md` | Tool options & plan keys (never grep `.py` files): `docs/tools-cheatsheet.md`

## The 5-Step Loop (Every Session)
1. **Ask the state machine:** `python ops.py next "<campaign>" --by <label>`
2. **Run ONLY the command it prints.** If it prints `STOP` or `WAIT`, relay it verbatim and stop.
3. **Relay output cleanly:** Show the owner ONLY the requested block (`topic_scan` picks, or `make_clip` Review Card / `HUMAN:` items). Never invent facts.
4. **Record the owner's decision:**
   - Pick/hook/accept: `python ops.py task "<campaign>" --pick N --hook "..." [--accept CHECK] [note]`
   - Owner tweak to a plan: `python plan_edit.py "<plan.json>" <flags> --autofix "<campaign>" "<clip.mp4>"` then rerun `make_clip.py`.
   - Final approved: `python campaign.py log "<campaign>" final "<mp4>"` then `python ops.py channels "<campaign>"`
5. **Repeat `ops.py next`** until the clip is live **AND immediately submitted + verified on Content Rewards** (`campaign.py log "<campaign>" submitted <url>`), then `python ops.py done "<campaign>"` (blocked in code if any live upload is unsubmitted).

## Hard STOP Rules (Never Break)
1. **Campaign rules win:** `<campaign>/card.json` + live Content Rewards page > this file. Never edit/delete `campaign-rules/` or `resource-materials/`.
2. **NEVER hand-edit plan JSON or write `tmp_*.py` scripts:** Always use `python plan_edit.py <plan.json> ...` (UTF-8, schema-validated, versioned). Max 2 renders per clip (enforced in code).
3. **NEVER pop out a non-final video:** Always pass `--no-open`. Open ONLY a checked final for owner review.
4. **NEVER pick a channel or upload on your own:** Always run `python ops.py channels "<campaign>"`, propose 1–2 niche channels, and WAIT for the owner's explicit channel OK. Drive each channel ONLY in its own Chrome profile (`jeromeclipping01`, `02`, `03`; NEVER `Jerome Main`).
5. **IP check FIRST + VPN window:** Run `python campaign.py ip "<campaign>"` BEFORE opening Studio/upload AND right before clicking Publish. Wrong country or lookup error = STOP and tell the owner. Keep VPN on until 1 min after Publish.
6. **UPLOAD = IMMEDIATE CR SUBMIT:** See banner above — `ops.py next` and `ops.py done` both hard-block until `campaign.py log "<campaign>" submitted <url>` is logged.
7. **Moments come from Gemini only:** Run `gemini_watch.py` + `topic_scan.py` (free key in `secrets/gemini_key.txt`; never print secrets). Never invent moments from scratch or bypass CAPTCHAs/anti-bot checks.
8. **Code/tool edits:** Only when `python tools_lock.py check` = OK, and MUST pass `python tests/test_plan.py` + `python tests/test_edit.py`.

## Command Surface
| Job | Command |
|---|---|
| Next step | `python ops.py next "<campaign>" --by <label>` |
| Record pick/hook/accept | `python ops.py task "<campaign>" --pick N --hook "..." [--accept CHECK]` |
| Tweak a plan safely | `python plan_edit.py "<plan.json>" --show` / `--hook` / `--word-fix` / `--drop-broll` / `--no-broll` / `--music` / `--reframe` / `--autofix` |
| Build one clip end-to-end | `python make_clip.py "<campaign>" <topics.json> --pick N [--hook "..."]` (background) |
| List channels & upload cmds | `python ops.py channels "<campaign>"` |
| Pre-upload gate | `python campaign.py check "<campaign>" <mp4> --title "..." --description "..." --channel "<ch>" --channel-confirmed` |
| Live check + CR submit | `python cr_submit.py "<campaign>" <url>` then `python campaign.py log "<campaign>" submitted <url>` |
| Status / Economics / Retro | `python progress.py` / `python passrate.py` / `python retro.py "<campaign>"` |
