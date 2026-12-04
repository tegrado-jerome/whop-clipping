"""Keep the person in the middle: a crop that smoothly follows them (like auto-reframe).

python reframe.py <in.mp4> <out.mp4> [--aspect 9:16] [--hint START-END:X ...]
The person is found on every 2nd frame (MediaPipe selfie segmenter). With several people on screen, the one
followed is the person nearest the --hint spot (X = 0 left .. 1 right of the picture, START-END in seconds) and,
after that, the one nearest where the crop already is, so it never jumps to someone else. The path is smoothed so
the crop glides, but never across a shot change (each shot is framed on its own). The crop is cut from the
full-height picture: square by default, or --aspect 9:16 for a full-screen Short. Sound is copied.
"""
import lowcpu  # noqa: F401  CPU cap + low priority
import argparse
import subprocess
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np

MODEL = Path(__file__).parent / "tools" / "models" / "selfie_segmenter.tflite"
SMOOTH_S = 0.5  # how slow the crop glides (seconds); bigger = calmer
CUT_DIFF = 28  # mean grey difference between frames that counts as a shot change


def people_x(seg, frame):
    """The centre x (pixels of `frame`) of each person on screen, biggest first."""
    rgb = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    mask = (np.squeeze(seg.segment(rgb).confidence_masks[0].numpy_view()) > 0.5).astype(np.uint8)
    n, _, stats, cents = cv2.connectedComponentsWithStats(mask)
    found = [(stats[i, cv2.CC_STAT_AREA], cents[i][0]) for i in range(1, n)
             if stats[i, cv2.CC_STAT_AREA] > 0.02 * mask.size]
    return [x for _, x in sorted(found, reverse=True)]


FACES = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")


def faces_x(frame):
    """The centre x (pixels of `frame`) of each face, biggest first: a face says exactly who is who, even when two
    people stand so close their bodies merge into one shape."""
    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    found = FACES.detectMultiScale(grey, 1.1, 6, minSize=(max(12, frame.shape[0] // 30),) * 2)
    return [x + fw / 2 for x, y, fw, fh in sorted(found, key=lambda f: -f[2])]


def main(src, out, aspect=None, hints=(), cut_times=()):
    cap = cv2.VideoCapture(src)
    fps, n = cap.get(cv2.CAP_PROP_FPS), int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    opts = mp.tasks.vision.ImageSegmenterOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(MODEL)), output_confidence_masks=True)
    xs, cuts, prev_grey, cur = np.full(n, np.nan), [0], None, None
    forced = {round(t * fps) for t in cut_times}  # shot changes given by hand (dark scenes fool the grey check)
    hint_at = lambda t: next((x for a, b, x in hints if a <= t < b), None)
    with mp.tasks.vision.ImageSegmenter.create_from_options(opts) as seg:
        for i in range(n):
            ok, fr = cap.read()
            if not ok:
                n = i
                break
            small = cv2.resize(fr, (256, 256 * h // w))
            grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
            if i in forced or prev_grey is not None and np.abs(grey - prev_grey).mean() > CUT_DIFF:
                cuts.append(i)
                cur = None  # a new shot: find the person again
            prev_grey = grey
            if i % 2:
                continue
            mid = cv2.resize(fr, (640, 640 * h // w))
            found = [x * w / 640 for x in faces_x(mid)] or [x * w / 256 for x in people_x(seg, small)]
            if not found:
                continue
            hint = hint_at(i / fps)
            want = cur if cur is not None else (hint * w if hint is not None else None)
            pick = min(found, key=lambda x: abs(x - want)) if want is not None else found[0]
            if cur is not None and abs(pick - cur) > 0.12 * w:  # a jump to someone else (a missed face): hold
                continue
            cur = pick
            xs[i] = cur
    xs, cuts = xs[:n], cuts + [n]
    for a, b in zip(cuts, cuts[1:]):  # fill and smooth each shot on its own
        part = xs[a:b]
        known = ~np.isnan(part)
        part = np.interp(np.arange(b - a), np.flatnonzero(known), part[known]) if known.any() else np.full(b - a, w / 2)
        k = max(1, min(int(fps * SMOOTH_S), (b - a) // 2))
        pad = np.pad(part, k, mode="edge")
        g = np.exp(-0.5 * (np.arange(-k, k + 1) / (k / 2)) ** 2)
        xs[a:b] = np.convolve(pad, g / g.sum(), mode="same")[k:-k]
    side_h = h // 2 * 2
    side_w = (int(h * aspect[0] / aspect[1]) // 2 * 2) if aspect else min(w, h) // 2 * 2
    left = np.clip(xs - side_w / 2, 0, w - side_w).astype(int)

    cap = cv2.VideoCapture(src)
    enc = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", f"{side_w}x{side_h}", "-r", str(fps), "-i", "-", "-i", src, "-map", "0:v", "-map", "1:a?",
                            "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "copy",
                            "-shortest", out], stdin=subprocess.PIPE)
    y = (h - side_h) // 2
    for i in range(n):
        ok, fr = cap.read()
        if not ok:
            break
        enc.stdin.write(np.ascontiguousarray(fr[y:y + side_h, left[i]:left[i] + side_w]).tobytes())
    enc.stdin.close()
    enc.wait()
    print(f"saved {out}: person kept centred over {len(cuts) - 1} shot(s), crop moved {left.min()}-{left.max()} px")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--aspect", help="crop shape, e.g. 9:16 (default square)")
    ap.add_argument("--hint", nargs="*", default=[], help="START-END:X - follow the person nearest X (0-1) then")
    ap.add_argument("--cuts", nargs="*", type=float, default=[], help="shot change times in s (when a dark scene hides them)")
    args = ap.parse_args()
    asp = tuple(int(v) for v in args.aspect.split(":")) if args.aspect else None
    hs = []
    for item in args.hint:
        span, x = item.split(":")
        a, b = span.split("-")
        hs.append((float(a), float(b), float(x)))
    main(args.src, args.out, asp, hs, args.cuts)
