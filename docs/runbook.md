# Clipping Runbook

Follow the simple workflow in [`AGENTS.md`](../AGENTS.md). Run tools directly—no session claims, locks, or `ops.py` gates required.

1. **Scan & pick (1 by 1)**: When given a campaign name, Content Rewards link, or video link, scan moments right away (create the campaign folder if needed). Show moments **1 by 1** with hook options and dialogue.
2. **Edit**: When the owner picks a moment, start building immediately and say plainly what is running. Keep **B-roll OFF by default** (`make_clip.py` without `--broll`) unless the owner asks for it or the campaign requires it.
3. **Check & review**: Before opening the clip, verify captions are visible, music is on, required logos/overlays are clearly visible, no words are cut off, and the file is the **latest** render. Apply owner tweaks to the current plan in one pass (never restart from scratch; max 2 renders per clip).
4. **Upload & submit**: Check campaign posting rules once before uploading. Confirm the target channel with the owner. Verify a US VPN IP before opening upload and again right before pressing Publish (use the channel's Chrome profile `01`/`02`/`03`, never `Jerome Main`, and keep VPN on 1 minute after Publish). Immediately submit the live URL on Content Rewards and verify it on `/c/submissions` before starting another upload. Stop on CAPTCHA or unusual activity.
