# whop-clipping

Turn approved source moments into vertical Shorts. Talk to your agent in plain natural language — no fixed commands, session claims, or `ops.py` gates. See [AGENTS.md](AGENTS.md) for the simple end-to-end flow and hard rules.

This repository is the **workflow and everything learned while running it** — the tools, the editing standard, the
agent rules, the sound method, the reference measurements and the lessons log. What it does not contain is the
worked campaigns themselves: their folders, footage, rules text and published clips.

## What's in here

| Area | Files |
|---|---|
| Orchestration | `make_clip.py` (one command: cut → brief → b-roll → plan → checks → build → QA) |
| Moment finding | `topic_scan.py`, `gemini_watch.py`, `find_moments.py`, `channel_scout.py`, `channel_study.py` |
| Cutting | `context_clip.py` (word-aligned spans, crossfaded joins), `prep_clips.py`, `strip.py`, `reframe.py` |
| Script / text | `word_check.py`, `caption_check.py`, `karaoke_check.py`, `emoji_align.py`, `story.py`, `templates/shorts-method.md` |
| Rendering | `edit_template.py`, `edit_from_reference.py`, `edit_like.py`, `reference_analysis.py`, `template.py` |
| Assets | `broll_finder.py`, `card_logo.py`, `sfx_study.py`, `sound_cards.py`, `sound_split.py` |
| Publishing | `publish.py`, `phone_post.py`, `cr_submit.py`, `browser.py`, `notify.py` |
| Campaign gates | `campaign.py` (card, live rules, pre-upload check, log), `prebuild.py`, `tools_lock.py`, `lowcpu.py` |
| Housekeeping | `progress.py`, `retro.py`, `hdr_fix.py` |
| Rules | `AGENTS.md` (the operating manual), `docs/`, `templates/standard-plan-T15.json` |
| Setup | `templates/campaign/` (per-campaign skeleton), `docs/quickstart.md`, `docs/models.md`, `docs/assets.md`, `templates/sfx-placeholders/`, `requirements.txt` |

`AGENTS.md` is the source of truth for how a clip is made: the script method, the standard edit, the text rules,
the title/tag format, the VPN/IP gate and the campaign-rule hierarchy. Read it before running anything.

## The pipeline, stage by stage

| Stage | Where it lives | You supply |
|---|---|---|
| **Find campaigns** | `AGENTS.md` (joining, one account per person), `cr_submit.py` / `browser.py` for Content Rewards | a Content Rewards account, one browser profile, the campaign links |
| **Read the rules** | `campaign.py card` / `approve` / `live-checked`, `templates/campaign/campaign-rules/` | the campaign's own rules text, pasted unedited |
| **The gate** | `campaign.py check` (tags, length, banned items, VPN country, safe zone, already-posted) | the final file, exact title and description |
| **Find moments** | `topic_scan.py` (default), `gemini_watch.py` (watch + listen), `find_moments.py` (older shortlist) | episode links or local files in `resource-materials/` |
| **Write the script** | `templates/shorts-method.md`, the code gate inside `topic_scan.py` | — |
| **Cut** | `context_clip.py` (word-aligned spans, crossfaded joins, whole words) | the source at best quality |
| **Visuals** | `broll_finder.py` (YouTube/Pixabay/Wikimedia, cached per name), `card_logo.py` (photo card), `reframe.py`, `templates/layouts.json` | `broll-library/` fills itself; campaign `brand-assets/` if any |
| **Edits** | `edit_template.py` (T15 standard), `prebuild.py`, `make_clip.py` to chain them | a plan, copied from `templates/standard-plan-T15.json` |
| **Sound fx** | `make_clip.py`'s sfx map, `audio-library/` + `sound-taste.md`, `sfx_study.py`, `sound_cards.py`, `sound_split.py` | your own licensed sfx pack |
| **Music** | plan keys `music_file` / `music_volume` / `no_music` + `in_app_song` (see `docs/assets.md`) | the track |
| **Review** | `strip.py` (frame + waveform sheets), a neutral Whisper listen at every join, the sync table, `AGENTS.md`'s Epiphany comparison | reference frames in `benchmarks/epiphany/` |
| **Upload** | `publish.py` (YouTube + Instagram), `phone_post.py` (phone, in-app sound), `campaign.py ip` before and at publish | OAuth tokens, a US VPN, the channel choice: one niche home per clip, 2 h apart, max 3/day, only channels whose audience is mostly Tier 1 (`AGENTS.md`, plus your own Studio geography figures — not in this repo) |
| **Submit** | `cr_submit.py` / Browser MCP submits the live URL and verifies `/c/submissions` | the post link |
| **Learn** | `retro.py` + `templates/workflow-lessons.template.md` | two days of post analytics |


