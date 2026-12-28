"""Run: .venv/bin/python dashboard/tests/test_channel_manager.py

The channel manager: nothing reaches YouTube until it has looked. The image
check fixes black edges, dark images and repeated thumbnail text and swaps
an off-brief image; the upload check fixes the words. What it cannot fix is
held, the scheduler leaves it alone and the owner can release it.
Sandboxed: temp stores, Claude replaced by scripted verdicts, no YouTube,
no spend."""
import json, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-manager-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tasks, image_library as il
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
tasks.OUTPUT_DIR = tmp / "generated"; tasks.OUTPUT_DIR.mkdir()
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {"owner@x.test": {"plan": "owner"}}}))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
ga.upscale_image = lambda p: None
import youtube_upload as yu
yu.is_connected = lambda cid="": True
yu.upload_video = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no real upload in tests"))
import notifications
sent = []
notifications._deliver = lambda to, subject, html, text: sent.append(subject) or {"ok": True}
import thumb_text
import channel_manager as cm
import seo_research as sr_mod
import autopilot as ap

from PIL import Image, ImageDraw
def scene(name, level=150, bars=0, wall=0):
    """A 16:9 test scene: a mid-grey room, optional pure-black bars top and
    bottom, optional dark (not black) wall on the left."""
    im = Image.new("RGB", (1920, 1080), (level, level, level)); d = ImageDraw.Draw(im)
    d.rectangle((700, 600, 1220, 760), fill=(min(255, level + 60),) * 3)          # a desk
    if bars:
        d.rectangle((0, 0, 1919, bars - 1), fill=(0, 0, 0)); d.rectangle((0, 1080 - bars, 1919, 1079), fill=(0, 0, 0))
    if wall:
        d.rectangle((0, 0, wall - 1, 1079), fill=(10, 10, 12))
    f = tasks.OUTPUT_DIR / name; im.save(f, quality=95); return f

# ── A. measuring ─────────────────────────────────────────────────────────
check("black bars top and bottom are a letterbox", cm.letterboxed(scene("lb.jpg", bars=60)))
check("a dark wall on one side is not", not cm.letterboxed(scene("wall.jpg", wall=120)))
check("a clean image is not", not cm.letterboxed(scene("clean.jpg")))
f = scene("crop.jpg", bars=60)
check("cropping removes the bars", cm.crop_edges(f) and not cm.letterboxed(f))
check("and keeps the size", Image.open(f).size == (1920, 1080))
f = scene("dark.jpg", level=30)
before = cm.brightness(f); after = cm.lift(f, 65)
check("a dark image is lifted", after > before + 15, (before, after))
check("brightness reads 0 to 255", 140 < cm.brightness(scene("mid.jpg")) < 170)
L = ["Deep Work Music", "Music to Concentrate", "Focus Music for Deep Work"]
check("a title opens with its lead", cm.opening("Deep Work Music | Late Night | X (2 Hours)", L) == "deep work music")
check("the longer lead wins", cm.opening("Focus Music for Deep Work | X", L + ["Focus Music"]) == "focus music for deep work")
check("without a lead, the first segment", cm.opening("Ultimate Work Mode — Music for Focus", L) == "ultimate work mode")

# ── B. the image check ───────────────────────────────────────────────────
verdicts, motion_asks = [], []
def scripted(system, content, schema, label, log=print):
    v = verdicts.pop(0) if verdicts else {"ok": True}
    if isinstance(v, Exception):
        raise v
    if schema is cm.ImageVerdict:
        return cm.ImageVerdict(ok=v["ok"], desk_in_foreground=v.get("desk", True), matches_brief=v.get("brief", v["ok"]),
                               text_matches_image=v.get("text", True),
                               too_similar_to_recent=v.get("similar", False), problems=v.get("problems", [])), 0.05
    if schema is cm.MotionPlan:
        motion_asks.append(label)
        return cm.MotionPlan(scene="A desk by a window over a snowy city at dusk.",
                             motion=["Snow falls outside the window.", "City lights twinkle."]), 0.03
    return cm.UploadVerdict(ok=v["ok"], problems=v.get("problems", []), better_title=v.get("better_title"),
                            better_description=v.get("better_description")), 0.05
thumb_text._ask = scripted

