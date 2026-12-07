# Active Guardrails (Max 15 Lines — Delete Once Enforced in Python)
- ALWAYS check **LIVE** Content Rewards campaign rules (active/budget, tags, logo/CTA, length, banned items) before editing or uploading.
- Never hand-edit complex plan JSON with cheap models; use `plan_edit.py` or `make_clip.py`.
- Never open a preview for the owner before `strip.py --sound` + auto-QA pass.
- Never upload without US IP check + verifying exact `/channel/UC...` URL in Studio.
- Upload + Content Rewards submit + `/c/submissions` verify are ONE atomic step.
- On YouTube Shorts, campaign "caption" = **Title** (clickable `@tags` + hashtags), not Description.
- For Instagram Browser MCP uploads, re-wrap `input[type="file"].files[0]` as `video/mp4` via `DataTransfer`.
- Keep replies short and plain English; never make the owner type commands.
- Always match trending clipper music to the clip's mood and start at the song's iconic viral drop (e.g. Memory Reboot for deep/emotional moods).
