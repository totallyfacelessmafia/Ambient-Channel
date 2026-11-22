"""Run: .venv/bin/python dashboard/tests/test_credit_pause.py

Out of generation credit: the video pauses where it is (not failed, no tries
used up, no manager hold, no skipped music), the owner is told once, the
scheduler tries again on its own every 30 minutes, and Continue picks it up.
Sandboxed: temp stores, every paid stage replaced, no fal, no YouTube, no spend."""
import json, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-credit-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tasks
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
tasks.OUTPUT_DIR = tmp / "generated"; tasks.OUTPUT_DIR.mkdir()
tasks.VIDEOS_DIR = tmp / "videos"
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {
    "owner@x.test": {"plan": "owner"}, "client@x.test": {"plan": "growth"}}}))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
import youtube_upload as yu
yu.is_connected = lambda cid="": True
yu.upload_video = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no real upload in tests"))
import notifications
sent = []
notifications._deliver = lambda to, subject, html, text: sent.append((to, subject, text)) or {"ok": True}
import channel_manager as cm
import autopilot as ap
ap.fal_balance = lambda: None          # no admin key: the pre-check is off

FAL_LOCKED = "User is locked. Reason: Exhausted balance. Top up your balance at fal.ai/dashboard/billing."

def mk_channel(owner="owner@x.test"):
    c = ch.create_channel(owner); c.update(channel_name="Credit Ch", completed=True,
        autopilot=dict(ch._channel_default()["autopilot"], enabled=True, lead_hours=72,
                       fresh_tracks=0, loop_model="seedance_lite"))
    ch.save_channel(c["id"], c); return c["id"]

def mk_video(cid, day="2026-11-25", **extra):
    p = state.create_project(); pid = p["id"]
    raw = tasks.OUTPUT_DIR / f"{p['slug']}_raw.jpg"; raw.write_bytes(b"x")
    state.update_project(pid, channel_id=cid, scheduled_date=day, title="Deep Work", step=2,
                         autopilot_state="queued", candidate_images=[str(raw)],
                         files={"raw_image": str(raw), "background": str(raw), "thumbnail": str(raw)},
                         manager={"image": {"ok": True}}, **extra)
    return pid

# ── A. spotting the credit error ─────────────────────────────────────────
cid = mk_channel()
pid = mk_video(cid)
state.append_log(pid, "[01:00:00] " + FAL_LOCKED)                     # an old run's error
state.append_log(pid, "[02:00:00] " + ap._RUN_START_LINE)
check("an old run's credit error is not this run's", ap.credit_problem(pid) == "")
state.append_log(pid, "[02:00:05] ERROR: " + FAL_LOCKED)
check("this run's credit error is found in the log", "Exhausted balance" in ap.credit_problem(pid))
check("a busy server is not a credit problem",
      not any(m in "502 bad gateway from load balancer; 429 resource exhausted" for m in ap._CREDIT_MARKERS))

# ── B. _fail pauses instead of failing ───────────────────────────────────
state.update_project(pid, autopilot_attempts=1)
ap._fail(pid, "video build failed")
p = state.get_project(pid)
check("the video is paused for credit, not failed", p["autopilot_state"] == "credit" and p["status"] == "idle", p["autopilot_state"])
check("the try is given back", p["autopilot_attempts"] == 0, p["autopilot_attempts"])
check("the owner is told once", len(sent) == 1 and sent[0][1].startswith("Paused:"), sent)
check("the operator is told to top up fal", "Top up at fal.ai" in sent[0][2])
state.append_log(pid, "[02:30:00] " + ap._RUN_START_LINE); state.append_log(pid, "[02:30:01] " + FAL_LOCKED)
ap._fail(pid, "image generation failed twice")
check("a second pause in a row does not tell them again", len(sent) == 1, sent)
other = mk_video(cid)
state.append_log(other, "[03:00:00] " + ap._RUN_START_LINE); state.append_log(other, "[03:00:01] disk full")
ap._fail(other, "video build failed")
check("an ordinary failure still fails", state.get_project(other)["autopilot_state"] == "failed")

# ── C. the scheduler comes back to it on its own ────────────────────────
cfg = ch.get_channel(cid)["autopilot"]
state.update_project(pid, autopilot_last_try="2026-11-23T06:00:00+00:00")
due = lambda now: ap._due_projects(cid, cfg, now=now)
check("not tried again within 30 minutes", pid not in due(datetime(2026, 11, 23, 6, 20, tzinfo=timezone.utc)))
check("tried again after 30 minutes", pid in due(datetime(2026, 11, 23, 6, 31, tzinfo=timezone.utc)))
state.update_project(pid, autopilot_attempts=ap.MAX_ATTEMPTS)
check("credit pauses never run out of tries", pid in due(datetime(2026, 11, 23, 7, 0, tzinfo=timezone.utc)))
missed = ap._mark_missed(cid, cfg, now=datetime(2026, 11, 26, 12, tzinfo=timezone.utc))
check("a paused video whose slot passed is closed out as missed", pid in missed)