def mk_channel(**extra):
    c = ch.create_channel("owner@x.test"); c.update(channel_name="Mgr Ch", completed=True,
        scene_notes="clear desk", color_notes="mid-tones", **extra); ch.save_channel(c["id"], c)
    for t in ("Zero Distractions", "Focus Zone", "Deep Work", "Flow State", "Night Shift", "Pure Focus"):
        thumb_text.set_phrase(c["id"], t, "approved")
    return c["id"]

def mk_video(cid, raw, text="Flow State", day="2026-10-30", **extra):
    p = state.create_project(); pid = p["id"]
    rawp = tasks.OUTPUT_DIR / f"{p['slug']}_raw.jpg"; rawp.write_bytes(Path(raw).read_bytes())
    bg = tasks.OUTPUT_DIR / f"{p['slug']}_background.png"
    state.update_project(pid, channel_id=cid, scheduled_date=day, title=text, step=2,
                         files={"raw_image": str(rawp), "background": str(bg)},
                         thumbnail_config={"text_position": "top"}, **extra)
    ga.generate_background(rawp, bg)
    tasks._run_step1_set_title(pid, text, "top")
    return pid

cid = mk_channel()
pid = mk_video(cid, scene("v1.jpg", level=45, bars=60))
v = cm.image_gate(pid, log=lambda m: None); p = state.get_project(pid)
check("a letterboxed, dark image is fixed and passes", v["ok"] and len(v["fixed"]) >= 2, v)
check("the bars are gone from the scene", not cm.letterboxed(p["files"]["raw_image"]))
check("the thumbnail now meets the brightness floor", cm.brightness(p["files"]["thumbnail"]) >= cm.MIN_BRIGHTNESS)
check("the original image is kept", Path(p["files"]["raw_image"]).with_name(Path(p["files"]["raw_image"]).stem + "_original.jpg").exists())
check("the verdict is kept on the project", p["manager"]["image"]["ok"] is True)
check("the review cost is in the ledger", any(e.get("stage") == "manager" for e in (p.get("ledger") or [])), p.get("ledger"))

# repeated thumbnail text is swapped; a planned repeat is left alone
pid_a = mk_video(cid, scene("v2.jpg"), text="Deep Work", day="2026-10-31")
pid_b = mk_video(cid, scene("v3.jpg"), text="Deep Work", day="2026-11-02")
v = cm.image_gate(pid_b, log=lambda m: None)
check("text used on a recent video is changed", v["ok"] and state.get_project(pid_b)["title"].lower() != "deep work", state.get_project(pid_b)["title"])
pid_c = mk_video(cid, scene("v4.jpg"), text="Deep Work", day="2026-11-04", plan={"thumb_text": "Deep Work"})
check("unless the plan asked for it", cm.image_gate(pid_c, log=lambda m: None)["ok"] and state.get_project(pid_c)["title"] == "Deep Work")
thumb_text.set_phrase(cid, "Night Shift", "rejected")
pid_d = mk_video(cid, scene("v5.jpg"), text="Night Shift", day="2026-11-06", plan={"thumb_text": "Night Shift"})
check("rejected text is changed even when planned", cm.image_gate(pid_d, log=lambda m: None)["ok"] and state.get_project(pid_d)["title"] != "Night Shift")

# an image Claude finds too close to recent ones is swapped for the next pool image
il.add_batch(cid, "pool", [scene("pool_1.jpg", level=120), scene("pool_2.jpg", level=130)])
pid_e = mk_video(cid, scene("v6.jpg"), text="Pure Focus", day="2026-11-09")
raw_before = Path(state.get_project(pid_e)["files"]["raw_image"]).read_bytes()
verdicts[:] = [{"ok": False, "similar": True, "problems": ["Same view as last week."]}, {"ok": True}]
v = cm.image_gate(pid_e, log=lambda m: None)
check("a look-alike image is swapped and passes", v["ok"] and "Same view as last week." in v["fixed"], v)
check("the scene really changed", Path(state.get_project(pid_e)["files"]["raw_image"]).read_bytes() != raw_before)
check("the pool image was spent", len(il.available(cid, tasks.OUTPUT_DIR)) == 1)

