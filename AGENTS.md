# Whop Clipping — Simple Workflow

Keep it fast, short, and low-friction. The owner talks in plain natural language — never make them type commands or flags, and never block them with claims, session locks, or `ops.py` bureaucracy. Pick the right tool behind the scenes.

The owner authorizes access to `jeromeclipping01`, `jeromeclipping02`, and `jeromeclipping03` Chrome profiles when needed for requested work (never `Jerome Main`). This does not waive channel/publish approval.

## Flow

1. **Find moments**: When the owner gives a campaign name, Content Rewards link, or video link, let our own Gemini key watch the footage right away (skip already-used moments; use visual mode for montages; create a campaign folder if needed; only ask for the CR link when needed for posting rules or submission). Show moments **1 by 1** (one moment per reply with hook options + dialogue) so the owner can review and reply 1 by 1.
2. **Edit**: Once the owner picks a moment, start editing right away and state plainly what is running. **B-roll is OFF by default**—only add B-roll if the owner asks for it or the campaign requires it. Keep the preview closed until the clip is checked and ready.
3. **Pre-review check & Review**: Before opening the video for the owner, run `strip.py --sound` and **visually inspect the PNG frames** (check face framing, captions below chin, hook/logo visibility, music on, no cut-off words, and that you are opening the **latest** rendered file—never an old render). If the owner asks Gemini to watch an edit, review it with our Gemini key. When the owner asks for fixes, edit the **current** plan/version (never rebuild from scratch) and apply all fixes together in one rebuild (max 2 renders per clip).
4. **Upload & Submit**: Check campaign posting rules once before uploading. After the owner approves the clip and channel, upload and immediately submit on Content Rewards.

## Editing Standard (Never Ship a Bare Draft)

- **Format & pacing**: Always use **T15 + S8** unless campaign rules require another format. Keep spoken clips tight (**11–21 s**, ≤65 words): cut dead air, fillers, and stutters while finishing every word cleanly (use `keep_pauses` to protect tight word tails).
- **Hook & captions**: Pin a 2-line hook with **one fitting emoji** and **colored `hook_highlight_words`** (plus `hook_highlight_words2` when helpful). Add **3–5 red `highlight_words`** in captions. Captions sit below the speaker's chin (never over the face/mouth).
- **Visual movement & cards**: Never ship `events: []`. When B-roll is off, add **2–4 intentional `zoom_punch`es** on key words + the final payoff clause (and `emoji_popup` or opening `photo_card` when relevant and allowed by campaign rules).
- **Sound & clean look**: Place SFX intentionally on punches, cards, and the payoff line (avoid dumping robotic `--fill-sfx` ticks on filler words like "the"/"I"). Keep the clean Epiphany look (`sharpen: 1.0`, `vivid_colour: 0`, `denoise: false`, steady music with no `hush` dip).
- **Full reference**: See [docs/rules-reference.md](docs/rules-reference.md) for the full Epiphany standard, script rules, and Chrome profile/channel mapping.

## The 4 Hard Rules (Never Break)

1. **US VPN before upload**: Check the IP before opening YouTube upload and again right before clicking Publish. Wrong country or lookup error = STOP. Keep VPN on for 1 minute after Publish.
2. **Confirm channel first**: Never pick a channel or publish without the owner's explicit OK. Use the channel's own Chrome profile (`jeromeclipping01`, `02`, or `03`), never `Jerome Main`.
3. **Campaign posting rules**: Check the campaign's rules once before uploading for required clickable `@tags`, hashtags, title/description rules, and platform limits.
4. **Immediate Content Rewards submit**: The moment a clip goes live, submit the URL on Content Rewards and verify it on `/c/submissions` before starting another upload. Stop on CAPTCHA or unusual activity.

## Keep AI Usage & Friction Low

- Keep replies short. Run tools directly (check [docs/tools-cheatsheet.md](docs/tools-cheatsheet.md) instead of reading script source code).
- Never `sleep`-poll long jobs; wait for completion or check once.
- Never edit or delete `campaign-rules/` or `resource-materials/`, invent moments, print credentials, or bypass anti-bot checks.
- If editing tool code, run `python tests/test_plan.py` and `python tests/test_edit.py` after changes.