# ── D. a real run: the loop stage hits the empty account ─────────────────
spent = []
def loop_refused(pid_, slot, model):
    tasks._log(pid_, "ERROR: " + FAL_LOCKED)
    state.update_project(pid_, status="error", task={"running": False, "step_running": None, "error": FAL_LOCKED})
tasks._run_step2_slot = loop_refused
held = []
cm.hold = lambda *a, **k: held.append(a)
cm.image_gate = lambda *a, **k: {"ok": True}
run = mk_video(cid, day="2026-11-27")
sent.clear()
ok = ap._run_project_inner(run)
p = state.get_project(run)
check("the run stops", ok is False)
check("it is paused for credit", p["autopilot_state"] == "credit", p["task"]["log"][-6:])
check("it is not put on the channel manager's hold", held == [], held)
check("its tries are not used up", int(p.get("autopilot_attempts") or 0) == 0, p.get("autopilot_attempts"))
check("the owner hears about it", len(sent) == 1)

# music: an empty account waits instead of skipping the new songs
music = mk_video(cid, day="2026-11-29")
state.update_project(music, step=3, files={"loop": str(tasks.OUTPUT_DIR / "loop.mp4")})
c = ch.get_channel(cid); c["autopilot"]["fresh_tracks"] = 3; ch.save_channel(cid, c)
def music_refused(pid_, prompt, n, owner):
    tasks._log(pid_, "  track 1 failed: " + FAL_LOCKED)
    state.update_project(pid_, status="error", task={"running": False, "step_running": None,
                         "error": "No tracks were generated. Check fal.ai balance and logs."})
tasks._run_step2b_stable_audio = music_refused
tasks._run_step3 = lambda *a: spent.append("build")
ap._run_project_inner(music)
p = state.get_project(music)
check("music that hits the empty account pauses the video", p["autopilot_state"] == "credit", p["autopilot_state"])
check("the songs are still owed (not marked done)", not p.get("autopilot_music_done"))
check("nothing after it ran", spent == [], spent)

# pre-check with an admin key: nothing is spent
ap.fal_balance = lambda: 1.25
pre = mk_video(cid, day="2026-12-01")
tasks._run_step2_slot = lambda *a: spent.append("loop")
ap._run_project_inner(pre)
p = state.get_project(pre)
check("a low balance pauses before anything is spent", p["autopilot_state"] == "credit" and spent == [], spent)
check("and says how much is there", any("$1.25" in line for line in p["task"]["log"]))
ap.fal_balance = lambda: None

# ── E. the pages ────────────────────────────────────────────────────────
import app as appmod
app = appmod.app; app.config["TESTING"] = True
appmod._maybe_seed_music = lambda *a, **k: None
appmod._maybe_learn_thumb_text = lambda *a, **k: None
started = []
ap.start_run_async = lambda p_: started.append(p_) or True
client = app.test_client()
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid
state.update_project(run, scheduled_date=(datetime.now().date() + timedelta(days=2)).isoformat())
for x in (pid, music, pre, other):
    state.update_project(x, scheduled_date="2026-01-01")
home = client.get("/").get_data(as_text=True)
check("Home leads with the paused video and a Continue button",
      "Paused" in home and "continueFromHome" in home and "Top up" in home)
page = client.get(f"/project/{run}").get_data(as_text=True)
check("the video page says fal is out of credit", "fal is out of credit" in page and "continueRun" in page)
r = client.post(f"/project/{run}/autopilot/run").get_json()
check("Continue starts the run again", r["ok"] and started == [run], (r, started))

ccid = mk_channel("client@x.test")
cpid = mk_video(ccid, day=(datetime.now().date() + timedelta(days=2)).isoformat())
state.update_project(cpid, autopilot_state="credit")
with client.session_transaction() as s:
    s["user"] = "client@x.test"; s["channel_id"] = ccid
cpage = client.get(f"/project/{cpid}").get_data(as_text=True)
check("a client sees a pause, never the supplier",
      "Paused for a short while" in cpage and "fal" not in cpage.lower().replace("false", ""))
sent.clear(); notifications.notify_credit(cpid)
check("a client's notice names no supplier", sent and "fal" not in sent[0][2].lower(), sent)

print(f"\nall {passed} checks passed")
