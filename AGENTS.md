# Whop Clipping Operator Card

Read-only audits of existing submissions or analytics do not require source links, a claim, or `ops.py next`.

**HARD RULE — Follow every campaign requirement.** Before downloading footage or suggesting moments, read the full live Content Rewards rules, all files in `campaign-rules/`, and any official campaign updates or attachments. Check every applicable requirement at each stage, including source selection, editing, upload, submission and proof. The card is a reference for the workflow. Verify it against the full rules. Owner approval and passing tool checks never waive a campaign requirement. If a rule is missing, unreadable, unclear or conflicts with another requirement, stop before the affected action and report the exact issue. Continue only after it is resolved.

**Every upload must be submitted immediately and verified on Content Rewards before another upload starts.**

1. Paste the campaign link or name. Read the full campaign rules and use its approved source links. Start or resume with `python ops.py next "<campaign>" --by <label>`. Use the same label when switching coding agents on the same job.
2. Run the command it prints. On WAIT or STOP, relay the relevant lines. When asked for a decision, show one moment with its hook options and speaker dialogue, the review card, or eligible channels.
3. Wait for the owner to say edit, then run the printed build command. Use the shown hook unless they choose another. At review, record the final and channel together if the owner approves both. Use `--broll` on the pick only if requested. Campaigns that require it can set `edit_preset.require_broll`.
4. YouTube requires a verified US VPN IP. Run the IP check before opening upload or attaching the video, and again immediately before pressing Publish. Use the approved channel's own Chrome profile. After publishing, run the printed `ops.py live` command with the URL immediately. It records the upload and submits it. Keep the VPN on until one minute after Publish.
5. Verified submission closes the task. Never ask permission to submit after uploading—if the modal shows "No new clips yet", paste the URL into the "Clip link" box and submit immediately. If automatic submission fails because the agent profile isn't joined, use the signed-in browser. Verify the exact URL on `/c/submissions`, then run `python campaign.py log "<campaign>" submitted "<url>" --verified` and `ops.py next`. Stop on CAPTCHA or unusual activity.

## Rules

- Never edit or delete `campaign-rules/` or `resource-materials/`.
- Run `plan_edit.py` for owner-requested plan changes. Never hand-edit plans or write `tmp_*.py`. Return to `ops.py next` after a tweak. Maximum two renders per clip.
- Use `--no-open` for non-final videos. Only open a checked final for owner review.
- Never choose a channel or publish without explicit owner approval. Use `jeromeclipping01`, `02` or `03` as listed by the tool, never Jerome Main. Wrong country or IP lookup error means STOP.
- The scan uses Gemini video moments and Whisper matches. Never invent moments, print credentials or bypass anti-bot checks.
- Before editing tools, run `python tools_lock.py check`. Tool changes require `python tests/test_plan.py` and `python tests/test_edit.py` to pass.

[Runbook](docs/runbook.md) ? [Command options](docs/tools-cheatsheet.md) ? [Full rules for code edits and campaign onboarding](docs/rules-reference.md)
