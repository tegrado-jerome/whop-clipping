# models and external binaries

Nothing heavy is committed. Put these where the tools expect them.

## ffmpeg / ffprobe

On `PATH`. Check with `ffmpeg -version`. Every render, crop, crossfade and loudness measure goes through them.

## yt-dlp

On `PATH` (`yt-dlp --version`). Used by `find_moments.py`, `topic_scan.py`, `broll_finder.py`, `channel_scout.py`
and `channel_study.py` to list and fetch YouTube sources and b-roll candidates.

## Whisper

`faster-whisper` from `requirements.txt`, model downloaded on first use (`base.en`, CPU, int8). No config needed.
This is the only "ear" left in the pipeline: every word check, join listen and quote verification runs on it.

## MediaPipe models (14 MB, needed by `reframe.py`)

```
tools/models/efficientdet_lite0.tflite     # person detection
tools/models/selfie_segmenter.tflite       # head/shoulder segmentation
```

`reframe.py` resolves them as `tools/models/<name>.tflite`. Fetch from the MediaPipe model index and keep the file
names exactly as above.

## Bandit voice separation (needed by `sound_split.py`)

Not committed: upstream code (~1.4 MB) plus a ~426 MB checkpoint.

```
tools/bandit/          # upstream Bandit source (assets, configs, core)
tools/bandit-model/checkpoints/last.ckpt
tools/bandit-model/hparams.yaml
```

`torch` + `torchaudio` (CPU) are also required. `sound_split.py` splits the voice from music/sfx so a clip can be
re-cut without music bleeding into the joins.

## Browser

`browser.py` drives its own Chrome profile in `.browser-profile/` (ignored) on `127.0.0.1:9333`; sign in once with
`python browser.py signin`. Browser MCP runs in a normal Chrome profile instead — see `docs/agent-setup.md`.

## Gemini key (optional)

`secrets/gemini_key.txt` — one free-tier key, read by `gemini_watch.py` and the b-roll watch round of
`broll_finder.py`. Everything else runs without it.