# a library image far too dark is set aside; a very dark scene is replaced, not brightened
il.add_batch(cid, "night", [scene("dark_pool.jpg", level=20), scene("bright_pool.jpg", level=140)])
pid_k = mk_video(cid, scene("v10.jpg", level=25), text="Deep Work", day="2026-11-10", plan={"thumb_text": "Deep Work"})
v = cm.image_gate(pid_k, log=lambda m: None); p = state.get_project(pid_k)
check("a very dark scene is replaced and passes", v["ok"] and any("far too dark" in f for f in v["fixed"]), v)
check("the dark library image was archived on the way", "dark_pool.jpg" in il.archived(cid), il.archived(cid))
check("the bright library image is the new scene", cm.brightness(p["files"]["raw_image"]) > 100)
check("it was not brightened in place", not Path(p["files"]["raw_image"]).with_name(Path(p["files"]["raw_image"]).stem + "_original.jpg").exists())

# thumbnail words must be true of the picture
pid_n = mk_video(cid, scene("v11.jpg"), text="Night Shift", day="2026-11-12")
verdicts[:] = [{"ok": False, "brief": True, "text": False, "problems": ["NIGHT SHIFT on a dusk picture."]}, {"ok": True}]
v = cm.image_gate(pid_n, log=lambda m: None)
check("words that do not fit the picture are changed", v["ok"] and state.get_project(pid_n)["title"] != "Night Shift", state.get_project(pid_n)["title"])
il.add_batch(cid, "more", [scene("pool_3.jpg", level=125)])
pid_o = mk_video(cid, scene("v12.jpg"), text="Late Night", day="2026-11-13", plan={"thumb_text": "Late Night"})
raw_before = Path(state.get_project(pid_o)["files"]["raw_image"]).read_bytes()
verdicts[:] = [{"ok": False, "brief": True, "text": False, "problems": ["LATE NIGHT on a dusk picture."]}, {"ok": True}]
v = cm.image_gate(pid_o, log=lambda m: None); p = state.get_project(pid_o)
check("planned words stay and the picture changes instead", v["ok"] and p["title"] == "Late Night"
      and Path(p["files"]["raw_image"]).read_bytes() != raw_before, (v, p["title"]))

# false words are replaced, whatever else is wrong (2027-01-25 was held on "Night Shift" over dusk pictures)
pid_q = mk_video(cid, scene("v13.jpg"), text="Late Shift", day="2026-11-17")
raw_before = Path(state.get_project(pid_q)["files"]["raw_image"]).read_bytes()
verdicts[:] = [{"ok": False, "brief": True, "desk": False, "text": False, "problems": ["LATE SHIFT on a dusk picture."]}, {"ok": True}]
v = cm.image_gate(pid_q, log=lambda m: None); q = state.get_project(pid_q)
check("a good picture is kept when only its words are false", v["ok"] and q["title"] != "Late Shift"
      and Path(q["files"]["raw_image"]).read_bytes() == raw_before, (v, q["title"]))
il.add_batch(cid, "words", [scene("pool_4.jpg", level=135)])
pid_r = mk_video(cid, scene("v14.jpg"), text="Late Shift", day="2026-11-18")
raw_before = Path(state.get_project(pid_r)["files"]["raw_image"]).read_bytes()
verdicts[:] = [{"ok": False, "similar": True, "text": False, "problems": ["Same view, and the words are false."]}, {"ok": True}]
v = cm.image_gate(pid_r, log=lambda m: None); r_ = state.get_project(pid_r)
check("a new picture gets new words when the old ones were false", v["ok"] and r_["title"] != "Late Shift"
      and Path(r_["files"]["raw_image"]).read_bytes() != raw_before, (v, r_["title"]))
seen_words = {thumb_text.pick(cid, r_["files"]["raw_image"], log=lambda m: None, avoid=["Pure Focus", "Zero Distractions"])["text"] for _ in range(3)}
check("words turned down for a video are not picked again", not seen_words & {"Pure Focus", "Zero Distractions"}, seen_words)

# the loop's motion is written for the image, once
plan1 = cm.motion_plan(pid_o, p["files"]["raw_image"], log=lambda m: None)
plan2 = cm.motion_plan(pid_o, p["files"]["raw_image"], log=lambda m: None)
check("the motion plan names what moves", plan1["motion"] == ["Snow falls outside the window.", "City lights twinkle."], plan1)
check("it is asked once per image", len(motion_asks) == 1 and plan2 == plan1, motion_asks)
check("the prompt says what moves and keeps the camera locked",
      "Snow falls outside the window." in ga.scene_prompt("seedance_lite", plan1["scene"], plan1["motion"])
      and "zero camera movement" in ga.scene_prompt("kling_v21", plan1["scene"], plan1["motion"]))

