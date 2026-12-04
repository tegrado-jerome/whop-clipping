# First clip from a fresh clone

This page puts the documented stages in order and names the setup inputs a fresh clone needs. Rendering also
requires the Concat desktop application and its headless MCP server; Python packages and ffmpeg alone are not
enough (see `docs/models.md`).

## 1. Install

```bash
pip install -r requirements.txt          # includes faster-whisper + easyocr
ffmpeg -version && yt-dlp --version      # both on PATH
# plus the Concat desktop app (free, open source): its headless MCP server does the rendering.
# Default path is C:\Program Files\Concat\concat.exe; set CONCAT_EXE if yours differs.
export EDITS_DIR="$HOME/Videos/whop-clipping"    # where work data goes (default is fine)
```

The two MediaPipe models are already in `tools/models/`. Whisper downloads its model on first use.

## 2. The two files only you can make

```bash
# a) sounds: the code names 14 sound files by path
mkdir -p audio-library/sfx audio-library/music
cp -r templates/sfx-placeholders/* audio-library/sfx/        # stand-ins; replace with your own pack

# b) music catalogue: edit_template reads audio-library/music/music.json
cp audio-library/music.example.json audio-library/music/music.json
```

Without (a) the build stops on a missing `sfx/videoeditingsfx/...`; without (b) the pre-build check dies on
`FileNotFoundError: audio-library/music/music.json`. Add your own cleared tracks under `audio-library/music/`
and mark them `"use": true` (see the `_note` in the catalogue for what each field means).

No track at all? Set the clip's `in_app_song` (T15 adds the song in the app) or `music_file: "none"` in the plan.

## 3. A campaign and its rules

```bash
cp -r templates/campaign "my-campaign"
# put the campaign's rules text in my-campaign/campaign-rules/, episode links in
# my-campaign/resource-materials/videos.txt, and a local episode in resource-materials/
python campaign.py card "my-campaign"      # drafts card.json from the rules
python campaign.py approve "my-campaign"   # after you checked every field
```

## 4. Moment, cut, brief, plan

```bash
python topic_scan.py "my-campaign"         # hosted scan needs the Gemini key
# Legacy manual shortlist route when you already know a moment's times:
python find_moments.py "my-campaign" --add <youtube-url> <start_s> <end_s> <feeling> <score> "<stop 0-2 s>" "<value 3 s to end>"
python context_clip.py ...                 # topic_scan prints the exact ready-made command
python edit_template.py "my-campaign" brief <clip.mp4> --quick
```

`brief` runs Whisper + frame sheets and writes, in `previews/brief/`:
a brief `.md` and a draft plan `plan_*.json`. Measured on a clone: 23 s for a 26 s clip.

## 5. Fill the plan, then check

The draft plan is a shell: you (or your agent) add the hook, title, b-roll events, punches and sounds.
Then:

```bash
python edit_template.py "my-campaign" T15 <clip.mp4> --plan <plan.json> --check-only
```

Check groups, each pass/fail with a reason: SAFE ZONE, TITLE, HOOK EMOJI, FRAME GAP, LENGTH, B-ROLL, TIMING,
SOUND CLASH, DENSITY, SHOT, FRAMING, QUALITY, LOOK. A draft plan fails TITLE / B-ROLL / DENSITY by design —
it has no creative decisions yet.

## 6. Build

```bash
python edit_template.py "my-campaign" T15 <clip.mp4> --plan <plan.json> --no-open
```

Output: `$EDITS_DIR/<campaign>/<stamp>-T15-1_<clip>.mp4`, then `strip.py <mp4>` for the QA sheets.

## 7. Upload

`python campaign.py ip "<campaign>"` before the upload starts and again before publishing; `publish.py` or
`phone_post.py` for the platform. Both need your own tokens / phone / VPN, none of which ship here.

## Known stops on a clone (verified, with the exact message)

| Stop | Message | Fix |
|---|---|---|
| no sound pack | build: missing `audio-library/sfx/videoeditingsfx/...` | step 2a |
| no music catalogue | `FileNotFoundError: .../audio-library/music/music.json` | step 2b |
| no song for the review copy | `IndexError` in `song_preview` after the render | set `preview_song` to a real file, or `music_file: "none"` / `in_app_song` |
| no Gemini key | `No hosted model client is configured for 'Gemini scans the topics'` | add the free key to `secrets/gemini_key.txt`; alternatively, use the legacy `find_moments.py --add` shortlist route (it is separate from `topic_scan.py`) |
