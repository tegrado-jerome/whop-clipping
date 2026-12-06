# Whop Clipping — Simple Workflow

Keep it fast, short, and low-friction. The owner talks in plain natural language — never make them type commands or flags, and never block them with claims, locks, or `ops.py` bureaucracy.

The owner authorizes `jeromeclipping01`, `jeromeclipping02`, and `jeromeclipping03` Chrome profiles when needed (never `Jerome Main`). This does not waive channel/publish approval.

## Flow

1. **Find moments**: Given a campaign, Content Rewards link, or video link, let our Gemini key watch the footage right away (skip used moments; visual mode for montages; create a campaign folder if needed; only ask for the CR link when needed for rules/submission). Show moments **1 by 1** (hook options + dialogue).
2. **Edit (1 subagent per clip)**: When the owner picks a moment, **spawn a dedicated background subagent for that ONE clip** (never juggle multiple clips in one thread) while the main chat shows the next moment. Always build through **`make_clip.py`** (never raw `edit_template.py brief` alone) so clean look, speaker reframes, 1-word synced captions, hook colors/emojis, and zooms apply automatically. **B-roll is OFF by default** unless asked or required. Keep preview closed until checked.
3. **Pre-review check & Review**: Before opening the video, run `strip.py --sound` and **visually inspect PNG frames** (face framing, cut silent non-speaker reaction shots, 1-word captions below chin, hook inside top bar, logo, music, every spoken word matches transcript, and you open the **latest** render). On fixes, edit the **current** plan (never rebuild from scratch) and batch all fixes in one rebuild (max 2 renders/clip).
4. **Upload & Submit (1 subagent per upload)**: Check campaign posting rules once before uploading. After owner approves clip + channel, spawn a background upload subagent to upload and immediately submit on Content Rewards while main chat opens the next clip.

## Editing Standard (Never Ship a Bare Draft)

- **Format & pacing**: Use **T15 + S8** unless rules require another format. Keep spoken clips tight (**11–21 s**, ≤65 words): cut dead air/fillers while finishing every word cleanly (`keep_pauses` protects tight tails).
- **Hook & captions**: Pin a 2-line hook inside the top bar (`hook_y: -0.355`) with **1 fitting emoji** and colored `hook_highlight_words` (plus `hook_highlight_words2`). Use **1-word synced captions** (`words_per_caption: 1`, `caption_on_word: true`) so no word appears early, with **3–5 red `highlight_words`**, below the chin.
- **Movement, sound & look**: Never ship `events: []` — add **2–4 `zoom_punch`es** on key words + payoff (and `emoji_popup` / `photo_card` when relevant). Place SFX intentionally (no `--fill-sfx` on filler words). Clean look: `sharpen: 1.0`, `vivid_colour: 0`, `denoise: false`, steady music (no `hush`).
- **Full reference**: [docs/rules-reference.md](docs/rules-reference.md) (Epiphany standard, script rules, Chrome profile/channel map).

## The 4 Hard Rules (Never Break)

1. **US VPN before upload**: Check IP before opening YouTube upload and right before Publish. Wrong country or error = STOP. Keep VPN on 1 min after Publish.
2. **Confirm channel first**: Never pick a channel or publish without explicit OK. Use the channel's Chrome profile (`jeromeclipping01`/`02`/`03`), never `Jerome Main`.
3. **Campaign posting rules**: Check rules once before uploading for required `@tags`, hashtags, title/description, and platform limits.
4. **Immediate Content Rewards submit**: Once live, submit the URL on Content Rewards and verify on `/c/submissions` before the next upload. Stop on CAPTCHA/unusual activity.

## Keep AI Usage & Friction Low

- Keep replies short. Run tools directly (check [docs/tools-cheatsheet.md](docs/tools-cheatsheet.md) instead of reading source code).
- Never `sleep`-poll long jobs; wait for completion or check once.
- Never edit/delete `campaign-rules/` or `resource-materials/`, invent moments, print credentials, or bypass anti-bot checks.
- After editing tool code, run `python tests/test_plan.py` and `python tests/test_edit.py`.
