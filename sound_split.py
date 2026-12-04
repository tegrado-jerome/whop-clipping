"""Split a video's sound into dialogue, music and effects with Bandit (cinematic source separation, CPU).

    python sound_split.py <video or audio file> <out folder>

Writes speech.wav, music.wav and effects.wav (44.1 kHz) into the out folder; skips the work when they exist.
Bandit's code is in tools/bandit, its model in tools/bandit-model (checkpoints/last.ckpt + hparams.yaml).
"""

import lowcpu  # noqa: F401  CPU cap + low priority
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BANDIT = ROOT / "tools" / "bandit"
MODEL = ROOT / "tools" / "bandit-model"
STEMS = ("speech", "music", "effects")
FS = 44100


def available():
    return (MODEL / "checkpoints" / "last.ckpt").is_file() and (BANDIT / "core").is_dir()


def split(src, out):
    """Stem paths {name: Path}; runs Bandit in its own process so its imports stay out of ours."""
    out = Path(out)
    paths = {s: out / f"{s}.wav" for s in STEMS}
    if all(p.is_file() for p in paths.values()):
        return paths
    if not available():
        return None
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PROJECT_ROOT": str(BANDIT)}
    res = subprocess.run([sys.executable, str(Path(__file__)), str(src), str(out)], env=env,
                         capture_output=True, text=True, errors="replace")
    if res.returncode or not all(p.is_file() for p in paths.values()):
        print(res.stderr[-800:], file=sys.stderr)
        return None
    return paths


def _run(src, out):
    import warnings
    warnings.filterwarnings("ignore")
    import numpy as np
    import soundfile as sf
    import torch
    sys.path.insert(0, str(BANDIT))
    from core import LightningSystem
    from utils.config import read_nested_yaml

    config = read_nested_yaml(str(MODEL / "hparams.yaml"))
    model = LightningSystem.load_from_checkpoint(str(MODEL / "checkpoints" / "last.ckpt"), config=config["system"],
                                                 map_location=torch.device("cpu"))
    model.attach_fader()  # the overlap-add chunker the model runs through
    fader = {**config["system"]["inference"]["fader"]["kwargs"], "hop_size_second": 3.0, "batch_size": 4}
    model.fader.__init__(**fader)  # 6 s chunks every 3 s: 4x fewer runs than the default, same clean joins
    model.fader.to(model.device)
    model.eval()
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-ac", "2", "-ar", str(FS), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    audio = torch.from_numpy(np.frombuffer(pcm, np.float32).reshape(-1, 2).T.copy())[None]
    with torch.inference_mode():
        _, output = model.predtest_step({"audio": {"mixture": audio}, "track": ["x"]}, 0, 0)
    for stem, x in output["audio"].items():
        sf.write(str(Path(out) / f"{stem}.wav"), x[0].cpu().numpy().T, FS)


if __name__ == "__main__":
    _run(sys.argv[1], sys.argv[2])
