#!/usr/bin/env python3
"""
generate_assets.py — Full asset pipeline for Ultra Focus Zone videos.

Two modes:
  --prompt  : generate a new AI image via fal.ai FLUX Pro, then produce assets
  --image   : use an existing image file, then produce assets

Usage
-----
    # AI-generated image (recommended)
    py generate_assets.py --prompt "cozy rainy cabin with fireplace" --title "Rainy Day"

    # Existing image
    py generate_assets.py --image "../images/light room/Cinematic_...png" --title "Deep Focus"

    # Flags
    py generate_assets.py --prompt "..." --title "..." --output-dir "../images/generated"
    py generate_assets.py --prompt "..." --title "..." --loop-duration 60

Outputs (saved to --output-dir, default: images/generated/)
------------------------------------------------------------
    <Slug>_raw.jpg         -- raw AI image from fal.ai
    <Slug>_thumbnail.jpg   -- 1280x720 YouTube thumbnail (Montserrat, no shadow)
    <Slug>_background.png  -- 1920x1080 still frame (lossless)
    <Slug>_loop.mp4        -- looping background video for build_video.py
                              AI animation (--animate) or static looped still
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT      = Path(__file__).parent
FONTS_DIR = ROOT / "fonts"

THUMB_W, THUMB_H = 1280, 720
BG_W,    BG_H    = 1920, 1080

WHITE = (255, 255, 255, 255)

# Automatically appended to every --prompt: photographic quality only. The
# setting, light and colours come from the channel's own notes and the plan;
# a scene here would override them on every channel (it once forced dark teal
# ocean cliffs onto every image).
PROMPT_STYLE = (
    ", architectural interior photography, photorealistic, hyperrealistic, "
    "shot on a high-end full-frame cinema camera, razor-sharp focus, "
    "intricate material textures, high dynamic range, "
    "no people, ultra-detailed, 8K"
)

DEFAULT_OUT_DIR = ROOT.parent / "images" / "generated"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def safe_slug(text: str) -> str:
    return re.sub(r"[^\w\s-]", "", text).strip().replace(" ", "_")


def load_fal_key() -> str:
    cfg_path = ROOT / "config.json"
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        key = cfg.get("fal", {}).get("api_key", "")
        if key and not key.startswith("your-"):
            return key
    key = os.environ.get("FAL_KEY", "")
    if key:
        return key
    raise RuntimeError("fal API key not set — edit config.json and set fal.api_key")


def load_font(filename: str, size: int) -> ImageFont.FreeTypeFont:
    path = FONTS_DIR / filename
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        print(f"  WARNING: font '{filename}' not found in fonts/")
        return ImageFont.load_default()


def smart_crop(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = round(src_w * scale)
    new_h = round(src_h * scale)
    img   = img.resize((new_w, new_h), Image.LANCZOS)
    left  = (new_w - target_w) // 2
    top   = (new_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))


# ---------------------------------------------------------------------------
# Step 1: AI image generation via fal.ai FLUX 1.1 Pro Ultra (native ~2752x1536)
# ---------------------------------------------------------------------------

def _flux_generate(full_prompt: str, count: int) -> list[dict]:
    """
    Generate images on FLUX 1.1 Pro Ultra (native ~2752x1536 at 16:9).
    Falls back to classic FLUX Pro (~1344x768) if the ultra endpoint fails.
    """
    import fal_client

    try:
        result = _fal_call(
            lambda: fal_client.run(
                "fal-ai/flux-pro/v1.1-ultra",
                arguments={
                    "prompt":           full_prompt,
                    "aspect_ratio":     "16:9",
                    "num_images":       count,
                    "safety_tolerance": "6",
                    "output_format":    "jpeg",
                },
            ),
            "FLUX Ultra generation", timeout_sec=300,
        )
        images = result.get("images") or []
        if images:
            return images
        print("  WARNING: FLUX Ultra returned no images — falling back to FLUX Pro.")
    except Exception as exc:
        print(f"  WARNING: FLUX Ultra failed ({exc}) — falling back to FLUX Pro.")

    result = _fal_call(
        lambda: fal_client.run(
            "fal-ai/flux-pro",
            arguments={
                "prompt":           full_prompt,
                "image_size":       "landscape_16_9",   # ~1344x768, native 16:9
                "num_images":       count,
                "safety_tolerance": "6",
                "output_format":    "jpeg",
            },
        ),
        "FLUX Pro generation", timeout_sec=300,
    )
    return result.get("images") or []


def generate_ai_image(prompt: str, output_path: Path) -> None:
    """Generate one image via fal.ai FLUX and save the result to output_path."""
    os.environ["FAL_KEY"] = load_fal_key()

    full_prompt = prompt + PROMPT_STYLE
    print(f"  Prompt     : {full_prompt[:100]}...")
    print("  Generating via fal.ai FLUX 1.1 Pro Ultra...")

    images = _flux_generate(full_prompt, 1)
    if not images:
        raise RuntimeError("fal.ai returned no images.")

    urllib.request.urlretrieve(images[0]["url"], str(output_path))
    print(f"  Raw image  : {output_path.name}")


def generate_ai_images(prompt: str, out_dir: Path, slug: str, count: int = 5,
                       style: str | None = None) -> list[Path]:
    """
    Generate `count` candidate images via fal.ai FLUX in a single API call.
    Saves them as <slug>_candidate_1.jpg … <slug>_candidate_N.jpg.
    Returns the list of saved Paths.

    style: the channel's own suffix (channel["image_style"]), used instead of
    the generic PROMPT_STYLE when the channel has one.
    """
    os.environ["FAL_KEY"] = load_fal_key()

    full_prompt = prompt + (style if style else PROMPT_STYLE)
    print(f"  Prompt     : {full_prompt[:100]}...")
    print(f"  Generating {count} images via fal.ai FLUX 1.1 Pro Ultra...")

    images = _flux_generate(full_prompt, count)
    if not images:
        raise RuntimeError("fal.ai returned no images.")

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i, img in enumerate(images, 1):
        dest = out_dir / f"{slug}_candidate_{i}.jpg"
        urllib.request.urlretrieve(img["url"], str(dest))
        print(f"  Candidate {i}: {dest.name}")
        paths.append(dest)

    return paths


# ---------------------------------------------------------------------------
# Step 1b: AI 4K upscale of the selected image (fal.ai)
# ---------------------------------------------------------------------------

UPSCALE_TARGET_W      = 3840   # aim for a 4K-wide master
UPSCALE_TIMEOUT_SEC   = 300    # per fal.ai call — a stalled connection must
                               # not wedge the dashboard worker thread
UPSCALE_DL_TIMEOUT    = 180    # result download


def _first_image_url(result: dict) -> str:
    img = result.get("image")
    if isinstance(img, dict) and img.get("url"):
        return img["url"]
    images = result.get("images") or []
    if images and isinstance(images[0], dict):
        return images[0].get("url") or ""
    return ""


def _call_with_timeout(fn, timeout_sec: int, label: str):
    """
    Run fn() with a hard timeout (fal_client exposes none of its own).

    Uses a daemon thread — ThreadPoolExecutor workers are non-daemon and get
    joined at interpreter exit, so a truly hung call would block server
    shutdown, which is the exact scenario this timeout exists for.
    """
    import threading

    result: list = []
    error: list = []

    def _target():
        try:
            result.append(fn())
        except BaseException as exc:
            error.append(exc)

    t = threading.Thread(target=_target, daemon=True, name=f"timeout-{label}")
    t.start()
    t.join(timeout_sec)
    if t.is_alive():
        raise RuntimeError(f"{label} timed out after {timeout_sec}s")
    if error:
        raise error[0]
    return result[0]


FAL_RETRY_ATTEMPTS = 3

# Markers must be phrases, not bare words: "502 Bad Gateway from load
# balancer" contains "balance" and "429 resource exhausted" contains
# "exhausted" — both are transient and MUST be retried.
_BILLING_MARKERS = ("exhausted balance", "insufficient")
_AUTH_MARKERS    = ("unauthorized", "forbidden", "invalid api key", "api key not set")


def _is_billing_error(msg: str) -> bool:
    m = msg.lower()
    return any(b in m for b in _BILLING_MARKERS)


def _non_retryable(msg: str) -> bool:
    m = msg.lower()
    return _is_billing_error(m) or any(a in m for a in _AUTH_MARKERS)


def _fal_call(fn, label: str, timeout_sec: int, attempts: int = FAL_RETRY_ATTEMPTS):
    """
    Run a fal.ai call with a hard timeout and exponential-backoff retries.

    Transient failures (network blips, 5xx, timeouts) are retried; billing and
    auth errors are raised immediately — retrying can't fix those and each
    generation retry bills again.
    """
    import time

    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return _call_with_timeout(fn, timeout_sec, label)
        except Exception as exc:
            if _non_retryable(str(exc)):
                raise
            last = exc
            if attempt < attempts:
                wait = 5 * 2 ** (attempt - 1)
                print(f"  WARNING: {label} failed ({exc}) — retrying in {wait}s "
                      f"(attempt {attempt}/{attempts})...")
                time.sleep(wait)
    raise RuntimeError(f"{label} failed after {attempts} attempts: {last}") from last


def upscale_image(source: Path, output: Path | None = None) -> Path:
    """
    Upscale `source` to a ~4K master with AI detail enhancement.

    Tries Clarity Upscaler first (diffusion-based — re-adds photorealistic
    texture, not just pixels), then AuraSR (faithful 4x GAN) as fallback.
    The result is re-encoded as a real JPEG capped at 4K width and written
    via temp-file-then-rename, so a failure can never corrupt `source`.
    Overwrites `source` in place when `output` is None.
    Raises RuntimeError if both upscalers fail.
    """
    import shutil

    output = output or source

    with Image.open(source) as im:
        src_w, src_h = im.size

    if src_w >= UPSCALE_TARGET_W:
        print(f"  Upscale    : skipped — source already {src_w}x{src_h}")
        if output != source:
            shutil.copy2(source, output)
        return output

    import fal_client

    os.environ["FAL_KEY"] = load_fal_key()

    # Smallest integer factor (2-4) that reaches the 4K target width.
    factor = min(4, max(2, (UPSCALE_TARGET_W + src_w - 1) // src_w))
    source_url = _fal_call(
        lambda: fal_client.upload_file(str(source)), "fal.ai upload",
        timeout_sec=UPSCALE_DL_TIMEOUT,
    )

    result_url = ""
    try:
        print(f"  Upscaling {factor}x via Clarity (AI detail enhancement)...")
        result = _fal_call(
            lambda: fal_client.run(
                "fal-ai/clarity-upscaler",
                arguments={
                    "image_url":      source_url,
                    "upscale_factor": factor,
                    "creativity":     0.30,   # add texture without repainting the scene
                    "resemblance":    0.75,
                },
            ),
            "Clarity upscale", timeout_sec=UPSCALE_TIMEOUT_SEC, attempts=2,
        )
        result_url = _first_image_url(result)
    except Exception as exc:
        print(f"  WARNING: Clarity upscaler failed ({exc}) — trying AuraSR...")

    if not result_url:
        result = _fal_call(
            lambda: fal_client.run("fal-ai/aura-sr", arguments={"image_url": source_url}),
            "AuraSR upscale", timeout_sec=UPSCALE_TIMEOUT_SEC, attempts=2,
        )
        result_url = _first_image_url(result)

    if not result_url:
        raise RuntimeError("Upscale failed: fal.ai upscalers returned no image.")

    # Download to a temp file, re-encode as a true JPEG capped at 4K width
    # (AuraSR's fixed 4x can return far larger; Clarity may return PNG bytes),
    # then atomically replace the destination.
    tmp_raw = output.with_name(output.name + ".upscale_dl")
    tmp_jpg = output.with_name(output.name + ".upscale_tmp.jpg")
    try:
        with urllib.request.urlopen(result_url, timeout=UPSCALE_DL_TIMEOUT) as resp, \
             open(tmp_raw, "wb") as fh:
            shutil.copyfileobj(resp, fh)

        with Image.open(tmp_raw) as im:
            im = im.convert("RGB")
            if im.width > UPSCALE_TARGET_W:
                new_h = round(im.height * UPSCALE_TARGET_W / im.width)
                im = im.resize((UPSCALE_TARGET_W, new_h), Image.LANCZOS)
            out_w, out_h = im.size
            im.save(str(tmp_jpg), "JPEG", quality=95, subsampling=0)

        os.replace(tmp_jpg, output)
    finally:
        tmp_raw.unlink(missing_ok=True)
        tmp_jpg.unlink(missing_ok=True)

    print(f"  Upscaled   : {output.name}  ({src_w}x{src_h} -> {out_w}x{out_h})")
    return output


# ---------------------------------------------------------------------------
# Step 2: Background frame (1920x1080 — clean, no text)
# ---------------------------------------------------------------------------

def generate_background(source: Path, output: Path) -> None:
    # 1920x1080 on purpose: every encode path outputs 1080p, and the animation
    # APIs cap upload size — a 4K PNG here is pure cost. The 4K master (raw
    # image) is what feeds the thumbnail.
    img = Image.open(source).convert("RGB")
    bg  = smart_crop(img, BG_W, BG_H)
    bg.save(str(output), "PNG")
    print(f"  Background : {output.name}  ({BG_W}x{BG_H})")


# ---------------------------------------------------------------------------
# Step 3: Thumbnail (1280x720 — minimal Montserrat style)
# ---------------------------------------------------------------------------

def generate_thumbnail(source: Path, title: str, output: Path, text_position: str = "top") -> None:
    """
    Minimal thumbnail: full atmospheric image + centered Montserrat text.
    Supports text placement (top/middle/bottom) and adds subtle readability
    styling for bright backgrounds.

    Composited at 2x (2560x1440) and downsampled to 1280x720 so both the image
    detail and the text anti-aliasing stay crisp, then saved as a JPEG under
    YouTube's 2 MB thumbnail limit.
    """
    SS = 2                              # supersampling factor
    W, H = THUMB_W * SS, THUMB_H * SS

    base = smart_crop(Image.open(source).convert("RGBA"), W, H)
    font = load_font("Montserrat-Regular.ttf", 120 * SS)
    draw = ImageDraw.Draw(base)

    bbox = draw.textbbox((0, 0), title, font=font)
    tw   = bbox[2] - bbox[0]
    th   = bbox[3] - bbox[1]

    x = (W - tw) // 2 - bbox[0]   # true horizontal center
    pos_y = {
        "top": round(H * 0.18),
        "middle": round((H - th) * 0.50),
        "bottom": round(H * 0.72),
    }
    y = pos_y.get(text_position, pos_y["top"])

    # Keep original clean style: no rectangle backing, only subtle legibility aids.
    # Thin stroke + gentle drop shadow for legibility without looking heavy.
    draw.text((x + 2 * SS, y + 2 * SS), title, font=font, fill=(0, 0, 0, 110))
    draw.text((x, y), title, font=font, fill=WHITE, stroke_width=2 * SS, stroke_fill=(10, 16, 28, 190))

    final = base.resize((THUMB_W, THUMB_H), Image.LANCZOS).convert("RGB")

    # YouTube rejects thumbnails over 2 MB — step quality down until it fits.
    for quality in (95, 92, 88, 84, 80):
        final.save(str(output), "JPEG", quality=quality, subsampling=0)
        if output.stat().st_size <= 2 * 1024 * 1024:
            break

    size_kb = output.stat().st_size // 1024
    print(f"  Thumbnail  : {output.name}  ({THUMB_W}x{THUMB_H}, {size_kb} KB)")


# ---------------------------------------------------------------------------
# Step 4: Looping background video (completely static — no zoom, no pan, NVENC)
# ---------------------------------------------------------------------------

def generate_loop_video(source: Path, output: Path, duration: int = 30) -> None:
    """
    Create a seamlessly loopable MP4 from a still image.

    Produces a completely static background — no zoom, no pan.
    Encoded with NVENC for speed; build_video.py will loop this to fill 1 hour.
    """
    fps = 30
    vf  = "scale=1920:1080:flags=lanczos,format=yuv420p"
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(source),
        "-vf", vf,
        "-c:v", "h264_nvenc",
        "-preset", "p4",
        "-cq", "21",
        "-t", str(duration),
        str(output),
    ]
    print(f"  Rendering loop video ({duration}s)...")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        # Fall back to CPU encoding if NVENC is unavailable
        cmd[cmd.index("h264_nvenc")] = "libx264"
        del cmd[cmd.index("-preset") : cmd.index("-preset") + 4]  # remove preset+cq
        cmd += ["-crf", "21", "-preset", "slow"]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(result.stderr[:2000])
            raise RuntimeError("FFmpeg failed while generating the loop video.")
    print(f"  Loop video : {output.name}  ({duration}s, loops seamlessly)")


# ---------------------------------------------------------------------------
# Step 4b: Ambient Glow loop — Pillow brightness oscillation, zero camera movement
# ---------------------------------------------------------------------------

def generate_ambient_loop(source: Path, output: Path, duration: int = 30) -> None:
    """
    Create a looping ambient video using a sinusoidal brightness oscillation.

    Technique:
      - Generate `duration * FPS` JPEG frames where each frame is the source
        image with brightness adjusted by  1.0 + A * sin(2π * t / P).
      - Encode the frame sequence to MP4 with NVENC.

    Properties:
      - ZERO camera movement — the frame content never shifts position.
      - Seamlessly loops: period P = 10 s divides evenly into any duration
        that is a multiple of 5 s (30 s, 60 s, etc.) so sin(0) = sin(end).
      - No AI, no external API, no credits required.
      - Typical runtime: < 30 seconds for a 30 s loop.
    """
    import math
    import shutil
    import tempfile
    from PIL import ImageEnhance

    FPS       = 6       # low framerate — brightness changes are imperceptible at higher fps
    PERIOD    = 10.0    # oscillation cycle in seconds
    AMPLITUDE = 0.025   # ±2.5 % brightness swing (very subtle)

    n_frames = duration * FPS

    img = Image.open(source).convert("RGB")
    img = smart_crop(img, BG_W, BG_H)

    tmp_dir = Path(tempfile.mkdtemp(prefix="ambient_frames_"))
    try:
        print(f"  Generating {n_frames} frames ({FPS} fps × {duration} s)...")
        for i in range(n_frames):
            t      = i / FPS
            factor = 1.0 + AMPLITUDE * math.sin(2 * math.pi * t / PERIOD)
            frame  = ImageEnhance.Brightness(img).enhance(factor)
            frame.save(str(tmp_dir / f"frame_{i:05d}.jpg"), quality=85)

        print("  Encoding ambient loop (NVENC)...")
        base_cmd = [
            "ffmpeg", "-y",
            "-framerate", str(FPS),
            "-i", str(tmp_dir / "frame_%05d.jpg"),
            "-t", str(duration),
        ]
        result = subprocess.run(
            base_cmd + ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21", str(output)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            result = subprocess.run(
                base_cmd + ["-c:v", "libx264", "-crf", "21", "-preset", "slow", str(output)],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                print(result.stderr[:2000])
                raise RuntimeError("FFmpeg failed while generating the ambient loop.")

        print(f"  Ambient loop: {output.name}  ({duration}s, zero camera movement)")

    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


# ---------------------------------------------------------------------------
# Step 4b: AI image-to-video animation — multi-model (Kling, Seedance, Hailuo)
# ---------------------------------------------------------------------------

# ── Per-model prompts ──────────────────────────────────────────────────────
#
# Key principle: each model needs a prompt written FOR THAT MODEL.
#
# Kling (no camera_fixed param): use cfg_scale=1.0 + long restrictive prompt + negative prompt.
# Seedance (camera_fixed=True): camera is locked by the API param — the prompt
#   should ONLY describe what to animate, not what NOT to do.  Long prohibition
#   lists confuse Seedance and cause it to invent extreme scene changes.
# Hailuo: intermediate — describe the scene, keep motion minimal.

# ── Kling prompt — Subject + Background + Movement formula ─────────────────
# Rules:
#  - Use literal rig metaphors ("locked-off frame", "fixed tripod perspective",
#    "zero lens drift") — avoid "cinematic" which triggers camera motion.
#  - Low-level atmospheric haze IS allowed with "linear wisp movement, zero
#    global wind". Racing sky clouds are not.
#  - Water motion must be magnitude-controlled: "barely perceptible, global motion 5%".
#  - cfg_scale=1.0 maximises adherence to this prompt (set in AI_VIDEO_MODELS).
KLING_MOTION_PROMPT = (
    # SUBJECT
    "Empty modern architectural interior — no people, no humans, no persons, no figures, no silhouettes. "
    "Architecture, furniture, and every object inside the room are completely anchored and motionless — "
    "the interior is a still photograph. "
    # CAMERA (rig metaphors — avoid vague words like 'cinematic')
    "Static shot, locked-off frame, zero camera movement, no lens drift, fixed tripod perspective. "
    "The camera is bolted to the floor — no panning, no zooming, no push-in, no tilting, no drift of any kind. "
    "Framing and focal length are identical in the first frame and the last frame. "
    # MOVEMENT — at most two barely-there sources, localized OUTSIDE the window
    "The only visible motion, at barely perceptible magnitude (global motion 5%): "
    "a faint slow swell on the distant water surface far outside the window, "
    "and a very light sway in exterior trees and brush. "
    "No waves crash. No splashing. Reflections stay almost completely still. "
    "The window glass is perfectly still and clear. "
    # REAL-TIME enforcement
    "THIS IS REAL-TIME FOOTAGE — NOT a time-lapse, NOT accelerated, NOT sped up. "
    "Exactly 10 real seconds. Time of day does NOT change. "
    "Lighting, color temperature, and atmospheric density are completely frozen. "
    "No sunrise, no sunset, no golden hour, no day-to-night transition, no new light sources. "
    "Ultra-realistic, calm, serene ambient scene."
)

# Kling negative prompt — deliberately verbose for time-lapse suppression.
# 'cinematic motion' is blocked — the word 'cinematic' alone triggers camera movement.
KLING_NEGATIVE_PROMPT = (
    # Camera motion — specific recommended block terms
    "camera movement, moving perspective, zoom, pan, tilt, camera shake, lens drift, "
    "zoom in, zoom out, push in, pull out, dolly, tracking shot, handheld, "
    "camera rotation, orbit, pedestal move, parallax, "
    "camera slide, camera sweep, camera arc, floating camera, "
    "unstable camera, wobbly camera, drifting camera, creeping zoom, breathing zoom, "
    "cinematic motion, cinematic camera, "
    # Time-lapse — many variants required to suppress Kling's default tendency
    "time-lapse, timelapse, time lapse, time lapses, time-lapses, "
    "accelerated, sped up, fast-forward, fast forward, speed up, "
    "time compression, temporal acceleration, time warp, compressed time, "
    "sunrise, sunset, golden hour, blue hour, dawn, dusk, twilight, "
    "day to night, night to day, day-to-night, night-to-day, sky transition, "
    "lighting change, color shift, exposure change, brightness change, "
    "fast clouds, cloud timelapse, moving clouds, racing clouds, sky movement, "
    # People and other unwanted content
    "people, humans, persons, figures, silhouettes, bodies, faces, hands, "
    "fast motion, speed ramp, motion blur trails, "
    "scene change, morphing, distortion, hallucination, random objects, "
    # Zoom variants + content the user has vetoed (2026-07: no zoom, minimal water)
    "ken burns, slow zoom, gradual zoom, scale change, focal length change, "
    "crashing waves, splashing, big waves, rough water, water on glass, rippling glass, "
    "sun rays, sunbeams, light rays, sunlight entering room, interior lighting change"
)

# ── Seedance v1 prompt — [Scene] + [Motion], + [Motion], [Camera] + [Motion]
# IMPORTANT: Seedance v1 does NOT respond to negative prompts — use positive
# constraints only. Describe only the moving part of each element; do not
# describe the static surrounding context (e.g. don't describe the pool tiles,
# only the water surface itself).
# Use adverbs ("extremely slowly", "gently", "barely perceptible") to control speed.
# camera_fixed=True API param locks camera; "fixed tripod perspective" reinforces it.
# End-frame trick: image is uploaded as both first AND last frame so the AI must
# return to the original state, producing a near-perfect natural loop.
SEEDANCE_PROMPT = (
    # [Scene]
    "Modern dark architectural interior, no people, no figures, no silhouettes. "
    # [Motion] — localized outside the window, with adverbs of degree.
    # (Unlocalized "water surface ripples" once put ripples ON the window glass;
    #  "morning mist" once summoned sunlight indoors — keep motion anchored and
    #  time-of-day words out.)
    "Far outside the window, the distant ocean surface swells extremely slowly — barely perceptible. "
    "Exterior trees and brush sway very gently. "
    "The window glass stays perfectly still and clear. "
    "Everything inside the room stays completely still. "
    # [Camera] + [Motion reinforcement]
    "Fixed tripod perspective, locked-off frame, zero camera movement. "
    # Style / lighting continuity
    "Lighting stays exactly as in the first frame — same brightness, same cool color temperature, "
    "no sunlight appears, no new light sources. "
    "Real-time footage, not accelerated, not a time-lapse."
)

# Hailuo: cinematic ambient description, keep it concise.
HAILUO_PROMPT = (
    "Empty architectural scene — no people, no humans, no figures, no silhouettes. "
    "Architecture, furniture, and everything inside the room are completely anchored and motionless. "
    "Static shot, locked-off frame, zero camera movement, no zooming, no push-in, "
    "no lens drift, fixed tripod perspective. "
    "The only visible motion, barely perceptible (global motion 5%): "
    "a faint slow swell on the distant water surface outside, "
    "and a very light sway in exterior trees and brush. "
    "No waves crash. The window glass stays perfectly still. "
    "Real-time footage — NOT a time-lapse, NOT accelerated. "
    "Lighting, color temperature, and atmospheric density frozen exactly as shown — no new light sources. "
    "No sunrise, sunset, golden hour, or day-to-night. Calm, serene ambient scene."
)

# ── Prompts written for one image ──────────────────────────────────────────
# The fixed prompts above name an ocean and trees, which most scenes do not
# have, and ask for "barely perceptible" motion: on a city or mountain view the
# model found nothing it was allowed to move, and every loop from 2026-10-14 to
# 10-30 played as a still image. When the caller knows what is in the picture
# (scene) and what in it should move (motion), the prompt says exactly that,
# with the same camera and lighting rules as the fixed prompts.

def scene_prompt(model: str, scene: str, motion: list) -> str:
    """The animation prompt for one image: its scene, its moving parts, and
    the locked camera and steady light every loop needs."""
    moving = " ".join(m.strip().rstrip(".") + "." for m in motion if m and m.strip())
    if model.startswith("kling"):
        return (f"{scene.strip().rstrip('.')}. No people, no figures. "
                "Static shot, locked-off frame, zero camera movement, fixed tripod perspective. "
                "The room, the furniture and every object inside stay completely still. "
                f"Clearly visible, continuous, natural motion in real time: {moving} "
                "Real-time footage, not a time-lapse. Time of day, lighting and colour do not change; "
                "no new light sources.")
    return (f"{scene.strip().rstrip('.')}, no people. {moving} "
            "Everything inside the room stays still. "
            "Fixed tripod perspective, locked-off frame, zero camera movement. "
            "Lighting stays as in the first frame, no new light sources. "
            "The sky and clouds stay still. "
            "Real-time footage at normal 1x speed, slow and calm, not a time-lapse.")


# ---------------------------------------------------------------------------
# Model registry — one entry per supported AI video model
# ---------------------------------------------------------------------------

AI_VIDEO_MODELS = {
    "kling_v16": {
        "label":    "Kling v1.6 Standard (~$0.25)",
        "endpoint": "fal-ai/kling-video/v1.6/standard/image-to-video",
        "duration": "10",           # string: "5" or "10"
        "prompt":   KLING_MOTION_PROMPT,
        "extra": {
            "negative_prompt": KLING_NEGATIVE_PROMPT,
            "aspect_ratio":    "16:9",
            # cfg_scale 1.0 = max prompt adherence → enforces "STATIC SHOT" instruction.
            # Kling image-to-video has no camera_fixed param; this is the strongest
            # lever available for suppressing camera drift and breathing zoom.
            "cfg_scale":       1.0,
        },
    },
    "kling_v21": {
        "label":    "Kling v2.1 Standard (~$0.28)",
        "endpoint": "fal-ai/kling-video/v2.1/standard/image-to-video",
        "duration": "10",
        "prompt":   KLING_MOTION_PROMPT,
        "extra": {
            "negative_prompt": KLING_NEGATIVE_PROMPT,
            "aspect_ratio":    "16:9",
            "cfg_scale":       1.0,
        },
    },
    "seedance_lite": {
        "label":    "Seedance v1 Lite (~$0.36, camera_fixed)",
        "endpoint": "fal-ai/bytedance/seedance/v1/lite/image-to-video",
        "duration": 10,             # integer: 2–10
        "prompt":   SEEDANCE_PROMPT,
        # Seedance v1 ignores negative_prompt — do NOT include it.
        # end_frame_loop=True → generate_animated_loop_ai sends end_image_url=image_url
        # so the AI must return to the first frame, creating a near-perfect natural loop.
        "end_frame_loop": True,
        "extra": {
            "camera_fixed": True,
        },
    },
    "seedance_pro": {
        "label":    "Seedance v1 Pro (~$1.24, camera_fixed, 1080p)",
        "endpoint": "fal-ai/bytedance/seedance/v1/pro/image-to-video",
        "duration": 10,
        "prompt":   SEEDANCE_PROMPT,
        # Seedance v1 ignores negative_prompt — do NOT include it.
        "end_frame_loop": True,
        "extra": {
            "camera_fixed": True,
            "resolution":   "1080p",
        },
    },
    "hailuo_pro": {
        "label":    "Hailuo-02 Pro (~$0.48)",
        "endpoint": "fal-ai/minimax/hailuo-02/pro/image-to-video",
        "duration": 6,              # integer: 6 or 10
        "prompt":   HAILUO_PROMPT,
        "extra": {},
    },
}


def generate_animated_loop_ai(
    source: Path,
    output: Path,
    model: str = "kling_v16",
    scene: str = "",
    motion: list | None = None,
) -> None:
    """
    Animate a still image using a fal.ai image-to-video model and bake in a
    crossfade dissolve so the clip loops seamlessly.

    With scene and motion (what the picture shows and what in it should move)
    the prompt is written for this image (scene_prompt); otherwise each model
    uses its own fixed prompt from AI_VIDEO_MODELS["prompt"].
    Supported models (``model`` key):
      kling_v16     — Kling v1.6 Standard  (~$0.25, 10 s)
      kling_v21     — Kling v2.1 Standard  (~$0.28, 10 s)
      seedance_lite — Seedance v1 Lite     (~$0.18,  5 s, camera_fixed)
      seedance_pro  — Seedance v1 Pro      (~$0.62,  5 s, camera_fixed)
      hailuo_pro    — Hailuo-02 Pro        (~$0.48,  6 s)

    Produces two files:
      <output>              — seamless loop clip (xfade dissolve at loop point)
      <output stem>_raw.mp4 — raw clip from fal.ai (kept for debugging)
    """
    import fal_client

    cfg = AI_VIDEO_MODELS.get(model)
    if cfg is None:
        raise ValueError(f"Unknown AI video model: {model!r}. "
                         f"Choose from: {list(AI_VIDEO_MODELS)}")

    os.environ["FAL_KEY"] = load_fal_key()

    # Use the per-model prompt — each model needs its own wording
    model_prompt = scene_prompt(model, scene, motion) if scene and motion else cfg["prompt"]
    if scene and motion:
        print(f"  Motion     : {'; '.join(motion)}")

    # Upload the source image to fal.ai storage so the model can read it
    print(f"  Uploading image to fal.ai for {cfg['label']}...")
    image_url = _fal_call(
        lambda: fal_client.upload_file(str(source)), "fal.ai image upload",
        timeout_sec=180,
    )

    arguments = {
        "image_url": image_url,
        "prompt":    model_prompt,
        "duration":  cfg["duration"],
    }
    arguments.update(cfg["extra"])

    # Start-to-End Frames trick: upload same image as last frame so the model
    # must return to the original state → near-perfect natural loop before crossfade.
    if cfg.get("end_frame_loop"):
        arguments["end_image_url"] = image_url
        print(f"  End-frame loop: first == last frame for seamless natural loop.")

    print(f"  Animating with {cfg['label']}...")
    try:
        result = _fal_call(
            lambda: fal_client.run(cfg["endpoint"], arguments=arguments),
            f"{cfg['label']} animation", timeout_sec=900, attempts=2,
        )
    except Exception as e:
        msg = str(e)
        if _is_billing_error(msg):
            raise RuntimeError(
                "fal.ai balance exhausted. Top up at: fal.ai/dashboard/billing"
            ) from e
        raise RuntimeError(f"{cfg['label']} animation failed: {msg}") from e

    # Extract video URL — fal.ai models return {"video": {"url": "..."}}
    video_info = result.get("video") or {}
    video_url  = video_info.get("url", "") if isinstance(video_info, dict) else ""
    if not video_url:
        raise RuntimeError(
            f"{cfg['label']} returned no video URL. Raw result: {result}"
        )

    # Download the raw clip
    raw_clip = output.with_name(output.stem + "_raw.mp4")
    urllib.request.urlretrieve(video_url, str(raw_clip))
    clip_duration = int(cfg["duration"])
    print(f"  Raw clip   : {raw_clip.name}  ({clip_duration}s, {model})")

    # Bake in the crossfade dissolve so the clip loops invisibly
    print(f"  Applying {CROSSFADE_DURATION}s crossfade dissolve at loop point...")
    _apply_crossfade_loop(raw_clip, output, clip_duration)
    print(f"  Loop file  : {output.name}  (seamless {clip_duration}s)")


# ---------------------------------------------------------------------------
# Beatoven music generation via fal.ai
# ---------------------------------------------------------------------------

BEATOVEN_NEGATIVE_PROMPT = (
    "vocals, singing, lyrics, speech, talking, "
    "fast tempo, upbeat, energetic, pop, rock, metal, jazz, "
    "drums, heavy percussion, distorted, harsh, abrupt"
)


def generate_music_beatoven(
    output_mp3: Path,
    prompt: str,
    duration: float = 30.0,
    seed: int | None = None,
) -> None:
    """
    Generate one ambient music track via Beatoven on fal.ai and save as MP3.

    Args:
        output_mp3: Destination .mp3 path.
        prompt:     Text description of the desired music style.
        duration:   Length in seconds (5–150). Default 30s (fast generation).
        seed:       Optional integer seed for reproducibility.
    """
    import fal_client
    import urllib.request
    import tempfile
    import subprocess

    os.environ["FAL_KEY"] = load_fal_key()

    arguments: dict = {
        "prompt":          prompt,
        "negative_prompt": BEATOVEN_NEGATIVE_PROMPT,
        "duration":        duration,
        "refinement":      100,
        "creativity":      16,
    }
    if seed is not None:
        arguments["seed"] = seed

    print(f"  Generating track via Beatoven ({duration}s, seed={seed})...")
    # _fal_call, not a `with ThreadPoolExecutor`: the with-block joins a hung
    # worker on exit, so its "hard timeout" never actually released the thread.
    result = _fal_call(
        lambda: fal_client.run("beatoven/music-generation", arguments=arguments),
        "Beatoven generation", timeout_sec=300, attempts=2,
    )

    audio_url = (result.get("audio") or {}).get("url", "")
    if not audio_url:
        raise RuntimeError(f"Beatoven returned no audio URL. Raw result: {result}")

    # Download WAV to a temp file, then convert to MP3 with FFmpeg
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_wav = Path(tmp.name)

    try:
        urllib.request.urlretrieve(audio_url, str(tmp_wav))
        output_mp3.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(tmp_wav),
             "-codec:a", "libmp3lame", "-q:a", "2",
             str(output_mp3)],
            check=True, capture_output=True,
        )
    finally:
        tmp_wav.unlink(missing_ok=True)

    print(f"  Saved: {output_mp3.name}")


def generate_music_stable_audio(
    output_mp3: Path,
    prompt: str,
    duration: float = 180.0,
    seed: int | None = None,
) -> None:
    """
    Generate one ambient music track via fal.ai Stable Audio and save as MP3.

    Args:
        output_mp3: Destination .mp3 path.
        prompt:     Text description of the desired music style.
        duration:   Length in seconds (max 190). Default 180s (3 min per track).
        seed:       Optional integer seed for reproducibility.
    """
    import fal_client
    import urllib.request
    import tempfile
    import subprocess

    os.environ["FAL_KEY"] = load_fal_key()

    # Stable Audio 2.5 — the original fal-ai/stable-audio endpoint now caps
    # seconds_total at 47, which is useless for 3-minute ambient tracks.
    arguments: dict = {
        "prompt":        prompt,
        "seconds_total": int(min(float(duration), 190.0)),
    }
    if seed is not None:
        arguments["seed"] = seed

    print(f"  Generating track via Stable Audio 2.5 ({duration}s, seed={seed})...")
    result = _fal_call(
        lambda: fal_client.run("fal-ai/stable-audio-25/text-to-audio", arguments=arguments),
        "Stable Audio generation", timeout_sec=360, attempts=2,
    )

    audio_url = ((result.get("audio") or result.get("audio_file") or {}).get("url", ""))
    if not audio_url:
        raise RuntimeError(f"Stable Audio returned no audio URL. Raw result: {result}")

    # Download to temp file, convert to MP3 with FFmpeg
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_wav = Path(tmp.name)

    try:
        urllib.request.urlretrieve(audio_url, str(tmp_wav))
        output_mp3.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(tmp_wav),
             "-codec:a", "libmp3lame", "-q:a", "2",
             str(output_mp3)],
            check=True, capture_output=True,
        )
    finally:
        tmp_wav.unlink(missing_ok=True)

    print(f"  Saved: {output_mp3.name}")


# ---------------------------------------------------------------------------
# Crossfade helper (used by both generate_animated_loop_ai and the legacy wrapper)
# ---------------------------------------------------------------------------

# Duration of the dissolve crossfade baked into each loop clip (seconds).
# 1.5s gives the xfade enough time to hide any remaining motion discontinuity
# at the loop point without looking like an obvious fade.
CROSSFADE_DURATION = 1.5


def _clip_seconds(clip: Path, fallback: float) -> float:
    """Real length of a clip (models return 10.04 s, 5.04 s and so on)."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(clip)],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        seconds = float(out)
        return seconds if seconds > 0 else float(fallback)
    except Exception:
        return float(fallback)


