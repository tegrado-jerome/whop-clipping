# Whop Clipping — Quality-First Workflow

Talk **very short and simple** in plain English. Never make the owner type commands or flags, and never block them with `ops.py` or locks.
Authorized Chrome profiles: `jeromeclipping01`, `jeromeclipping02`, `jeromeclipping03` (never `Jerome Main`).

## 4-Step Flow (Quality Over Quantity)

0. **LIVE Campaign Rules First (HARD):** Always check the **live** Content Rewards campaign rules (active status, budget, allowed platforms/footage, `@tags`, hashtags, logo/CTA, length, banned items) **before** editing or uploading—no point making a clip if it gets rejected.
1. **Find Killer Moments (`my-taste.md`):** Scan all approved footage wide with `gemini_watch.py` (universal signal-driven: auto-detects language + speech density, watches video+audio directly or scouts-then-watches top windows, and runs the 500M-view Anti-Jail Judge) and `topic_scan.py` for spoken picks. Skip used moments, kill weak/quota-padded picks (<8.5/10 go to Tier A backups), and show **Tier S** bangers **1 by 1** (hook + exact dialogue + payoff).
2. **Bulk Edit (`make_clip.py` + `plan_edit.py`):** Spawn 1 background subagent per approved pick. Always build via **`make_clip.py`** (auto-adapts pacing/captions/zooms from clip speech density, trims 0.0s dead silence, and resolves viral `--music` drops; never hand-edit raw JSON; use `plan_edit.py` for tweaks).
   - **Target:** **11–14s** default (30–45s only for stand-up comedy), **0.0s start**, host <=3s, natural HD look (`sharpen: 1.0`, `vivid_colour: 0`, `denoise: false`, no `reframe[].adjust`), trending music + intentional SFX, **B-roll OFF by default** (only iconic literal proof, never generic stock), and strict 100% A/V sync (no frozen frames or silent-listener splices).
3. **Pre-review & Review:** Run `strip.py --sound` and visually inspect PNG frames (face framing, captions below chin, hook inside top bar, music, every word synced, no frozen/out-of-sync frames) before opening the latest render. Batch all fixes in one `plan_edit.py` pass.
4. **Hands-Off Upload & CR Submit (HARD — ONE ATOMIC STEP):** Check live campaign rules first. After owner confirms clip + channel, upload in background:
   - Verify **US IP** + **exact channel/account name** (and `/channel/UC...` URL on YouTube).
   - **Follow ALL campaign rules** (logo/watermark, CTA, length, banned items, platform-specific `@tags` and `#hashtags`).
   - **YouTube Shorts: campaign "caption" = YouTube Title** (put all required `@tags` and `#hashtags` in the **Title** so they are **clickable**, never only in Description).
   - Keep VPN on 1 min after Publish, then **IMMEDIATELY submit on Content Rewards AND verify `/c/submissions`** (never leave an uploaded clip unsubmitted, and never claim it's submitted without verifying BOTH its exact video ID AND campaign name on `/c/submissions`).
   - **Never duplicate-upload:** Before retrying any upload, check the channel's Shorts list and delete any failed/raw-filename draft first — never leave duplicate or raw-filename uploads live.
   - For Instagram Browser MCP uploads, re-wrap `input[type="file"].files[0]` as `video/mp4` via `DataTransfer`.

## Continuous Learning (No Prompt Bloat)
- Keep `AGENTS.md` short. Read [my-taste.md](my-taste.md) for moment finding (auto-updated by `python sync_winners.py`) and [lessons-active.md](lessons-active.md) for temporary guardrails (max 15 lines; move repeat bugs into Python checks/tests, then prune).
- Never `sleep`-poll long jobs, edit/delete `campaign-rules/` or `resource-materials/`, invent moments, print credentials, or bypass anti-bot checks.
- After editing tool code, run `python tests/test_plan.py` and `python tests/test_edit.py`.
