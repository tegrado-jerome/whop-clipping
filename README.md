# whop-clipping

An agent-driven pipeline for turning podcast / stream episodes into vertical Shorts, end to end: find a moment,
write the script, cut it word-tight, fetch b-roll, render, check it, publish, submit.

This repository is the **workflow only** — the tools, the editing standard and the agent rules. It contains no
campaign data, no footage, no account credentials and no published clips.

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

`AGENTS.md` is the source of truth for how a clip is made: the script method, the standard edit, the text rules,
the title/tag format, the VPN/IP gate and the campaign-rule hierarchy. Read it before running anything.

## Requirements

- Python 3.10+ with `pip install -r requirements.txt` (OpenCV, NumPy, Pillow, MediaPipe)
- **ffmpeg** / **ffprobe** on `PATH`, plus **yt-dlp** for fetching source footage and b-roll
- Optional, per stage: **Whisper** (local transcription), **adb** (phone uploads), a Chromium profile with the
  Browser MCP extension (Content Rewards), a free Gemini API key (moment finding and b-roll selection)
- No NVIDIA GPU is assumed: everything runs on CPU (`lowcpu.py` caps builds at 2 and halves the ffmpeg threads)

## Setup

```bash
git clone <this repo> && cd whop-clipping
pip install -r requirements.txt

# Work data (campaigns, previews, b-roll library) lives OUTSIDE the repo:
export EDITS_DIR="$HOME/Videos/whop-clipping"     # default; change it if you like

cp accounts.example.json accounts.json            # then fill in your own tokens
cp secrets/README.md secrets/README.md             # see the secrets/ notes for what each file must contain
```

Paths inside `templates/standard-plan-T15.json` are placeholders (`<edits dir>/...`): replace them with your
own b-roll pieces and song file when you copy the plan for a clip.

No `secrets/`, `accounts.json` or `.browser-profile/` is committed: the tools read them if present and fail
cleanly if not.

## First run

```bash
python campaign.py claim "my-campaign" --by me     # creates/reads the campaign's card.json
python campaign.py card  "my-campaign"             # drafts it from campaign-rules/
python topic_scan.py "my-campaign" <youtube-url>   # top 3 scripts + the code gate
python make_clip.py  "my-campaign" previews/topics/<stamp>.json --pick 1   # build + QA, stops on human items
python campaign.py check "my-campaign" <final.mp4> --title "..." --description "..."   # gate before upload
```

`campaign.py check` is deliberately blocking: a FAIL means no upload.

## Tests

```bash
python tests/test_references.py     # reference breakdown still reads known Shorts (downloads them once)
TEST_CLIP=/path/to/a/local/moment.mp4 python tests/test_edit.py   # editor self-test: captions, word order, sound peaks
```

`test_edit.py` needs a source clip of its own; pass one with `TEST_CLIP` (it rebuilds, so it takes ~2 minutes).

## Licensing of bundled assets

`fonts/` contains fonts under the SIL Open Font License / Apache 2.0. The campaign footage, campaign rules and
reference clips used by the original author are **not** included and are not redistributed here.
