# Runbook: the only page a working session needs (owner 2026-12-05)

You are the terminal operator of a scripted pipeline. The repo knows the state; you run commands
and relay their output. AGENTS.md is the owner's rulebook (read it once at session start); this
page is the whole job.

## The contract

1. Run `python ops.py next "<campaign>" --by <label>`.
2. Run the ONE command it prints. Nothing else. If it prints STOP or WAIT: relay it, stop.
3. Relay the command's report block to the owner exactly as written. Add nothing, invent nothing.
4. When the owner answers, record their decision with `ops.py task` (or run what they said),
   then `ops.py next` again.
5. Anything not printed by `ops.py next`, not said by the owner, or not in AGENTS.md = do not do it.
   Report it and ask. An error message is relayed verbatim, never "fixed" by improvising.

## Never (hard, all sessions)

- Never hand-edit a plan JSON or write `tmp_*.py` scripts. Use `python plan_edit.py <plan.json> ...`
  (UTF-8, schema-validated, versioned) or `--accept` / `--autofix`. `make_clip` refuses a 3rd render and a 5th run by itself.
- Never pick a channel, upload, post, submit or join anything without the owner's explicit ok.
- **NEVER FAIL THIS — UPLOAD = IMMEDIATE CONTENT REWARDS SUBMIT:** The instant any upload goes live,
  run `campaign.py live`, submit immediately on Content Rewards (`cr_submit.py` or Browser MCP), verify
  on `/c/submissions`, and log `campaign.py log "<campaign>" submitted <url>`. Never wait to be asked,
  never end a turn, and never start another upload while a live clip is unsubmitted (`ops.py next` and
  `ops.py done` both hard-block until submitted).
- Never poll/sleep-wait: start the long job, come back when it reports (one `python progress.py` check).
- Never listen to audio by "ear" as a decision: quote Whisper's transcript lines, nothing else.
- Never invent facts: a claim is only what the transcript says, what OCR/ffprobe measured,
  or what the card/rule text states.
- Never touch tool/editor code while `python tools_lock.py check` says BUSY, and never change it
  without test_edit.py + test_plan.py PASS.

## The command surface

| What | Command |
|---|---|
| What to do next | `python ops.py next "<campaign>" --by <label>` |
| Record the owner's pick/hook/accept | `python ops.py task "<campaign>" --pick N --hook "..." [--accept CHECK] [note]` |
| Tweak a plan safely (no JSON hand-edits) | `python plan_edit.py "<plan.json>" --show` / `--drop-broll` / `--no-broll` / `--word-fix` / `--music` / `--reframe` / `--autofix` |
| Propose channels & get upload cmds | `python ops.py channels "<campaign>"` |
| Task finished (clip final) | `python ops.py done "<campaign>"` |
| Status right now | `python progress.py` |
| One clip end to end | `python make_clip.py "<campaign>" <topics json> --pick N` (background; self-capping) |
| Campaign gates | `python campaign.py card/approve/live-checked/check/ip/live/log "<campaign>" ...` |
| Upload (after the owner confirms the channel) | `python publish.py "<campaign>" --youtube <clip>` or `python phone_post.py yt ...` |
| CR submit after live | `python cr_submit.py "<campaign>" <url>` then `campaign.py log "<campaign>" submitted <url>` |
| Which campaigns deserve work | `python passrate.py` (PRUNE CANDIDATE = do not start it, ask the owner) |
| What retained (2+ days after live) | `python retention.py` then `retention.py log <url> <pct>` |
| After every clip | `python retro.py "<campaign>"` (fill its 5 lines) |
| Tool option you need | `docs/tools-cheatsheet.md` (never grep the tool source) |

## MCP / browser policy

Browser MCP is for ONE thing in the normal flow: the daily read of the LIVE Content Rewards rules
page (`ops.py next` prints when it is due) and rare owner-approved joins. Uploads go through
publish.py / phone_post.py; CR submits go through cr_submit.py (its own paced browser). A CAPTCHA
or "unusual activity" anywhere = stop, touch nothing, tell the owner.

## If you are a cheap or different model

Nothing here needs taste. When a check fails, its output names the exact fix and which command
applies it; when it needs taste (a hook choice, a face accept, a channel), it says HUMAN: relay it.
If you find yourself writing a script, editing JSON, or running a command twice without changing
anything: stop, that is the loop the caps exist to kill. Report instead.
