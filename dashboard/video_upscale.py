"""
video_upscale.py: make the approved loop sharp before the video is built.

The video model returns a clip of about 1248x704, which the render used to
stretch to 1080p, so the finished video was softer than its own picture.
This rebuilds the clip frame by frame with Real-ESRGAN (BSD licence) on this
machine, at no cost per video, and applies the same loop dissolve again.

It runs only after the loop passed its check, and never blocks a video: any
problem raises UpscaleError and the caller carries on with the normal loop.

The tool lives in UltraFocusZone_Automation/tools/realesrgan (not in git).
AMBIHUB_UPSCALER points somewhere else.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
MODELS = {"photo": ("realesrgan-x4plus", 4), "fast": ("realesr-animevideov3", 2)}
OUT_W, OUT_H = 1920, 1080
TIME_LIMIT   = 3000       # seconds for the frames; about 14 minutes is normal
MAX_LOOK_DIFF = 12.0      # mean grey-level difference from the clip it came from


class UpscaleError(RuntimeError):
    pass


def tool_dir() -> Path:
    return Path(os.getenv("AMBIHUB_UPSCALER") or _ROOT / "UltraFocusZone_Automation" / "tools" / "realesrgan")


def available() -> bool:
    return (tool_dir() / "realesrgan-ncnn-vulkan").exists()


def _run(cmd: list, what: str, limit: int = 600) -> str:
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        raise UpscaleError(f"{what} took longer than {limit // 60} minutes")
    except OSError as exc:
        raise UpscaleError(f"{what} could not start ({exc})")
    if r.returncode != 0:
        raise UpscaleError(f"{what} failed: {(r.stderr or '').strip()[-200:]}")
    return r.stdout.strip()


def _probe(clip: Path) -> tuple:
    """(width, height, frame rate as text, frames)"""
    out = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                "stream=width,height,r_frame_rate,nb_read_frames", "-of", "csv=p=0", clip], "reading the clip")
    w, h, rate, n = out.split(",")[:4]
    return int(w), int(h), rate, int(n)


def _grey(clip: Path, at: float = 2.0):
    """One small grey frame as bytes, to compare two clips' overall look."""
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(at), "-i", str(clip), "-frames:v", "1",
                        "-vf", "scale=160:90,format=gray", "-f", "rawvideo", "-"], capture_output=True, timeout=60)
    return r.stdout


def upscale_loop(raw_clip: Path, loop_clip: Path, output: Path, mode: str = "photo", log=print) -> Path:
    """raw_clip: the model's clip. loop_clip: the approved loop made from it.
    Writes the sharp 1080p loop to output and returns it."""
    import generate_assets as ga

    raw_clip, loop_clip, output = Path(raw_clip), Path(loop_clip), Path(output)
    if not available():
        raise UpscaleError("the upscaler is not installed")
    if not raw_clip.exists():
        raise UpscaleError("the original clip is gone")
    model, scale = MODELS[mode]
    w, h, rate, frames = _probe(raw_clip)
    if w >= OUT_W:
        raise UpscaleError(f"the clip is already {w}x{h}")
    if shutil.disk_usage(output.parent).free < 8e9:
        raise UpscaleError("not enough disk space")

    with tempfile.TemporaryDirectory(prefix="upscale_", dir=output.parent) as d:
        src, big = Path(d) / "in", Path(d) / "out"
        src.mkdir(); big.mkdir()
        _run(["ffmpeg", "-loglevel", "error", "-y", "-i", raw_clip, src / "%05d.png"], "splitting the clip")
        log(f"  Enhancing {frames} frames ({w}x{h} to {OUT_W}x{OUT_H})...")
        _run(["nice", "-n", "10", tool_dir() / "realesrgan-ncnn-vulkan", "-i", src, "-o", big,
              "-m", tool_dir() / "models", "-n", model, "-s", scale, "-f", "jpg"], "enhancing the frames", TIME_LIMIT)
        made = len([p for p in big.glob("*.jpg") if p.stat().st_size > 0])
        if made != len(list(src.glob("*.png"))):
            raise UpscaleError(f"only {made} of {frames} frames came back")
        hd_raw = Path(d) / "raw_hd.mp4"
        _run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", rate, "-i", big / "%05d.jpg",
              "-vf", f"scale={OUT_W}:{OUT_H}:flags=lanczos:out_range=tv,format=yuv420p", "-c:v", "libx264", "-crf", "12",
              "-preset", "medium", hd_raw], "joining the frames")
        part = Path(d) / "loop_hd.mp4"
        ga._apply_crossfade_loop(hd_raw, part, 10, crf=15)

        # The sharp loop must be the same loop: same length, same look.
        nw, nh, _, n = _probe(part)
        _, _, _, want = _probe(loop_clip)
        if (nw, nh) != (OUT_W, OUT_H) or abs(n - want) > 1:
            raise UpscaleError(f"the result is {nw}x{nh} with {n} frames, expected {want}")
        a, b = _grey(part), _grey(loop_clip)
        diff = sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(b))
        if not a or len(a) != len(b) or diff > MAX_LOOK_DIFF:
            raise UpscaleError(f"the result does not look like the clip (difference {diff:.0f})")
        os.replace(part, output)
    return output
