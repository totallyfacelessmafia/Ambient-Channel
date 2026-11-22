"""Run: .venv/bin/python dashboard/tests/test_loop_check.py

The loop check against clips with a known answer. Every clip is synthesized
here with Pillow and ffmpeg (a detailed still, a small moving object standing
in for water, then one deliberate fault per clip), so the expected verdict is
known by construction and nothing depends on the channel's own media."""
import random, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repo root
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-loopcheck-"))
print("sandbox:", tmp)

from PIL import Image, ImageDraw
import loop_check as lc
import generate_assets as ga

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

W, H, FPS, SEC = 1280, 720, 24, 10

# A still with plenty of fixed corners, like an interior: dark ground, many
# rectangles and lines. Larger than the frame so pan and tilt have room.
rnd = random.Random(7)
still = Image.new("RGB", (W + 80, H + 80), (22, 28, 44))
d = ImageDraw.Draw(still)
for _ in range(160):
    x, y = rnd.randrange(0, W + 40), rnd.randrange(0, H + 40)
    w, h = rnd.randrange(20, 160), rnd.randrange(20, 120)
    c = tuple(rnd.randrange(40, 200) for _ in range(3))
    d.rectangle([x, y, x + w, y + h], outline=c, width=2, fill=None if rnd.random() < 0.6 else c)
for _ in range(60):
    d.line([rnd.randrange(0, W + 80), rnd.randrange(0, H + 80),
            rnd.randrange(0, W + 80), rnd.randrange(0, H + 80)],
           fill=tuple(rnd.randrange(60, 220) for _ in range(3)), width=2)
still_png = tmp / "still.png"; still.save(still_png)

def render(name, view, extra=""):
    """view: filter chain turning the oversized still into a WxH picture.
    A white box drifts across one corner in every clip: local motion that a
    camera fit must ignore and that makes a time jump at the seam visible."""
    out = tmp / name
    graph = (f"[0:v]{view}[bg];color=c=white:s=70x70:r={FPS}[box];"
             f"[bg][box]overlay=x='120+40*t':y={H - 140}:shortest=1{extra}[v]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS),
                    "-i", str(still_png), "-filter_complex", graph, "-map", "[v]",
                    "-t", str(SEC), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18", str(out)],
                   check=True)
    return out

locked  = render("locked.mp4",  f"crop={W}:{H}:40:40")
zoom    = render("zoom.mp4",    f"crop={W}:{H}:40:40,scale=w='{W}*(1+0.03*t/{SEC})':h=-2:eval=frame,crop={W}:{H}")
pan     = render("pan.mp4",     f"crop={W}:{H}:x='40+2*t':y=40")
tilt    = render("tilt.mp4",    f"crop={W}:{H}:x=40:y='40+1.2*t'")
bright  = render("bright.mp4",  f"crop={W}:{H}:40:40", extra=f",eq=brightness='0.14*t/{SEC}':eval=frame")
flat    = tmp / "flat.mp4"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x202838:s={W}x{H}:r={FPS}",
                "-t", str(SEC), "-pix_fmt", "yuv420p", "-c:v", "libx264", str(flat)], check=True)

# The camera clips have one small moving box, subtle scene motion (section F);
# sections A and D judge the camera and the seam.
CAMERA_ONLY = {"motion_min_pct": 0}

# A. locked camera with local motion passes
rep = lc.check_loop(locked, limits=CAMERA_ONLY)
check("locked camera passes", rep["ok"], rep["reasons"])
check("locked camera measures near zero", abs(rep["camera"]["zoom_pct"]) < 0.1
      and abs(rep["camera"]["shift_x_pct"]) < 0.1 and abs(rep["camera"]["shift_y_pct"]) < 0.1, rep["camera"])
check("summary of a pass names the camera", "camera still" in lc.summary(rep), lc.summary(rep))

