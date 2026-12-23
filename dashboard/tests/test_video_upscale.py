"""Sharpening the approved loop: same loop, 1080p, and never in a video's way.
Run: python tests/test_video_upscale.py   (a stand-in upscaler; nothing real is touched)"""
import os, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-upscale-"))
import state, tasks, autopilot as ap, video_upscale as vu, generate_assets as ga, tiktok_cuts as tc
state._PROJECTS_FILE = tmp / "projects.json"
os.environ["AMBIHUB_UPSCALER"] = str(tmp / "tool")
passed = 0
def check(label, cond, info=""):
    global passed
    print(("ok    " if cond else "FAIL  ") + label, "" if cond else info)
    if not cond: sys.exit(1)
    passed += 1

def tool(body):
    (tmp / "tool").mkdir(exist_ok=True)
    f = tmp / "tool" / "realesrgan-ncnn-vulkan"
    f.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp}/tool/fake.py" "$@"\n')
    (tmp / "tool" / "fake.py").write_text("import sys, glob, os\nfrom PIL import Image\na = sys.argv\n"
                 "src, out = a[a.index('-i') + 1], a[a.index('-o') + 1]\nfiles = sorted(glob.glob(src + '/*.png'))\n" + body)
    f.chmod(0o755)
GOOD = "for f in files:\n    im = Image.open(f).convert('RGB'); im.resize((im.width * 2, im.height * 2)).save(out + '/' + os.path.basename(f)[:-4] + '.jpg')\n"

raw, loop = tmp / "v_loop_a_raw.mp4", tmp / "v_loop_a.mp4"
subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=416x234:rate=24:duration=6",
                "-pix_fmt", "yuv420p", str(raw)], check=True)
ga._apply_crossfade_loop(raw, loop, 6)
out = tmp / "v_loop_hd.mp4"
def refused(why, **k):
    try: vu.upscale_loop(raw, loop, out, log=lambda m: None, **k)
    except vu.UpscaleError as e: return why in str(e) and not out.exists() and not list(tmp.glob("upscale_*"))
    return False

check("without the tool it says so", not vu.available() and refused("not installed"))
tool("for f in files[:-3]:\n    Image.open(f).convert('RGB').save(out + '/' + os.path.basename(f)[:-4] + '.jpg')\n")
check("missing frames are caught", refused("frames came back"))
tool("for f in files:\n    Image.new('RGB', (832, 468)).save(out + '/' + os.path.basename(f)[:-4] + '.jpg')\n")
check("a black result is caught", refused("does not look like"))
tool("sys.exit(3)\n"); check("a crash is caught", refused("failed"))
tool("import time; time.sleep(9)\n"); real = vu.TIME_LIMIT; vu.TIME_LIMIT = 1
check("a hung tool is stopped", refused("took longer")); vu.TIME_LIMIT = real
tool(GOOD); vu.upscale_loop(raw, loop, out, log=lambda m: None)
check("the sharp loop is 1080p, same rate and length", vu._probe(out)[:3] == (1920, 1080, "24/1")
      and abs(vu._probe(out)[3] - vu._probe(loop)[3]) <= 1, vu._probe(out))

cfg = {"upscale_loop_from": "2027-01-08"}
def proj(date="2027-01-08", **files): return {"scheduled_date": date, "files": dict({"loop": str(loop)}, **files)}
check("on from its start date", ap._upscale_wanted(cfg, proj()) and ap._upscale_wanted(cfg, proj("2027-01-11")))
check("off before it, and off without the setting", not ap._upscale_wanted(cfg, proj("2027-01-06")) and not ap._upscale_wanted({}, proj()))
check("not once the video is built", not ap._upscale_wanted(cfg, proj(final_video="x.mp4")))
check("not twice for one loop", not ap._upscale_wanted(cfg, proj(loop=str(out), loop_hd=str(out))))
check("again when the loop was remade", ap._upscale_wanted(cfg, proj(loop_hd=str(out))))

p = state.create_project(); pid = p["id"]
state.update_project(pid, channel_id="c", files={"loop": str(loop), "loop30": str(loop), "loop_a": str(loop)})
tool("sys.exit(3)\n"); tasks._run_loop_upscale(pid); p = state.get_project(pid)
check("when it fails the video keeps its normal loop, with a warning",
      p["files"]["loop"] == str(loop) and p["status"] != "error" and p["quality"]["loop_hd"] is False and p["quality"]["warnings"])
tool(GOOD); tasks._run_loop_upscale(pid); p = state.get_project(pid)
check("when it works the render uses the sharp loop", p["files"]["loop"] == p["files"]["loop_hd"] and Path(p["files"]["loop"]).exists()
      and p["files"]["loop_a"] == str(loop) and p["quality"]["loop_hd"] is True and not p["quality"]["warnings"])
tc._resolve = lambda f: Path(f) if f else None
check("vertical cuts do not count the sharp copy as another scene", len(tc.loop_pool("c")) == 1, tc.loop_pool("c"))
import branding
check("the log names no supplier", not any("esrgan" in l.lower() for l in p["task"]["log"]), p["task"]["log"])
print(f"\n{passed} checks passed")