# what it cannot fix is held
pid_f = mk_video(cid, scene("v7.jpg"), text="Focus Zone", day="2026-11-11")
gen = []
tasks._run_step1 = lambda p_: gen.append(p_) or state.update_project(p_, candidate_images=[str(scene("gen_1.jpg", level=140))])
verdicts[:] = [{"ok": False, "problems": ["No desk."]}] * 8
v = cm.image_gate(pid_f, log=lambda m: None)
check("an image that keeps failing is not passed", not v["ok"] and v["issues"] == ["No desk."], v)
check("after trying the pool and one fresh batch, no more", len(gen) == 1, gen)
cm.hold(pid_f, "image", v); p = state.get_project(pid_f)
check("held: the scheduler's state says so", p["autopilot_state"] == "held" and p["status"] == "idle")
check("the owner is emailed", sent and sent[-1].startswith("On hold:"), sent)
check("the log says why", any("MANAGER HOLD" in l and "No desk." in l for l in p["task"]["log"]))

verdicts[:] = [RuntimeError("Channel manager (image): could not reach the Claude API.")] * 4
pid_g = mk_video(cid, scene("v8.jpg"), text="Zero Distractions", day="2026-11-13")
v = cm.image_gate(pid_g, log=lambda m: None)
check("without Claude the video is not waved through", not v["ok"] and "could not review" in v["issues"][0], v)

pid_m = state.create_project()["id"]; state.update_project(pid_m, channel_id=cid, title="Deep Work", scheduled_date="2026-11-14")
v = cm.image_gate(pid_m, log=lambda m: None)
check("a video with files missing is held, not crashed", not v["ok"] and any("could not" in i for i in v["issues"]), v)
verdicts.clear()
c = ch.get_channel(cid); c["manager"] = {"enabled": False}; ch.save_channel(cid, c)
pid_h = mk_video(cid, scene("v9.jpg", level=20, bars=60), text="Flow State", day="2026-11-16")
check("a channel with the manager off is not checked", cm.image_gate(pid_h, log=lambda m: None).get("skipped") == "off")
c["manager"] = {"enabled": True}; ch.save_channel(cid, c)

# ── C. the upload check ──────────────────────────────────────────────────
verdicts.clear()
LEADS = "Deep Work Music; Music to Concentrate; Focus Music for Deep Work"
cid2 = mk_channel(title_lead=LEADS, title_no_year=True)
prev = mk_video(cid2, scene("u0.jpg"), text="Deep Work", day="2026-10-28")
state.update_project(prev, seo={"title": "Deep Work Music | Lock In | Desk Session (2 Hours)"})
pid_u = mk_video(cid2, scene("u1.jpg"), text="Flow State", day="2026-10-30", song_config={"target_minutes": 120})
state.update_project(pid_u, seo={"title": "Deep Work Music | Late Night | Rainy Desk (2 Hours)",
                                 "description": "Slow ambient — nothing sudden. Rendered with fal."})
v = cm.upload_gate(pid_u, log=lambda m: None); seo = state.get_project(pid_u)["seo"]
check("the upload check fixes the words and passes", v["ok"], v)
check("no em dash is left", "—" not in seo["title"] + seo["description"], seo)
check("no supplier is named", "fal" not in seo["description"], seo["description"])
check("the title no longer opens like the last video", seo["title"].startswith("Music to Concentrate | Late Night"), seo["title"])

