# Clipping runbook

Paste the campaign name or link. Apply the [hard campaign-rules gate](../AGENTS.md) before selecting sources or moments. Recheck the live rules before opening YouTube Studio or attaching a video. Run `python ops.py next "<campaign>" --by <label>`. This works from any coding agent with terminal access. Use the same label to resume the same job from a different agent, or wait for the old claim to expire. The job and approvals are stored in the campaign folder.

1. Show one moment with hooks and dialogue. When the owner says edit, run the printed command to record the pick and build. Keep the suggested hook unless they choose another. Add B-roll only if requested or required by the campaign.
2. Show the edit for review and suggest one or two eligible channels. Apply requested changes together with `plan_edit.py`. Record the owner's final and channel approvals together if they confirm both.
3. Run the printed upload check. Verify a US IP before opening upload or attaching the video, and again immediately before pressing Publish. Use the approved channel's Chrome profile and keep the VPN on for one minute after Publish.
4. When live, run the printed `ops.py live` command. It records the URL, submits it, and closes the task after verification. On failure, keep the URL pending and follow `ops.py next`. Stop on CAPTCHA or unusual activity.

For a long-running job, collect the result when it finishes. `python progress.py` shows recent progress. The review card includes source timestamps, unverified speaker suggestions, stage timings and saved edit call counts. `python passrate.py` counts distinct clip URLs from the local snapshots.

A legacy active task without a scan filename needs the original pick confirmed once. Resume using the exact scan filename from that approval. Legacy manual submission rows are treated as prior attestations. Failed and explicitly unverified rows remain pending.
