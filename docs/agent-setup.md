# Using this project with different coding agents

`AGENTS.md` is the canonical, agent-neutral guide. The clipping workflow is implemented as Python scripts and JSON/Markdown campaign data, so any CLI with filesystem access and Python can use the same core system. Keep model choice separate from workflow rules. Agent neutrality does not guarantee every CLI has browser access, background jobs, image/video inspection, or the ability to listen to audio; check those capabilities before a dependent step.

## Setup by agent

- **Codex CLI:** reads `AGENTS.md` files from the repository path hierarchy and applies them as project instructions.
- **OpenCode:** discovers and loads repository `AGENTS.md` files by default. Check that you launched OpenCode with this folder as its workspace.
- **Mistral Vibe CLI:** loads `AGENTS.md` from the working directory up to its trusted folder. Start it inside this repository (and make sure the repository is trusted). Other Mistral-branded CLIs may be different; if yours does not discover `AGENTS.md`, configure its project instruction to read the file each session. Do not paste secrets into prompts.
- **Command Goat or any other command runner:** start it in this repository, provide `AGENTS.md` as its instruction/context file, and allow it to run the repository's Python commands. If it cannot read a project guide or execute shell commands, it can still help with review and planning, but cannot run the pipeline.

For any named or custom agent, confirm that it starts in this workspace, can read the project guide, and can run local shell commands. If instruction discovery is unclear, explicitly tell it to read `AGENTS.md` before doing work. Provider-specific entry points should only point to the shared guide.

## First-session prompt

> Work in this repository. Read `AGENTS.md` and the selected campaign's `card.json`, campaign rules, and `status.md` before acting. Follow the workflow and safety checks there. Use the existing Python tools rather than inventing a parallel pipeline. Tell me which required capabilities (background jobs, image/frame inspection, browser access) are unavailable in this CLI before attempting a step that depends on them. Do not post, submit, or change account settings unless my current request explicitly asks you to do so.

## What is shared and what is agent-specific

| Shared by every CLI | Depends on the installed agent/tooling |
|---|---|
| `AGENTS.md`, campaign cards/rules/status, Python scripts, templates, locks, publish log | Automatic instruction-file discovery |
| Clip finding, editing, checks, logs, local Whisper/Gemini workflow | Background jobs and completion notifications |
| `python campaign.py`, `python make_clip.py`, `python publish.py` | Browser MCP availability and logged-in browser profile |
| Human approval gates and campaign requirements | Visual inspection of frames/video and agent image capabilities |

Use the normal Python CLI for the core pipeline. Browser-dependent steps need a compatible browser session. `.claude/` hooks are optional Claude Code adapters; they do not automatically protect other CLIs. Every CLI must follow the written browser safety rules, and any automation-specific pacing, CAPTCHA, and usage protections must be configured in that CLI or followed manually.

When background execution is unavailable, do not emulate it with a busy wait. Start a bounded process using that CLI's shell/session support, return control, and inspect the process only when needed. `python progress.py` is the quick workflow status command.

## Keep it portable

Put new workflow rules in `AGENTS.md`, not in a provider-only prompt file. Keep provider setup in a short adapter file that points to `AGENTS.md`. Prefer checked-in Python commands and data files over agent-specific tools, and document any feature that genuinely requires a particular CLI or connected app. Provider adapters and hooks may remain, but must be optional and must not define the shared workflow.