pid_v = mk_video(cid2, scene("u2.jpg"), text="Focus Zone", day="2026-11-02", song_config={"target_minutes": 120})
state.update_project(pid_v, seo={"title": "Focus Music for Deep Work | Focus Zone | Desk (2 Hours)", "description": "Clean."})
verdicts[:] = [{"ok": False, "problems": ["The title is vague."], "better_title": "Focus Music for Deep Work | Focus Zone | Snowy Mountain Desk (2 Hours)"}, {"ok": True}]
v = cm.upload_gate(pid_v, log=lambda m: None)
check("Claude's better title is used", v["ok"] and state.get_project(pid_v)["seo"]["title"].endswith("Snowy Mountain Desk (2 Hours)"), state.get_project(pid_v)["seo"])
cl = ch.get_channel(cid2); cl["title_pattern"] = "{lead} | {scene} | {description} ({length})"; ch.save_channel(cid2, cl)
pid_x = mk_video(cid2, scene("u4.jpg"), text="Night Shift", day="2026-11-03", song_config={"target_minutes": 120})
state.update_project(pid_x, seo={"title": "Deep Focus Music | Night Shift | Desk (2 Hours)", "description": "Clean."})
want = sr_mod.title_rules(ch.get_channel(cid2), state.get_project(pid_x))["lead"]
verdicts[:] = [{"ok": False, "problems": ["Vague."], "better_title": "Deep Work Music | Night Shift | City Rain Desk (2 Hours)"}, {"ok": True}]
cm.upload_gate(pid_x, log=lambda m: None); t = state.get_project(pid_x)["seo"]["title"]
check("a suggested title gets this video's lead in the lead slot, once", t == f"{want} | Night Shift | City Rain Desk (2 Hours)", (want, t))
cl["title_pattern"] = ""; ch.save_channel(cid2, cl)
lead_before = cl.get("title_lead", ""); cl["title_lead"] = "Deep Focus Music; Music to Concentrate"; ch.save_channel(cid2, cl)
pid_d = mk_video(cid2, scene("u6.jpg"), text="Deep Focus", day="2026-11-06", song_config={"target_minutes": 120})
state.update_project(pid_d, seo={"title": "Deep Focus Music | Deep Focus | Cliff Office (2 Hours)", "description": "Clean."})
verdicts[:] = [{"ok": True}] * 3
v = cm.upload_gate(pid_d, log=lambda m: None); t = state.get_project(pid_d)["seo"]["title"]
check("a title saying the thumbnail words twice is fixed with another lead",
      v["ok"] and t.startswith("Music to Concentrate | Deep Focus |"), (v, t))
cl["title_lead"] = lead_before; ch.save_channel(cid2, cl)
pid_r = mk_video(cid2, scene("u5.jpg"), text="Deep Focus", day="2026-11-05", song_config={"target_minutes": 120})
state.update_project(pid_r, seo={"title": "Deep Focus Music | Deep Focus | Rainy Cliff Office (2 Hours)",
                                 "description": "Rain on the windows. 00:00 Track one"})
verdicts[:] = [{"ok": False, "problems": ["Not rainy in the frames."],
                "better_title": "Deep Focus Music | Deep Focus | Foggy Cliff Office (2 Hours)",
                "better_description": "Fog over the cliffs \u2014 calm. 00:00 Track one"}, {"ok": True}]
v = cm.upload_gate(pid_r, log=lambda m: None); seo = state.get_project(pid_r)["seo"]
check("a wrong weather word is corrected in title and description", v["ok"] and "Foggy" in seo["title"]
      and seo["description"].startswith("Fog over the cliffs") and "Rain" not in seo["description"], seo)
check("a corrected description still has no em dash", "\u2014" not in seo["description"], seo["description"])
pid_w = mk_video(cid2, scene("u3.jpg"), text="Pure Focus", day="2026-11-04", song_config={"target_minutes": 120})
state.update_project(pid_w, seo={"title": "Deep Focus Music | Pure Focus | Desk (2 Hours)", "description": "Clean."})
verdicts[:] = [{"ok": False, "problems": ["The frames show a glitch."]}] * 6
check("a problem words cannot fix is not passed", not cm.upload_gate(pid_w, log=lambda m: None)["ok"])

# a repeated title gets up to three new ones, and each look sees what was turned down
T = lambda w: f"Deep Focus Music | Pure Focus | {w} (2 Hours)"
again = lambda w: {"ok": False, "problems": ["Repeats a recent title."], "better_title": T(w)}
pid_t = mk_video(cid2, scene("u3.jpg"), text="Pure Focus", day="2026-11-04", song_config={"target_minutes": 120})
state.update_project(pid_t, seo={"title": T("Desk"), "description": "Clean."})
seen, real_look = [], cm._look_upload
def spy(chan, project, frames, log):
    seen.append(list(project.get("titles_turned_down") or [])); return real_look(chan, project, frames, log)
cm._look_upload = spy
verdicts[:] = [again("Glass Office"), again("Sea Lamp"), {"ok": True}]
v = cm.upload_gate(pid_t, log=lambda m: None); t = state.get_project(pid_t)["seo"]["title"]
check("a second new title is tried when the first still repeats", v["ok"] and "Sea Lamp" in t, (v, t))
check("each look sees the titles already turned down", [len(x) for x in seen] == [0, 1, 2]
      and "Glass Office" in seen[2][1], seen)
