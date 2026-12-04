# Audit prompt: can a stranger do the 1:1 workflow?

Copy everything below the line into another coding agent (Claude Code, Codex, OpenCode, Vibe). Replace
`<REPO>` with the GitHub URL — or, while the repo is still local only, with its path; the prompt handles both.
It is read-only by design: it clones, inspects and runs the stages that need no credentials, then reports.

---

You are auditing a freshly cloned repository to answer one question: can a stranger who clones it run the
clip-making workflow it documents, start to end, without the original author's machine, accounts or campaign
folders? You are READ-ONLY: do not edit tracked files, do not commit, push, post, upload, or join anything.
Work in a scratch folder for anything you create.

Repo: `<REPO>`            # a git URL, or a local path until it is pushed
Scratch workdir: `./audit-scratch`     # everything you generate goes here, nowhere else

Get the clone the way a stranger would: `git clone <REPO> audit-scratch/repo` (or, if it is still local only,
run `git archive HEAD | tar -x -C audit-scratch/repo` inside it) and audit THAT copy, never the original
working tree.

1. BASELINE. Record `git log --oneline`, `git ls-files | wc -l`, total tracked size, and whether the working
   tree is clean. Quote the numbers.

2. EXTRACT THE CLAIMED WORKFLOW. Read `AGENTS.md` end to end and turn it into a checklist of stages and named
   commands (e.g. `campaign.py card/approve/claim/live-checked/check/ip/live/log`, `topic_scan.py`,
   `broll_finder.py`, `context_clip.py`, `edit_template.py`, `prebuild.py`, `make_clip.py`, `strip.py`,
   `publish.py`, `phone_post.py`, `cr_submit.py`, `retro.py`). Do the same for `README.md`'s stage table,
   `docs/quickstart.md` and anything named in `docs/*.md`.

3. CHECK EVERY REFERENCE. For each command, script, template, plan key, data file and directory path those
   documents mention, verify it exists in the clone and that the command's flags match its `--help`. Flag every
   reference to something absent, and tag each one: `[by design: media]` / `[by design: credentials]` /
   `[by design: per-campaign]` / `[GAP]`. Read the code to confirm a path is really read by a tool, not just
   mentioned in prose.

4. LEAK CHECK. Using `git ls-files`: confirm no campaign folders, no footage or audio binaries (any
   mp4/mov/wav/mp3/m4a), no OAuth tokens or client secrets, no `accounts.json`, no browser profiles, no
   publish/submission logs, no channel analytics, no absolute paths of the original machine (`C:/Users/...`,
   home dirs). List anything that matches, with the reason.

5. RUNNABILITY WITHOUT A CAMPAIGN. Set `EDITS_DIR` to a scratch dir, then prove these work on the clone alone:
   copy `templates/campaign` to a scratch campaign, run `campaign.py card` + `approve` + `status`; generate a
   6 s 1080x1920 test mp4 with ffmpeg; run `campaign.py check <campaign> <mp4> --title ... --description ...
   --no-ocr` and `strip.py <mp4>`. Paste real output, not just exit codes. A check that should FAIL must
   actually say FAIL. Also run one path with no footage (`topic_scan.py <scratch campaign>`) and confirm it
   reports a clear message rather than a traceback.

6. DEPENDENCY TRUTH. Extract every third-party import from the root `*.py` files and map each to
   `requirements.txt` or to a documented system binary (ffmpeg/ffprobe/yt-dlp/adb). Report the map and every
   miss (check torch, torchaudio, easyocr, mediapipe, faster-whisper, soundfile, playwright). Note which tool
   each dependency gates.

7. EXTERNAL ASSETS. For every non-code asset the code reads by path (sound effects pack, music catalogue and
   tracks, broll-library, gameplay-library, benchmarks, MediaPipe models, Bandit checkpoint, CTA,
   approved-audio), confirm `docs/models.md` or `docs/assets.md` tells the reader what to supply and where — and
   whether the repository ships a stand-in (`templates/sfx-placeholders/`, `audio-library/music.example.json`).
   Flag any that would fail with no explanation.

8. FULL-CHAIN ATTEMPT. With a scratch `EDITS_DIR`: `edit_template.py <campaign> brief <mp4> --quick`, then
   `--plan <draft plan> --check-only`, then a build with `--skip-prebuild --no-open`. Report how far it got and
   the exact error if it stopped. A build that renders a real file is the only proof the stage works; reading
   the code is not.

9. VERDICT. Output a table: stage | can a stranger do it? (YES / YES-WITH-INPUTS / BLOCKED) | evidence
   (command + output) | what is missing. Then:
   - a gap list tagged `[GAP]` vs `[by design]`, each with the `file:line` you saw it in;
   - the 3 highest-value fixes, ordered by how much of the workflow they unblock;
   - one paragraph answering the question directly: up to which stage does a clone work with only
     `pip install -r requirements.txt` and ffmpeg, and what is the first hard stop?

Mark anything you could not test as "unverified — <reason>". Never call a stage verified from reading code
alone; a stage is verified only if you ran it and read the output.

Do not run `publish.py`, `phone_post.py`, `cr_submit.py`, `browser.py`, `notify.py` or anything that reaches an
account, a phone or a live campaign. Do not print secret values if you find any: say only which file and which
line.

---

## Why it is written this way

- Step 4 exists because a public repo is a one-way door: a leaked token in a public commit is a leaked token
  until it is rotated.
- Step 8 exists because every gap this repository actually had (missing `videos.txt`, missing sound paths,
  missing `music.json`) was invisible in the code and only appeared when a stage ran.
- The `[by design]` tags matter: benchmarks, licensed audio and credentials are excluded on purpose, and an
  audit that reports them as bugs is wrong.
