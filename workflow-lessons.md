# Workflow lessons

## 2026-11-29 patricia-ai Steve Jobs (first real T15 clip): bottleneck fixes

Measured: 88 min span 18:24-19:52 (retro.py, new version): tools busy 28 min, idle 60 min; 3 b-roll runs, 2 cuts,
3 briefs, ~11 pre-build check runs, 2 builds (then 2 more by the next session).

1. B-roll ran 3 times (missing lines searched one by one by hand-written lines jsons).
   Fix: broll_finder plans ALL b-roll moments of the script in one AI call (~40% of the clip / 1.6 s, 3-6,
   several per line, not one per line), a 2nd round of new searches for the moments with nothing usable inside the
   same run, one AI watch call per moment in parallel, rejects under 720p, burned-in text (AI flag + OCR),
   the same piece twice, look-alike products.
   Before: 3 runs 87 + 95 + 114 s + ~2 min hand work between = ~7 min, 3 of the needed pieces per run, 480p keynote.
   After: 1 run, no hand work. Batched watch: 5 of 5 moments in 315 s (but 2 were wrong: an Apple Newton for
   the iPhone prototype, an interview of someone else). Parallel watch + "no look-alikes" rule: 207 s, 3 of 5 true
   pieces, the 2 with nothing true stay on the speaker (270p and subtitle pieces rejected). AI was slow today
   (plan call 17 s, watch ~80 s per round).
2. Clip cut twice + briefed twice (script spans from YouTube captions, Drive file ~33 s earlier, cut words inside).
   Fix: topic_scan matches every script line word by word to a local Whisper of the clean source (offset found by
   sound cross-correlation, saved per file), edges on the quietest 10 ms, writes exact pieces + the ready
   context_clip.py command; then a neutral AI listen per line (one sound per request) before any cut.
   `topic_scan.py "<c>" --align <topic json>` redoes it after a line edit.
   Before: 2 cuts + 3 briefs + ~24 min of hand alignment/listening. After: 130 s cold / 30 s warm for all 3 scripts,
   and it found BEFORE cutting the 'Mhm' (Ricardo, Whisper heard 'and'), the doubled 'the the' and a leftover 'and'
   that cost the 2nd build and the 2 extra rounds.
3. Pre-build checks ran ~11 times with fixes one by one.
   Fix: every problem line gives the exact fix value in clip-file seconds plus the edit time; new SOUND CLASH (the
   build's dropped sound), text INSIDE photo cards / b-roll by OCR at its placed spot, end_word for b-roll returns;
   `python prebuild.py "<c>" <clip> --plan <plan> --autofix` applies the safe fixes (snap to word starts, clamp
   into the safe zone, pieces 1.2-1.9 s, drop a clashing sound) and rewrites the plan (.bak kept).
   Before: ~11 runs, 2-7 min hand fixing between. After: on a plan with 6 planted faults, 1 check (0.6 s) +
   1 autofix (2.3 s) = ALL CHECKS OK; with the join listen ~25-35 s.
4. Build 2 fixed: length 14.9 s < 15 (pre-build counted 0.12 s past the clip end: now clamped like the build), a
   dropped sound (now SOUND CLASH before the build), a hand-set 'And' that was the other voice's 'Mhm' (now flagged:
   a word_replace word Whisper never heard), the Jobs slide text in the bottom 25% (now OCR in SAFE ZONE).
   JOIN LISTEN now hears every join (pause cuts, cut_outs, context_clip scene joins from ctx_<name>.json), one
   sound per AI request (batched ones came back identical); a split word ('wasn't' -> 'wants a') is not an extra.
5. progress.txt: every step logs start + done (context clip, pre-build, broll, topic align added); retro.py pairs
   them, counts a step without a done line at most its target, and reports idle time on its own.
   Before: the retro showed one pre-build "took 1876 s" (idle counted as work). After: busy 28 min / idle 60 min.
Editor (test_edit PASS): brief drafts T15 from templates/standard-plan-T15.json (was T2-S2 from the old card style),
plan `logo_badge` {file, left, top, width} for a corner logo (no ffmpeg overlay after the build), sound log lines
name the word really under the sound.
Left: the 60 min idle (reading, choosing, owner) is now the biggest share: show the pick + exact cut in one reply.

## Lessons from the first T15 clip (patricia-ai Steve Jobs, 2026-11-29)
- Took ~105 min wall / ~76 min tool time, 5 builds (target 30 min, 1-2). Causes: Whisper-planned cuts missed "the the", "Mhm", a half "like" (fixed: topic_scan aligns + listens before cutting); photo-card slide text in the safe zone (fixed: OCR in prebuild); logo added after the build (fixed: logo_badge).
- Still open: (1) a context_clip re-cut moves camera-change times, plan crop switches go stale silently -> prebuild must re-detect scene changes and warn/autofix reframe times; (2) AI listen windows must be >=3 s (2 s gives nonsense); (3) AI mishears fast words ("he had"->"yeah"): treat a single-ear disagreement as a check-by-ear item, not a fail; (4) tools_lock only covers builds; prebuild/topic_scan edits by another session mid-run -> lock must cover tool edits too.
- What worked: one-reply picks, word-aligned cut commands, --autofix, neutral one-sound listens, the old API as the 2nd ear.

## 2026-11-29 fixes for the 4 open T15 issues + 3 new checks (tested on patricia-ai Jobs: ctx_jobs_t15.mp4, plan_jobs_t15_v1.json copies)
1. Stale camera-change times. New SHOT CHECK in prebuild (and --check-only): camera changes re-detected in the clip
   (ffmpeg scene > 0.3, cached); a reframe switch within 1 s of a change but not on it = flagged, --autofix snaps it
   (both neighbours); a switch on no change = flagged. Before: a switch 0.15 s early passed silently (Jobs v2 showed
   the wrong crop). After: "reframe switch at 14.52 s is 0.15 s off the camera change at 14.67 s", autofix -> 14.67;
   FRAMING also flags the 0.15 s piece ("crop 0.60-0.96 shows no whole face").
2. Listen windows >= 3 s everywhere: JOIN LISTEN 3 s around each join (was 2 s), topic_scan line listens padded to
   3 s with the words around them (expected words padded too), word_check spot PAD 1.2 -> 1.5 s.
3. Two ears: every join/line listen is heard by AI AND the old API (same sound, cached). Extra or cut word heard by
   BOTH at the same place = fail; one ear = "CHECK BY EAR" with the exact second (not a fail, also in --check-only).
   A misheard fast word (replace) is not a "cut" word; a word past the window's edge is not an extra.
   Before (first run): Jobs v1 JOIN LISTEN 2 fails ('he had a' -> 'yeah the', 'expert on' at the window edge).
   After: JOIN LISTEN OK + 1 CHECK BY EAR (3.90 s edit: AI alone hears 'yeah'). topic_scan --align: Ricardo's
   'Mhm' and 'the the' now CHECK BY EAR lines (AI only).
4. tools_lock covers tools: edit_template (also --check-only), prebuild, topic_scan, broll_finder, context_clip hold
   the lock while they run (reentrant per process); `tools_lock.py check` said BUSY during a topic_scan run. Rule line
   in CLAUDE.md step 1. (This session itself waited twice for the Jobs builds before patching.)
5. LOOK CHECK: per speaker shot, middle 60% of the crop the band shows, signalstats, predicted after the plan's adjust
   + our look chain (calibrated raw vs final on Jobs v2 + Prime: Y +0.5, sat x1.17, V +2, range x1.1; approximate) vs
   Epiphany (Y 55-64, sat 8-18, range 22-124, U 123-124, V 134-145), >5% off = flag; autofix brightness/saturation/
   contrast per shot (warmth flagged only). Note: these targets match the band's middle, not the face box (the
   approved Prime face box is Y ~92). Jobs v1: shot 1 flat 27-109 -> contrast +25; wide shot Y 48 + flat -> fixed.
6. FRAMING CHECK: OpenCV faces per shot inside the crop: face 29-36% of the band, eyes ~1/3 (22-40%), head not on the
   top edge, centred (+-8%), nobody else in frame; autofix sets that shot's reframe (scale/subject_x/offset_y), capped at
   1.35x upscale. Jobs v1 wide shot: face 25% even at the cap -> "use the close-up camera" (left for me/owner).
7. QUALITY CHECK: upscale per shot (crop px vs band): Jobs wide shot 1.56x (> 1.35x) -> scale 1.3 -> 1.12 or other
   camera; plus "the source file is only 1920x1080: ask the owner for a 4K file".
   Autofix on the stale Jobs plan: 7 changes in one run, only the close-up-camera line left.
Side bug fixed: prebuild's ffprobe size read failed on files that print the size twice (the b-roll OCR check skipped
those videos silently). test_edit PASS.
Limits: frontal faces only (a profile face gives no framing line); who is the speaker is not known (the face nearest
the crop centre counts as the speaker).

- 2026-11-30 Jobs clip: owner saw the look change at the camera switch (wide shot brighter/warmer: YAVG 62 vs 53). Cause: each camera graded to a different Epiphany target (his close vs wide numbers differ because his own footage differs). Rule: ONE consistent look per clip - grade every shot of a clip to match the main speaker shot; LOOK CHECK must also compare shots against each other (flag >5% jumps at camera changes), not only against Epiphany's targets.

- 2026-11-30 Guillaume Love is Blind: owner angry "not the Epiphany filter, dark". Cause: prebuild LOOK CHECK autofix pushed every shot to brightness -12..-24, saturation -43..-54, contrast +19..+34 (its Epiphany targets are measured on the band middle; a dark studio backdrop drags the numbers). Fix rule: never take LOOK autofix values blindly; start from standard-plan-T15 adjusts (brightness -3, contrast -5, saturation -3), look at a frame next to the Epiphany reference before building. Also: make_clip doubled the hook break ("Blind / / couples" showed a "/" on screen) when the --hook already had " / ".
## Retro l3vel3-barber 2026-11-30 10:36

Span: 09:51:10 -> 10:29:48 = 39 min: tools busy 20.1 min, idle 18.5 min (reading, choosing, hand work, waiting)

Runs: context clip 1, brief 1, pre-build 91, build 18

