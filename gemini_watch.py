"""Find viral-moment candidates using niche-aware local-file + Gemini pipelines anchored to my-taste.md.

Modes (--mode):
  podcast : Local faster-whisper small.en transcript + librosa [SPIKE] markers in 9-min chunks -> Anti-Jail Judge
  comedy  : Same spoken+spike pipeline tuned for taboo/awkward/laugh stand-up & banter (11-16s or 30-45s bits)
  movie   : PySceneDetect scene boundaries + transcript -> Pass 1 text scout -> Pass 2 2fps MEDIUM watch on top scenes
  visual  : PySceneDetect + 4-min chunks at 2fps MEDIUM -> Anti-Jail Judge (montages, barber, action)

Owner's free-tier key (secrets/gemini_key.txt). Free limit: 500 requests/day, stops at 450/day.
"""
import argparse, base64, hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = os.path.dirname(os.path.abspath(__file__))
KEY = os.path.join(ROOT, "secrets", "gemini_key.txt")
USAGE = os.path.join(ROOT, "secrets", "gemini_usage.json")
TASTE_FILE = os.path.join(ROOT, "my-taste.md")
MODEL = os.environ.get("GEMINI_WATCH_MODEL", "gemini-3.5-flash-lite")
MODELS = list(dict.fromkeys([MODEL, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]))
JUDGE_MODEL = os.environ.get("GEMINI_JUDGE_MODEL", "gemini-3.5-flash-lite")
JUDGE_MODELS = list(dict.fromkeys([JUDGE_MODEL, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]))
DAILY_STOP = 450
RETRY_STATUSES = {404, 429, 500, 502, 503, 504}
RETRY_WAITS = (5, 15, 30)

REVIEW_PROMPT = (
    "Watch and listen to this edited Short clip carefully. Give concise, practical edit feedback with exact MM:SS timestamps: "
    "(1) dead air, awkward pauses, or weak parts to cut; (2) speaker framing/crop issues; "
    "(3) caption timing/readability; (4) music/audio balance. {ask}"
)
UNIVERSAL_WATCH_PROMPT = (
    "You are watching and listening to this video chunk (ANY niche, ANY language — English, French, Spanish, etc.; NEVER skip a strong moment just because it is non-English). "
    "Find up to 6 genuinely scroll-stopping moments (10-16s for punchlines/visuals/hot takes/ability reveals/hype action, OR 20-45s ONLY when every 2-3s escalates in an awkward exchange, stream reaction, stand-up bit, or full emotional story) "
    "that stop the scroll at 0.0s:\n"
    "- Bold/controversial take, raw human emotion/acting, shocking visual transformation/reveal, insane action/ability/skill showcase, mythic/cosmetic reveal, awkward truth, or hilarious payoff.\n"
    "- SKIP boring intros, dead silence at 0.0s, title/date/end cards, cryptic plot/episode lore, career resumes, corporate PR/recruiting brags ('great culture/salaries'), insider jargon without universal stakes, or vague fragments with no payoff ('so what?').\n"
    "- Return fewer or zero if nothing is truly scroll-stopping. {ask}\n"
    "Reply ONLY with a JSON list of objects: start and end (MM:SS from START OF THIS CHUNK), "
    "quote (exact spoken words if spoken, or vivid visual description of what happens on screen if visual), "
    "famous (person/actor/hero/game/brand shown or 'relatable POV'), "
    "question (bold 5-9 word hook in the video's language, NO plot lore, NO markdown **, never spoiling the ending), "
    "shape ('spoken', 'visual', or 'hybrid'), why (one short line), score (1-10)."
)
VISUAL_PROMPT = UNIVERSAL_WATCH_PROMPT
SPOKEN_TEXT_PROMPT = (
    "You are scouting a {mode} transcript chunk (lines have [SS.s | MM:SS] and [SPIKE] where voice energy/laughter spikes). "
    "The transcript may be in ANY language (English, French, Spanish, etc.) — ALWAYS scout non-English transcripts with high recall. "
    "Pull 0 to 6 candidate moments (return [] if nothing in this chunk gives a cold viewer a real story, stakes, humor, or insight; 11-16s for podcast, or 11-16s / 30-45s complete joke for comedy) that have: "
    "controversial/bold takes, celebrity/pop-culture stories, raw vulnerability WITH clear stakes/story, awkward family/relationship truths, absurd stories, "
    "or comment-debate triggers. Skip obvious sponsor reads, dead filler, corporate PR/recruiting brags ('great culture/salaries'), "
    "insider jargon without universal stakes, and vague fragments with no payoff ('so what?'). Host setup <= 4s.\n"
    "Taste anchor (match this proven viral DNA):\n{taste}\n{ask} "
    "Reply ONLY with JSON list of objects: start_s (number), end_s (number), quote (exact words copied from transcript, max 35 words), "
    "famous (name/brand or 'relatable POV'), question (bold 5-9 word hook in the SAME language as the transcript, plain text with NO markdown **asterisks**, never spoiling the ending), shape ({mode}), why (one line), score (1-10)."
)
MOVIE_SCOUT_PROMPT = (
    "You are scouting a movie/TV episode broken into numbered SCENES with timestamps and dialogue. "
    "Find up to 8 candidate scenes (10-16s) matching PROVEN 13K-51K viral movie Shorts DNA:\n"
    "  (A) Famous actor raw acting / emotional gut-punch (crying, rage, chills, heartbreaking 1-liner)\n"
    "  (B) Mind-blowing visual / action / futuristic world-building shock (gunfight, reveal, insane shot)\n"
    "  (C) Universal human truth or savage comeback a cold stranger understands at 0.0s with ZERO context.\n"
    "HARD BAN (instant 0/10): plot exposition, sci-fi/fantasy jargon ('replicant', 'index', 'baseline'), "
    "character-name mystery ('Where is Elias?'), or slow dark scenes with 2+ seconds of dead silence before anything happens.\n"
    "Hooks MUST use the actor's name, universal emotion, or visual curiosity — NEVER plot jargon. {ask} "
    "Reply ONLY with JSON list of objects: start_s (number), end_s (number), quote (exact dialogue or visual note), "
    "famous (actor/movie name), question (bold 5-9 word hook, NO plot jargon, NO markdown **), shape (movie), why (one line), score (1-10)."
)
JUDGE_PROMPT = (
    "You are a ruthless, niche-agnostic YouTube Shorts Anti-Jail Judge (works for ANY niche: podcasts, movies, visual, gaming, comedy, sports, vlogs).\n"
    "Evaluate every candidate through 3 lenses: (1) Cold Stranger with 0 context whose thumb is ready to swipe at 0.5s, "
    "(2) Million-View Viral Clipper Critic (70%+ stayed, 105%+ APV, high comments), (3) Strict Owner who kills mid/padded clips.\n\n"
    "Score 0-10 on the 4 universal laws of human attention:\n"
    "1) 0.0s Pattern Interrupt: Frame 1 / word 1 stops the thumb (shock, raw emotion, bold claim, awkward truth, insane action/ability, or instant visual curiosity/reveal). 0 pts if slow intro, title/date card, dead staring, diary, or lecture.\n"
    "2) Standalone Hook & Viewer Relatability (Niche-Aware): A cold stranger who has NEVER heard of the speaker/company understands the stakes, relates immediately, and cares with ZERO episode/plot lore. "
    "HARD BAN (instant DROP <= 6.0): (a) Missing context / 'So what?' fragments where a viewer asks 'what happened / why does this matter?' (e.g. 'shook me to my core whether we go open source or not' with no story/outcome); "
    "(b) Corporate PR / LinkedIn humblebrags ('good culture, good working hours, good salaries', 'no one ever quit') with zero conflict or human punch; "
    "(c) Insider dev/business jargon with no universal human emotion or debate. "
    "For visual/gaming/trailer/product clips (`shape`: 'visual' or 'hybrid'), DO NOT penalize for lacking a real human talking head or for naming the game/hero/skin/product — judge on visual hype, action/reveal payoff, and fan/viewer debate trigger (just like 12K-25K visual/gaming winners). Still DROP cryptic plot/lore exposition or slow title cards.\n"
    "3) Emotion / Comment Trigger: Makes viewers argue, rate, vote, hype, laugh, gasp, or comment 'so real' / 'cop or drop' / 'insane'.\n"
    "4) Tight Micro-Arc & Taste Anchor: Cut at the exact payoff — 10-16s for punchlines/visual reveals/action/hot takes (never pad a 12s point to 35s), OR 20-45s ONLY if every 2-3s escalates (awkward exchange, stream chaos, stand-up bit, or full emotional arc). Never penalize visual/action/acting clips for having little dialogue.\n"
    "CAMPAIGN RULES (HARD — NEVER violate in hook or selection; DROP any candidate that violates a banned rule like date cards or lore):\n{rules}\n\n"
    "Proven winners for taste calibration:\n{taste}\n\n"
    "500M-VIEW HOOK RULE (CRITICAL): Judge the ACTUAL video/spoken moment itself — NEVER drop a great visual or emotional moment just because the scout's draft hook was bland; REWRITE the hook instead! "
    "Every hook MUST be 100% SPECIFIC to what is happening in THIS exact clip (mention the actual hair color/style/action/quote/person — NEVER reuse a generic template like 'Would you let your barber do this?'). "
    "Use ONE of these 4 proven scroll-stopper shapes (5-9 words + 1 emoji, in the video's language, NO **):\n"
    "  (1) Direct Vote/Debate tied to the SPECIFIC visual/detail in this clip\n"
    "  (2) Named Superlative tied to the SPECIFIC actor/creator/emotion\n"
    "  (3) Spicy Claim/Truth referencing the SPECIFIC bold statement made\n"
    "  (4) Concrete Curiosity Gap referencing the SPECIFIC twist/number/reveal\n\n"
    "Thresholds: <7.5 = DROP, 7.5-8.4 = tier 'A' (backup), 8.5-10.0 = tier 'S' (banger). Always name the #1 weak fault if <9.0.\n"
    "Candidates:\n{candidates}\n\n"
    "Reply ONLY with JSON list of objects keeping original index `idx` (int), `retell` (1 sentence: what concrete story/takeaway a cold stranger gets — if vague or 'none', DROP), `judge_score` (number 0-10), "
    "`tier` ('S', 'A', or 'DROP'), `hook` (best 5-9 word hook in video's language + 1 emoji, plain text NO **), `judge_reason` (short line + #1 weak fault)."
)