def _apply_crossfade_loop(raw_clip: Path, output: Path, clip_duration: int, crf: int = 21) -> None:
    """
    Crossfade the end of the clip back into its own beginning so it loops
    invisibly.

    The dissolve ends on the raw clip's frame at CROSSFADE_DURATION, so the
    loop has to START there too: the output is the raw clip from
    CROSSFADE_DURATION to its end, with the last CROSSFADE_DURATION seconds
    dissolving into the raw clip's opening. Its last frame then leads straight
    into its first. (Starting the output at 0 instead, as this did before
    2026-10-01, jumped back CROSSFADE_DURATION seconds on every repeat.)
    The output is CROSSFADE_DURATION shorter than the raw clip.
    """
    seconds = _clip_seconds(raw_clip, clip_duration)
    xf      = min(CROSSFADE_DURATION, seconds / 4)
    offset  = seconds - xf
    vf = (
        f"[0:v][1:v]xfade=transition=fade:duration={xf:.3f}:offset={offset:.3f},"
        f"trim=start={xf:.3f},setpts=PTS-STARTPTS[v]"
    )
    base = [
        "ffmpeg", "-y",
        "-i", str(raw_clip), "-i", str(raw_clip),
        "-filter_complex", vf,
        "-map", "[v]",
        "-t", f"{offset:.3f}",
    ]
    result = subprocess.run(
        base + ["-pix_fmt", "yuv420p", "-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf), str(output)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        result = subprocess.run(
            base + ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", str(crf), "-preset", "slow", str(output)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print(result.stderr[:2000])
            raise RuntimeError("FFmpeg failed while applying the crossfade dissolve.")


def _make_loop30(loop_clip: Path, output: Path) -> None:
    """
    Concatenate 3 copies of the seamless loop clip into a 30-second file.
    Each copy already ends with a crossfade into its own beginning, so the
    joins at the 10s and 20s marks are seamless.
    """
    base = [
        "ffmpeg", "-y",
        "-i", str(loop_clip), "-i", str(loop_clip), "-i", str(loop_clip),
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1[v]",
        "-map", "[v]",
    ]
    result = subprocess.run(
        base + ["-pix_fmt", "yuv420p", "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21", str(output)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        result = subprocess.run(
            base + ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "21", "-preset", "slow", str(output)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print(result.stderr[:2000])
            raise RuntimeError("FFmpeg failed while building the 30-second loop.")


def generate_animated_loop(
    source: Path,
    output: Path,
    motion_prompt: str = KLING_MOTION_PROMPT,
    duration: str = "10",         # "5" or "10" seconds (Kling supports both)
) -> None:
    """
    Animate a still image using Kling v1.6 via fal.ai.
    Only exterior elements (waves, clouds, pool) move; interior stays static.

    Produces two files:
      <output>              -- seamless loop clip (xfade dissolve at loop point)
      <output stem>30.mp4   -- 30-second version (3 x loop, seamless joins)
    """
    import fal_client

    os.environ["FAL_KEY"] = load_fal_key()

    # Upload the source image to fal.ai's storage so Kling can read it
    print("  Uploading image to fal.ai...")
    image_url = _fal_call(
        lambda: fal_client.upload_file(str(source)), "fal.ai image upload",
        timeout_sec=180,
    )

    print(f"  Animating with Kling v1.6 ({duration}s)...")
    try:
        result = _fal_call(
            lambda: fal_client.run(
                "fal-ai/kling-video/v1.6/standard/image-to-video",
                arguments={
                    "image_url":       image_url,
                    "prompt":          motion_prompt,
                    "negative_prompt": KLING_NEGATIVE_PROMPT,
                    "duration":        duration,      # "5" or "10"
                    "aspect_ratio":    "16:9",
                },
            ),
            "Kling animation", timeout_sec=900, attempts=2,
        )
    except Exception as e:
        msg = str(e)
        if _is_billing_error(msg):
            raise RuntimeError(
                "fal.ai balance exhausted — top up at fal.ai/dashboard/billing"
            ) from e
        raise RuntimeError(f"Kling animation failed: {msg}") from e

    video_url = (result.get("video") or {}).get("url", "")
    if not video_url:
        print(result)
        raise RuntimeError("Kling returned no video.")

    # Download the raw Kling clip
    raw_clip = output.with_name(output.stem + "_raw.mp4")
    urllib.request.urlretrieve(video_url, str(raw_clip))
    print(f"  Raw clip   : {raw_clip.name}  ({duration}s, Kling v1.6)")

    # Bake in the crossfade dissolve so the clip loops invisibly
    print(f"  Applying {CROSSFADE_DURATION}s crossfade dissolve at loop point...")
    _apply_crossfade_loop(raw_clip, output, int(duration))
    print(f"  Loop file  : {output.name}  (seamless {duration}s)")

    # Build the 30-second version: 3 x seamless loop
    loop30 = output.with_name(output.stem + "30.mp4")
    print("  Building 30s version (3 x loop)...")
    _make_loop30(output, loop30)
    print(f"  Loop 30s   : {loop30.name}  (seamless 30s)")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Generate AI image + YouTube thumbnail + 1920x1080 background."
    )

    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--prompt",
        help="Scene description for fal.ai FLUX Pro  e.g. 'cozy rainy cabin'",
    )
    src.add_argument(
        "--image",
        help="Path to an existing image to use instead of generating one",
    )

    parser.add_argument(
        "--title",      required=True,
        help="Thumbnail title — 1-2 words, Title Case  e.g. 'Deep Focus'",
    )
    parser.add_argument(
        "--output-dir", default=str(DEFAULT_OUT_DIR),
        help=f"Output folder  (default: {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--animate",         action="store_true",
        help="Use an AI model to animate the image (moving waves/clouds)",
    )
    parser.add_argument(
        "--animate-duration", choices=["5", "10"], default="10",
        help="Kling clip length in seconds when using --animate (default: 10)",
    )
    parser.add_argument(
        "--loop-duration", type=int, default=30,
        help="Ken Burns loop length in seconds when NOT using --animate (default: 30)",
    )
    parser.add_argument(
        "--no-loop",         action="store_true",
        help="Skip loop video generation entirely",
    )
    parser.add_argument(
        "--thumbnail-only",  action="store_true",
        help="Generate thumbnail only (skip background + loop)",
    )
    parser.add_argument(
        "--background-only", action="store_true",
        help="Generate background frame only (skip thumbnail + loop)",
    )
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = safe_slug(args.title)

    print(f"Generating assets for: {args.title!r}")

    # ── Resolve source image ─────────────────────────────────────────────────
    if args.prompt:
        raw_path = out_dir / f"{slug}_raw.jpg"
        generate_ai_image(args.prompt, raw_path)
        source = raw_path
    else:
        source = Path(args.image)
        if not source.exists():
            print(f"ERROR: image not found: {source}")
            sys.exit(1)

    # ── Produce assets ───────────────────────────────────────────────────────
    only_mode = args.thumbnail_only or args.background_only

    if not args.thumbnail_only:
        generate_background(source, out_dir / f"{slug}_background.png")

    if not args.background_only:
        generate_thumbnail(
            source = source,
            title  = args.title,
            output = out_dir / f"{slug}_thumbnail.jpg",
        )

    if not only_mode and not args.no_loop:
        bg_png = out_dir / f"{slug}_background.png"
        loop_out = out_dir / f"{slug}_loop.mp4"
        if args.animate:
            generate_animated_loop(
                source         = bg_png,
                output         = loop_out,
                duration       = args.animate_duration,
            )
        else:
            generate_loop_video(
                source   = bg_png,
                output   = loop_out,
                duration = args.loop_duration,
            )

    print("Done.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)
