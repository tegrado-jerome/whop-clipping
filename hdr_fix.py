"""Convert phone HDR video (HLG/PQ, bt2020) to normal bt709 ONCE, so the editor never fails with 'open encoder failed'.
Usage: python hdr_fix.py <video> [...]   -> writes <name>_sdr.mp4 next to it (skips files that are already SDR).
Then use the *_sdr.mp4 as the source. Never touches the original."""
import json
import subprocess
import sys
from pathlib import Path

HDR = {"arib-std-b67", "smpte2084"}
VF = "zscale=t=linear:npl=100,format=gbrpf32le,tonemap=hable:desat=0,zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p"


def transfer(p):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer",
                          "-of", "json", str(p)], capture_output=True, text=True).stdout
    return (json.loads(out or "{}").get("streams") or [{}])[0].get("color_transfer", "")


for arg in sys.argv[1:]:
    src = Path(arg)
    t = transfer(src)
    if t not in HDR:
        print(f"SDR already ({t or 'unknown'}): {src.name}")
        continue
    out = src.with_name(src.stem + "_sdr.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", VF, "-c:v", "libx264", "-crf", "14", "-preset", "fast",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-c:a", "copy", str(out)], check=True)
    print(f"HDR ({t}) -> {out}")
