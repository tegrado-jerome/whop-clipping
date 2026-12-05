# Clipping runbook

Paste the campaign name or link. Apply the [hard campaign-rules gate](../AGENTS.md) before selecting sources or moments. Recheck the live rules before opening YouTube Studio or attaching a video. Run `python ops.py next "<campaign>" --by <label>`. This works from any coding agent with terminal access. Use the same label to resume the same job from a different agent, or wait for the old claim to expire. The job and approvals are stored in the campaign folder.

1. Show one verified moment at a time with hooks and dialogue. Wait for the owner to say edit or ask for the next moment. Keep the shown hook unless they choose another. Use `--broll` only with owner approval. Use `edit_preset.require_broll` when the approved campaign rules require it, or `edit_preset.no_broll` when they prohibit it.
2. Show the review card. Apply requested changes together with `plan_edit.py`, then ask `ops.py next` again. When the owner approves the upload file, record that file with the printed command.
3. Show one or two suitable channels from the list. Record the exact channel the owner confirms. The public IP must show US before opening upload or attaching the video. Use the channel's listed Chrome profile and repeat `python campaign.py ip "<campaign>"` immediately before Publish. Keep the VPN on for one minute after Publish.
4. As soon as it's live, run the printed `ops.py live` command with the URL. The script records the link and attempts Content Rewards submission. If automatic submission fails, verify the exact URL in the signed-in Content Rewards browser before manually recording `campaign.py log "<campaign>" submitted "<url>" --verified`. Stop on CAPTCHA or unusual activity.
5. Ask `ops.py next` again. A pending URL in this campaign is handled immediately. Pending URLs in other campaigns block the next upload while editing can continue. Once verified, finish the task when prompted.

For a long-running job, collect the result when it finishes. `python progress.py` shows recent progress. The review card includes source timestamps, unverified speaker suggestions, stage timings and saved edit call counts. `python passrate.py` counts distinct clip URLs from the local snapshots.

A legacy active task without a scan filename needs the original pick confirmed once. Resume using the exact scan filename from that approval. Legacy manual submission rows are treated as prior attestations. Failed and explicitly unverified rows remain pending.