# B. each fault is caught and named
rep = lc.check_loop(zoom)
check("3% push-in fails", not rep["ok"])
check("push-in is reported as zooming in", any("zooms in" in r for r in rep["reasons"]), rep["reasons"])
check("push-in size is measured (body is about 2.1% of the 3%)", 1.5 < rep["camera"]["zoom_pct"] < 2.7, rep["camera"]["zoom_pct"])

rep = lc.check_loop(pan)
check("sideways pan fails", not rep["ok"])
check("pan is reported as sliding left (camera moved right)", any("slides left" in r for r in rep["reasons"]), rep["reasons"])
check("pan is not mistaken for a zoom", abs(rep["camera"]["zoom_pct"]) < lc.LIMITS["zoom_pct"], rep["camera"]["zoom_pct"])

rep = lc.check_loop(tilt)
check("tilt fails", not rep["ok"])
check("tilt is reported as sliding up (camera moved down)", any("slides up" in r for r in rep["reasons"]), rep["reasons"])

rep = lc.check_loop(bright)
check("brightness ramp fails", not rep["ok"])
check("brightness ramp is reported", any("Brightness changes" in r or "brighter or darker" in r for r in rep["reasons"]), rep["reasons"])
check("brightness ramp is not reported as camera movement",
      not any("zooms" in r or "slides" in r or "rotates" in r for r in rep["reasons"]), rep["reasons"])

# C. a picture with nothing to follow is not vouched for
rep = lc.check_loop(flat)
check("featureless clip is not passed", not rep["ok"] and "Could not confirm" in rep["reasons"][0], rep["reasons"])

# D. the loop point: the app's bake is clean, the pre-fix bake is caught
baked = tmp / "locked_loop.mp4"
ga._apply_crossfade_loop(locked, baked, SEC)
seam = lc.measure_seam(baked)
check("baked loop is one crossfade shorter than the raw clip",
      abs(seam["frames"] / FPS - (SEC - ga.CROSSFADE_DURATION)) < 0.15, seam)
rep = lc.check_loop(locked, baked, crossfade_sec=ga.CROSSFADE_DURATION, limits=CAMERA_ONLY)
check("baked loop passes with a clean loop point", rep["ok"] and rep["seam"]["seam_ratio"] <= lc.LIMITS["seam_ratio"], rep)

old = tmp / "locked_loop_oldbake.mp4"   # how loops were built before 2026-10-01: starts at 0, ends at 1.5 s
off = SEC - ga.CROSSFADE_DURATION
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(locked), "-i", str(locked), "-filter_complex",
                f"[0:v][1:v]xfade=transition=fade:duration={ga.CROSSFADE_DURATION}:offset={off:.3f}[v]",
                "-map", "[v]", "-t", str(SEC), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18", str(old)],
               check=True)
rep = lc.check_loop(locked, old, crossfade_sec=ga.CROSSFADE_DURATION, limits=CAMERA_ONLY)
check("a loop that jumps back at the restart fails", not rep["ok"])
check("the jump is reported as a visible jump", any("Visible jump" in r for r in rep["reasons"]), rep["reasons"])

# F. a frozen clip plays as a still image; subtle motion like Lock In's passes
# (2026-11-21: the floor went back from 0.5% to 0.05%. Lock In's original loop
# measures 0.08%, Oct 30's frozen one 0.02%.)
frozen = tmp / "frozen.mp4"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(still_png),
                "-vf", f"crop={W}:{H}:40:40", "-t", str(SEC), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18",
                str(frozen)], check=True)
rep = lc.check_loop(frozen)
check("a frozen clip fails as a still", not rep["ok"]
      and any("Almost nothing moves" in r for r in rep["reasons"]), rep["reasons"])
check("its motion is measured near zero", rep["motion_pct"] < lc.LIMITS["motion_min_pct"], rep["motion_pct"])
rep = lc.check_loop(locked)
check("a small, subtle movement (Lock In level) is not called a still",
      not any("Almost nothing moves" in r for r in rep["reasons"]), (rep["motion_pct"], rep["reasons"]))