## Requirements

- Python 3.10+ with `pip install -r requirements.txt` (OpenCV, NumPy, Pillow, MediaPipe, faster-whisper, easyocr)
- **ffmpeg** / **ffprobe** on `PATH`, plus **yt-dlp** for fetching source footage and b-roll
- Two MediaPipe models are committed under `tools/models/`; Bandit's checkpoint is not — see `docs/models.md`
- Optional, per stage: **adb** (phone uploads), a Chromium profile with the Browser MCP extension (Content
  Rewards), your own Gemini API key in `secrets/gemini_key.txt` (moment finding, edit review, and b-roll selection)
- No NVIDIA GPU is assumed: everything runs on CPU (`lowcpu.py` caps builds at 2 and halves the ffmpeg threads)

## Setup

```bash
git clone <this repo> && cd whop-clipping
pip install -r requirements.txt

# Work data (campaigns, previews, b-roll library) lives OUTSIDE the repo:
export EDITS_DIR="$HOME/Videos/whop-clipping"     # default; change it if you like

cp accounts.example.json accounts.json            # then fill in your own tokens
```

Paths inside `templates/standard-plan-T15.json` are placeholders (`<edits dir>/...`): replace them with your
own b-roll pieces and song file when you copy the plan for a clip.

No `secrets/`, `accounts.json` or `.browser-profile/` is committed: the tools read them if present and fail
cleanly if not. What each `secrets/` file must contain is in `secrets/README.md`; the model and binary
placements are in `docs/models.md`.

**The judge.** `AGENTS.md` says every final is checked frame by frame against real Epiphany Shorts kept in
`<edits dir>/benchmarks/epiphany/`. That footage is someone else's, so it is not shipped: put a few reference
Shorts there yourself. Without frames to compare, positions, sizes and sharpness cannot be judged.

## First run

Every command resolves a campaign folder at the repo root, so create it first — the skeleton and its full
layout are described in `templates/campaign/README.md`:

```bash
cp -r templates/campaign "my-campaign"            # then fill campaign-rules/ and resource-materials/
python campaign.py card  "my-campaign"            # drafts card.json from campaign-rules/, check every field
python campaign.py claim "my-campaign" --by me    # marks the campaign as yours for this session
python topic_scan.py "my-campaign" <youtube-url>  # top 3 scripts + the code gate
python make_clip.py  "my-campaign" previews/topics/<stamp>.json --pick 1   # build + QA, stops on human items
python campaign.py check "my-campaign" <final.mp4> --title "..." --description "..."   # gate before upload
```

`campaign.py check` is deliberately blocking: a FAIL means no upload.

## Learning loop

`templates/workflow-lessons.template.md` is the per-clip retro (`retro.py` measures the steps, you fill the five
lines: rebuild causes, quality misses, wrong claims, what worked, top problem → fix). It is kept per operator:
name it `workflow-lessons.md` at the repo root, which is ignored.

## Tests

```bash
python tests/test_references.py     # reference breakdown still reads known Shorts (downloads them once)
TEST_CLIP=/path/to/a/local/moment.mp4 python tests/test_edit.py   # editor self-test: captions, word order, sound peaks
```

`test_edit.py` needs a source clip of its own; pass one with `TEST_CLIP` (it rebuilds, so it takes ~2 minutes).

## Licensing of bundled assets

`fonts/` contains fonts under the SIL Open Font License / Apache 2.0. The campaign footage, campaign rules and
reference clips used by the original author are **not** included and are not redistributed here.