| step | started | took | target | slow? |
|---|---|---|---|---|
| pre-build | 09:51:26 | 3 s | 30 s |  |
| pre-build | 09:51:41 | 8 s | 30 s |  |
| pre-build | 09:51:51 | 4 s | 30 s |  |
| pre-build | 09:52:05 | 10 s | 30 s |  |
| pre-build | 09:52:18 | 4 s | 30 s |  |
| pre-build | 09:52:33 | 5 s | 30 s |  |
| pre-build | 09:52:42 | 7 s | 30 s |  |
| pre-build | 09:52:51 | 2 s | 30 s |  |
| pre-build | 09:52:56 | 3 s | 30 s |  |
| build | 09:53:01 | 39 s | 150 s |  |
| context clip | 09:53:49 | 18 s | 60 s |  |
| brief | 09:54:07 | 85 s | 60 s | SLOW |
| pre-build | 09:54:35 | 43 s | 30 s | SLOW |
| pre-build | 09:55:24 | 11 s | 30 s |  |
| pre-build | 09:55:35 | ? (no done line, counted 3 s) | 30 s |  |
| pre-build | 09:55:38 | 4 s | 30 s |  |
| pre-build | 09:55:44 | 4 s | 30 s |  |
| pre-build | 09:55:51 | ? (no done line, counted 4 s) | 30 s |  |
| pre-build | 09:55:55 | ? (no done line, counted 5 s) | 30 s |  |
| pre-build | 09:56:00 | 3 s | 30 s |  |
| pre-build | 09:56:07 | 8 s | 30 s |  |
| pre-build | 09:56:17 | 3 s | 30 s |  |
| pre-build | 09:56:23 | 3 s | 30 s |  |
| build | 09:56:26 | 41 s | 150 s |  |
| pre-build | 09:56:31 | 4 s | 30 s |  |
| pre-build | 09:56:50 | ? (no done line, counted 6 s) | 30 s |  |
| pre-build | 09:56:56 | 1 s | 30 s |  |
| pre-build | 09:57:24 | 6 s | 30 s |  |
| pre-build | 09:57:34 | ? (no done line, counted 7 s) | 30 s |  |
| pre-build | 09:57:41 | 2 s | 30 s |  |
| pre-build | 09:57:45 | 5 s | 30 s |  |
| build | 09:57:55 | ? (no done line, counted 38 s) | 150 s |  |
| pre-build | 09:58:02 | 15 s | 30 s |  |
| pre-build | 09:58:20 | 5 s | 30 s |  |
| build | 09:58:33 | 31 s | 150 s |  |
| pre-build | 09:59:25 | 4 s | 30 s |  |
| pre-build | 09:59:31 | 11 s | 30 s |  |
| pre-build | 09:59:46 | 11 s | 30 s |  |
| pre-build | 10:00:00 | 4 s | 30 s |  |
| pre-build | 10:00:09 | 5 s | 30 s |  |
| build | 10:00:14 | 48 s | 150 s |  |
| pre-build | 10:02:19 | 10 s | 30 s |  |
| pre-build | 10:02:31 | 3 s | 30 s |  |
| pre-build | 10:03:01 | 6 s | 30 s |  |
| pre-build | 10:03:11 | ? (no done line, counted 6 s) | 30 s |  |
| pre-build | 10:03:17 | 1 s | 30 s |  |
| pre-build | 10:03:20 | 3 s | 30 s |  |
| build | 10:03:25 | 40 s | 150 s |  |
| pre-build | 10:03:43 | 16 s | 30 s |  |
| pre-build | 10:04:04 | 7 s | 30 s |  |
| pre-build | 10:04:13 | 3 s | 30 s |  |
| build | 10:04:18 | 51 s | 150 s |  |
| pre-build | 10:04:24 | 8 s | 30 s |  |
| pre-build | 10:04:38 | 18 s | 30 s |  |
| pre-build | 10:05:01 | 7 s | 30 s |  |
| build | 10:05:11 | 59 s | 150 s |  |
| pre-build | 10:05:57 | 5 s | 30 s |  |
| pre-build | 10:06:10 | 6 s | 30 s |  |
| pre-build | 10:06:20 | 7 s | 30 s |  |
| pre-build | 10:06:29 | 3 s | 30 s |  |
| build | 10:06:34 | 49 s | 150 s |  |
| pre-build | 10:08:59 | 3 s | 30 s |  |
| pre-build | 10:09:03 | 6 s | 30 s |  |
| pre-build | 10:09:12 | 7 s | 30 s |  |
| pre-build | 10:09:21 | 3 s | 30 s |  |
| build | 10:09:25 | 37 s | 150 s |  |
| pre-build | 10:10:11 | 17 s | 30 s |  |
| pre-build | 10:10:39 | 8 s | 30 s |  |
| pre-build | 10:10:50 | 7 s | 30 s |  |
| pre-build | 10:10:59 | 3 s | 30 s |  |
| build | 10:11:04 | 39 s | 150 s |  |
| pre-build | 10:11:22 | ? (no done line, counted 14 s) | 30 s |  |
| pre-build | 10:11:36 | 7 s | 30 s |  |
| pre-build | 10:11:47 | 0 s | 30 s |  |
| pre-build | 10:12:00 | 4 s | 30 s |  |
| pre-build | 10:12:08 | 7 s | 30 s |  |
| pre-build | 10:12:19 | 6 s | 30 s |  |
| pre-build | 10:12:37 | 6 s | 30 s |  |
| pre-build | 10:12:56 | ? (no done line, counted 8 s) | 30 s |  |
| pre-build | 10:13:04 | 1 s | 30 s |  |
| pre-build | 10:13:09 | 16 s | 30 s |  |
| pre-build | 10:13:29 | ? (no done line, counted 1 s) | 30 s |  |
| pre-build | 10:13:30 | 6 s | 30 s |  |
| build | 10:13:37 | ? (no done line, counted 33 s) | 150 s |  |
| pre-build | 10:13:49 | 19 s | 30 s |  |
| build | 10:14:10 | 11 s | 150 s |  |
| pre-build | 10:16:41 | 4 s | 30 s |  |
| pre-build | 10:16:49 | ? (no done line, counted 11 s) | 30 s |  |
| pre-build | 10:17:00 | ? (no done line, counted 2 s) | 30 s |  |
| pre-build | 10:17:02 | 2 s | 30 s |  |
| pre-build | 10:17:08 | 0 s | 30 s |  |
| pre-build | 10:17:13 | ? (no done line, counted 7 s) | 30 s |  |
| pre-build | 10:17:20 | 1 s | 30 s |  |
| pre-build | 10:17:24 | 3 s | 30 s |  |
| pre-build | 10:17:30 | 0 s | 30 s |  |
| build | 10:17:31 | ? (no done line, counted 15 s) | 150 s |  |
| pre-build | 10:17:33 | 11 s | 30 s |  |
| build | 10:17:46 | 30 s | 150 s |  |
| pre-build | 10:17:48 | 13 s | 30 s |  |
| build | 10:18:20 | 38 s | 150 s |  |
| pre-build | 10:23:22 | 15 s | 30 s |  |
| pre-build | 10:23:56 | 16 s | 30 s |  |
| pre-build | 10:24:31 | 13 s | 30 s |  |
| pre-build | 10:24:48 | 11 s | 30 s |  |
| pre-build | 10:25:01 | 6 s | 30 s |  |
| build | 10:25:09 | 39 s | 150 s |  |
| pre-build | 10:27:48 | 7 s | 30 s |  |
| pre-build | 10:27:57 | 8 s | 30 s |  |
| pre-build | 10:28:08 | 10 s | 30 s |  |
| pre-build | 10:28:20 | 6 s | 30 s |  |
| build | 10:28:28 | 41 s | 150 s |  |

Per step (all runs): context clip 18 s; brief 85 s; pre-build 627 s; build 679 s
Idle gaps over 2 min: 2 min before pre-build at 10:16; 4 min before pre-build at 10:23
Repeated steps: pre-build x91, build x18 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: (First Press Cursor, 11-30) 7 builds: Wikimedia card = a ghost crab ("Ocypode cursor"), generic stock b-roll while good Cursor/VS Code pieces sat in the library, captions hidden under the card, frozen static UI pieces, autofix FRAMING widened the crop into the next Zoom tile twice, an OOM kill.
- Quality misses (owner/QA caught): owner: logo card mostly empty (wide wordmark in a square card); owner: cuts noticeable in sound and picture (11 joins in 16 s, hard audio joins with no fade, a "had they had, had they" stutter Whisper missed).
- Hallucinations / wrong claims: topic_scan lines were paraphrases (15-56% word match) on the coarse old captions; Whisper wrote "had they stuck" over a stutter; AI+the old API listen caught it.
- What worked (keep): few long pieces (4 joins) with tiny fillers left in beats many word cuts; every join under a b-roll or punch; stacked logo card (word above, cube below) fills the square and keeps text out of the bottom 25%; zoompan push on static UI pieces; 12 ms audio fades at joins (now in context_clip.py).
- Top problem -> fix: (1) prebuild FRAMING autofix must never widen past a split-screen/Zoom tile edge ("other person in frame" = keep the tight crop); (2) broll_finder card search must match the entity type (company/product logo, not a species with the same word); (3) still screen-recording pieces get an automatic slow push.

- Rebuild causes: (L3VEL3 Sean Casey x3, 11-30) 18 builds for 3 clips. context_clip cut 4K at 1080p (ffprobe prints height twice; fixed in context_clip.py), caption typo "barber's", source jump cuts not covered, 1-frame flicker (punch-in 1 frame after join), speaker not centred (left edge), 💈 rendered as a box in the hook font, cape print OCR'd in the bottom zone, owner changes (no Memory Reboot, Ad label at picture bottom).
- Quality misses (owner/QA caught): Memory Reboot is wrong for barber mood (owner); Ad label placement (owner); I caught speaker off-centre + emoji box only by comparing frames to Epiphany, after the agents said "done".
- Hallucinations / wrong claims: agents read "KRAY" print as a possible competitor brand (it's the cape print in L3VEL3's own footage); campaign.py live says tags NOT clickable when the page links /@lv3pro (it also wants @bonezdagoat on every clip, from card mention_channels).
- What worked (keep): own-video cut-aways only (campaign bans outside footage); one background agent per clip; frame-vs-Epiphany look before showing.
- Top problem -> fix: (1) hook emoji check: render the hook's emoji with the hook font and fail on a missing glyph (box) before the build; (2) FRAMING autofix must centre the speaker (subject_x) not just size; (3) campaign.py live: only require the @tags that are in this clip's title.
## Retro first-press 2026-11-30 18:46

Span: 16:42:56 -> 18:46:15 = 123 min: tools busy 47.8 min, idle 75.5 min (reading, choosing, hand work, waiting)

Runs: topic scan 5, broll 2, context clip 3, brief 1, pre-build 11, build 7

| step | started | took | target | slow? |
|---|---|---|---|---|
| topic scan | 16:42:56 | 257 s | 300 s |  |
| topic scan | 16:54:25 | 1 s | 300 s |  |
| topic scan | 16:54:36 | 512 s | 300 s | SLOW |
| topic scan | 17:08:10 | 368 s | 300 s | SLOW |
| context clip | 17:14:40 | 23 s | 60 s |  |
| broll | 17:14:42 | ? (no done line, counted 13 s) | 600 s |  |
| broll | 17:14:55 | 543 s | 600 s |  |
| brief | 17:15:04 | 122 s | 60 s | SLOW |
| pre-build | 17:24:03 | 66 s | 30 s | SLOW |
| pre-build | 17:25:20 | 91 s | 30 s | SLOW |
| pre-build | 17:26:57 | 6 s | 30 s |  |
| pre-build | 17:29:51 | 146 s | 30 s | SLOW |
| pre-build | 17:33:36 | 113 s | 30 s | SLOW |
| pre-build | 17:35:56 | 20 s | 30 s |  |
| build | 17:37:17 | ? (no done line, counted 150 s) | 150 s |  |
| build | 18:17:07 | 62 s | 150 s |  |
| pre-build | 18:19:33 | 5 s | 30 s |  |
| pre-build | 18:19:56 | 20 s | 30 s |  |
| build | 18:20:25 | 49 s | 150 s |  |
| pre-build | 18:22:39 | 35 s | 30 s | SLOW |
| build | 18:23:27 | 52 s | 150 s |  |
| context clip | 18:30:29 | 9 s | 60 s |  |
| pre-build | 18:31:16 | 110 s | 30 s | SLOW |
| context clip | 18:34:19 | 9 s | 60 s |  |
| pre-build | 18:34:29 | 52 s | 30 s | SLOW |
| build | 18:35:38 | 67 s | 150 s |  |
| build | 18:37:08 | 55 s | 150 s |  |
| build | 18:38:22 | 54 s | 150 s |  |
| topic scan | 18:46:15 | ? (no done line, counted 0 s) | 300 s |  |

