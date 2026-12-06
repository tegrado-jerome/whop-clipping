# models and external binaries

The MediaPipe models used by `reframe.py` are committed. Other optional models and binaries are described below.

## ffmpeg / ffprobe

On `PATH`. Check with `ffmpeg -version`. Every render, crop, crossfade and loudness measure goes through them.

## yt-dlp

On `PATH` (`yt-dlp --version`). Used by `find_moments.py`, `topic_scan.py`, `broll_finder.py`, `channel_scout.py`
and `channel_study.py` to list and fetch YouTube sources and b-roll candidates.

## Concat renderer

Rendering with `edit_template.py` uses the Concat desktop application in headless MCP mode. Install Concat
separately; it is not a Python package and is not included in this repository. It is free and open source, with
builds for Windows, macOS and Linux from its GitHub releases (the same app that was previously published as
WolfCut). The editor looks for `C:\Program Files\Concat\concat.exe` by default — that is where the `.msi`
installs; the per-user setup `.exe` lands in `%LOCALAPPDATA%\Programs\Concat`, so set `CONCAT_EXE` to that
`concat.exe` instead. Mac and Linux: install from the release artefacts and point `CONCAT_EXE` at the binary.

Without it the build stops before rendering with:
`STOP: Concat not found at <path>. Set CONCAT_EXE to concat.exe.`
The application must support the `--mcp headless` interface used by the editor. Concat only permits project
output under the current user's profile, so set `EDITS_DIR` to a folder inside that profile (for example,
`~/Videos/whop-clipping`). An output path outside the permitted profile is refused by Concat.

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

`secrets/gemini_key.txt` — owner's Gemini API key, loaded automatically by `gemini_watch.py`, `find_moments.py`, `topic_scan.py`, and `broll_finder.py` with automatic retry/backoff and fallback (`gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`). Everything else runs locally without it.
