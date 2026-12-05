# Claude Code entry point

The canonical, agent-neutral project instructions are in [`AGENTS.md`](AGENTS.md). Read and follow that file for all work in this repository. Claude-specific hooks and settings remain under `.claude/`; see `docs/agent-setup.md` for what other CLIs need to configure separately.

## MANDATORY OWNER DIRECTIVES (2026-12-05 — STRICT, ALL SESSIONS)
1. **UPLOAD = IMMEDIATE CONTENT REWARDS SUBMIT (NON-NEGOTIABLE):** The instant any clip is uploaded/live, submitting its link on Content Rewards (same profile, verify on `/c/submissions`, run `python campaign.py log "<campaign>" submitted <url>`) is mandatory and part of the upload step itself. NEVER stop at "uploaded", NEVER end your turn, and NEVER start another upload while any live upload is unsubmitted.
2. **ALWAYS DISCUSS & CONFIRM CHANNEL WITH OWNER BEFORE UPLOADING:** NEVER pick a channel and upload on your own. Before uploading ANY clip, always propose the target niche channel(s) to the owner and wait for their explicit confirmation. `campaign.py check` requires `--channel "<name>" --channel-confirmed` and blocks if any prior live upload is unsubmitted.