Per step (all runs): topic scan 1138 s; broll 556 s; context clip 41 s; brief 122 s; pre-build 664 s; build 489 s
Idle gaps over 2 min: 7 min before topic scan at 16:54; 5 min before topic scan at 17:08; 3 min before pre-build at 17:29; 37 min before build at 18:17; 6 min before context clip at 18:30; 7 min before topic scan at 18:46
Repeated steps: topic scan x5, broll x2, context clip x3, pre-build x11, build x7 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: montage plates drifting with push-in / covering heads, CTA past the right 12% safe line, sound peaks/counts, ⏱️ rendered B/W (EMOJI_RE missed U+2300-23FF), m9 meme music, Nerf box in a shelf shot, faces under popups.
- Quality misses (owner/QA caught): owner caught B/W ⏱️ and the meme music; I caught a Nerf box in the owner's screenshot (QA had missed it), and the CTA missing from the title (caption needs the buy line).
- Hallucinations / wrong claims: first title had no buy line though the caption rule needs one; told the owner the emoji was fine before checking the ⏱️ case.
- What worked (keep): owner-designed style-2 plates (transparent PNG overlays, steady stickers), one fork per clip, file-marker serialised upload queues across profiles 01/02, 3 dedicated channels so 9 posts/day.
- Top problem -> fix: brand-safety scan (other brands' logos, aiming at lens) was not built into the montage QA -> add a full-res other-brand scan step to the montage brief; EMOJI_RE fixed (test_edit PASS). Shared clipboard broke emoji pastes -> set the clipboard right before each paste, re-read the box before Publish.


## L3VEL3 montages x6 (bald, bangs, low fade, afro taper, rebuild, aura), 2026-11-30
- Rebuild causes: Jan -17.2 LUFS (editor loudness undershoots on music-only clips; loudnorm after), sfx at -12 dB vs bed inaudible (needed ~-5 dB), editor drops a 2nd text starting within 0.3 s of another, short whip = 1-frame flash, source dissolve = ghost, aura too short after cutting every sword-handle frame (my over-strict brief).
- Quality misses: T15 has a hard-coded vignette (strength 25) with no plan option (breaks "no vignette"); prebuild B-ROLL/DENSITY/SHOT/FRAMING checks don't fit no-speech montages -> every montage needed --skip-prebuild.
- Hallucinations / wrong claims: Box agent called Papi's client "long curly hair" (it was already short); bald agent caught "shave spray" was really Oil Sheen Spray (good).
- What worked: one background agent per montage with a full brief + the earlier plans to copy; Box fetch agent for new footage; checking 6-7 frames myself before opening.
- Top problem -> fix: add a `montage` mode to edit_template/prebuild (no-speech: skip B-ROLL/FRAMING/JOIN, count cuts in the input, loudness to -14 on music-only, sfx gain vs bed not vs silence) + a plan option to turn the vignette off.

- 2026-11-30 First Press Amazon (owner, angry, repeated error): 'ecosystem' cut off at a join. Cause: piece ends set from Whisper word START times (+guess); Whisper also put the word start 0.1 s early and the soft '-tem' tail fooled the 'quiet' test. Fix: context_clip.py whole_words() moves each end to the first 80 ms under 8% of the piece's loud speech (max +0.6 s), short-dip rule for run-on words, starts moved back the same way; rule added to CLAUDE.md. Check after every cut: transcribe the final, every piece's last word whole.
## Retro bucket-golf 2026-12-01 05:06

Span: 03:53:28 -> 05:05:54 = 72 min: tools busy 31.6 min, idle 40.8 min (reading, choosing, hand work, waiting)

Runs: topic scan 2, context clip 9, brief 5, pre-build 15, build 5

| step | started | took | target | slow? |
|---|---|---|---|---|
| topic scan | 03:53:28 | 706 s | 300 s | SLOW |
| context clip | 04:19:24 | 117 s | 60 s | SLOW |
| topic scan | 04:20:22 | ? (no done line, counted 59 s) | 300 s |  |
| context clip | 04:22:46 | 31 s | 60 s |  |
| context clip | 04:24:07 | 51 s | 60 s |  |
| brief | 04:25:33 | 16 s | 60 s |  |
| context clip | 04:27:10 | ? (no done line, counted 14 s) | 60 s |  |
| context clip | 04:27:24 | 43 s | 60 s |  |
| context clip | 04:30:33 | ? (no done line, counted 54 s) | 60 s |  |
| context clip | 04:31:27 | 26 s | 60 s |  |
| brief | 04:32:53 | 24 s | 60 s |  |
| brief | 04:38:30 | ? (no done line, counted 18 s) | 60 s |  |
| brief | 04:38:48 | 30 s | 60 s |  |
| context clip | 04:39:11 | 37 s | 60 s |  |
| pre-build | 04:44:03 | ? (no done line, counted 30 s) | 30 s |  |
| context clip | 04:44:04 | 179 s | 60 s | SLOW |
| pre-build | 04:45:06 | 12 s | 30 s |  |
| pre-build | 04:48:11 | ? (no done line, counted 30 s) | 30 s |  |
| pre-build | 04:48:42 | 11 s | 30 s |  |
| pre-build | 04:49:40 | 8 s | 30 s |  |
| pre-build | 04:50:21 | 8 s | 30 s |  |
| brief | 04:50:26 | 28 s | 60 s |  |
| pre-build | 04:50:57 | 8 s | 30 s |  |
| build | 04:51:23 | ? (no done line, counted 150 s) | 150 s |  |
| pre-build | 04:52:15 | 41 s | 30 s | SLOW |
| pre-build | 04:53:41 | 4 s | 30 s |  |
| build | 04:54:25 | ? (no done line, counted 78 s) | 150 s |  |
| pre-build | 04:55:22 | 9 s | 30 s |  |
| build | 04:55:43 | 25 s | 150 s |  |
| pre-build | 04:59:32 | 18 s | 30 s |  |
| pre-build | 04:59:52 | 61 s | 30 s | SLOW |
| build | 05:00:05 | 85 s | 150 s |  |
| pre-build | 05:03:35 | ? (no done line, counted 7 s) | 30 s |  |
| pre-build | 05:03:42 | 9 s | 30 s |  |
| build | 05:04:11 | 82 s | 150 s |  |
| pre-build | 05:05:52 | 2 s | 30 s |  |

Per step (all runs): topic scan 765 s; context clip 552 s; brief 116 s; pre-build 258 s; build 420 s
Idle gaps over 2 min: 14 min before context clip at 04:19; 2 min before context clip at 04:30; 5 min before brief at 04:38; 4 min before pre-build at 04:44; 3 min before pre-build at 04:59; 2 min before pre-build at 05:03
Repeated steps: topic scan x2, context clip x9, brief x5, pre-build x15, build x5 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes (s-bg footshot clip; the span also counts a peer session's 'hio' runs): build 1 crashed after the render on my plan's word_doubts written as plain strings (edit_template wants {start, heard, options}); build 2 = captions were on the ball in the sneaker close-up (caption_y moved down too far) + Kyle's head cut by a 1.1 reframe on the close camera; build 3 = in the replay the ball flew right where 'What a' popped up (replay moved 0.1 s earlier, so the flight ends before the word).
- Quality misses (QA caught): context_clip piece 1 ended 0.07 s into the next 'I' (AI heard 'Wow. I'); last piece ran 2 frames into the next scene (Matt), found by a scene scan, so it now ends at 44.38; the cheer was captioned 'Oh what's wrong? Come on' by the word check (fixed by hand to 'Oh come on! Come on!', CHECK WORD for the owner).
- Hallucinations / wrong claims: the word check made up 'what's wrong'; Whisper merged 'we'll see' over 6 s of silence and missed 'Let's go/come on'; YouTube captions say 'Let's go. Come on.'
- What worked (keep): own-video cut-aways cut straight from the 4K source with ffmpeg crops (bucket, ball on sneaker, closer shot with the 3-frame shake, replay) + a 'label' REPLAY tag; visual: true on on-screen beats; keep_pauses over the whole silent shot so the shot stays uncut; frame sheets at 0.1 s to find the real contact/ball-in frames.
- Top problem -> fix: (1) prebuild DENSITY uses the T15 reference (7-11 sounds/10 s) even when the card asks for fewer (sfx_per_20s 6-12): read the card's sfx_per_20s and cut-away limits (forced --skip-prebuild here); (2) sounds that come with an event (sfx_file) can't be marked visual: let cutaway events pass visual on to their sound; (3) edit_template: check word_doubts' format in --check-only, not after the render; (4) context_clip: warn when a piece runs past a scene change in the source.

## Retro bucket-golf 2026-12-01 05:12

Span: 04:19:24 -> 05:09:53 = 50 min: tools busy 21.5 min, idle 29.0 min (reading, choosing, hand work, waiting)

Runs: topic scan 1, context clip 9, brief 5, pre-build 18, build 7

| step | started | took | target | slow? |
|---|---|---|---|---|
| context clip | 04:19:24 | 117 s | 60 s | SLOW |
| topic scan | 04:20:22 | ? (no done line, counted 59 s) | 300 s |  |
| context clip | 04:22:46 | 31 s | 60 s |  |
| context clip | 04:24:07 | 51 s | 60 s |  |
| brief | 04:25:33 | 16 s | 60 s |  |
| context clip | 04:27:10 | ? (no done line, counted 14 s) | 60 s |  |
| context clip | 04:27:24 | 43 s | 60 s |  |
| context clip | 04:30:33 | ? (no done line, counted 54 s) | 60 s |  |
| context clip | 04:31:27 | 26 s | 60 s |  |
| brief | 04:32:53 | 24 s | 60 s |  |
| brief | 04:38:30 | ? (no done line, counted 18 s) | 60 s |  |
| brief | 04:38:48 | 30 s | 60 s |  |
| context clip | 04:39:11 | 37 s | 60 s |  |
| pre-build | 04:44:03 | ? (no done line, counted 30 s) | 30 s |  |
| context clip | 04:44:04 | 179 s | 60 s | SLOW |
| pre-build | 04:45:06 | 12 s | 30 s |  |
| pre-build | 04:48:11 | ? (no done line, counted 30 s) | 30 s |  |
| pre-build | 04:48:42 | 11 s | 30 s |  |
| pre-build | 04:49:40 | 8 s | 30 s |  |
| pre-build | 04:50:21 | 8 s | 30 s |  |
| brief | 04:50:26 | 28 s | 60 s |  |
| pre-build | 04:50:57 | 8 s | 30 s |  |
| build | 04:51:23 | ? (no done line, counted 150 s) | 150 s |  |
| pre-build | 04:52:15 | 41 s | 30 s | SLOW |
| pre-build | 04:53:41 | 4 s | 30 s |  |
| build | 04:54:25 | ? (no done line, counted 78 s) | 150 s |  |
| pre-build | 04:55:22 | 9 s | 30 s |  |
| build | 04:55:43 | 25 s | 150 s |  |
| pre-build | 04:59:32 | 18 s | 30 s |  |
| pre-build | 04:59:52 | 61 s | 30 s | SLOW |
| build | 05:00:05 | 85 s | 150 s |  |
| pre-build | 05:03:35 | ? (no done line, counted 7 s) | 30 s |  |
| pre-build | 05:03:42 | 9 s | 30 s |  |
| build | 05:04:11 | 82 s | 150 s |  |
| pre-build | 05:05:52 | 2 s | 30 s |  |
| pre-build | 05:06:44 | 3 s | 30 s |  |
| pre-build | 05:07:03 | 0 s | 30 s |  |
| pre-build | 05:07:04 | 4 s | 30 s |  |
| build | 05:07:20 | ? (no done line, counted 11 s) | 150 s |  |
| build | 05:07:31 | 79 s | 150 s |  |

Per step (all runs): topic scan 59 s; context clip 552 s; brief 116 s; pre-build 265 s; build 510 s
Idle gaps over 2 min: 2 min before context clip at 04:30; 5 min before brief at 04:38; 4 min before pre-build at 04:44; 3 min before pre-build at 04:59; 2 min before pre-build at 05:03
Repeated steps: context clip x9, brief x5, pre-build x18, build x7 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes (s-bg 'hio' hole-in-one/flag clip; span also counts the peer footshot runs): v1 -> captions sat on the bucket/ball at caption_y 0.055 (moved to 0.2) and 'Oh! Hole' / 'counts Check' were joined into one caption (a lone word merges with its neighbour; fixed by word end times); v2 -> 'the Flag' capitalised, graphic sliver + cap cut on the last shot (scale 1.1 removed).
- Quality misses (QA caught): the owner's brief said the ball 'drops in', but frame-by-frame the ball HITS THE FLAG and bounces away (that is why Steven argues 'flag counts'); the first ball is his teammate's, not the rival's; the pause cutter dropped the whole silent swing/flight (10.9 s spoken) until keep_pauses covered it; captions sit over the creator's rules-card banner (caption height is one value for the whole clip).
- Hallucinations / wrong claims: Whisper wrote 'Oh wait' / 'on the way' for a far-off 'No way' and stretched 'Hole in one' over the 'Oh!' shout; AI heard 'fly/flight counts' for 'flag counts'; the brief transcript invented 'The' before 'flag' then the build's Whisper + the old API did hear it (kept, CHECK WORD).
- What worked (keep): reading the scene at 30 fps zoomed crops before planning (found the flag hit); red-colour tracking of the bucket per frame to set subject_x; own-footage pieces pre-cropped at the band aspect (0.815) so the editor can't widen them into the scoreboard; visual: true + plan sfx instead of event sfx_file; reframe 'checked' on switches inside whip pans.
- Top problem -> fix: (1) caption_y per time range in the plan (action shots need low captions, a creator graphic needs them elsewhere); (2) a plan 'caption_break' after a word so a lone word never merges into the next line ('Oh! Hole'); (3) the main-picture shake layer moves the hook bar too, so no 3-frame shake was possible outside a cut-away: make 'shake' picture-only like the cut-away shake; (4) AUTO CHECK treats a text_popup tag (REPLAY) as an off-centre caption; (5) prebuild DENSITY/B-ROLL should read the card's sfx_per_20s and own-footage-only limits (forced --skip-prebuild again).

## Retro bucket-golf 2026-12-01 05:29

Span: 04:19:24 -> 05:23:06 = 64 min: tools busy 25.3 min, idle 38.4 min (reading, choosing, hand work, waiting)

Runs: topic scan 1, context clip 9, brief 5, pre-build 21, build 9

| step | started | took | target | slow? |
|---|---|---|---|---|
| context clip | 04:19:24 | 117 s | 60 s | SLOW |
| topic scan | 04:20:22 | ? (no done line, counted 59 s) | 300 s |  |
| context clip | 04:22:46 | 31 s | 60 s |  |
| context clip | 04:24:07 | 51 s | 60 s |  |
| brief | 04:25:33 | 16 s | 60 s |  |
| context clip | 04:27:10 | ? (no done line, counted 14 s) | 60 s |  |
| context clip | 04:27:24 | 43 s | 60 s |  |
| context clip | 04:30:33 | ? (no done line, counted 54 s) | 60 s |  |
| context clip | 04:31:27 | 26 s | 60 s |  |
| brief | 04:32:53 | 24 s | 60 s |  |
| brief | 04:38:30 | ? (no done line, counted 18 s) | 60 s |  |
| brief | 04:38:48 | 30 s | 60 s |  |
| context clip | 04:39:11 | 37 s | 60 s |  |
| pre-build | 04:44:03 | ? (no done line, counted 30 s) | 30 s |  |
| context clip | 04:44:04 | 179 s | 60 s | SLOW |
| pre-build | 04:45:06 | 12 s | 30 s |  |
| pre-build | 04:48:11 | ? (no done line, counted 30 s) | 30 s |  |
| pre-build | 04:48:42 | 11 s | 30 s |  |
| pre-build | 04:49:40 | 8 s | 30 s |  |
| pre-build | 04:50:21 | 8 s | 30 s |  |
| brief | 04:50:26 | 28 s | 60 s |  |
| pre-build | 04:50:57 | 8 s | 30 s |  |
| build | 04:51:23 | ? (no done line, counted 150 s) | 150 s |  |
| pre-build | 04:52:15 | 41 s | 30 s | SLOW |
| pre-build | 04:53:41 | 4 s | 30 s |  |
| build | 04:54:25 | ? (no done line, counted 78 s) | 150 s |  |
| pre-build | 04:55:22 | 9 s | 30 s |  |
| build | 04:55:43 | 25 s | 150 s |  |
| pre-build | 04:59:32 | 18 s | 30 s |  |
| pre-build | 04:59:52 | 61 s | 30 s | SLOW |
| build | 05:00:05 | 85 s | 150 s |  |
| pre-build | 05:03:35 | ? (no done line, counted 7 s) | 30 s |  |
| pre-build | 05:03:42 | 9 s | 30 s |  |
| build | 05:04:11 | 82 s | 150 s |  |
| pre-build | 05:05:52 | 2 s | 30 s |  |
| pre-build | 05:06:44 | 3 s | 30 s |  |
| pre-build | 05:07:03 | 0 s | 30 s |  |
| pre-build | 05:07:04 | 4 s | 30 s |  |
| build | 05:07:20 | ? (no done line, counted 11 s) | 150 s |  |
| build | 05:07:31 | 79 s | 150 s |  |
| pre-build | 05:14:42 | 0 s | 30 s |  |
| pre-build | 05:15:25 | 0 s | 30 s |  |
| build | 05:15:43 | 120 s | 150 s |  |
| pre-build | 05:21:03 | 0 s | 30 s |  |
| build | 05:21:20 | 106 s | 150 s |  |

Per step (all runs): topic scan 59 s; context clip 552 s; brief 116 s; pre-build 265 s; build 736 s
Idle gaps over 2 min: 2 min before context clip at 04:30; 5 min before brief at 04:38; 4 min before pre-build at 04:44; 3 min before pre-build at 04:59; 2 min before pre-build at 05:03; 6 min before pre-build at 05:14; 3 min before pre-build at 05:21
Repeated steps: context clip x9, brief x5, pre-build x21, build x9 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: (oneshot, agent s-bg; table mixes the 2 peer bucket-golf agents) 3 builds: v1 captions sat on the bucket in both same-video cut-aways (fix caption_y 0.15) + replay/impact cut-aways never punched in; v2 replay still unzoomed: cutaway punches only fire when the punch time is on a frame (steps = p <= on_frame(a)+1e-3; 0.27 s never matched) -> 0.3 s fixed it; also a 1-frame main-track blip between two back-to-back cut-aways from 1.22 s plan durations vs 1.2 s pieces.
- Quality misses (owner/QA caught): first cut lost the backswing: I timed the shot from a yt-dlp --download-sections proxy whose video ran ~1 s off its audio; times must come from the ctx clip itself. Source scoreboard graphic shows half-cropped in the bucket crops.
- Hallucinations / wrong claims: Whisper 'Bang!' over a loud yell after the hit (AI 'Oh god'/'Dang', the old API nothing on the short window, both 'Oh! Dang!' on the full clip): left uncaptioned, flagged CHECK WORD.
- What worked (keep): own topic json + topic_scan --align for word times; keep_pauses for a silent action shot; same-video cut-aways via source_time; visual: true on action beats; checked: true on eye-checked reframes (scene score misses angle joins).
- Top problem -> fix: (1) edit_from_reference cut-away punches: compare against the frame-rounded punch time (on_frame(p)) so any punch time works; (2) prebuild DENSITY sounds should read the card's sfx_per_20s (card 6-12/20 s vs fixed 7-11/10 s forced --skip-prebuild); (3) broll() source_time starts ~0.95 s before the asked time when no scene cut is near (wide starts at t-1, piece at shot start) - start at the asked time.

## Retro first-press 2026-12-01 10:11

Span: 08:49:40 -> 10:11:01 = 81 min: tools busy 41.4 min, idle 40.0 min (reading, choosing, hand work, waiting)

Runs: topic scan 8, broll 16, context clip 5, brief 7, pre-build 48, build 4

| step | started | took | target | slow? |
|---|---|---|---|---|
| topic scan | 08:49:40 | 254 s | 300 s |  |
| topic scan | 08:54:11 | 283 s | 300 s |  |
| topic scan | 09:32:21 | ? (no done line, counted 206 s) | 300 s |  |
| broll | 09:34:52 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 09:34:54 | ? (no done line, counted 250 s) | 600 s |  |
| context clip | 09:35:17 | 5 s | 60 s |  |
| brief | 09:35:23 | ? (no done line, counted 60 s) | 60 s |  |
| topic scan | 09:35:47 | ? (no done line, counted 148 s) | 300 s |  |
| topic scan | 09:38:15 | 38 s | 300 s |  |
| broll | 09:39:04 | ? (no done line, counted 1 s) | 600 s |  |
| broll | 09:39:05 | 16 s | 600 s |  |
| context clip | 09:39:20 | 6 s | 60 s |  |
| brief | 09:39:27 | ? (no done line, counted 6 s) | 60 s |  |
| brief | 09:39:33 | 0 s | 60 s |  |
| broll | 09:39:33 | ? (no done line, counted 1 s) | 600 s |  |
| broll | 09:39:34 | 298 s | 600 s |  |
| topic scan | 09:43:17 | ? (no done line, counted 119 s) | 300 s |  |
| pre-build | 09:44:38 | 7 s | 30 s |  |
| pre-build | 09:44:48 | ? (no done line, counted 18 s) | 30 s |  |
| pre-build | 09:45:06 | 28 s | 30 s |  |
| topic scan | 09:45:16 | 3 s | 300 s |  |
| pre-build | 09:45:36 | ? (no done line, counted 4 s) | 30 s |  |
| pre-build | 09:45:40 | 6 s | 30 s |  |
| context clip | 09:46:10 | 9 s | 60 s |  |
| pre-build | 09:46:56 | 7 s | 30 s |  |
| broll | 09:47:05 | ? (no done line, counted 2 s) | 600 s |  |
| context clip | 09:47:06 | 5 s | 60 s |  |
| broll | 09:47:07 | ? (no done line, counted 76 s) | 600 s |  |
| brief | 09:47:11 | ? (no done line, counted 60 s) | 60 s |  |
| topic scan | 09:47:15 | 173 s | 300 s |  |
| broll | 09:48:23 | ? (no done line, counted 2 s) | 600 s |  |
| brief | 09:48:23 | 70 s | 60 s | SLOW |
| broll | 09:48:25 | 193 s | 600 s |  |
| pre-build | 09:53:01 | 20 s | 30 s |  |
| pre-build | 09:53:25 | 26 s | 30 s |  |
| pre-build | 09:53:53 | 5 s | 30 s |  |
| pre-build | 09:55:24 | ? (no done line, counted 29 s) | 30 s |  |
| broll | 09:55:27 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 09:55:29 | 304 s | 600 s |  |
| pre-build | 09:55:53 | 13 s | 30 s |  |
| pre-build | 09:56:14 | 11 s | 30 s |  |
| context clip | 09:56:28 | 10 s | 60 s |  |
| pre-build | 09:56:30 | 11 s | 30 s |  |
| brief | 09:56:40 | ? (no done line, counted 60 s) | 60 s |  |
| pre-build | 09:56:44 | ? (no done line, counted 4 s) | 30 s |  |
| pre-build | 09:56:48 | 8 s | 30 s |  |
| pre-build | 09:57:36 | 5 s | 30 s |  |
| pre-build | 09:57:42 | 14 s | 30 s |  |
| pre-build | 09:57:58 | 11 s | 30 s |  |
| pre-build | 09:58:41 | ? (no done line, counted 11 s) | 30 s |  |
| pre-build | 09:58:52 | 8 s | 30 s |  |
| pre-build | 09:59:04 | ? (no done line, counted 5 s) | 30 s |  |
| pre-build | 09:59:09 | 8 s | 30 s |  |
| pre-build | 09:59:20 | 8 s | 30 s |  |
| pre-build | 09:59:30 | 9 s | 30 s |  |
| pre-build | 09:59:42 | 8 s | 30 s |  |
| build | 09:59:52 | 49 s | 150 s |  |
| pre-build | 10:01:07 | 17 s | 30 s |  |
| broll | 10:01:13 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 10:01:15 | ? (no done line, counted 274 s) | 600 s |  |
| pre-build | 10:01:30 | 17 s | 30 s |  |
| pre-build | 10:01:50 | 10 s | 30 s |  |
| pre-build | 10:03:26 | 8 s | 30 s |  |
| pre-build | 10:03:36 | ? (no done line, counted 11 s) | 30 s |  |
| pre-build | 10:03:47 | 3 s | 30 s |  |
| pre-build | 10:03:52 | 9 s | 30 s |  |
| pre-build | 10:04:14 | 7 s | 30 s |  |
| build | 10:04:21 | 37 s | 150 s |  |
| pre-build | 10:04:28 | 5 s | 30 s |  |
| pre-build | 10:04:35 | 10 s | 30 s |  |
| pre-build | 10:04:49 | 9 s | 30 s |  |
| pre-build | 10:05:09 | 9 s | 30 s |  |
| pre-build | 10:05:22 | 12 s | 30 s |  |
| pre-build | 10:05:38 | 11 s | 30 s |  |
| broll | 10:05:49 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 10:05:51 | 28 s | 600 s |  |
| build | 10:05:52 | 50 s | 150 s |  |
| pre-build | 10:07:00 | 13 s | 30 s |  |
| pre-build | 10:07:46 | 28 s | 30 s |  |
| pre-build | 10:08:24 | 17 s | 30 s |  |
| brief | 10:08:50 | 1 s | 60 s |  |
| pre-build | 10:08:50 | ? (no done line, counted 2 s) | 30 s |  |
| pre-build | 10:08:52 | 7 s | 30 s |  |
| build | 10:09:00 | 52 s | 150 s |  |
| pre-build | 10:09:28 | ? (no done line, counted 18 s) | 30 s |  |
| pre-build | 10:09:46 | 18 s | 30 s |  |
| pre-build | 10:10:36 | 11 s | 30 s |  |
| pre-build | 10:10:53 | 8 s | 30 s |  |

Per step (all runs): topic scan 1224 s; broll 1453 s; context clip 35 s; brief 257 s; pre-build 544 s; build 188 s
Idle gaps over 2 min: 33 min before topic scan at 09:32
Repeated steps: topic scan x8, broll x16, context clip x5, brief x7, pre-build x48, build x4 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: (pure steel, agent willie; table mixes the peer Ticketmaster agent) 1 build so far + 1 pending: v1 photo card covered the captions at 0-2.4 s (place_card reads layout caption_y, not the plan's caption_y 0.114) + a 1-frame shot at 0.13 s (card at 0.12 s instead of 0.0).
- Quality misses (owner/QA caught): auto reframe (and FRAMING CHECK's own suggestion) framed the LA-cap listener, not Jake (3-panel call layout); caught by comparing to the approved reddit_r2 final. Hand-written topic json had 67 words / 21.3 s and the 'Every' + 'ex' false starts stayed in the ctx cut (Whisper never heard them).
- Hallucinations / wrong claims: QA 'the the' at 1.94 s (AI alone) not heard on a second neutral listen. the old API ear returned None on every listen (second ear missing).
- What worked (keep): neutral listens on short windows found both false starts; Pixabay/Wikimedia only b-roll (YouTube bot-flagged) reached 35% share with real bomb photos + steel works; card = Nagasaki cloud square crop.
- Top problem -> fix: (1) make_clip.place_card: use the plan's caption_y (plan.get('caption_y') or layout) for cap_hi; (2) make_clip --accept change regenerates the plan and silently drops hand edits: keep the plan when only --accept changes; (3) reframe/face pick on multi-panel calls: prefer the speaking face (mouth motion vs voice), not the biggest one. 

## Retro first-press 2026-12-01 10:15

Span: 08:49:40 -> 10:14:55 = 85 min: tools busy 42.7 min, idle 42.6 min (reading, choosing, hand work, waiting)

Runs: topic scan 8, broll 16, context clip 7, brief 7, pre-build 52, build 4

| step | started | took | target | slow? |
|---|---|---|---|---|
| topic scan | 08:49:40 | 254 s | 300 s |  |
| topic scan | 08:54:11 | 283 s | 300 s |  |
| topic scan | 09:32:21 | ? (no done line, counted 206 s) | 300 s |  |
| broll | 09:34:52 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 09:34:54 | ? (no done line, counted 250 s) | 600 s |  |
| context clip | 09:35:17 | 5 s | 60 s |  |
| brief | 09:35:23 | ? (no done line, counted 60 s) | 60 s |  |
| topic scan | 09:35:47 | ? (no done line, counted 148 s) | 300 s |  |
| topic scan | 09:38:15 | 38 s | 300 s |  |
| broll | 09:39:04 | ? (no done line, counted 1 s) | 600 s |  |
| broll | 09:39:05 | 16 s | 600 s |  |
| context clip | 09:39:20 | 6 s | 60 s |  |
| brief | 09:39:27 | ? (no done line, counted 6 s) | 60 s |  |
| brief | 09:39:33 | 0 s | 60 s |  |
| broll | 09:39:33 | ? (no done line, counted 1 s) | 600 s |  |
| broll | 09:39:34 | 298 s | 600 s |  |
| topic scan | 09:43:17 | ? (no done line, counted 119 s) | 300 s |  |
| pre-build | 09:44:38 | 7 s | 30 s |  |
| pre-build | 09:44:48 | ? (no done line, counted 18 s) | 30 s |  |
| pre-build | 09:45:06 | 28 s | 30 s |  |
| topic scan | 09:45:16 | 3 s | 300 s |  |
| pre-build | 09:45:36 | ? (no done line, counted 4 s) | 30 s |  |
| pre-build | 09:45:40 | 6 s | 30 s |  |
| context clip | 09:46:10 | 9 s | 60 s |  |
| pre-build | 09:46:56 | 7 s | 30 s |  |
| broll | 09:47:05 | ? (no done line, counted 2 s) | 600 s |  |
| context clip | 09:47:06 | 5 s | 60 s |  |
| broll | 09:47:07 | ? (no done line, counted 76 s) | 600 s |  |
| brief | 09:47:11 | ? (no done line, counted 60 s) | 60 s |  |
| topic scan | 09:47:15 | 173 s | 300 s |  |
| broll | 09:48:23 | ? (no done line, counted 2 s) | 600 s |  |
| brief | 09:48:23 | 70 s | 60 s | SLOW |
| broll | 09:48:25 | 193 s | 600 s |  |
| pre-build | 09:53:01 | 20 s | 30 s |  |
| pre-build | 09:53:25 | 26 s | 30 s |  |
| pre-build | 09:53:53 | 5 s | 30 s |  |
| pre-build | 09:55:24 | ? (no done line, counted 29 s) | 30 s |  |
| broll | 09:55:27 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 09:55:29 | 304 s | 600 s |  |
| pre-build | 09:55:53 | 13 s | 30 s |  |
| pre-build | 09:56:14 | 11 s | 30 s |  |
| context clip | 09:56:28 | 10 s | 60 s |  |
| pre-build | 09:56:30 | 11 s | 30 s |  |
| brief | 09:56:40 | ? (no done line, counted 60 s) | 60 s |  |
| pre-build | 09:56:44 | ? (no done line, counted 4 s) | 30 s |  |
| pre-build | 09:56:48 | 8 s | 30 s |  |
| pre-build | 09:57:36 | 5 s | 30 s |  |
| pre-build | 09:57:42 | 14 s | 30 s |  |
| pre-build | 09:57:58 | 11 s | 30 s |  |
| pre-build | 09:58:41 | ? (no done line, counted 11 s) | 30 s |  |
| pre-build | 09:58:52 | 8 s | 30 s |  |
| pre-build | 09:59:04 | ? (no done line, counted 5 s) | 30 s |  |
| pre-build | 09:59:09 | 8 s | 30 s |  |
| pre-build | 09:59:20 | 8 s | 30 s |  |
| pre-build | 09:59:30 | 9 s | 30 s |  |
| pre-build | 09:59:42 | 8 s | 30 s |  |
| build | 09:59:52 | 49 s | 150 s |  |
| pre-build | 10:01:07 | 17 s | 30 s |  |
| broll | 10:01:13 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 10:01:15 | ? (no done line, counted 274 s) | 600 s |  |
| pre-build | 10:01:30 | 17 s | 30 s |  |
| pre-build | 10:01:50 | 10 s | 30 s |  |
| pre-build | 10:03:26 | 8 s | 30 s |  |
| pre-build | 10:03:36 | ? (no done line, counted 11 s) | 30 s |  |
| pre-build | 10:03:47 | 3 s | 30 s |  |
| pre-build | 10:03:52 | 9 s | 30 s |  |
| pre-build | 10:04:14 | 7 s | 30 s |  |
| build | 10:04:21 | 37 s | 150 s |  |
| pre-build | 10:04:28 | 5 s | 30 s |  |
| pre-build | 10:04:35 | 10 s | 30 s |  |
| pre-build | 10:04:49 | 9 s | 30 s |  |
| pre-build | 10:05:09 | 9 s | 30 s |  |
| pre-build | 10:05:22 | 12 s | 30 s |  |
| pre-build | 10:05:38 | 11 s | 30 s |  |
| broll | 10:05:49 | ? (no done line, counted 2 s) | 600 s |  |
| broll | 10:05:51 | 28 s | 600 s |  |
| build | 10:05:52 | 50 s | 150 s |  |
| pre-build | 10:07:00 | 13 s | 30 s |  |
| pre-build | 10:07:46 | 28 s | 30 s |  |
| pre-build | 10:08:24 | 17 s | 30 s |  |
| brief | 10:08:50 | 1 s | 60 s |  |
| pre-build | 10:08:50 | ? (no done line, counted 2 s) | 30 s |  |
| pre-build | 10:08:52 | 7 s | 30 s |  |
| build | 10:09:00 | 52 s | 150 s |  |
| pre-build | 10:09:28 | ? (no done line, counted 18 s) | 30 s |  |
| pre-build | 10:09:46 | 18 s | 30 s |  |
| pre-build | 10:10:36 | 11 s | 30 s |  |
| pre-build | 10:10:53 | 8 s | 30 s |  |
| pre-build | 10:12:40 | 28 s | 30 s |  |
| context clip | 10:13:27 | 5 s | 60 s |  |
| pre-build | 10:13:46 | 25 s | 30 s |  |
| pre-build | 10:14:27 | 13 s | 30 s |  |
| context clip | 10:14:46 | 5 s | 60 s |  |
| pre-build | 10:14:49 | 6 s | 30 s |  |

Per step (all runs): topic scan 1224 s; broll 1453 s; context clip 45 s; brief 257 s; pre-build 616 s; build 188 s
Idle gaps over 2 min: 33 min before topic scan at 09:32
Repeated steps: topic scan x8, broll x16, context clip x7, brief x7, pre-build x52, build x4 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: (ticketmaster_r1, agent willie; table mixes the peer ai_internet agent) 3 builds: v1 the crop showed the Riverside lower-third bar ('FIRST PRESS / Welcome') + the next guest's tile edge (auto reframe 1.122 on a 3-tile 1080p call) and the square card cut the wide logo to 'icketmaste'; v2 captions sat on the beard/chin (caption_y 0.055 with the bigger face) though FRAMING CHECK said OK; v3 OK (reframe 1.37 / subject_x 0.1715 / offset_y 0.108, caption_y 0.12, card 0.38 at 0.272).
- Quality misses (owner/QA caught): auto photo card = a Statista bar chart (with the cut 'Eventbrite' + watermark) instead of the logo; lemonade b-roll = lemon slices in water, not a stand; no b-roll at 2-5 s; captions 'with a ticket master' + an extra 'and' (Whisper only: the old API out of credits, so no second listen).
- Hallucinations / wrong claims: brief said 'local 4K source': Willie Episode.mp4 is 1920x1080 (speaker tile 660x840, ~1.64x upscale). AI heard 'and' after 'Ticketmaster' only in the final with music, not on the clean cut. My own 'company is cut' guess was wrong: extending to 240.98 added 'when'; 240.83 was right.
- What worked (keep): Wikimedia wordmark on brand-blue square = clean full-logo card; Wikimedia real lemonade-stand still + Pixabay 4K concert crowd when YouTube was blocked; tiny AI listens on source windows (end 185.84 vs 185.96) to settle WHOLE WORD edges.
- Top problem -> fix: (1) prebuild FRAMING CHECK passed captions on the chin: its chin estimate is too high for close faces, add a margin / measure the beard bottom; (2) reframe should detect a multi-tile call layout + burned-in lower third and crop to the speaker tile by itself; (3) card picker must reject charts/infographics and prefer the brand logo; (4) card_png crops everything square: fit a wide logo on a brand-colour square instead; (5) YouTube bot-check blocks all b-roll downloads (owner deciding).

## Retro chris-heyn 2026-12-01 12:30

Span: 08:36:53 -> 08:41:13 = 4 min: tools busy 2.3 min, idle 2.1 min (reading, choosing, hand work, waiting)

Runs: pre-build 3, build 2

| step | started | took | target | slow? |
|---|---|---|---|---|
| pre-build | 08:37:35 | 18 s | 30 s |  |
| build | 08:37:53 | 34 s | 150 s |  |
| pre-build | 08:39:31 | 17 s | 30 s |  |
| pre-build | 08:40:06 | 20 s | 30 s |  |
| build | 08:40:26 | 47 s | 150 s |  |

Per step (all runs): pre-build 55 s; build 81 s
Repeated steps: pre-build x3, build x2 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: Margiela 3 owner rounds (20,000 split into '20' + ',000'; captions on the chin; pauses/'uh'/'bout' left in), Bape 5 (speaker off-screen 0-4 s from the auto reframe, dark opener, soft piece, card duplicating the same package shot), Labels 4 (Capitol tower misleading, head touching hook bar, breaths). make_clip --redo cut silently kept the old pieces (it reads script['cut'], not line cut_pieces).
- Quality misses (owner/QA caught): number split in captions (owner), captions over the face (owner), not tight like Epiphany (owner: pauses, stutters); first word 'Margiela' and 'GATs' cut at piece edges (me); speaker not in frame at the start (me, Epiphany frame compare).
- Hallucinations / wrong claims: the planner's 'no word where 1.2 s fits before the last clause' left Margiela with no b-roll; FRAMING 'other person' false alarms (painting); YT caption '8 years' vs heard 'five' -> dropped the number.
- What worked (keep): 4K episode locally (yt-dlp bot block passed later); one fork agent per clip in parallel; my frame strip vs Epiphany before every open; card from the episode's own frame; owner OK'd soft hits only + Memory Reboot (copyright: no issues x3).
- Top problem -> fix: clips reached the owner not tight and with caption bugs. Fixed now: numbers stay one word in transcribe (reference_analysis.py, test_edit PASS) + CLAUDE.md caption rule. Next fix (open): make_clip should run the TIGHT pass (cut every gap >0.12 s / filler via word times) before the first build, and --redo cut should take line cut_pieces.

## Retro l3vel3-barber 2026-12-01 12:43

Span: 08:52:03 -> 09:01:11 = 9 min: tools busy 2.6 min, idle 6.5 min (reading, choosing, hand work, waiting)

Runs: pre-build 4, build 8

| step | started | took | target | slow? |
|---|---|---|---|---|
| pre-build | 08:52:03 | 5 s | 30 s |  |
| build | 08:52:18 | 27 s | 150 s |  |
| build | 08:54:23 | 18 s | 150 s |  |
| build | 08:55:00 | 19 s | 150 s |  |
| pre-build | 08:55:13 | 5 s | 30 s |  |
| pre-build | 08:55:23 | 12 s | 30 s |  |
| pre-build | 08:55:47 | 10 s | 30 s |  |
| build | 08:56:01 | ? (no done line, counted 6 s) | 150 s |  |
| build | 08:56:07 | 19 s | 150 s |  |
| build | 08:58:26 | ? (no done line, counted 6 s) | 150 s |  |
| build | 08:58:32 | 19 s | 150 s |  |
| build | 09:00:54 | 17 s | 150 s |  |

Per step (all runs): pre-build 32 s; build 131 s
Idle gaps over 2 min: 2 min before build at 09:00
Repeated steps: pre-build x4, build x8 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: l3vel3 12-01 (6 montages): Drastic 1 fix (CG lightning flash), Mustafa 2 fixes (zoom pushed hair under hook; blurry push-in frames), beard 1 fix (empty 3 s reveal). Javier built fine but the OWNER REJECTED it: the source was a clipper ad (tools held next to the head, no cutting on camera).
- Quality misses (owner/QA caught): "haircut montage" = hair visibly being cut in every shot; I picked Javier from a contact sheet without checking that. Ad label sits on beard/jaw in tight close-ups.
- Hallucinations / wrong claims: I told the owner 2 old finals (aura, Drastic rebuild) were unposted only after checking status.md + the public Shorts lists: right. Earlier I wrongly named Backroad Tunes as a barber channel (fixed in chat).
- What worked (keep): reading the public Box share without the browser (postStreamData JSON, box_download_shared_file) gave 2,000 files + direct downloads; T15 montage pattern (muted source, beat cuts, Ad bottom) built each clip in 1-3 builds; one upload agent doing 2 channels back to back.
- Top problem -> fix: montage picks need a "real cutting on camera" check (look for blade on hair in 3+ frames) before showing; campaign.py live should check the card's YouTube tag (@Conversationsthatqure), not @bonezdagoat; editor needs a montage mode (no-speech: skip b-roll/density/join checks, keep source fps).
## Retro l3vel3-barber 2026-12-02 03:01

Span: 01:15:56 -> 03:01:11 = 105 min: tools busy 16.4 min, idle 88.8 min (reading, choosing, hand work, waiting)

Runs: brief 5, pre-build 19, build 12

| step | started | took | target | slow? |
|---|---|---|---|---|
| pre-build | 01:15:56 | 18 s | 30 s |  |
| build | 01:16:27 | 81 s | 150 s |  |
| build | 01:20:17 | 51 s | 150 s |  |
| build | 01:24:20 | 63 s | 150 s |  |
| build | 01:48:37 | 66 s | 150 s |  |
| pre-build | 02:20:25 | 12 s | 30 s |  |
| build | 02:21:04 | 46 s | 150 s |  |
| brief | 02:31:54 | 24 s | 60 s |  |
| pre-build | 02:33:30 | 19 s | 30 s |  |
| build | 02:34:19 | 33 s | 150 s |  |
| brief | 02:34:57 | 29 s | 60 s |  |
| pre-build | 02:36:40 | ? (no done line, counted 30 s) | 30 s |  |
| pre-build | 02:38:10 | 92 s | 30 s | SLOW |
| build | 02:41:34 | 16 s | 150 s |  |
| brief | 02:42:05 | 13 s | 60 s |  |
| pre-build | 02:42:19 | 77 s | 30 s | SLOW |
| brief | 02:43:21 | 12 s | 60 s |  |
| brief | 02:45:26 | 8 s | 60 s |  |
| pre-build | 02:45:35 | ? (no done line, counted 30 s) | 30 s |  |
| pre-build | 02:46:09 | 5 s | 30 s |  |
| pre-build | 02:47:04 | 19 s | 30 s |  |
| pre-build | 02:47:58 | ? (no done line, counted 1 s) | 30 s |  |
| pre-build | 02:47:59 | 4 s | 30 s |  |
| pre-build | 02:48:15 | 4 s | 30 s |  |
| build | 02:48:21 | 39 s | 150 s |  |
| pre-build | 02:49:09 | 5 s | 30 s |  |
| build | 02:49:30 | 41 s | 150 s |  |
| pre-build | 02:56:39 | 24 s | 30 s |  |
| build | 02:57:06 | 58 s | 150 s |  |
| pre-build | 02:57:16 | 21 s | 30 s |  |
| pre-build | 02:57:56 | 7 s | 30 s |  |
| pre-build | 02:58:05 | 6 s | 30 s |  |
| build | 02:58:11 | 34 s | 150 s |  |
| pre-build | 03:00:34 | 5 s | 30 s |  |
| pre-build | 03:00:40 | 5 s | 30 s |  |
| build | 03:00:45 | 26 s | 150 s |  |

Per step (all runs): brief 86 s; pre-build 384 s; build 554 s
Idle gaps over 2 min: 2 min before build at 01:20; 3 min before build at 01:24; 23 min before build at 01:48; 31 min before pre-build at 02:20; 10 min before brief at 02:31; 6 min before pre-build at 02:56
Repeated steps: brief x5, pre-build x19, build x12 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: (bonez_kid_fade, this agent; table mixes peer l3vel3 agents) 2 builds: v1 campaign.py check FAIL on the cape print 'KRAY RAY COLOR' OCR'd in the picture's bottom 20% (band runs to 85%); v2 bottom of each shot faded into the black bar at the 80% line -> PASS.
- Quality misses (owner/QA caught): none yet (owner not reviewed). Captions had only ~30 px between chin and caption on the tilted shots: needed per-shot offset_y (-0.12/-0.16/-0.18) found by a mock of the caption zone on frames.
- Hallucinations / wrong claims: prebuild FRAMING face detector took the back of the head / background people as faces and its autofix set 1.35x zoom + saturation +30.5 (reverted); AI 'hears' scissor snips and a beat when given the video (it guesses from the picture; audio-only listens + RMS said beat gone); AI once heard 'a simple' (solo listen: no 'a').
- What worked (keep): Bandit speech stem removes a baked-in beat cleanly (effects stem near silent on voice-over sources); context_clip.whole_words imported on the stem for edges; vertical 4K cut with a helper (context_clip pads vertical into 16:9).
- Top problem -> fix: (1) sound_split.py CLI needs PROJECT_ROOT and never mkdirs the out folder (fails after the whole run); (2) prebuild FRAMING should skip faces on montage/voice-over clips and never autofix saturation; (3) campaign.py OCR should flag in-picture print separately from our text (fix = fade band bottom; could be a plan option band_fade_bottom); (4) context_clip should support vertical sources.

## Retro patricia-ai 2026-12-02 06:21

Span: 04:05:04 -> 06:06:57 = 122 min: tools busy 23.0 min, idle 98.9 min (reading, choosing, hand work, waiting)

Runs: context clip 2, brief 2, pre-build 35, build 5

| step | started | took | target | slow? |
|---|---|---|---|---|
| pre-build | 04:05:04 | 8 s | 30 s |  |
| pre-build | 04:05:29 | 6 s | 30 s |  |
| pre-build | 04:05:49 | 6 s | 30 s |  |
| pre-build | 04:06:15 | 6 s | 30 s |  |
| pre-build | 04:06:24 | 10 s | 30 s |  |
| pre-build | 04:06:36 | 6 s | 30 s |  |
| build | 04:06:43 | 36 s | 150 s |  |
| pre-build | 04:11:34 | 60 s | 30 s | SLOW |
| pre-build | 04:12:45 | 5 s | 30 s |  |
| pre-build | 04:12:54 | 9 s | 30 s |  |
| pre-build | 04:13:05 | 7 s | 30 s |  |
| build | 04:13:15 | 37 s | 150 s |  |
| context clip | 04:48:14 | 10 s | 60 s |  |
| brief | 04:48:25 | 15 s | 60 s |  |
| pre-build | 04:48:42 | 27 s | 30 s |  |
| pre-build | 04:49:16 | 204 s | 30 s | SLOW |
| pre-build | 04:52:50 | 16 s | 30 s |  |
| pre-build | 04:54:42 | 13 s | 30 s |  |
| pre-build | 04:55:17 | 14 s | 30 s |  |
| pre-build | 04:55:58 | 20 s | 30 s |  |
| pre-build | 04:56:40 | 25 s | 30 s |  |
| pre-build | 04:57:26 | 17 s | 30 s |  |
| pre-build | 04:58:01 | 16 s | 30 s |  |
| pre-build | 04:58:39 | 16 s | 30 s |  |
| pre-build | 04:59:35 | 23 s | 30 s |  |
| pre-build | 05:00:31 | 15 s | 30 s |  |
| pre-build | 05:01:00 | 17 s | 30 s |  |
| pre-build | 05:01:25 | 37 s | 30 s | SLOW |
| pre-build | 05:02:04 | 15 s | 30 s |  |
| pre-build | 05:02:25 | 15 s | 30 s |  |
| build | 05:02:43 | 99 s | 150 s |  |
| context clip | 05:19:47 | 22 s | 60 s |  |
| brief | 05:23:13 | 33 s | 60 s |  |
| pre-build | 05:23:50 | 25 s | 30 s |  |
| pre-build | 05:24:20 | 196 s | 30 s | SLOW |
| pre-build | 05:27:38 | 20 s | 30 s |  |
| pre-build | 05:29:41 | 18 s | 30 s |  |
| pre-build | 05:30:16 | 24 s | 30 s |  |
| pre-build | 05:31:07 | 16 s | 30 s |  |
| pre-build | 05:31:29 | 28 s | 30 s |  |
| pre-build | 05:32:03 | 14 s | 30 s |  |
| build | 05:32:23 | 60 s | 150 s |  |
| pre-build | 06:02:34 | 43 s | 30 s | SLOW |
| build | 06:03:43 | 69 s | 150 s |  |

Per step (all runs): context clip 32 s; brief 48 s; pre-build 997 s; build 301 s
Idle gaps over 2 min: 4 min before pre-build at 04:11; 34 min before context clip at 04:48; 15 min before context clip at 05:19; 3 min before brief at 05:23; 29 min before pre-build at 06:02
Repeated steps: context clip x2, brief x2, pre-build x35, build x5 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: Claude Code 5 builds (cut dropped 'from'; TechCrunch photo + terminal screens failed safe zone; wrong-face frames at the end; owner: 'were vs code' rushed + visible jump cuts + stitched voice); Facebook 4 (auto card = Inuktitut Facebook logo; wide shot of the other guy for 1.7 s; 'marketing'/'ads' cut short).
- Quality misses (owner/QA caught): owner: stitched voice + noticeable cuts (fixed: crossfaded joins); I caught: other person on screen at clip start/end, filler 'like', '10 X' caption.
- Hallucinations / wrong claims: brief's Whisper words ('implement Sunday', 'VSCO', 'a eye') kept differing from my own transcribe; plan regenerates whenever --accept changes (lost my edits twice).
- What worked (keep): owner's own line picks from the full dialogue list; 60 ms crossfade + merged pause-split pieces + b-roll/punch-in on every face join = 'very good'; real logo cards from Wikimedia on a plain square; neutral listen of the whole clip in 3 chunks.
- Top problem -> fix: make_clip regenerates the plan when --accept changes and copied events carry stale end_word/max_dur_s: fix = keep the hand-edited plan when only accept changes (open, needs tools_lock OK + test_edit).

## Retro coco-jones 2026-12-02 11:37

Span: 09:26:50 -> 11:33:07 = 126 min: tools busy 34.9 min, idle 91.4 min (reading, choosing, hand work, waiting)

Runs: topic scan 6, context clip 7, brief 4, pre-build 32, build 8

| step | started | took | target | slow? |
|---|---|---|---|---|
| topic scan | 09:26:50 | 481 s | 300 s | SLOW |
| topic scan | 10:11:46 | ? (no done line, counted 185 s) | 300 s |  |
| topic scan | 10:14:51 | ? (no done line, counted 128 s) | 300 s |  |
| topic scan | 10:16:59 | ? (no done line, counted 83 s) | 300 s |  |
| topic scan | 10:18:22 | ? (no done line, counted 84 s) | 300 s |  |
| topic scan | 10:19:46 | 235 s | 300 s |  |
| context clip | 10:25:38 | 17 s | 60 s |  |
| context clip | 10:28:06 | 17 s | 60 s |  |
| context clip | 10:39:37 | 17 s | 60 s |  |
| context clip | 10:40:46 | 17 s | 60 s |  |
| context clip | 10:49:11 | 16 s | 60 s |  |
| context clip | 10:49:58 | 22 s | 60 s |  |
| context clip | 10:50:32 | 21 s | 60 s |  |
| brief | 10:56:44 | 1 s | 60 s |  |
| pre-build | 10:56:46 | 27 s | 30 s |  |
| pre-build | 10:57:19 | 53 s | 30 s | SLOW |
| pre-build | 10:58:14 | 4 s | 30 s |  |
| pre-build | 11:00:57 | 23 s | 30 s |  |
| pre-build | 11:01:33 | 15 s | 30 s |  |
| pre-build | 11:01:57 | 5 s | 30 s |  |
| pre-build | 11:02:12 | ? (no done line, counted 4 s) | 30 s |  |
| brief | 11:02:13 | 2 s | 60 s |  |
| pre-build | 11:02:16 | 2 s | 30 s |  |
| build | 11:02:21 | 50 s | 150 s |  |
| pre-build | 11:03:07 | 57 s | 30 s | SLOW |
| pre-build | 11:04:06 | 6 s | 30 s |  |
| pre-build | 11:07:56 | 36 s | 30 s | SLOW |
| pre-build | 11:08:59 | 10 s | 30 s |  |
| pre-build | 11:09:32 | 8 s | 30 s |  |
| pre-build | 11:09:54 | 8 s | 30 s |  |
| build | 11:10:17 | 44 s | 150 s |  |
| build | 11:11:32 | 26 s | 150 s |  |
| build | 11:12:55 | 25 s | 150 s |  |
| brief | 11:14:14 | 2 s | 60 s |  |
| pre-build | 11:14:17 | 45 s | 30 s | SLOW |
| pre-build | 11:15:09 | 44 s | 30 s | SLOW |
| pre-build | 11:15:55 | 5 s | 30 s |  |
| pre-build | 11:16:26 | 15 s | 30 s |  |
| build | 11:17:01 | 42 s | 150 s |  |
| build | 11:18:38 | 33 s | 150 s |  |
| brief | 11:20:04 | 1 s | 60 s |  |
| pre-build | 11:20:06 | 22 s | 30 s |  |
| pre-build | 11:20:32 | 34 s | 30 s | SLOW |
| pre-build | 11:21:08 | 3 s | 30 s |  |
| pre-build | 11:22:15 | 16 s | 30 s |  |
| pre-build | 11:26:30 | 10 s | 30 s |  |
| pre-build | 11:27:04 | 3 s | 30 s |  |
| pre-build | 11:27:23 | 3 s | 30 s |  |
| pre-build | 11:27:28 | 3 s | 30 s |  |
| pre-build | 11:27:43 | 3 s | 30 s |  |
| pre-build | 11:28:03 | 3 s | 30 s |  |
| build | 11:28:09 | 40 s | 150 s |  |
| pre-build | 11:31:08 | 4 s | 30 s |  |
| pre-build | 11:31:42 | 3 s | 30 s |  |
| pre-build | 11:32:07 | 4 s | 30 s |  |
| pre-build | 11:32:33 | 4 s | 30 s |  |
| build | 11:32:37 | 30 s | 150 s |  |

Per step (all runs): topic scan 1196 s; context clip 127 s; brief 6 s; pre-build 482 s; build 290 s
Idle gaps over 2 min: 37 min before topic scan at 10:11; 2 min before context clip at 10:28; 11 min before context clip at 10:39; 8 min before context clip at 10:49; 6 min before brief at 10:56; 3 min before pre-build at 11:00; 4 min before pre-build at 11:07; 4 min before pre-build at 11:26; 2 min before pre-build at 11:31
Repeated steps: topic scan x6, context clip x7, brief x4, pre-build x32, build x8 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: vlog footage, many people/cameras: reframes landed on the wrong face (painting, stylist, headband woman), a 1-frame BLINK at a camera change (clip 2), b-roll gaps flashing the face (clip 4), CoCo walking out of frame (clip 4).
- Quality misses (owner/QA caught): blurry auto face cards (bestcard picked the stylist/old photos), mom talking with her back to camera (clip 2), off-screen voices under CoCo (clip 4 'I remember...'), clip 2 only 10.67 s.
- Hallucinations / wrong claims: the topic script put the headband woman's lines on CoCo (clip 5) and an off-screen voice's 'It is black Barbie' on mom (clip 2); Whisper missed clip 1 line 1, AI heard 'get to' vs captions 'need to'.
- What worked (keep): AI video speaker check per line before cutting; local 4K vlog pieces cut for b-roll/cards instead of broll_finder; seeding make_clip state for vlog b-roll; consecutive b-rolls to hide off-camera speech.
- Top problem -> fix: topic_scan has no speaker check for multi-person vlogs -> add a AI video who-says-it pass per line to the gate (needs tools_lock OK; not done here, this session only clipped). 

## Retro xshot-v2 2026-12-02 12:38

Span: 06:39:35 -> 07:05:40 = 26 min: tools busy 5.7 min, idle 20.4 min (reading, choosing, hand work, waiting)

Runs: build 13

| step | started | took | target | slow? |
|---|---|---|---|---|
| build | 06:39:35 | 23 s | 150 s |  |
| build | 06:40:34 | 16 s | 150 s |  |
| build | 06:41:40 | 45 s | 150 s |  |
| build | 06:42:42 | ? (no done line, counted 1 s) | 150 s |  |
| build | 06:42:43 | 26 s | 150 s |  |
| build | 06:44:39 | 23 s | 150 s |  |
| build | 06:45:13 | 23 s | 150 s |  |
| build | 06:45:51 | 29 s | 150 s |  |
| build | 06:47:16 | 27 s | 150 s |  |
| build | 06:48:59 | 23 s | 150 s |  |
| build | 06:54:11 | 40 s | 150 s |  |
| build | 07:03:18 | 39 s | 150 s |  |
| build | 07:05:16 | 24 s | 150 s |  |

Per step (all runs): build 339 s
Idle gaps over 2 min: 5 min before build at 06:54; 8 min before build at 07:03
Repeated steps: build x13 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: 
- Quality misses (owner/QA caught): 
- Hallucinations / wrong claims: 
- What worked (keep): 
- Top problem -> fix: 


## xshot-v2 grandma + cup + dance uploads (12-04)
- Rebuild causes: grandma helper did 3 renders (wrong captions, missing plate, short sound list); fixed in 2 more.
- Quality misses: caption pair across a sentence break; first/last words unsure (owner accepted).
- Wrong claims: helper said @xshottrickshots was not in profile 01 (it looked at the wrong Google account); card wrongly says 01 only. Cup/grandma checks said "not clickable" falsely.
- Worked: IP check first, 1 min after publish; CR submit within 2 min of live.
- Top problem -> fix: helpers must check the Google account/channel list in 01 before saying a channel is missing; the shared clipboard gets overwritten by other sessions (emoji/description pasted wrong twice), so verify pasted text before Publish.

## 2026-12-04 coco-jones: music must fit the clip (owner, HARD)
- Never use a song that does not fit the clip's mood/point just because it is the default (Memory Reboot). Lion hair clip went live with Memory Reboot: not relevant, owner flagged it, too late to change.
- Every clip: pick the song by the clip's main point/mood (fashion = runway, funny = light/funny, etc.); show/say the song choice before upload. Memory Reboot only when it really fits.
- Also: hook/title must match what is really said and shown (cave hook promised a thing never shown; "asked her team" never said).
## Retro coco-jones 2026-12-04 06:41

Span: 01:48:11 -> 03:46:09 = 118 min: tools busy 40.2 min, idle 77.8 min (reading, choosing, hand work, waiting)

Runs: topic scan 1, context clip 9, brief 4, pre-build 85, build 26

| step | started | took | target | slow? |
|---|---|---|---|---|
| build | 01:48:14 | 29 s | 150 s |  |
| topic scan | 01:49:10 | 155 s | 300 s |  |
| pre-build | 01:55:12 | 6 s | 30 s |  |
| pre-build | 01:55:23 | 7 s | 30 s |  |
| pre-build | 01:56:03 | 6 s | 30 s |  |
| build | 01:56:13 | 36 s | 150 s |  |
| context clip | 01:58:08 | 20 s | 60 s |  |
| pre-build | 01:59:40 | 16 s | 30 s |  |
| pre-build | 02:01:18 | 8 s | 30 s |  |
| pre-build | 02:01:35 | 25 s | 30 s |  |
| pre-build | 02:02:09 | 17 s | 30 s |  |
| pre-build | 02:02:27 | 8 s | 30 s |  |
| pre-build | 02:03:00 | 21 s | 30 s |  |
| pre-build | 02:03:28 | 15 s | 30 s |  |
| pre-build | 02:03:43 | 7 s | 30 s |  |
| build | 02:03:55 | 39 s | 150 s |  |
| pre-build | 02:08:15 | 14 s | 30 s |  |
| pre-build | 02:08:36 | 14 s | 30 s |  |
| pre-build | 02:08:51 | 7 s | 30 s |  |
| build | 02:09:00 | 40 s | 150 s |  |
| pre-build | 02:13:17 | 30 s | 30 s |  |
| pre-build | 02:13:56 | 16 s | 30 s |  |
| pre-build | 02:14:12 | 8 s | 30 s |  |
| build | 02:14:22 | 35 s | 150 s |  |
| pre-build | 02:21:05 | 37 s | 30 s | SLOW |
| pre-build | 02:21:50 | 14 s | 30 s |  |
| pre-build | 02:22:04 | 7 s | 30 s |  |
| build | 02:22:13 | 34 s | 150 s |  |
| context clip | 02:24:43 | 34 s | 60 s |  |
| brief | 02:26:01 | ? (no done line, counted 3 s) | 60 s |  |
| brief | 02:26:04 | 16 s | 60 s |  |
| pre-build | 02:26:54 | 7 s | 30 s |  |
| build | 02:27:17 | 45 s | 150 s |  |
| pre-build | 02:31:25 | ? (no done line, counted 10 s) | 30 s |  |
| pre-build | 02:31:35 | 24 s | 30 s |  |
| pre-build | 02:32:32 | 30 s | 30 s |  |
| pre-build | 02:33:10 | 21 s | 30 s |  |
| pre-build | 02:33:37 | 23 s | 30 s |  |
| pre-build | 02:34:00 | 9 s | 30 s |  |
| pre-build | 02:34:15 | 22 s | 30 s |  |
| pre-build | 02:34:38 | 7 s | 30 s |  |
| pre-build | 02:34:54 | 17 s | 30 s |  |
| pre-build | 02:35:12 | 6 s | 30 s |  |
| pre-build | 02:35:32 | 18 s | 30 s |  |
| pre-build | 02:36:03 | 18 s | 30 s |  |
| pre-build | 02:36:28 | 18 s | 30 s |  |
| pre-build | 02:36:46 | 6 s | 30 s |  |
| pre-build | 02:36:57 | 7 s | 30 s |  |
| pre-build | 02:37:09 | 6 s | 30 s |  |
| build | 02:37:20 | 55 s | 150 s |  |
| pre-build | 02:39:37 | 18 s | 30 s |  |
| pre-build | 02:39:55 | 7 s | 30 s |  |
| pre-build | 02:41:51 | 19 s | 30 s |  |
| pre-build | 02:42:10 | 7 s | 30 s |  |
| pre-build | 02:42:20 | 7 s | 30 s |  |
| build | 02:42:27 | 48 s | 150 s |  |
| pre-build | 02:45:12 | 9 s | 30 s |  |
| pre-build | 02:45:27 | 8 s | 30 s |  |
| pre-build | 02:45:44 | 6 s | 30 s |  |
| pre-build | 02:46:11 | 18 s | 30 s |  |
| pre-build | 02:46:30 | 6 s | 30 s |  |
| pre-build | 02:46:42 | 6 s | 30 s |  |
| pre-build | 02:46:53 | 6 s | 30 s |  |
| pre-build | 02:47:03 | 6 s | 30 s |  |
| build | 02:47:09 | 46 s | 150 s |  |
| pre-build | 02:48:48 | 7 s | 30 s |  |
| pre-build | 02:49:04 | 7 s | 30 s |  |
| pre-build | 02:49:16 | 6 s | 30 s |  |
| pre-build | 02:49:28 | 6 s | 30 s |  |
| pre-build | 02:49:41 | 6 s | 30 s |  |
| pre-build | 02:49:57 | 6 s | 30 s |  |
| pre-build | 02:50:03 | 6 s | 30 s |  |
| pre-build | 02:50:10 | 6 s | 30 s |  |
| pre-build | 02:50:20 | 6 s | 30 s |  |
| pre-build | 02:50:30 | 6 s | 30 s |  |
| pre-build | 02:50:40 | 6 s | 30 s |  |
| build | 02:50:46 | 42 s | 150 s |  |
| pre-build | 03:00:08 | 14 s | 30 s |  |
| pre-build | 03:00:23 | 5 s | 30 s |  |
| pre-build | 03:00:44 | 12 s | 30 s |  |
| pre-build | 03:00:57 | 4 s | 30 s |  |
| pre-build | 03:01:06 | 5 s | 30 s |  |
| pre-build | 03:01:20 | 6 s | 30 s |  |
| pre-build | 03:01:32 | 6 s | 30 s |  |
| pre-build | 03:01:42 | 6 s | 30 s |  |
| build | 03:01:48 | 44 s | 150 s |  |
| pre-build | 03:03:19 | 5 s | 30 s |  |
| pre-build | 03:03:50 | 5 s | 30 s |  |
| pre-build | 03:04:12 | 5 s | 30 s |  |
| build | 03:04:41 | 30 s | 150 s |  |
| build | 03:05:32 | 31 s | 150 s |  |
| build | 03:07:17 | 34 s | 150 s |  |
| build | 03:08:05 | 30 s | 150 s |  |
| build | 03:09:55 | 30 s | 150 s |  |
| build | 03:10:41 | 29 s | 150 s |  |
| build | 03:11:34 | 31 s | 150 s |  |
| context clip | 03:16:28 | 16 s | 60 s |  |
| pre-build | 03:18:00 | ? (no done line, counted 3 s) | 30 s |  |
| pre-build | 03:18:03 | 43 s | 30 s | SLOW |
| pre-build | 03:18:47 | 7 s | 30 s |  |
| context clip | 03:19:11 | 25 s | 60 s |  |
| pre-build | 03:19:59 | 62 s | 30 s | SLOW |
| pre-build | 03:21:38 | 27 s | 30 s |  |
| pre-build | 03:22:11 | 6 s | 30 s |  |
| pre-build | 03:22:23 | 7 s | 30 s |  |
| build | 03:24:19 | 56 s | 150 s |  |
| build | 03:27:18 | 62 s | 150 s |  |
| context clip | 03:28:57 | 15 s | 60 s |  |
| brief | 03:30:51 | 25 s | 60 s |  |
| pre-build | 03:32:38 | 27 s | 30 s |  |
| pre-build | 03:33:12 | 8 s | 30 s |  |
| pre-build | 03:33:42 | 5 s | 30 s |  |
| pre-build | 03:33:58 | 5 s | 30 s |  |
| pre-build | 03:34:12 | 6 s | 30 s |  |
| pre-build | 03:34:28 | 5 s | 30 s |  |
| context clip | 03:34:50 | 15 s | 60 s |  |
| brief | 03:35:05 | 17 s | 60 s |  |
| context clip | 03:35:46 | 15 s | 60 s |  |
| build | 03:36:05 | 48 s | 150 s |  |
| build | 03:37:34 | 29 s | 150 s |  |
| build | 03:41:23 | 35 s | 150 s |  |
| context clip | 03:42:52 | 15 s | 60 s |  |
| build | 03:43:11 | 42 s | 150 s |  |
| context clip | 03:45:11 | 16 s | 60 s |  |
| build | 03:45:30 | 39 s | 150 s |  |

Per step (all runs): topic scan 155 s; context clip 171 s; brief 61 s; pre-build 1007 s; build 1019 s
Idle gaps over 2 min: 3 min before pre-build at 01:55; 4 min before pre-build at 02:08; 4 min before pre-build at 02:13; 6 min before pre-build at 02:21; 3 min before pre-build at 02:31; 9 min before pre-build at 03:00; 4 min before context clip at 03:16; 2 min before build at 03:27; 3 min before build at 03:41
Repeated steps: context clip x9, brief x4, pre-build x85, build x26 (target: 1 each, pre-build 2 = check + after --autofix)

- Rebuild causes: cave clip 5 renders (garbled emoji in plan, Coco off-centre, alternate cut broke captions); pre-build x85, build x26 (framing check disagrees on Coco)
- Quality misses (owner/QA caught): weak point (cave: the 'weird thing' never shown); music not fitting (Memory Reboot on lion hair); hook/title said what Coco never says
- Hallucinations / wrong claims: lion hair 'asked her team' title (not said); description credited a song not in the file
- What worked (keep): hand-cut b-roll, 11 s clips, song picked per clip (runway), title checked against the transcript
- Top problem -> fix: helper copied default song; pick song by clip mood and say it before upload (rule added); save plans as UTF-8

## 2026-12-08 Frame.io 75GB raw download bottleneck -> 1080p HLS scan + 4K HLS clip cut
- Bottleneck: Frame.io `Download Asset` serves ~1 GB/min raw 4K camera files (`AI subs.MP4` 54s = 1 GB = 30 min download). Also cinema-aspect (`2.4:1`) 1080p HLS is `1920x800` (1.62x vertical upscale).
- Fix: Open asset in Frame.io via Browser MCP (`call_mcp_tool(browsermcp, browser)`), grab `sahls.frame.io/...` from `performance.getEntriesByType('resource')`: use `python tools/frameio_hls.py "<base>" "<out.mp4>" --quality h264_1080_best` to scan all footage wide, then cut approved clips directly from `h264_2160` 4K (or `h264_1080_best`) HLS (`ffmpeg -ss <t1> -to <t2>`, ~20s per clip).

- A partial MP4 can look finished by file size. Stage Frame.io downloads and publish the MP4 only after the audio/video mux exits successfully. Match each file to the share duration with ffprobe before scanning. Review the full footage pool and show zero picks if none has an instant hook and a standalone payoff.
- Windows redirected output can default to CP1252 and crash on an emoji after Gemini finishes. Save the scan JSON before printing and use UTF-8 for CLI output.
