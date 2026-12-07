"""Single source of truth for viral clipper music presets and exact drop timestamps.

Used by make_clip.py and plan_edit.py so agents never guess random song timestamps
(e.g., Memory Reboot iconic drop = 145.0s, Runway iconic drop = 15.0s).
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BENCH_MUSIC = Path.home() / "Videos" / "whop-clipping" / "benchmarks" / "broll"
AUDIO_LIB = ROOT / "audio-library"
MUSIC_INDEX = AUDIO_LIB / "music" / "music.json"

# Verified viral clipper songs + exact drop timestamps (seconds)
VIRAL_PRESETS = {
    "memory-reboot": {
        "candidates": [
            BENCH_MUSIC / "song-memory-reboot" / "BX7exLYSEy8.m4a",
            AUDIO_LIB / "music" / "Memory Reboot (Slowed).mp3",
        ],
        "start_s": 145.0,
        "vs_voice_db": -10.0,
        "in_app_song": "Memory Reboot (Slowed) - added in the YouTube app",
        "aliases": ("memory-reboot", "memory_reboot", "memory", "reboot", "sad", "emotional", "deep", "dramatic", "bx7exlysey8"),
    },
    "runway": {
        "candidates": [
            BENCH_MUSIC / "song-runway" / "S9rigSkNJwg.m4a",
        ],
        "start_s": 15.0,
        "vs_voice_db": -10.0,
        "in_app_song": "Runway - viral drop",
        "aliases": ("runway", "runway-drop", "funny", "story", "banter", "upbeat", "comedy", "s9rigsknjwg"),
    },
}


def _norm(text):
    return "".join(c for c in str(text or "").lower() if c.isalnum() or c in "-_")


def _first_existing(paths):
    for p in paths:
        if Path(p).is_file():
            return Path(p).as_posix()
    return Path(paths[0]).as_posix()


def _load_library_tracks():
    if not MUSIC_INDEX.is_file():
        return {}
    try:
        raw = json.loads(MUSIC_INDEX.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, dict) and v.get("use")}


def resolve_music(name_or_path, start_s=None, vs_voice_db=None):
    """Resolve a preset alias or file path to {file, start_s, vs_voice_db, in_app_song, preset}.

    If start_s is None, fills in the verified viral drop / beat_start_s automatically.
    """
    raw = str(name_or_path or "").strip()
    if not raw:
        return None
    token = _norm(raw)
    stem_token = _norm(Path(raw).stem)

    # 1. Exact viral preset alias or matching file stem (e.g. BX7exLYSEy8.m4a -> 145.0s)
    for preset_name, cfg in VIRAL_PRESETS.items():
        aliases = {_norm(a) for a in cfg["aliases"]}
        if token in aliases or stem_token in aliases:
            file_path = Path(raw).as_posix() if Path(raw).is_file() else _first_existing(cfg["candidates"])
            return {
                "preset": preset_name,
                "file": file_path,
                "start_s": float(cfg["start_s"]) if start_s is None else float(start_s),
                "vs_voice_db": float(cfg["vs_voice_db"]) if vs_voice_db is None else float(vs_voice_db),
                "in_app_song": cfg["in_app_song"],
            }

    # 2. YouTube Audio Library use=true tracks from audio-library/music/music.json
    lib = _load_library_tracks()
    for rel, info in lib.items():
        full = AUDIO_LIB / rel
        rel_norm = _norm(Path(rel).stem)
        if token == rel_norm or stem_token == rel_norm or (len(token) >= 4 and token in rel_norm):
            file_path = Path(raw).as_posix() if Path(raw).is_file() else full.as_posix()
            return {
                "preset": Path(rel).stem,
                "file": file_path,
                "start_s": float(info.get("beat_start_s", 0.0)) if start_s is None else float(start_s),
                "vs_voice_db": -10.0 if vs_voice_db is None else float(vs_voice_db),
                "in_app_song": Path(rel).stem,
            }

    # 3. Direct file path fallback
    p = Path(raw)
    return {
        "preset": None,
        "file": p.as_posix(),
        "start_s": 0.0 if start_s is None else float(start_s),
        "vs_voice_db": -10.0 if vs_voice_db is None else float(vs_voice_db),
        "in_app_song": p.stem,
    }


def list_presets():
    """Return sorted list of preset names + verified start_s for help/debugging."""
    out = {k: {"start_s": v["start_s"], "file": _first_existing(v["candidates"])} for k, v in VIRAL_PRESETS.items()}
    for rel, info in _load_library_tracks().items():
        out[Path(rel).stem] = {"start_s": float(info.get("beat_start_s", 0.0)), "file": (AUDIO_LIB / rel).as_posix()}
    return out