check("turned-down titles are not saved on the video", "titles_turned_down" not in state.get_project(pid_t))
state.update_project(pid_t, seo={"title": T("Desk"), "description": "Clean."}, manager={}); seen.clear()
verdicts[:] = [again(w) for w in ("One Lamp", "Two Lamps", "Three Lamps", "Four Lamps", "Five Lamps")]
check("after three new titles the video is held", not cm.upload_gate(pid_t, log=lambda m: None)["ok"]
      and len(seen) == 4, seen)
cm._look_upload = real_look; verdicts.clear()

# a render that does not move is not uploaded
import subprocess
still_mp4 = tasks.OUTPUT_DIR / "still_render.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(scene("u5.jpg")), "-t", "30",
                "-vf", "scale=640:360", "-pix_fmt", "yuv420p", str(still_mp4)], check=True)
pid_s = mk_video(cid2, scene("u6.jpg"), text="Deep Work", day="2026-11-05", song_config={"target_minutes": 120})
state.update_project(pid_s, seo={"title": "Music to Concentrate | Deep Work | Desk (2 Hours)", "description": "Clean."},
                     files={"final_video": str(still_mp4)})
verdicts.clear()
v = cm.upload_gate(pid_s, log=lambda m: None)
check("a render that barely moves is not passed", not v["ok"] and any("barely moves" in i for i in v["issues"]), v)
moving_mp4 = tasks.OUTPUT_DIR / "moving_render.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24", "-t", "30",
                "-pix_fmt", "yuv420p", str(moving_mp4)], check=True)
check("a moving render measures above the floor", cm.video_motion(moving_mp4, tmp) >= cm._motion_floor(),
      cm.video_motion(moving_mp4, tmp))

# ── D. held videos, the scheduler and release ────────────────────────────
from datetime import datetime, timezone
cid3 = mk_channel(); c3 = ch.get_channel(cid3)
c3["autopilot"] = dict(ch._channel_default()["autopilot"], enabled=True, lead_hours=72); ch.save_channel(cid3, c3)
held = mk_video(cid3, scene("h1.jpg"), text="Flow State", day="2026-11-20", autopilot_state="held")
queued = mk_video(cid3, scene("h2.jpg"), text="Deep Work", day="2026-11-20", autopilot_state="queued")
due = ap._due_projects(cid3, ch.get_channel(cid3)["autopilot"], now=datetime(2026, 11, 18, 12, tzinfo=timezone.utc))
check("the scheduler leaves a held video alone", held not in due and queued in due, due)

state.update_project(held, manager={"image": {"ok": False, "issues": ["No desk."]}})
import app as appmod
app = appmod.app; app.config["TESTING"] = True
appmod._maybe_seed_music = lambda *a, **k: None
appmod._maybe_learn_thumb_text = lambda *a, **k: None
started = []
ap.start_run_async = lambda p_: started.append(p_) or True
client = app.test_client()
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid3
page = client.get(f"/project/{held}").get_data(as_text=True)
check("the project page shows the hold and why", "On hold:" in page and "No desk." in page and "releaseHold" in page)
r = client.post(f"/project/{held}/manager/release").get_json()
p = state.get_project(held)
check("release continues the run", r["ok"] and started == [held] and p["autopilot_state"] == "interrupted", (r, p.get("autopilot_state")))
check("and the held check is waved through next time", cm.image_gate(held, log=lambda m: None).get("released") is True)
check("a video that is not held cannot be released", client.post(f"/project/{queued}/manager/release").get_json()["ok"] is False)
with client.session_transaction() as s:
    s["user"] = "someone@else.test"
check("only the owner can release", client.post(f"/project/{held}/manager/release").status_code in (302, 401, 403))

# ── E. the gates sit in the autopilot run ────────────────────────────────
src = Path(ap.__file__).read_text()
check("the image check runs before the loop is paid for", src.index("cm.image_gate(") < src.index("Stage 2: video loop"))
check("the upload check runs after SEO and before upload", src.index("Stage 4a: SEO") < src.index("cm.upload_gate(") < src.index("Stage 4b: upload"))

print(f"\nall {passed} checks passed")
