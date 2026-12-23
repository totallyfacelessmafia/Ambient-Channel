"""The image prompt follows each channel's own notes, never the old shared profile.
Run: python tests/test_image_prompt.py   (no network, nothing paid)"""
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-imgprompt-"))
import state, channels as ch, tasks, image_library as il, channel_profile as cp
import generate_assets as ga
state._PROJECTS_FILE = tmp / "projects.json"
ch._CHANNELS_FILE = tmp / "channels.json"
il.add_batch = lambda *a, **k: None
il.set_generating = lambda *a, **k: None
cp.load = lambda: {"completed": True, "scene_notes": "OLD SHARED PROFILE rain-slicked windows"}
prompts = []
def fake_images(prompt, out, slug, count=4, style=""):
    prompts.append(prompt); return [tmp / "a.jpg"]
ga.generate_ai_images = fake_images

passed = 0
def check(label, cond, info=""):
    global passed
    print(("ok    " if cond else "FAIL  ") + label, "" if cond else info)
    if not cond: sys.exit(1)
    passed += 1

def channel(name, notes):
    c = ch.create_channel(name + "@x.test")
    c.update(channel_name=name, completed=True, scene_notes=notes); ch.save_channel(c["id"], c)
    return c["id"]
villa, cabin = channel("Villa", "cliffside villa, clear glass"), channel("Cabin", "cozy cabin by a lake")

def step1(cid, **gen):
    p = state.create_project(); state.update_project(p["id"], channel_id=cid, **({"generation": gen} if gen else {}))
    tasks._run_step1(p["id"]); return prompts[-1]
check("a video uses its channel's notes", "cliffside villa, clear glass" in step1(villa))
check("another channel gets its own look", "cozy cabin" in step1(cabin) and "villa" not in prompts[-1])
check("the old shared profile is never used", not any("OLD SHARED" in p for p in prompts))
c = ch.get_channel(villa); c["scene_notes"] = "villa with a pool"; ch.save_channel(villa, c)
check("an edit in Channel Setup reaches the next image", "villa with a pool" in step1(villa))
check("a prompt typed by hand still wins", step1(villa, prompt="my own scene", use_channel_style=True) == "my own scene")
tasks._run_library_generate(cabin, "", 4)
check("the Image Library uses the channel's notes too", "cozy cabin" in prompts[-1] and "OLD SHARED" not in prompts[-1])
print(f"\n{passed} checks passed")