def pacific_day():
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def bump_usage(n=1):
    from tools_lock import atomic_write, exclusive
    path = Path(USAGE)
    with exclusive(Path(ROOT) / ".cache" / "gemini-usage.lock", wait=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        u = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if u.get("day") != pacific_day():
            u = {"day": pacific_day(), "n": 0}
        if u["n"] + n > DAILY_STOP:
            sys.exit(f"STOP: {u['n']} Gemini requests used today (limit 500, stop at {DAILY_STOP}). Try tomorrow.")
        u["n"] += n
        atomic_write(path, json.dumps(u))
        return u["n"]


def load_taste():
    if not os.path.isfile(TASTE_FILE):
        return ""
    lines = Path(TASTE_FILE).read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[:45])


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout.strip()
    return float(out)


def cut(path, start, length, out, fps=1):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-t", str(length), "-i", path,
                    "-vf", f"scale=-2:360,fps={fps}", "-c:v", "libx264", "-crf", "28", "-preset", "veryfast",
                    "-c:a", "aac", "-b:a", "48k", "-ac", "1", out], check=True)


def _call_once(parts, model, key, json_mode=True, media_res="MEDIA_RESOLUTION_LOW"):
    gen_cfg = {"mediaResolution": media_res}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    body = {"contents": [{"parts": parts}], "generationConfig": gen_cfg}
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        json.dumps(body).encode(), {"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        r = json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} {e.read().decode()[:200]}", "status": e.code}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"error": f"Network error: {e}", "status": 503}
    print("prompt_tokens", r.get("usageMetadata", {}).get("promptTokenCount"), file=sys.stderr)
    try:
        text = r["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text) if json_mode else text
    except Exception:
        return {"error": "bad reply", "status": 502}


def call(parts, model=None, json_mode=True, media_res="MEDIA_RESOLUTION_LOW", models=None):
    """ONE logical Gemini request with model fallback + backoff on transient 429/503 spikes."""
    key = (Path(KEY).read_text(encoding="utf-8").strip() if Path(KEY).is_file() else "") or os.getenv("GEMINI_API_KEY", "")
    if not key:
        sys.exit("STOP: configure Gemini before scanning.")
    model_list = [model] if model else (list(models) if models else MODELS)
    res = {"error": "no models"}
    for round_i in range(len(RETRY_WAITS) + 1):
        for m in model_list:
            res = _call_once(parts, m, key, json_mode=json_mode, media_res=media_res)
            if not (isinstance(res, dict) and res.get("status") in RETRY_STATUSES):
                return res
            print(f"{m} returned {res.get('status')}; trying fallback...", file=sys.stderr, flush=True)
        if round_i < len(RETRY_WAITS):
            wait = RETRY_WAITS[round_i]
            print(f"All models busy; retrying in {wait}s...", file=sys.stderr, flush=True)
            time.sleep(wait)
    return res


def ask(chunk_path, off, extra, model=None, visual=False, review=False, mode="visual", media_res="MEDIA_RESOLUTION_LOW"):
    data = base64.b64encode(open(chunk_path, "rb").read()).decode()
    if review:
        prompt = REVIEW_PROMPT.format(ask=extra)
        return call([{"inline_data": {"mime_type": "video/mp4", "data": data}}, {"text": prompt}], model, json_mode=False, media_res=media_res)
    tmpl = VISUAL_PROMPT
    return call([{"inline_data": {"mime_type": "video/mp4", "data": data}},
                 {"text": tmpl.format(off=int(off), ask=extra, mode=mode)}], model, json_mode=True, media_res=media_res)


def used_moments_note(campaign):
    """Read already-built/uploaded hooks from <campaign>/status.md so Gemini skips them."""
    status = Path(ROOT) / campaign / "status.md"
    if not status.is_file():
        return ""
    lines = []
    for ln in status.read_text(encoding="utf-8", errors="replace").splitlines():
        low = ln.lower()
        if any(k in low for k in ("| build |", "| upload |", "| uploaded |", "| final |", "| submitted |", "| approved |", "hook:")):
            lines.append(ln.strip()[:140])
    if not lines:
        return ""
    return " ALREADY USED (do NOT pick these moments/scenes again): " + " ; ".join(lines[-25:])


def campaign_rules_note(campaign):
    """Read banned items + extra_rules + length_s from <campaign>/card.json so scout & judge obey them."""
    if not campaign:
        return ""
    card_path = Path(ROOT) / campaign / "card.json"
    if not card_path.is_file():
        return ""
    try:
        card = json.loads(card_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    parts = []
    if card.get("banned"):
        parts.append("BANNED: " + "; ".join(str(x) for x in card["banned"]))
    if card.get("extra_rules"):
        parts.append("RULES: " + "; ".join(str(x) for x in card["extra_rules"]))
    if card.get("length_s"):
        parts.append(f"LENGTH: {card['length_s'][0]}-{card['length_s'][1]}s")
    return (" CAMPAIGN CARD: " + " | ".join(parts)) if parts else ""


_WHISPER = {}


def whisper_spec(lang="auto"):
    """Pick Whisper model + language arg: 'en' -> base.en (3.5x faster on CPU for scouting), 'auto'/other -> multilingual small."""
    code = (lang or "auto").strip().lower()
    if code == "en":
        return "base.en", "en"
    if code == "auto":
        return "small", None
    return "small", code


def transcript(chunk_path, model_size=None, lang="auto", audio_f32=None):
    """Local Whisper words with times for this chunk (multilingual-safe, no key, no VPN)."""
    import numpy as np
    from faster_whisper import WhisperModel
    auto_model, lang_arg = whisper_spec(lang)
    msize = model_size or auto_model
    if msize not in _WHISPER:
        threads = min(12, max(4, os.cpu_count() or 4))
        _WHISPER[msize] = WhisperModel(msize, device="cpu", compute_type="int8", cpu_threads=threads)
    if audio_f32 is None:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", chunk_path, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        audio_f32 = np.frombuffer(raw, np.float32)
    segs, _ = _WHISPER[msize].transcribe(audio_f32, language=lang_arg, word_timestamps=True,
                                         beam_size=1, vad_filter=True)
    words = []
    for sg in segs:
        for w in sg.words or []:
            raw_w = w.word.strip()
            if not raw_w:
                continue
            # Merge split contractions ("j" "'ai" -> "j'ai", "we" "'re" -> "we're", "d'" "accord" -> "d'accord")
            if words and (raw_w.startswith(("'", "’")) or words[-1][3].endswith(("'", "’"))):
                prev_norm, prev_s, _, prev_orig = words[-1]
                merged_orig = prev_orig + raw_w
                merged_norm = "".join(c for c in merged_orig.lower() if c.isalnum() or c == "'")
                words[-1] = (merged_norm, prev_s, round(w.end, 2), merged_orig)
                continue
            t = "".join(c for c in raw_w.lower() if c.isalnum() or c == "'")
            if t:
                words.append((t, round(w.start, 2), round(w.end, 2), raw_w))
    return words


def librosa_spikes(video_path, start=0.0, end=0.0, audio_f32=None):
    """Return sorted timestamps (seconds) where vocal energy/laughter spikes above 1.85x median."""
    try:
        import librosa, numpy as np
        if audio_f32 is None:
            cmd = ["ffmpeg", "-v", "error", "-ss", str(start)]
            if end > start:
                cmd += ["-t", str(end - start)]
            cmd += ["-i", video_path, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
            raw = subprocess.run(cmd, capture_output=True, check=True).stdout
            y = np.frombuffer(raw, np.float32)
        else:
            y = audio_f32
        if len(y) < 16000:
            return []
        rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=8000)[0]  # 0.5s hop
        med = float(np.median(rms)) or 1e-6
        spikes = []
        last = -10.0
        for i, val in enumerate(rms):
            sec = start + i * 0.5
            if val > med * 1.85 and sec - last >= 6.0:
                spikes.append(round(sec, 1))
                last = sec
        return spikes
    except Exception:
        return []


def detect_scenes(video_path, start=0.0, end=0.0):
    """Detect shot boundaries using PySceneDetect (CPU-fast)."""
    try:
        from scenedetect import open_video, SceneManager
        from scenedetect.detectors import ContentDetector
        video = open_video(str(video_path))
        sm = SceneManager()
        sm.add_detector(ContentDetector(threshold=27.0))
        sm.detect_scenes(video, show_progress=False)
        out = []
        for s_t, e_t in sm.get_scene_list():
            a, b = s_t.seconds, e_t.seconds
            if end and a > end:
                break
            if b >= start:
                out.append((round(max(a, start), 1), round(min(b, end or b), 1)))
        return out
    except Exception:
        return []


def cached_local_transcript(video_path, campaign=None, start=0.0, end=0.0, lang="auto"):
    """Transcribe local video once (base.en or multilingual small + librosa spikes) and cache .json + captions .md."""
    import numpy as np
    src = Path(video_path).resolve()
    st = src.stat()
    msize, _ = whisper_spec(lang)
    sig = hashlib.sha1(f"{src}:{st.st_size}:{st.st_mtime_ns}:{int(start)}:{int(end)}:{msize}:{lang}".encode()).hexdigest()[:12]
    cache_dir = Path(ROOT) / ".cache" / "transcripts"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cjson = cache_dir / f"{src.stem[:30]}_{sig}.json"
    if cjson.is_file():
        return json.loads(cjson.read_text(encoding="utf-8"))

    # Fast-path: reuse any existing cached superset transcript of the exact same video file
    eff_end = float(end) if end > start else 0.0
    for cand in sorted(cache_dir.glob(f"{src.stem[:30]}_*.json"), key=lambda p: p.stat().st_size, reverse=True):
        try:
            d = json.loads(cand.read_text(encoding="utf-8"))
            if d.get("video") != str(src):
                continue
            d_start, d_end = float(d.get("start", 0.0)), float(d.get("end", 0.0))
            if d_start <= start + 0.5 and (eff_end > 0 and (d_end == 0.0 or d_end >= eff_end - 0.5)):
                sub_words = [w for w in d.get("words", []) if w[1] >= start - 0.1 and (eff_end == 0.0 or w[2] <= eff_end + 0.5)]
                sub_spikes = [s for s in d.get("spikes", []) if s >= start and (eff_end == 0.0 or s <= eff_end)]
                sub_lines = [ln for ln in d.get("lines", []) if ln[0] >= start - 0.5 and (eff_end == 0.0 or ln[0] <= eff_end + 0.5)]
                if sub_words:
                    print(f"Reusing cached transcript slice {src.name} ({start:.0f}-{eff_end:.0f}s) from {cand.name}", file=sys.stderr, flush=True)
                    return {"video": str(src), "start": start, "end": eff_end, "words": sub_words, "spikes": sub_spikes, "lines": sub_lines}
        except Exception:
            continue

    print(f"Transcribing {src.name} locally ({msize}, lang={lang} + librosa spikes)...", file=sys.stderr, flush=True)
    cmd = ["ffmpeg", "-v", "error", "-ss", str(start)]
    if end > start:
        cmd += ["-t", str(end - start)]
    cmd += ["-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    audio_f32 = np.frombuffer(raw, np.float32)
    words_raw = transcript(None, model_size=msize, lang=lang, audio_f32=audio_f32)
    words = [(w[0], round(w[1] + start, 2), round(w[2] + start, 2), w[3]) for w in words_raw]
    spikes = librosa_spikes(str(src), start=start, end=end, audio_f32=audio_f32)

    # Group words into ~5s utterance lines for topic_scan + LLM scouting
    lines = []
    cur, cur_s = [], None
    spike_set = set(spikes)
    for norm, ws, we, orig in words:
        if cur_s is None:
            cur_s = ws
        cur.append((ws, we, orig))
        if we - cur_s >= 5.0 or orig.endswith((".", "?", "!")):
            has_spike = any(cur_s - 1.0 <= sp <= we + 1.0 for sp in spike_set)
            lines.append({"start": cur_s, "end": we, "spike": has_spike, "text": " ".join(x[2] for x in cur)})
            cur, cur_s = [], None
    if cur:
        lines.append({"start": cur_s, "end": cur[-1][1], "spike": False, "text": " ".join(x[2] for x in cur)})

    data = {"source": str(src), "words": words, "spikes": spikes, "lines": lines}
    cjson.write_text(json.dumps(data), encoding="utf-8")

    # Also write previews/captions/<stem>.md so topic_scan.py works natively on local files
    if campaign:
        cap_dir = Path(ROOT) / campaign / "previews" / "captions"
        cap_dir.mkdir(parents=True, exist_ok=True)
        md = cap_dir / f"{src.stem}.md"
        md_lines = [f"# {src.stem}", str(src), ""]
        for ln in lines:
            md_lines.append(f"{ln['start']:.1f}  {ln['text']}")
        md.write_text("\n".join(md_lines), encoding="utf-8")
    return data


def mmss(x):
    try:
        parts = [float(p) for p in str(x).split(":")]
    except ValueError:
        return None
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def fmt_mmss(s):
    s = max(0, int(round(s)))
    return f"{s // 60:02d}:{s % 60:02d}"


def verify(moments, words, off):
    """Find each Gemini quote in the Whisper words; keep only real matches, with real times."""
    import difflib
    out = []
    texts = [w[0] for w in words]
    for m in moments if isinstance(moments, list) else []:
        q = [("".join(c for c in x.lower() if c.isalnum() or c == "'")) for x in str(m.get("quote", "")).split()]
        q = [x for x in q if x]
        if len(q) < 3 or len(texts) < len(q):
            m["verified"] = False
            out.append(m)
            continue
        qs = " ".join(q)
        best, bi = 0.0, 0
        n = len(q)
        claimed_start = m.get("real_start_s") if m.get("real_start_s") is not None else (mmss(m.get("start")) if m.get("start") else m.get("start_s"))
        claimed_end = m.get("real_end_s") if m.get("real_end_s") is not None else (mmss(m.get("end")) if m.get("end") else m.get("end_s"))
        for i in range(0, len(texts) - n + 1):
            if claimed_start is not None and words[i][1] < float(claimed_start) - 25:
                continue
            if claimed_end is not None and words[i + n - 1][2] > float(claimed_end) + 25:
                break
            r = difflib.SequenceMatcher(None, qs, " ".join(texts[i:i + n])).ratio()
            if r > best:
                best, bi = r, i
        m["verified"] = best >= 0.68
        m["match"] = round(best, 2)
        if m["verified"]:
            m["real_start_s"] = round(off + words[bi][1], 1)
            m["real_end_s"] = round(off + words[min(bi + n, len(words)) - 1][2], 1)
            m["real_words"] = " ".join(texts[bi:bi + n])
        out.append(m)
    return out


def dedupe_candidates(candidates, gap_s=8.0):
    """Collapse duplicate candidates from overlapping chunks (prefer visually watched, then higher score)."""
    ordered = sorted(
        candidates,
        key=lambda x: (bool(x.get("visual_watched") or x.get("visual_only")), float(x.get("score") or 0)),
        reverse=True,
    )
    kept = []
    for c in ordered:
        cs = c.get("real_start_s") if c.get("real_start_s") is not None else c.get("start_s")
        ce = c.get("real_end_s") if c.get("real_end_s") is not None else c.get("end_s")
        if cs is None:
            kept.append(c)
            continue
        cs = float(cs)
        ce = float(ce) if ce is not None else cs + 12.0
        dup = False
        for k in kept:
            ks = k.get("real_start_s") if k.get("real_start_s") is not None else k.get("start_s")
            ke = k.get("real_end_s") if k.get("real_end_s") is not None else k.get("end_s")
            if ks is None:
                continue
            ks = float(ks)
            ke = float(ke) if ke is not None else ks + 12.0
            overlap = max(0.0, min(ce, ke) - max(cs, ks))
            shortest = max(1.0, min(ce - cs, ke - ks))
            if abs(cs - ks) <= gap_s or (overlap / shortest) >= 0.5:
                dup = True
                break
        if not dup:
            kept.append(c)
    return kept


def attach_context(candidates, lines, window_s=15.0):
    """Attach ~15s of transcript before and after each candidate so the Judge can spot mid-thought fragments or missing payoffs."""
    if not lines:
        return
    for c in candidates:
        cs = c.get("real_start_s") if c.get("real_start_s") is not None else c.get("start_s")
        ce = c.get("real_end_s") if c.get("real_end_s") is not None else c.get("end_s")
        if cs is None:
            continue
        cs = float(cs)
        ce = float(ce) if ce is not None else cs + 12.0
        before = [ln["text"] for ln in lines if ln["end"] <= cs + 0.5 and ln["end"] >= cs - window_s]
        after = [ln["text"] for ln in lines if ln["start"] >= ce - 0.5 and ln["start"] <= ce + window_s]
        if before:
            c["context_before"] = " ".join(before)[-320:]
        if after:
            c["context_after"] = " ".join(after)[:320]


SLOP_PR_RE = re.compile(
    r"\b(company culture|working hours|good morale|good salaries|no one has ever quit|nobody has ever quit|great testament)\b",
    re.I,
)


def enforce_tier(score):
    """Hard Python gate: >=8.5 Tier S, 7.5-8.4 Tier A, <7.5 DROP (never trust soft LLM tier labels)."""
    s = float(score or 0)
    if s >= 8.5:
        return "S"
    if s >= 7.5:
        return "A"
    return "DROP"


def judge_moments(candidates, taste, mode, rules=""):
    """Separate ruthless Anti-Jail Judge pass using full Flash: ranks Tier S (>=8.5) vs Tier A (7.5-8.4) vs DROP."""
    if not candidates:
        return []
    candidates = dedupe_candidates(candidates)
    slim = []
    for idx, c in enumerate(candidates):
        s_t = c.get("real_start_s") if c.get("real_start_s") is not None else c.get("start_s")
        e_t = c.get("real_end_s") if c.get("real_end_s") is not None else c.get("end_s")
        dur_s = round(float(e_t) - float(s_t), 1) if (s_t is not None and e_t is not None) else None
        slim.append({
            "idx": idx,
            "start_s": s_t,
            "end_s": e_t,
            "dur_s": dur_s,
            "shape": c.get("shape", mode),
            "visual_watched": bool(c.get("visual_watched") or c.get("visual_only")),
            "famous": c.get("famous", ""),
            "question": c.get("question", ""),
            "context_before": c.get("context_before", ""),
            "quote": c.get("real_words") or c.get("quote", ""),
            "context_after": c.get("context_after", ""),
            "why": c.get("why", ""),
        })
    res = call([{"text": JUDGE_PROMPT.format(taste=taste or "(none)", rules=rules or "(none)", candidates=json.dumps(slim, ensure_ascii=False))}],
               json_mode=True, models=JUDGE_MODELS)
    bump_usage()
    # Unwrap dict responses like {"candidates": [...]} if model returned an object wrapper
    if isinstance(res, dict) and not res.get("error"):
        for k in ("candidates", "results", "moments", "items"):
            if isinstance(res.get(k), list):
                res = res[k]
                break
    if isinstance(res, list) and res:
        by_idx = {r.get("idx"): r for r in res if isinstance(r, dict)}
        for idx, c in enumerate(candidates):
            j = by_idx.get(idx, {})
            if j and j.get("judge_score") is not None:
                score = float(j["judge_score"])
                retell = str(j.get("retell") or "").strip()
                if retell:
                    c["retell"] = retell
                # Hard-drop if Judge couldn't state a concrete 1-sentence takeaway for a cold viewer
                quote_txt = str(c.get("real_words") or c.get("quote") or "")
                s_t = c.get("real_start_s") if c.get("real_start_s") is not None else c.get("start_s")
                e_t = c.get("real_end_s") if c.get("real_end_s") is not None else c.get("end_s")
                dur_s = (float(e_t) - float(s_t)) if (s_t is not None and e_t is not None) else None
                if len(retell.split()) < 4 or retell.lower().startswith(("none", "n/a", "vague", "unclear")):
                    score = min(score, 6.0)
                    c["judge_reason"] = (str(j.get("judge_reason") or "").strip() + " [HARD DROP: no concrete retell]").strip()
                elif SLOP_PR_RE.search(quote_txt):
                    score = min(score, 5.5)
                    c["judge_reason"] = (str(j.get("judge_reason") or "").strip() + " [HARD DROP: corporate PR]").strip()
                elif dur_s is not None and dur_s < 10.0:
                    score = min(score, 7.0)
                    c["judge_reason"] = (str(j.get("judge_reason") or "").strip() + f" [HARD DROP: too short ({dur_s:.1f}s < 10s)]").strip()
                elif j.get("judge_reason"):
                    c["judge_reason"] = str(j["judge_reason"]).strip()
                c["judge_score"] = round(score, 2)
                c["tier"] = enforce_tier(score)
                if j.get("hook"):
                    c["question"] = str(j["hook"]).replace("**", "").strip()
            else:
                # Never promote an unjudged candidate to Tier S or Tier A
                score = min(6.9, float(c.get("score") or 0))
                c["judge_score"] = round(score, 2)
                c["tier"] = enforce_tier(score)
                c["judge_reason"] = "UNJUDGED (missing from judge reply) — dropped"
    else:
        print(f"WARNING: Anti-Jail Judge call failed ({res}); dropping unjudged candidates.", file=sys.stderr, flush=True)
        for c in candidates:
            score = min(6.9, float(c.get("score") or 0))
            c["judge_score"] = round(score, 2)
            c["tier"] = enforce_tier(score)
            c["judge_reason"] = "UNJUDGED (judge API failed) — dropped"
    for c in candidates:
        if c.get("question"):
            c["question"] = str(c["question"]).replace("**", "").strip()
    candidates.sort(key=lambda x: ({"S": 2, "A": 1}.get(x.get("tier", "DROP"), 0), float(x.get("judge_score") or 0)), reverse=True)
    kept = [c for c in candidates if c.get("tier") != "DROP"]
    if not kept and candidates:
        dropped_top = [
            {"start_s": c["real_start_s"] if c.get("real_start_s") is not None else c.get("start_s"),
             "end_s": c["real_end_s"] if c.get("real_end_s") is not None else c.get("end_s"),
             "hook": c.get("question", ""), "judge_score": c.get("judge_score"), "judge_reason": c.get("judge_reason", "")}
            for c in candidates[:3]
        ]
        print(f"JUDGE DROPPED ALL ({len(candidates)}): {json.dumps(dropped_top, ensure_ascii=False)}", file=sys.stderr, flush=True)
    return kept


def run_spoken(a, end, extra, taste, mode):
    """Transcript-first + librosa spikes in 9-min overlapping chunks -> verify -> Judge."""
    tr = cached_local_transcript(a.video, campaign=a.campaign, start=a.start, end=end, lang=a.lang)
    lines, words = tr["lines"], tr["words"]
    chunk_s = min(a.chunk, 540.0) if a.chunk == 2100 else a.chunk  # 9-min chunks default
    candidates, requests = [], 0
    t = a.start
    while t < end:
        w_end = min(end, t + chunk_s)
        chunk_lines = [ln for ln in lines if ln["end"] >= t and ln["start"] <= w_end]
        if chunk_lines:
            txt_block = "\n".join(
                f"[{ln['start']:.1f}s | {fmt_mmss(ln['start'])}]{' [SPIKE]' if ln['spike'] else ''} {ln['text']}"
                for ln in chunk_lines
            )
            prompt = SPOKEN_TEXT_PROMPT.format(mode=mode, taste=taste, ask=extra) + "\n\nTRANSCRIPT:\n" + txt_block
            res = call([{"text": prompt}], json_mode=True)
            n = bump_usage()
            requests += 1
            if isinstance(res, dict) and res.get("error"):
                print(f"WARNING: scout chunk at {t:.0f}s failed: {res}", file=sys.stderr, flush=True)
            elif isinstance(res, list):
                verified = verify(res, words, 0.0)
                candidates.extend([m for m in verified if m.get("verified")])
                print(json.dumps({"chunk_start": t, "requests_today": n, "raw": len(res), "verified": len([m for m in verified if m.get('verified')])}), flush=True)
        t += max(60.0, chunk_s - 30.0)  # 30s overlap so boundary moments aren't split
        if t < end:
            time.sleep(2)
    attach_context(candidates, lines)
    judged = judge_moments(candidates, taste, mode, rules=extra)
    requests += 1 if candidates else 0
    return judged, requests


def run_movie(a, end, extra, taste):
    """Movie/TV pipeline: for short clips (<=6 min) watch directly at 2fps MEDIUM (don't miss silent acting/action);
    for full episodes, PySceneDetect + Transcript -> Pass 1 text scout -> Pass 2 2fps MEDIUM watch on top scenes."""
    total_len = end - a.start
    raw_picks, requests = [], 0
    if total_len > 360.0:
        tr = cached_local_transcript(a.video, campaign=a.campaign, start=a.start, end=end, lang=a.lang)
        scenes = detect_scenes(a.video, start=a.start, end=end)
        if not scenes:
            scenes = [(round(t, 1), round(min(end, t + 45), 1)) for t in range(int(a.start), int(end), 45)]
        lines = tr["lines"]
        scene_lines = []
        for idx, (sa, sb) in enumerate(scenes, 1):
            txt = " ".join(ln["text"] for ln in lines if ln["end"] >= sa and ln["start"] <= sb).strip()
            if txt or (sb - sa >= 4):
                scene_lines.append(f"SCENE {idx} [{sa:.1f}s-{sb:.1f}s]: {txt or '(visual/action)'}")
        for i in range(0, len(scene_lines), 80):
            batch = "\n".join(scene_lines[i:i + 80])
            res = call([{"text": MOVIE_SCOUT_PROMPT.format(taste=taste, ask=extra) + "\n\nSCENES:\n" + batch}], json_mode=True)
            bump_usage()
            requests += 1
            if isinstance(res, list):
                raw_picks.extend(res)
        raw_picks.sort(key=lambda x: float(x.get("score") or 0), reverse=True)

    # Pass 2 (or direct watch for <=6 min clips / visual-heavy scenes): watch video at 2fps MEDIUM_RES
    windows = []
    if raw_picks:
        for p in raw_picks[:8]:
            sa = max(a.start, float(p.get("start_s") or 0) - 3.0)
            sb = min(end, float(p.get("end_s") or sa + 20) + 3.0)
            if sb - sa < 8:
                sb = min(end, sa + 20)
            windows.append((sa, min(60.0, sb - sa)))
    else:
        t = a.start
        while t < end:
            windows.append((t, min(120.0, end - t)))
            t += 120.0

    verified_picks = []
    movie_ask = (
        "Focus ONLY on: (A) raw actor emotion/acting, (B) insane action/visual shock, or (C) universal human line with ZERO plot lore. "
        "NEVER use sci-fi jargon ('replicant', 'index') or character names ('Elias') in hooks. " + extra
    )
    with tempfile.TemporaryDirectory() as tmp:
        for idx, (sa, dur_w) in enumerate(windows):
            clip = os.path.join(tmp, f"s{idx}.mp4")
            cut(a.video, sa, dur_w, clip, fps=2)
            while os.path.getsize(clip) > 14_000_000 and dur_w > 30:
                dur_w /= 2
                cut(a.video, sa, dur_w, clip, fps=2)
            wres = ask(clip, sa, movie_ask, visual=True, mode="movie", media_res="MEDIA_RESOLUTION_MEDIUM")
            bump_usage()
            requests += 1
            if isinstance(wres, list):
                for m in wres:
                    m["verified"] = True
                    m["visual_only"] = True
                    s0, e0 = mmss(m.get("start")), mmss(m.get("end"))
                    if s0 is not None:
                        m["real_start_s"] = round(sa + s0, 1)
                    if e0 is not None:
                        m["real_end_s"] = round(sa + e0, 1)
                    # Visual/hybrid reveals often get tagged as just 4-6s; pad FORWARD first so 0.0s stays on the reveal (pull back only near chunk end)
                    if m.get("real_start_s") is not None and m.get("real_end_s") is not None:
                        span = m["real_end_s"] - m["real_start_s"]
                        if 2.0 <= span < 10.0:
                            new_start = m["real_start_s"]
                            new_end = round(min(sa + dur_w, new_start + 12.0), 1)
                            if (new_end - new_start) < 10.0:
                                new_start = round(max(sa, new_end - 12.0), 1)
                            m["real_start_s"], m["real_end_s"] = new_start, new_end
                    verified_picks.append(m)
            time.sleep(2)
    judged = judge_moments(verified_picks, taste, "movie", rules=extra)
    requests += 1 if verified_picks else 0
    return judged, requests


def watch_windows(video_path, windows, extra, mode="auto"):
    """Watch a list of (start_s, dur_s) windows directly with Gemini video+audio at 2fps MEDIUM_RES."""
    picks, requests = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        for idx, (sa, dur_w) in enumerate(windows):
            clip = os.path.join(tmp, f"w{idx}.mp4")
            cut(video_path, sa, dur_w, clip, fps=2)
            while os.path.getsize(clip) > 14_000_000 and dur_w > 30:
                dur_w /= 2
                cut(video_path, sa, dur_w, clip, fps=2)
            wres = ask(clip, sa, extra, visual=True, mode=mode, media_res="MEDIA_RESOLUTION_MEDIUM")
            if isinstance(wres, dict) and wres.get("error"):
                print(f"WARNING: visual watch at {sa:.0f}s failed: {wres}", file=sys.stderr, flush=True)
            n = bump_usage()
            requests += 1
            if isinstance(wres, list):
                for m in wres:
                    m["verified"] = True
                    m["visual_watched"] = True
                    s0, e0 = mmss(m.get("start")), mmss(m.get("end"))
                    if s0 is not None:
                        m["real_start_s"] = round(sa + s0, 1)
                    if e0 is not None:
                        m["real_end_s"] = round(sa + e0, 1)
                    # Visual/hybrid reveals often get tagged as just 4-6s; pad FORWARD first so 0.0s stays on the reveal (pull back only near chunk end)
                    if m.get("real_start_s") is not None and m.get("real_end_s") is not None:
                        span = m["real_end_s"] - m["real_start_s"]
                        if 2.0 <= span < 10.0:
                            new_start = m["real_start_s"]
                            new_end = round(min(sa + dur_w, new_start + 12.0), 1)
                            if (new_end - new_start) < 10.0:
                                new_start = round(max(sa, new_end - 12.0), 1)
                            m["real_start_s"], m["real_end_s"] = new_start, new_end
                picks.extend(wres)
                print(json.dumps({"watch_start": round(sa, 1), "requests_today": n, "found": len(wres)}, ensure_ascii=False), flush=True)
            if idx + 1 < len(windows):
                time.sleep(2)
    return picks, requests


def run_universal(a, end, extra, taste):
    """Niche-agnostic signal-driven pipeline (ZERO hardcoded niche rules):
    1) Short clips (<=6 min): watch directly at 2fps MEDIUM (sees visuals, acting, audio, speech together).
    2) Long videos (>6 min): measure speech density locally (words/s).
       - Low speech (<1.3 w/s: visual/cinematic/action/gaming): watch directly at 2fps MEDIUM in 3-min chunks.
       - Talk-heavy (>=1.3 w/s): Pass 1 transcript+spike scout -> Pass 2 2fps MEDIUM visual watch on top 6 windows.
    3) Universal 4-pillar Anti-Jail Judge scores all candidates."""
    total_len = max(1.0, end - a.start)
    if total_len <= 360.0:
        # Short clip: always watch video+audio directly (fast, high-sense, works on any niche)
        windows = []
        t = a.start
        while t < end:
            windows.append((t, min(180.0, end - t)))
            t += 180.0
        picks, requests = watch_windows(a.video, windows, extra, mode="auto")
        judged = judge_moments(picks, taste, "auto", rules=extra)
        requests += 1 if picks else 0
        return judged, requests, {"strategy": "direct_multimodal_watch", "duration_s": round(total_len, 1)}

    # Long video: measure speech density locally first ($0)
    tr = cached_local_transcript(a.video, campaign=a.campaign, start=a.start, end=end, lang=a.lang)
    words, lines = tr["words"], tr["lines"]
    wps = round(len(words) / total_len, 2)
    if wps < 1.3:
        windows = []
        t = a.start
        while t < end:
            windows.append((t, min(180.0, end - t)))
            t += 180.0
        picks, requests = watch_windows(a.video, windows, extra, mode="auto")
        judged = judge_moments(picks, taste, "auto", rules=extra)
        requests += 1 if picks else 0
        return judged, requests, {"strategy": "visual_multimodal_watch", "words_per_sec": wps}

    # Long talk-heavy video: Pass 1 wide transcript+spike scout -> Pass 2 watch top 6 windows with video+audio!
    chunk_s = min(a.chunk, 540.0) if a.chunk == 2100 else a.chunk
    candidates, requests = [], 0
    t = a.start
    while t < end:
        w_end = min(end, t + chunk_s)
        chunk_lines = [ln for ln in lines if ln["end"] >= t and ln["start"] <= w_end]
        if chunk_lines:
            txt_block = "\n".join(
                f"[{ln['start']:.1f}s | {fmt_mmss(ln['start'])}]{' [SPIKE]' if ln['spike'] else ''} {ln['text']}"
                for ln in chunk_lines
            )
            prompt = SPOKEN_TEXT_PROMPT.format(mode="auto", taste=taste, ask=extra) + "\n\nTRANSCRIPT:\n" + txt_block
            res = call([{"text": prompt}], json_mode=True)
            n = bump_usage()
            requests += 1
            if isinstance(res, dict) and res.get("error"):
                print(f"WARNING: scout chunk at {t:.0f}s failed: {res}", file=sys.stderr, flush=True)
            elif isinstance(res, list):
                verified = verify(res, words, 0.0)
                candidates.extend([m for m in verified if m.get("verified")])
                print(json.dumps({"chunk_start": t, "requests_today": n, "raw": len(res), "verified": len([m for m in verified if m.get('verified')])}), flush=True)
        t += max(60.0, chunk_s - 30.0)
        if t < end:
            time.sleep(2)

    candidates = dedupe_candidates(candidates)
    # Pass 2: actually WATCH top 6 candidate windows (+6s context each side) so Gemini sees face/energy/payoff before judging
    top_windows = []
    for c in candidates[:6]:
        c_s = c["real_start_s"] if c.get("real_start_s") is not None else (c.get("start_s") or 0)
        c_e = c["real_end_s"] if c.get("real_end_s") is not None else (c.get("end_s") or (float(c_s) + 18))
        sa = max(a.start, float(c_s) - 6.0)
        sb = min(end, float(c_e) + 6.0)
        top_windows.append((sa, max(14.0, min(40.0, sb - sa))))
    if top_windows:
        watched, w_req = watch_windows(a.video, top_windows, extra, mode="auto")
        requests += w_req
        # Re-verify watched quotes against local words when spoken; never resurrect unwatched guesses from watched windows
        if watched:
            for m in watched:
                if m.get("shape") != "visual" and m.get("quote"):
                    v = verify([m], words, 0.0)
                    if v and v[0].get("verified"):
                        m.update(v[0])
        candidates = dedupe_candidates(watched or [])

    attach_context(candidates, lines)
    judged = judge_moments(candidates, taste, "auto", rules=extra)
    requests += 1 if candidates else 0
    return judged, requests, {"strategy": "hybrid_scout_then_watch", "words_per_sec": wps}


def main():
    # Windows pipes can default to a code page that cannot print hooks or quotes.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    a = argparse.ArgumentParser()
    a.add_argument("video")
    a.add_argument("--start", type=float, default=0)
    a.add_argument("--end", type=float, default=0)
    a.add_argument("--chunk", type=float, default=2100)
    a.add_argument("--ask", default="")
    a.add_argument("--out", help="save moments and source metadata for topic_scan")
    a.add_argument("--source-url", help="source link for the downloaded video")
    a.add_argument("--campaign", help="campaign folder name to avoid already-used moments in status.md")
    a.add_argument("--mode", default="auto", choices=["auto", "podcast", "movie", "comedy", "visual"])
    a.add_argument("--lang", default="auto", help="Whisper language: 'auto' (multilingual small), 'en' (fast small.en), or ISO code like 'fr'")
    a.add_argument("--visual", action="store_true", help="visual/montage mode (2fps 4-min chunks)")
    a.add_argument("--review", action="store_true", help="watch a clip and print plain edit feedback (no JSON/Whisper)")
    a = a.parse_args()

    mode = "visual" if a.visual and a.mode == "auto" else a.mode
    end = a.end or duration(a.video)
    extra = a.ask + (campaign_rules_note(a.campaign) if a.campaign else "") + (used_moments_note(a.campaign) if a.campaign else "")
    taste = load_taste()

    if a.review:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "c.mp4")
            cut(a.video, a.start, min(180.0, end - a.start), out, fps=2)
            res = ask(out, a.start, extra, review=True, media_res="MEDIA_RESOLUTION_MEDIUM")
            bump_usage()
            print(res, flush=True)
        return

    meta = {}
    if mode == "auto":
        moments, requests, meta = run_universal(a, end, extra, taste)
    elif mode in ("podcast", "comedy"):
        moments, requests = run_spoken(a, end, extra, taste, mode)
    elif mode == "movie":
        moments, requests = run_movie(a, end, extra, taste)
    else:
        # Visual / montage: 4-min chunks at 2fps MEDIUM_RES
        chunk_s = min(a.chunk, 240.0) if a.chunk == 2100 else a.chunk
        t = a.start
        windows = []
        while t < end:
            windows.append((t, min(chunk_s, end - t)))
            t += chunk_s
        picks, requests = watch_windows(a.video, windows, extra, mode="visual")
        moments = judge_moments(picks, taste, "visual", rules=extra)
        requests += 1 if picks else 0

    tier_s = len([m for m in moments if m.get("tier") == "S"])
    tier_a = len([m for m in moments if m.get("tier") == "A"])
    out_obj = {"mode": mode, "lang": a.lang, **meta, "total_kept": len(moments), "tier_s": tier_s, "tier_a": tier_a, "moments": moments}
    if tier_s == 0:
        out_obj["low_yield_warning"] = "No Tier S (>=8.5) bangers found in this scan — do NOT pad weak picks; scan more footage or use Tier A backups only if asked."
    if a.out:
        from tools_lock import atomic_write
        source = Path(a.video).resolve()
        stat = source.stat()
        atomic_write(Path(a.out), json.dumps({"source": str(source), "url": a.source_url, "mode": mode,
                     "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                     "moments": moments, "requests": requests}, ensure_ascii=False, indent=2))
    print(json.dumps(out_obj, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
