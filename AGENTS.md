# Whop Clipping Operator Card

For read-only audits of existing submissions or analytics, the 5-Step Loop below does not apply: it is for producing and uploading clips. Audit work does not require source-video links, a claim, or `ops.py next`. Upload and campaign safety rules still apply to any posting work.

**Every upload must be submitted immediately and verified on Content Rewards before another upload starts.**

1. Paste the campaign link or name. Read all of its rules and use its approved source links. Start or resume with `python ops.py next "<campaign>" --by <label>`. Use the same label when switching coding agents on the same job.
2. Run the command it prints. On WAIT or STOP, relay the relevant lines. When asked for a decision, show one moment with its hook options and speaker dialogue, the review card, or eligible channels.
3. Wait for the owner to say edit. Use the shown hook unless they choose another. The owner approves the final and confirms the channel. Record each decision with the command shown by `ops.py next`. Use `--broll` on the pick only if requested. Campaigns that require it can set `edit_preset.require_broll`.
4. YouTube requires a verified US VPN IP. Run the IP check before opening upload or attaching the video, and again immediately before pressing Publish. Use the approved channel's own Chrome profile. After publishing, run the printed `ops.py live` command with the URL immediately. It records the upload and submits it. Keep the VPN on until one minute after Publish.
5. Follow `ops.py next` to finish the verified task. If automatic submission fails because the agent profile isn't joined, use the signed-in browser. Verify the exact URL on `/c/submissions`, then run `python campaign.py log "<campaign>" submitted "<url>" --verified`. Stop on CAPTCHA or unusual activity.

## Rules

- The approved campaign card and live Content Rewards rules take priority. Never edit or delete `campaign-rules/` or `resource-materials/`.
- Run `plan_edit.py` for owner-requested plan changes. Never hand-edit plans or write `tmp_*.py`. Return to `ops.py next` after a tweak. Maximum two renders per clip.
- Use `--no-open` for non-final videos. Only open a checked final for owner review.
- Never choose a channel or publish without explicit owner approval. Use `jeromeclipping01`, `02` or `03` as listed by the tool, never Jerome Main. Wrong country or IP lookup error means STOP.
- The scan uses Gemini video moments and Whisper matches. Never invent moments, print credentials or bypass anti-bot checks.
- Before editing tools, run `python tools_lock.py check`. Tool changes require `python tests/test_plan.py` and `python tests/test_edit.py` to pass.

[Runbook](docs/runbook.md) ? [Command options](docs/tools-cheatsheet.md) ? [Full rules for code edits and campaign onboarding](docs/rules-reference.md)
