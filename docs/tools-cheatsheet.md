# Tools cheat sheet (read this instead of the tool source code)
Written 2026-12-03 from the real `add_argument` / plan keys. Never grep the .py files for option names: look here first.

## Plan rails (owner 2026-12-05, in the code, not prose)
- `plan_schema.py` validates every plan at every door (make_clip, prebuild, edit_template): an unknown key, unknown event type or cp1252-garbled text = `PLAN INVALID` with the valid keys listed, exit 1, nothing built. A hallucinated key can no longer be silently ignored.
- Plans carry a `version`; every save prints `plan vN saved` (prebuild --autofix, make_clip writes). If your edit is not in the next printed version, it was dropped - look at the .bak, do not retype blindly.
- Caps: `make_clip` refuses a 3rd build and a 5th run per pick (MAX RENDERS / LOOP CAP = NEED OWNER); `prebuild` refuses run 13 on an UNCHANGED plan. The old "run check-only until OK" loop is dead: change the plan (via --accept / --autofix / a real key fix) or stop.
- `make_clip --accept` keeps the plan and redoes only the checks; `--redo cut` follows the lines' `cut_pieces` (a hand line edit now re-cuts, never silently keeps the old pieces).
- A narrow/empty-glyph hook emoji is auto-swapped to a tested round one (owner informed in the report).

## The dispatcher (any model, any CLI)
- `python ops.py next "<campaign>" --by <label>` = THE next command from repo state (claim -> card -> live rules read -> unsubmitted CR submit first -> exact `yt-dlp` / `make_clip` / `ops.py channels` line). `ops.py task ... --pick N --hook "..."` records the owner's pick as the scope card; `ops.py channels "<campaign>"` lists eligible channels, Chrome profiles, today's upload counts, and exact post-confirmation commands; `ops.py done` clears the task card. `docs/runbook.md` is the whole session job.
- `python plan_edit.py <plan.json> [options]` = deterministic, UTF-8-safe, schema-validated CLI plan patcher (replaces hand-editing JSON or `tmp_*.py` scripts). Options: `--show`, `--hook`, `--title`, `--word-fix "START:heard=said"`, `--drop-broll N|word`, `--no-broll`, `--drop-card`, `--card-y`, `--card-size`, `--music FILE`, `--music-start S`, `--baked-music`, `--no-music`, `--hook-y`, `--caption-y`, `--hook-size`, `--caption-size`, `--trim-start`, `--trim-end`, `--keep-pause A-B`, `--cut-out A-B[:why]`, `--reframe IDX:k=v,...`, `--fill-sfx`, `--autofix CAMPAIGN CLIP`.
- `card.json` `edit_preset` = declarative per-campaign defaults read by `make_clip.py`: `{"no_broll": bool, "no_photo_card": bool, "default_music": "path", "music_start_s": 0.0, "no_music": bool}` (top-level shorthands also supported).
- `python passrate.py` = campaign economics table (posted/submitted/pass/pending/rejected + PRUNE CANDIDATE verdicts).
- `python retention.py` = retention due list; `retention.py log <url> <pct>` records it.


## Rules that save renders (from the usage analysis 12-03)
- Real plan keys: `caption_y`, `reframe[].offset_y / subject_x / scale / crop_bottom`, card `size / screen_y`. These do NOT exist: `caption_pos`, `crop_left`, `no_sfx`, `skip_density`.
- No Gemini/OpenAI keys exist, so DON'T pass `--no-listen`, `--no-fit`, `--skip-join-listen` out of habit. `--skip-prebuild` only when the owner says so.
- Montage / non-speech edits: the speech checks don't apply; don't copy the last clip's plan.py / mk.py (AGENTS.md rule 8): add the option to edit_template.py.
- Plan JSON edits: ONE python script that writes UTF-8 (`open(p,"w",encoding="utf-8")`, `ensure_ascii=False`); a Git Bash heredoc through cp1252 garbled an emoji twice.
- Before any render: `--check-only` all OK, then LOOK at 4-6 frames (face, caption position, card) once, fix everything in ONE plan edit, then render. HDR phone video (.mov, arib-std-b67/bt2020) fails "open encoder failed": run `python hdr_fix.py <file>` once and use the `_sdr.mp4` it writes.
- Brand/logo photo card: `python card_logo.py "<brand>" [--library-name x]` fetches the logo ONCE (Wikimedia) and writes the white square `broll-library/<name>/card_logo/photo_card.png`; look at it once, then reuse.
- Join listen = local Whisper now (no keys): its notes are CHECK BY EAR, never a stop; do not pass --no-listen / --skip-join-listen.
- `strip.py <mp4> --sound` for sheets (no `-h`); sheets are auto-shrunk to 1400 px.