from PIL import ImageFilter   # water: a soft textured band along the bottom that keeps moving
water = Image.effect_noise((W + 400, 120), 90).filter(ImageFilter.GaussianBlur(2)).convert("RGB")
water_png = tmp / "water.png"; water.save(water_png)
def water_clip(name, band):
    out = tmp / name
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(still_png),
                    "-loop", "1", "-framerate", str(FPS), "-i", str(water_png), "-filter_complex",
                    f"[0:v]crop={W}:{H}:40:40[bg];[1:v]crop={W}:{band}:x='30*t':y=0[w];"
                    f"[bg][w]overlay=0:{H - band}:shortest=1[v]",
                    "-map", "[v]", "-t", str(SEC), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18", str(out)],
                   check=True)
    return out
rep = lc.check_loop(water_clip("wavy.mp4", 50))
check("a locked clip with calm moving water passes", rep["ok"], (rep["reasons"], rep["motion_pct"]))
check("its motion is measured above the floor", rep["motion_pct"] >= lc.LIMITS["motion_min_pct"], rep["motion_pct"])
check("summary of a pass names the motion", "scene moving" in lc.summary(rep), lc.summary(rep))
fast = lc.check_loop(water_clip("fast.mp4", 120))
check("a clip where too much moves fails as a time-lapse (owner, Nov 3: 3.2% read as one)",
      not fast["ok"] and any("time-lapse" in r for r in fast["reasons"]), (fast["reasons"], fast["motion_pct"]))

check("calm moving water is not mistaken for the scenery changing",
      rep["drift_pct"] <= lc.LIMITS["drift_pct"], rep["drift_pct"])
check("summary of a pass names the scenery", "scenery steady" in lc.summary(rep), lc.summary(rep))

# G. scenery that changes shape fails even with the camera locked
# (2026-11-21: a Seedance loop passed every check above while its cliff grew
# trees and its rocks reshaped mid-clip, then returned for the loop point.)
# The upper right of the picture dissolves into different shapes and back,
# with water moving along the bottom as before.
morph = still.copy(); md = ImageDraw.Draw(morph)
mr = random.Random(11)
for _ in range(40):
    x, y = mr.randrange(W // 2, W + 40), mr.randrange(0, H // 2)
    md.rectangle([x, y, x + mr.randrange(30, 180), y + mr.randrange(30, 140)],
                 fill=tuple(mr.randrange(60, 230) for _ in range(3)))
morph_png = tmp / "morph.png"; morph.save(morph_png)
def morph_clip(name):
    out = tmp / name
    k = f"(1-abs(T/{SEC / 2}-1))"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                    "-loop", "1", "-framerate", str(FPS), "-i", str(still_png),
                    "-loop", "1", "-framerate", str(FPS), "-i", str(morph_png),
                    "-loop", "1", "-framerate", str(FPS), "-i", str(water_png), "-filter_complex",
                    f"[0:v]crop={W}:{H}:40:40,format=gbrp[a];[1:v]crop={W}:{H}:40:40,format=gbrp[b];"
                    f"[a][b]blend=all_expr='A+(B-A)*{k}',format=yuv420p[bg];"
                    f"[2:v]crop={W}:50:x='30*t':y=0[w];[bg][w]overlay=0:{H - 50}[v]",
                    "-map", "[v]", "-t", str(SEC), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18", str(out)],
                   check=True)
    return out
rep = lc.check_loop(morph_clip("morph.mp4"))
check("a clip whose scenery reshapes mid-clip fails",
      not rep["ok"] and any("scenery changes shape" in r for r in rep["reasons"]),
      (rep["reasons"], rep["drift_pct"]))
check("the reshaping is not mistaken for a camera move",
      not any("The picture" in r for r in rep["reasons"]), rep["reasons"])

# E. unreadable input is an error, not a verdict
(tmp / "junk.mp4").write_bytes(b"not a video")
try:
    lc.check_loop(tmp / "junk.mp4"); raised = False
except lc.LoopCheckError:
    raised = True
check("unreadable clip raises LoopCheckError", raised)

print(f"\n{passed} checks passed")
