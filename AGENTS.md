# Whop Clipping — Simple Workflow

Keep it fast, short, and low-friction. The owner talks in plain natural language — never make them type commands or flags, and never block them with claims, locks, or `ops.py` bureaucracy.

The owner authorizes `jeromeclipping01`, `jeromeclipping02`, and `jeromeclipping03` Chrome profiles when needed (never `Jerome Main`). This does not waive channel/publish approval.

## Flow

1. **Find moments**: Given a campaign, CR link, or video link, use the established [moment finder workflow](docs/moment-selection.md): let our Gemini key watch approved footage with `gemini_watch.py`, then use `topic_scan.py` to develop and align spoken picks when matched captions are available. Use visual mode for montages. Check the footage, skip used moments, and show moments **1 by 1** (hook options + dialogue). Create the folder if needed. Only ask for the CR link for rules or submitting.
2. **Edit (1 subagent per clip)**: When owner picks a moment, **spawn 1 background subagent per clip** (never juggle multiple clips in one thread) while main chat shows the next moment. Always build through **`make_clip.py`** (never raw `edit_template.py brief`) so clean look, reframes, 1-word captions, hook colors/emojis, and zooms apply automatically. **B-roll OFF by default** unless asked/required. Keep preview closed until checked.
3. **Pre-review & Review**: Before opening video, run `strip.py --sound` and **visually inspect PNG frames** (face framing, 1-word captions below chin, hook inside top bar, logo, music, every word matches approved dialogue, no frozen/out-of-sync frames, and opening the **latest** render). On fixes, edit the **current** plan and batch all fixes in one rebuild.
4. **Upload & Submit (1 subagent per upload)**: Check campaign rules once before uploading. After owner approves clip + channel, spawn a background upload subagent to upload and immediately submit on CR while main chat opens the next clip. For **Instagram**, attach the `.mp4` in Browser MCP (`jeromeclipping01`/`02`/`03`) and re-wrap `input[type="file"].files[0]` as `type: 'video/mp4'` via `DataTransfer` (see [docs/rules-reference.md](docs/rules-reference.md#L37)).

## Editing Standard (Never Ship a Bare Draft)

- **Format & pacing**: Use **T15 + S8** unless rules require another format. Keep spoken clips tight (**11–21 s**, ≤65 words): cut dead air/fillers while finishing every word cleanly (`keep_pauses` protects tight tails).
- **Hook & captions**: Pin a 2-line hook inside the top bar (`hook_y: -0.355`) with **1 fitting emoji** and colored `hook_highlight_words` (plus `hook_highlight_words2`). Use **1-word synced captions** (`words_per_caption: 1`, `caption_on_word: true`) timed strictly to when each word is actually spoken (never appearing early/advanced or lingering across pauses/cuts), with **every spoken word included** (add any missed word via `word_replace` / `word_fixes`) and **3–5 red `highlight_words`**, below the chin.
- **Movement, sound & look**: Never ship `events: []` — add **2–4 `zoom_smooth`es** on key words + payoff (and `emoji_popup` / `photo_card` when relevant). Place SFX intentionally (no `--fill-sfx` on fillers). Clean look: `sharpen: 1.0`, `vivid_colour: 0`, `denoise: false`, steady music (no `hush`).
- **Strict A/V sync (NEVER fake video)**: Video, audio, and captions must stay **100% locked together** from the exact approved dialogue only. **NEVER** splice a different speaker timestamp over audio (broken lip-sync / speaker not talking), **NEVER** freeze a frame, and **NEVER** keep unapproved filler words/frames (cut fillers like `"Like"` out of A+V together). If raw footage cuts to a listener mid-sentence, cut that clause (A+V together) or keep the real synced cut / non-talking B-roll (if allowed) — never paste fake speaker video.
- **Full reference**: [docs/rules-reference.md](docs/rules-reference.md) (Epiphany standard, scripts, channel map).

## The 4 Hard Rules (Never Break)

1. **US VPN before upload**: Check IP before opening YouTube upload and right before Publish. Wrong country or error = STOP. Keep VPN on 1 min after Publish.
2. **Confirm channel first**: Never pick a channel or publish without explicit OK. Use the channel's Chrome profile (`jeromeclipping01`/`02`/`03`), never `Jerome Main`.
3. **Campaign posting rules**: Check rules once before uploading for `@tags`, hashtags, title/description, and platform limits. **On YouTube Shorts, "caption" = Title (NOT Description)** — put required tags/text in the **Title**.
4. **Immediate Content Rewards submit**: Once live, submit URL on CR and verify on `/c/submissions` before next upload. Stop on CAPTCHA/unusual activity.

## Keep AI Usage & Friction Low

- Short replies; run tools directly ([docs/tools-cheatsheet.md](docs/tools-cheatsheet.md) instead of reading source).
- Never `sleep`-poll long jobs; wait or check once.
- Never edit/delete `campaign-rules/` or `resource-materials/`, invent moments, print credentials, or bypass anti-bot checks.
- After editing tool code, run `python tests/test_plan.py` and `python tests/test_edit.py`.