Items marked (Gemini-era) still exist but their Gemini/OpenAI part is switched off now; agents still pass them out of habit.

## make_clip.py  (one command: align, cut, brief, broll, plan, checks, build, qa, report)
| option | meaning |
|---|---|
| `campaign` | campaign folder name |
| `topics` | `previews/topics/<stamp>.json` written by topic_scan |
| `--pick N` (required) | the script's rank in the topics json |
| `--hook "..."` | owner's hook (default: the pick's own) |
| `--title "..."` | exact YouTube title (default: hook + the card's title tags) |
| `--dry` | plan + checks only, builds nothing |
| `--redo STEP` | redo this step and every step after it (STEP = align, cut, brief, broll, plan, checks, build, qa, report) |
| `--quick-brief` | brief without the word check (no CHECK WORD lines) |
| `--accept "CHECK"` (repeatable) | a check group the owner accepts, e.g. `'LENGTH CHECK'`: listed in the report, not a stop |

## edit_template.py  `<campaign> <template> <clips...>`
`template` = T1..T16 (templates/layouts.json) or `brief` / `summary` (word check + story + transcript + frames + draft plan). `clips` = pick numbers or .mp4 paths (a bare clip NAME is not found: "Clip not found").
| option | meaning |
|---|---|
| `--plan FILE` | build from a saved plan json (clips in the same order) |
| `--check-only` | with --plan: run every pre-build check, print them, build nothing (seconds) |
| `--no-open` | never open the result (always pass it) |
| `--skip-prebuild` | build even when pre-build checks (SAFE ZONE, TITLE, LENGTH, B-ROLL, TIMING, DENSITY, JOIN LISTEN) fail (owner says so) |
| `--skip-sound-check` | with --plan: build even if the sounds are thin ("Sounds not ready") |
| `--skip-join-listen` | skip the listen at the cut_out joins (Gemini-era) |
| `--no-listen` | skip the sound listening check (Gemini-era; 24 builds still passed it) |
| `--listen` | T15: run the sound listening check (off by default) |
| `--no-fit` / `--fit` | skip / run the "each sound fits its scene" check (Gemini-era) |
| `--review` / `--no-review` / `--apply-review` | cold-viewer story review (Gemini-era, off by default) / rebuild with its fixes |
| `--plan-only` | save the plan (words checked, no sound design) and stop |
| `--redesign-sounds` | with --plan: run the sound design pass again |
| `--quick` | brief: Whisper + frames + cached story only (~20 s) |
| `--brief-template T` | brief: the template the draft plan is for (default T2) |
| `--hook "..."` (repeatable) | owner's hook, one per clip |
| `--style S1..S5` | text style (default: the template's own) |
| `--context-tag` | show the plan's small context line under the hook |
| `--hook-stays` | keep the hook on screen the whole clip |
| `--gameplay FOLDER` | T6: a folder in gameplay-library/ |
| `--no-clean` | keep the clip's own sound (no voice cleaning) |
| `--deep-clean` | Bandit voice split (slow); only for loud crowd/music behind voice |
| `--teaser` | open on the peak (flash-forward) |

## context_clip.py  `<campaign> <youtube-url or file> <name> a-b c-d ...`
| option | meaning |
|---|---|
| positional pieces `178.6-185.0 ...` | source-second ranges joined in order into `previews/ctx_<name>.mp4` + `.json` + `_scenes.png` |
| `--no-snap` | do not move piece edges to the nearest quiet/whole-word point |
| `--hard-joins` | no 60 ms crossfade at joins (old way) |
| `-h` | prints the docstring only (argv < 5) |

## broll_finder.py  `<campaign> <script>`
| option | meaning |
|---|---|
| `script` | topic_scan json, a plan json, or `{"lines":[{text, broll_idea}]}` |
| `--pick N` | which topic_scan script (default 1) |
| `--max-downloads N` | default 14 |
| `--pieces N` | b-roll moments to find (default ~40% of clip at 1.6 s, 3-6) |
| `--out DIR` | result folder (default `<campaign>/previews/broll`) |

## prebuild.py  `<campaign> <clip> --plan FILE`
| option | meaning |
|---|---|
| `--plan FILE` (required) | the plan to check |
| `--template T` | default T15 |
| `--autofix` | apply the safe mechanical fixes (keeps a `.bak`); also suggests reframe scale/offset_y (prebuild.py ~l.600-680) |
| `--skip-join-listen` | skip JOIN LISTEN |
| `prebuild.py reference` | re-measure the locked T15 reference into layouts.json (density targets) |
Check groups printed: SAFE ZONE, TITLE, HOOK EMOJI, FRAME GAP, LENGTH, B-ROLL, TIMING, SOUND CLASH, DENSITY, JOIN LISTEN, SHOT, FRAMING, QUALITY, LOOK, ACCEPT SMALLER FACE.

## strip.py  `<mp4> [--sound] [--hd]`
| option | meaning |
|---|---|
| `--sound` | add the waveform + spectrogram under the frames. Auto-shrinks to max 1400 px on all CLIs (pass `--hd` for full size). No `-h`; works only on a finished clip, not on source ranges |

## publish.py (scheduled batch) & watchdog.py (+3 min auto-submit)
- `python publish.py "<campaign>" --youtube <clip>... --schedule "14:00" --schedule-batch [--unverified <acct>...] [--stagger 5] [--channel-confirmed] [--dry-run]` — lane-aware scheduler (2 h gap/channel, 5 min cross-channel stagger, max 3/day verified, max 2/day unverified, live channel counts, stops on YT daily cap, records `schedule-plans/YYYY-MM-DD.json` once per batch).
- `python watchdog.py add "<campaign>" <shorts-url> --at "14:00" [--channel "<name>"] [--title "..."] [--delay 3]` — queues a Studio-scheduled Short (no YT API token needed) for `+3 min` public-URL check -> `cr_submit.py` -> `campaign.py log submitted` -> `/c/submissions` verify -> ntfy (`Live + submitted` or urgent on any stop/CAPTCHA/hold >15 m). Draft-approval & proof-needed campaigns are auto-excluded and flagged manual.
- `python watchdog.py [--window 08:00-23:00] [--interval 300] [--once] [--status] [--dry-run]` — runs the poll loop for both Studio-queued and API-scheduled clips.

## topic_scan.py  `<campaign> [sources...]`
| option | meaning |
|---|---|
| `sources` | YouTube links or captions .md files (default previews/captions/*.md) |
| `--top N` | scripts to keep (default 3) |
| `--avoid "topic"` (repeatable) | a moment others already clipped |
| `--align TOPIC_JSON` | only redo the word-exact cut of a saved scan |
| `--pick N` | with --align: only this script |

## Plan JSON: top level
`template`, `style`, `clips[]` (one object per clip; keys below).

## Plan JSON: clip-level keys (templates/standard-plan-T15.json plus keys read by the code)
| key | file read in | meaning |
|---|---|---|
| `clip_number`, `trim_start`, `trim_end` | edit_template | which clip, cut from/to (s) |
| `cut_out` | edit_template, prebuild | list of ranges removed from the clip |
| `keep_pauses` | edit_from_reference, prebuild | ranges where natural pauses are kept |
| `subject_x` | edit_from_reference | default horizontal speaker position (0-1) |
| `reframe[]` | edit_from_reference, prebuild | per-segment crop: `start,end,subject_x,scale,offset_y,crop_bottom,adjust{brightness,contrast},sharpen,checked,why,no_push` (crop_bottom hides burned-in captions) |
| `no_auto_zoom` | edit_template | switch off automatic zooms |
| `speaker_push` | edit_from_reference | slow push-in on the speaker |
| `events[]` | everything | timed things; `type` = cutaway_video, photo_card, news_card, name_tag, counter, zoom_punch, zoom_smooth, shake, label, text_popup |
| `sfx[]` | edit_template | `{time,file,why,loudness,max_s}` sounds |
| `sfx_on_peak` | edit_from_reference | place each sound on the PEAK frame |
| `hook_text`, `hook_highlight_words`, `hook_highlight_words2` | edit_from_reference | hook text and coloured key words (blue/red/green) |
| `hook_y`, `hook_size`, `hook_max_lines`, `hook_max_w`, `hook_line_height`, `hook_emoji_line` | edit_from_reference | hook bar placement/size/wrapping |
| `highlight_words` | edit_from_reference | red key word(s) in captions |
| `caption_on_word` | edit_from_reference | caption appears on its word start |
| `caption_y`, `caption_size`, `caption_solo_s`, `caption_pop_curve` | edit_from_reference | caption height / size / long words alone / pop curve |
| `captions_on`, `captions_off[]` | edit_from_reference | force our captions on (T16 default off) / off ranges |
| `context_tag` | edit_from_reference | small context line under the hook |
| `title`, `caption` | prebuild, publish | YouTube title (<=100 chars incl tags) / caption |
| `skipped_for_rules` | plan note | what was left out because of campaign rules |
| `word_fixes`, `word_replace[]`, `word_doubts` | edit_template, word_check | caption word corrections; hand-timed words; words Whisper doubted |
| `flash_forward` | edit_template | open on a peak shot |
| `in_app_song`, `music_file`, `no_music`, `music_volume`, `music_start_s`, `music_stop_at`, `music_vs_voice_db`, `preview_song` | edit_template, edit_from_reference | music choice and level; `preview_song` = mix the song into the review copy |
| `song_only` | edit_template | a song: never voice-cleaned |
| `sharpen`, `vivid_colour`, `vignette`, `auto_look`, `denoise`, `background` | edit_from_reference, edit_template | look (Epiphany look = no grade, `vignette: 0`) |
| `montage` | edit_from_reference | beat montage: picture from shots, clip's own song under it |
| `speed[]`, `replay`, `logo_badge`, `lower_shots` | edit_*  | speed ramps, replay, logo badge, lower-shots layout |

## Plan JSON: event keys
| key | used by | meaning |
|---|---|---|
| `type`, `time`, `duration_s`, `sync_word`, `why`, `copies` | all | what, when (clip s), length, word it is tied to, reason/credit |
| `file`, `source_time`, `subject_x` | cutaway_video, photo_card | media file, in-point in the file, horizontal centre of the subject in the crop |
| `punches[]`, `punch_scale`, `shake[]` | cutaway_video | punch-ins, their zoom, 3-frame shakes |
| `fx`, `fx_out`, `fx_s` | cutaway_video | transition in/out (zoom blur / whip), length |
| `sfx_file`, `sfx_out`, `sfx_max_s` | events | sound on the event / on the return to the speaker, max length |
| `size`, `screen_x`, `screen_y`, `color`, `border`, `pop`, `pop_s`, `max_s` | photo_card, label | card size (frame fraction), position, border colour, pop |
| `content`, `highlight_words`, `text_size`, `max_dur`, `keep_y` | text_popup, label | text, red words, size, max seconds, keep position under hook |
| `label_look`, `width_px` | label | label style/width |
| `value`, `label`, `source`, `outlet`, `prefix`, `suffix`, `decimals`, `count_s`, `steps` | counter, news_card | number counter / news card contents |

## Not in the code (names agents grepped for and did not find)
`caption_pos`, `caption_offset`, `crop_left/right/top`, `no_sfx`, `skip_density`, `no_captions`, `no_checks`, `skip_check`, `visual_only`, `plan_defaults`. (`cut_pauses_over_s` exists but only in templates/layouts.json per template, not as a plan key; an agent tried to override it per plan and had to test pause limits by hand with `efr.keep_spans`.) Real equivalents: `caption_y`, `reframe[].crop_bottom`, `--skip-prebuild`, `--skip-sound-check`, `captions_off`.

## gemini_watch.py (12-04, owner's free Gemini key, moment finding only)
`python gemini_watch.py <video> [--start S] [--end E] [--chunk 2100] [--ask "focus"]` -> Flash Lite watches+listens in chunks (360p, ~90 tokens/s; the 14 MB upload limit halves a 35-min chunk, so ~1 request per 17 min of video), prints JSON: start_s/end_s (full-video seconds), quote, famous, why, score. Counter `secrets/gemini_usage.json` stops at 450/day. Run in background. Candidates only: the active agent checks them against the transcript and applies the decision rules in `AGENTS.md`.

gemini_watch.py checks (12-04): Gemini times are MM:SS from the chunk start; every quote is matched against local Whisper (base.en, CPU, no key, no VPN). Output fields: verified, real_start_s, real_end_s, real_words. Use real_* times, ignore verified:false picks. Adds some CPU time per chunk. Moment finding needs no VPN.
