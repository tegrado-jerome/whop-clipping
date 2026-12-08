"""Fast parallel Frame.io HLS downloader (16 threads instead of single-threaded ffmpeg).

Usage:
    python tools/frameio_hls.py "<base_hls_url>" "<out.mp4>" [--quality h264_360] [--ss 0] [--to 0]
"""
import argparse
import concurrent.futures
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urljoin


def fetch(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://next.frame.io/",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def parse_m3u8(m3u8_url):
    text = fetch(m3u8_url).decode("utf-8", "replace")
    init_url = None
    segs = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("#EXT-X-MAP:"):
            part = ln.split('URI="', 1)[1].split('"', 1)[0]
            init_url = urljoin(m3u8_url, part)
        elif ln and not ln.startswith("#"):
            segs.append(urljoin(m3u8_url, ln))
    return init_url, segs


def download_track(m3u8_url, out_path, workers=16):
    init_url, segs = parse_m3u8(m3u8_url)
    urls = ([init_url] if init_url else []) + segs
    results = [b""] * len(urls)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch, u): i for i, u in enumerate(urls)}
        for f in concurrent.futures.as_completed(futs):
            results[futs[f]] = f.result()
    with open(out_path, "wb") as fp:
        for chunk in results:
            fp.write(chunk)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base_url", help="Frame.io HLS base URL (up to token/...)")
    ap.add_argument("out", help="Output MP4 path")
    ap.add_argument("--quality", default="h264_360", help="h264_360, h264_720, h264_1080_best, h264_2160")
    ap.add_argument("--workers", type=int, default=16)
    a = ap.parse_args()

    base = a.base_url.rstrip("/")
    if base.endswith("/main.m3u8"):
        base = base[:-10]
    vid_m3u8 = f"{base}/{a.quality}/media-vid.m3u8"
    aud_m3u8 = f"{base}/aac_cha2/media-aud.m3u8"

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        v_raw = Path(tmp) / "v.mp4"
        a_raw = Path(tmp) / "a.mp4"
        muxed = Path(tmp) / "muxed.mp4"
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            fv = ex.submit(download_track, vid_m3u8, v_raw, a.workers)
            fa = ex.submit(download_track, aud_m3u8, a_raw, a.workers)
            fv.result()
            fa.result()
        subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(v_raw), "-i", str(a_raw),
            "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", str(muxed),
        ], check=True)
        muxed.replace(out)
    print(f"Downloaded {out} ({out.stat().st_size / 1_048_576:.1f} MB)")


if __name__ == "__main__":
    main()
