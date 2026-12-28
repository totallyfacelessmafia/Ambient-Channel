"""Run: .venv/bin/python dashboard/tests/test_autopilot_schedule.py

The publishing schedule and the unattended run, with nothing real behind
them: every store is redirected to a temp dir before app is imported, every
pipeline stage is a fake that only writes project state, YouTube is a stub
and email is recorded instead of sent. No fal call, no upload, no spend."""
import json, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repo root
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-schedule-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tiers, tasks
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
tasks.OUTPUT_DIR = tmp / "generated"; tasks.OUTPUT_DIR.mkdir()
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {
    "free@x.test": {"plan": "free"}, "starter@x.test": {"plan": "starter"},
    "owner@x.test": {"plan": "owner"}}}))

def mk_channel(owner, name, **autopilot_cfg):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True
    if autopilot_cfg:
        c["autopilot"] = dict(ch._channel_default()["autopilot"], **autopilot_cfg)
    ch.save_channel(c["id"], c); return c["id"]

import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
import youtube_upload as yu
connected = {"on": True}
yu.is_connected = lambda cid="": connected["on"]
yu.upload_video = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no real upload in tests"))
import notifications
mail = {"failed": [], "scheduled": []}
notifications.notify_failed    = lambda pid, reason: mail["failed"].append((pid, reason)) or {"ok": True}
notifications.notify_scheduled = lambda pid: mail["scheduled"].append(pid) or {"ok": True}

import autopilot as ap
import thumb_text
def _no_writer(*a, **k): raise RuntimeError("no writer in tests")
thumb_text._ask = _no_writer            # picks fall back to rotation; nothing is ever sent
import channel_manager as cm    # the manager has its own suite; these runs test other things
cm.image_gate = cm.upload_gate = lambda pid, log=print: {"ok": True}

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

LA = {"publish_time": "06:00", "timezone": "America/Los_Angeles"}
iso = lambda dt: dt.isoformat().replace("+00:00", "Z")

# ── A. slot time: local wall clock, per date ──────────────────────────────
check("6:00 AM Pacific in daylight time is 13:00 UTC",
      iso(ap.slot_utc("2026-10-30", LA)) == "2026-10-30T13:00:00Z", ap.slot_utc("2026-10-30", LA))
check("6:00 AM Pacific after the clocks change is 14:00 UTC",
      iso(ap.slot_utc("2026-11-02", LA)) == "2026-11-02T14:00:00Z", ap.slot_utc("2026-11-02", LA))
check("evening slot lands on the next UTC day",
      iso(ap.slot_utc("2026-10-30", {"publish_time": "19:30", "timezone": "America/Los_Angeles"})) == "2026-10-31T02:30:00Z")
check("schedule saved before time zones existed still reads as a UTC hour",
      iso(ap.slot_utc("2026-10-30", {"publish_hour_utc": 14})) == "2026-10-30T14:00:00Z")
check("unreadable date gives no slot", ap.slot_utc("soon", LA) is None and ap.slot_utc("", LA) is None)
check("parse_time accepts HH:MM", ap.parse_time("06:05") == (6, 5) and ap.parse_time("23:59") == (23, 59))
check("parse_time rejects junk", ap.parse_time("25:00") is None and ap.parse_time("6pm") is None and ap.parse_time("") is None)
check("valid_timezone", ap.valid_timezone("America/Los_Angeles") and not ap.valid_timezone("Mars/Olympus"))

# ── B. upcoming slots ─────────────────────────────────────────────────────
mwf = dict(LA, days=["mon", "wed", "fri"])
now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)   # Monday 05:00 in Los Angeles
check("today's slot counts while there is time to finish (it is 1 h away: too late)",
      ap._upcoming_slots(mwf, now=now)[:3] == ["2026-10-07", "2026-10-09", "2026-10-12"], ap._upcoming_slots(mwf, now=now))
early = datetime(2026, 10, 5, 8, 0, tzinfo=timezone.utc)  # Monday 01:00 in Los Angeles, slot 5 h away
check("today's slot is included when it is far enough ahead",
      ap._upcoming_slots(mwf, now=early)[0] == "2026-10-05", ap._upcoming_slots(mwf, now=early))
late = datetime(2026, 10, 6, 3, 0, tzinfo=timezone.utc)   # still Monday evening in Los Angeles
check("weekdays are the channel's own calendar days, not UTC days",
      ap._upcoming_slots(dict(LA, days=["tue"]), now=late)[0] == "2026-10-06")
check("no days picked means no slots", ap._upcoming_slots(dict(LA, days=[]), now=now) == [])
check("upcoming() returns UTC instants for display",
      ap.upcoming(mwf, count=2, now=now) == ["2026-10-07T13:00:00Z", "2026-10-09T13:00:00Z"], ap.upcoming(mwf, count=2, now=now))

# ── C. shells: created once, limited by the plan ──────────────────────────
every_day = dict(LA, days=list(ap._DAY_INDEX), enabled=True)
cid_own = mk_channel("owner@x.test", "Owner Ch", **every_day)
chan = ch.get_channel(cid_own)
ap._ensure_shells(cid_own, chan, chan["autopilot"])
shells = state.projects_for_channel(cid_own)
want = ap._upcoming_slots(chan["autopilot"])
check("one shell per upcoming slot", sorted(p["scheduled_date"] for p in shells) == want, (len(shells), want))
check("shells are queued for autopilot", all(p["autopilot_state"] == "queued" for p in shells))
ap._ensure_shells(cid_own, chan, chan["autopilot"])
check("running it again adds nothing", len(state.projects_for_channel(cid_own)) == len(want))

cid_st = mk_channel("starter@x.test", "Starter Ch", **every_day)
chan_st = ch.get_channel(cid_st)
ap._ensure_shells(cid_st, chan_st, chan_st["autopilot"])
check("a Starter schedule stops at the plan's 6 videos a month",
      len(state.projects_for_channel(cid_st)) == 6, len(state.projects_for_channel(cid_st)))

# ── D. what is due ────────────────────────────────────────────────────────
utc = {"publish_time": "12:00", "timezone": "UTC", "days": ["mon"], "lead_hours": 36, "enabled": True}
cid_d = mk_channel("owner@x.test", "Due Ch", **utc)
now = datetime(2026, 10, 5, 0, 0, tzinfo=timezone.utc)     # slot for 2026-10-05 is 12 h away

def shell(date, st="queued", **extra):
    p = state.create_project()
    state.update_project(p["id"], channel_id=cid_d, scheduled_date=date, autopilot_state=st, **extra)
    return p["id"]

p_due   = shell("2026-10-05")
p_far   = shell("2026-10-07")                               # 60 h away, outside the 36 h window
p_done  = shell("2026-10-05", st="done")
p_run   = shell("2026-10-05", st="running")
ago = lambda m: (now - timedelta(minutes=m)).isoformat()
p_wait  = shell("2026-10-05", st="failed", autopilot_attempts=1, autopilot_last_try=ago(5))
p_retry = shell("2026-10-05", st="failed", autopilot_attempts=1, autopilot_last_try=ago(25))
p_spent = shell("2026-10-05", st="failed", autopilot_attempts=ap.MAX_ATTEMPTS, autopilot_last_try=ago(90))
p_cut   = shell("2026-10-05", st="interrupted", autopilot_attempts=1, autopilot_last_try=ago(1))
due = ap._due_projects(cid_d, utc, now=now)
check("a queued video inside the review window is due", p_due in due)
check("a video outside the review window waits", p_far not in due)
check("finished and running videos are left alone", p_done not in due and p_run not in due)
check("a failed video waits before its retry", p_wait not in due)
check("a failed video is retried after the wait", p_retry in due)
check("a video out of tries is not retried", p_spent not in due)
check("an interrupted video resumes without waiting", p_cut in due)
close = datetime(2026, 10, 5, 11, 0, tzinfo=timezone.utc)   # slot is 1 h away
check("too close to the publish time to start", ap._due_projects(cid_d, utc, now=close) == [])

# ── E. missed slots are closed out and reported ───────────────────────────
manual = state.create_project()
state.update_project(manual["id"], channel_id=cid_d, scheduled_date="2026-10-05")   # a person's own project
mail["failed"].clear()
missed = ap._mark_missed(cid_d, utc, now=close)
st = lambda pid: state.get_project(pid).get("autopilot_state")
check("videos that can no longer make their slot are marked missed",
      {p_due, p_wait, p_retry, p_spent, p_cut} <= set(missed) and st(p_due) == "missed")
check("a later slot is untouched", st(p_far) == "queued")
check("a project a person scheduled by hand is untouched", st(manual["id"]) is None)
mailed = {pid for pid, _ in mail["failed"]}
check("the owner is emailed about videos that were started and missed", {p_retry, p_spent, p_cut} <= mailed)
check("an empty placeholder that never started sends no email", p_due not in mailed)
again = ap._due_projects(cid_d, utc, now=now)
check("missed videos are not picked up again", not set(missed) & set(again), again)
check("a dated project made by hand (Content Scheduler) is still run by the schedule", again == [manual["id"]], again)

# ── F. restart recovery ───────────────────────────────────────────────────
resumed = ap.recover_interrupted()
check("a run cut off by a restart is marked to resume", p_run in resumed and st(p_run) == "interrupted")

# ── G. the unattended run, with fake stages ───────────────────────────────
cid_r = mk_channel("owner@x.test", "Run Ch", fresh_tracks=0)
calls = {"loop": 0, "ambient": 0, "models": []}
script = {"verdicts": []}          # verdict for each loop attempt, in order

def f_step1(pid):
    state.update_project(pid, candidate_images=[str(tmp / "c1.jpg")], title_suggestions=["Deep Focus"], status="idle")
def f_select(pid, chosen):
    bg = tmp / f"{pid}_bg.jpg"; bg.write_bytes(b"jpg")
    state.update_project(pid, files={"background": str(bg)}, status="idle")
def f_title(pid, title, pos):
    state.update_project(pid, title=title, status="idle")
def f_slot(pid, slot, model):
    calls["loop"] += 1; calls["models"].append(model)
    verdict = script["verdicts"].pop(0)
    if verdict == "error":
        state.update_project(pid, status="error", files={"loop_a": None}, loop_checks={"a": None}); return
    f = tasks.OUTPUT_DIR / f"{pid}_loop_a.mp4"; f.write_bytes(b"mp4")
    state.update_project(pid, status="idle", files={"loop_a": str(f), "loop": str(f), "loop_a_model": model},
                         loop_checks={"a": {"ok": verdict, "reasons": [] if verdict else ["The picture zooms in 3.1% during the clip"],
                                            "summary": "ok" if verdict else "The picture zooms in 3.1% during the clip"}})
def f_ambient(source, output, duration=30):
    calls["ambient"] += 1; Path(output).write_bytes(b"mp4")
def f_build(pid):
    state.update_project(pid, files={"final_video": str(tmp / f"{pid}_1hr.mp4")}, status="idle")
def f_seo(pid):
    state.update_project(pid, seo={"title": "T", "generated": True}, status="idle")
def f_upload(pid):
    state.update_project(pid, youtube={"upload_status": "done", "video_id": "FAKE"}, status="done")

tasks._run_step1, tasks._run_step1_select, tasks._run_step1_set_title = f_step1, f_select, f_title
tasks._run_step2_slot, tasks._run_step3 = f_slot, f_build
tasks._run_step4_seo, tasks._run_step4_upload = f_seo, f_upload
ga.generate_ambient_loop = f_ambient

def run(verdicts, cid=cid_r, **project_fields):
    calls.update(loop=0, ambient=0, models=[]); script["verdicts"] = list(verdicts)
    p = state.create_project()
    state.update_project(p["id"], channel_id=cid, **project_fields)
    ok = ap.run_project(p["id"])
    return ok, state.get_project(p["id"])

loop_entries = lambda p: [e for e in p.get("ledger", []) if e["stage"] == "loop"]
warnings     = lambda p: (p.get("quality") or {}).get("warnings") or []

ok, p = run([True])
check("a loop that passes its check is used as is", ok and calls["loop"] == 1 and calls["ambient"] == 0)
check("the run finishes uploaded and done", p["autopilot_state"] == "done" and p["youtube"]["upload_status"] == "done")
check("the default loop model is the locked-camera one", calls["models"] == ["seedance_lite"], calls["models"])
check("one loop is paid for", len(loop_entries(p)) == 1 and not warnings(p))
check("the owner gets the review email", p["id"] in mail["scheduled"])

ok, p = run([False, True])
check("a rejected loop is generated once more", ok and calls["loop"] == 2 and calls["ambient"] == 0)
check("both clips are in the ledger", len(loop_entries(p)) == 2, p.get("ledger"))
check("the second, passing clip is the one used", p["loop_checks"]["a"]["ok"] is True and p["files"]["loop_a_model"] == "seedance_lite")
check("the rejection reason is in the project log", any("rejected: The picture zooms in 3.1%" in l for l in p["task"]["log"]))

ok, p = run([False, False])
check("two rejected loops hold the video, no still-image stand-in", not ok and calls["loop"] == 2
      and calls["ambient"] == 0 and p["autopilot_state"] == "held", p.get("autopilot_state"))
check("the hold names the loop and the reason",
      any("HOLD at the loop check" in l and "zooms in 3.1%" in l for l in p["task"]["log"]), p["task"]["log"][-3:])
check("a held video is not uploaded", (p.get("youtube") or {}).get("upload_status") != "done")

ok, p = run(["error", True])
check("a failed generation is retried and only the delivered clip is paid for",
      ok and calls["loop"] == 2 and len(loop_entries(p)) == 1, p.get("ledger"))

ok, p = run([None, None])
check("a clip the check could not measure is not trusted", not ok and p["autopilot_state"] == "held"
      and calls["ambient"] == 0)

good = tasks.OUTPUT_DIR / "kept_loop_a.mp4"; good.write_bytes(b"mp4")
ok, p = run([], candidate_images=["x"], step=2, files={"background": str(tmp / "bg.jpg"), "loop_a": str(good), "loop": str(good)},
            loop_checks={"a": {"ok": True, "summary": "ok", "reasons": []}})
check("a loop that already passed (made by hand, or before a restart) is reused, not regenerated",
      ok and calls["loop"] == 0 and len(loop_entries(p)) == 0 and p["files"]["loop"] == str(good))

ok, p = run([True], candidate_images=["x"], step=2, files={"background": str(tmp / "bg.jpg"), "loop_a": str(good), "loop": str(good)},
            loop_checks={"a": {"ok": False, "summary": "The picture zooms in 2.0% during the clip", "reasons": ["x"]}})
check("a leftover loop that failed its check is replaced", ok and calls["loop"] == 1)

ok, p = run([], candidate_images=["x"], step=3, files={"background": str(tmp / "bg.jpg"), "loop_a": str(good), "loop": str(good)})
check("a loop a person approved is never second-guessed", ok and calls["loop"] == 0 and calls["ambient"] == 0)

# a picture whose clips are all rejected is changed once, then the video is held
import channel_manager as cm_t
real_swap = cm_t.swap_still_picture
swaps = []
def f_swap(pid, log=print):
    swaps.append(pid); state.update_project(pid, loop_picture_rejected=False); return {"ok": True}
cm_t.swap_still_picture = f_swap
ok, p = run([False, False, True])
check("two rejected clips change the picture and the new one is used", ok and calls["loop"] == 3 and len(swaps) == 1, (calls, swaps))
check("every clip is paid for in the ledger", len(loop_entries(p)) == 3)
swaps.clear(); ok, p = run([False] * 4)
check("only one other picture is tried, then it is held", not ok and calls["loop"] == 4 and len(swaps) == 1
      and p["autopilot_state"] == "held", (calls, swaps))
swaps.clear(); calls["loop"] = 0; script["verdicts"] = [True]
state.update_project(p["id"], autopilot_state="interrupted", autopilot_attempts=0)
ok = ap.run_project(p["id"])
check("a held video started again begins with another picture", ok and len(swaps) == 1 and calls["loop"] == 1, (calls, swaps))
swaps.clear(); ok, p = run(["error", "error"])
check("the video model failing is no reason to change the picture", not ok and not swaps and calls["loop"] == 2, (calls, swaps))
cm_t.swap_still_picture = lambda pid, log=print: {"ok": False, "issues": ["Too dark."]}
ok, p = run([False, False])
check("a new picture that fails its own check holds the video", not ok and calls["loop"] == 2
      and any("HOLD at the image check" in l for l in p["task"]["log"]))
cm_t.swap_still_picture = real_swap

# the real swap, on a channel with the manager on and faked pictures
keep = cm_t._next_image, cm_t._rebuild_from_raw, cm_t.image_gate, cm_t.settings
cm_t.settings = lambda chan: {"enabled": True, "min_brightness": 0}
cm_t._next_image = lambda pid, cid, tried, log: tried.append("generated") or True
cm_t._rebuild_from_raw = lambda pid: None
cm_t.image_gate = lambda pid, log=print: {"ok": True}
q = state.create_project()
state.update_project(q["id"], channel_id=cid_r, manager={"image": {"ok": False, "released": True}},
                     loop_motion={"image": "x_raw.jpg", "motion": ["old waves"]}, loop_checks={"a": {"ok": False}},
                     files={"loop_a": "old.mp4"}, loop_picture_rejected=True)
v = cm_t.swap_still_picture(q["id"], log=lambda m: None); q = state.get_project(q["id"])
check("the swap forgets the old picture's motion plan, clip, verdict and release", v["ok"] and not q["loop_motion"]["motion"]
      and not q["loop_checks"]["a"] and not q["files"]["loop_a"] and not q["manager"]["image"] and not q["loop_picture_rejected"], q)
check("fresh pictures are in the ledger", [e["stage"] for e in q["ledger"]] == ["images"])
cm_t._next_image, cm_t._rebuild_from_raw, cm_t.image_gate, cm_t.settings = keep

cid_sr = mk_channel("starter@x.test", "Starter Run", fresh_tracks=0)
for old in state.projects_for_channel(cid_st):               # free the Starter quota used in C
    state.delete_project(old["id"])
ok, p = run([True], cid=cid_sr)
check("Starter runs on the locked-camera model too", calls["models"] == ["seedance_lite"], calls["models"])
check("Kling is on no plan", not any("kling" in m for t in tiers.TIERS.values() for m in t["loop_models"]))
check("every plan includes Seedance Lite", all("seedance_lite" in t["loop_models"] for t in tiers.TIERS.values()))
c = ch.get_channel(cid_sr); c["autopilot"] = dict(c["autopilot"], loop_model="kling_v16"); ch.save_channel(cid_sr, c)
ok, p = run([True], cid=cid_sr)
check("a schedule saved with Kling earlier runs on Seedance Lite instead", calls["models"] == ["seedance_lite"], calls["models"])

# ── G2. the image pool: unused library images first, generate only when empty ──
import image_library as il
from PIL import Image
cid_pool = mk_channel("owner@x.test", "Pool Ch", fresh_tracks=0)
def png(name, w=2752, color=(120, 130, 150)):
    f = tasks.OUTPUT_DIR / name; Image.new("RGB", (w, 1548 if w > 1000 else 760), color).save(f); return f
older = [png("lib_1_candidate_1.jpg"), png("lib_1_candidate_2.jpg")]
newer = [png("lib_2_candidate_1.jpg"), png("lib_2_candidate_2.jpg")]
il.add_batch(cid_pool, "older batch", older); il.add_batch(cid_pool, "newer batch", newer)
gen_calls = {"n": 0}
_orig_f_step1 = f_step1
def f_step1_counting(pid):
    gen_calls["n"] += 1; _orig_f_step1(pid)
tasks._run_step1 = f_step1_counting
selected = []
def f_select_pool(pid, chosen):
    selected.append(Path(chosen).name)
    state.update_project(pid, files={"background": str(tmp / "bg.jpg"), "raw_image": chosen}, status="idle")
tasks._run_step1_select = f_select_pool

ok, p = run([True], cid=cid_pool)
check("a video takes the newest waiting image from the Image Library", ok and selected[-1] == "lib_2_candidate_1.jpg", selected)
check("nothing was generated and nothing paid for images", gen_calls["n"] == 0 and not any(e["stage"] == "images" for e in p["ledger"]))
check("the image is marked used, its batch-mates stay in the pool",
      il.available(cid_pool, tasks.OUTPUT_DIR) == ["lib_2_candidate_2.jpg", "lib_1_candidate_1.jpg", "lib_1_candidate_2.jpg"], il.available(cid_pool))
check("the log says where the image came from", any("from the Image Library" in l and "3 more waiting" in l for l in p["task"]["log"]))

(tasks.OUTPUT_DIR / "lib_2_candidate_2.jpg").unlink()           # deleted from disk
ok, p = run([True], cid=cid_pool)
check("a deleted image is skipped even if the index still lists it", selected[-1] == "lib_1_candidate_1.jpg", selected)
run([True], cid=cid_pool)
check("the pool drains in order", selected[-1] == "lib_1_candidate_2.jpg" and il.available(cid_pool, tasks.OUTPUT_DIR) == [])
il.add_batch(cid_pool, "night batch", [png("lib_3_candidate_1.jpg", color=(20, 30, 50))])   # made before the brightness rule
gen_calls["n"] = 0
ok, p = run([True], cid=cid_pool)
check("a library image far too dark for the channel is not used", "lib_3_candidate_1.jpg" not in selected[-1:] and gen_calls["n"] == 1, selected)
check("it is archived, not deleted", "lib_3_candidate_1.jpg" in il.archived(cid_pool)
      and (tasks.OUTPUT_DIR / "lib_3_candidate_1.jpg").exists())
gen_calls["n"] = 0
ok, p = run([True], cid=cid_pool)
check("with the pool empty, four images are generated and paid for", ok and gen_calls["n"] == 1 and any(e["stage"] == "images" for e in p["ledger"]))
check("the log says why it generated", any("no unused images; generating four" in l for l in p["task"]["log"]))
tasks._run_step1, tasks._run_step1_select = f_step1, f_select

# catch-up import of what earlier videos left behind
cid_old = mk_channel("owner@x.test", "Old Ch")
c1, c2, c3 = png("oldvid_candidate_1.jpg"), png("oldvid_candidate_2.jpg", color=(200, 180, 160)), png("oldvid_candidate_3.jpg", w=1344)
raw = tasks.OUTPUT_DIR / "oldvid_raw.jpg"                                        # candidate 2 was the one used, then upscaled
Image.open(c2).resize((3840, 2160)).save(raw, quality=90)
pr = state.create_project()
state.update_project(pr["id"], channel_id=cid_old, prompt="old prompt", candidate_images=[str(c1), str(c2), str(c3)],
                     files={"raw_image": str(raw)})
r = il.import_leftovers(cid_old, state.all_projects(), tasks.OUTPUT_DIR)
check("an old video's unchosen full-size candidate joins the pool", il.available(cid_old, tasks.OUTPUT_DIR) == ["oldvid_candidate_1.jpg"], il.available(cid_old))
check("its chosen candidate is marked used, the reduced-resolution one is left out",
      r == {"added": 1, "marked_used": 1} and "oldvid_candidate_2.jpg" in il.load(cid_old)["used_images"], r)
check("running the import again changes nothing", il.import_leftovers(cid_old, state.all_projects(), tasks.OUTPUT_DIR) == {"added": 0, "marked_used": 0})
check("the pool is per channel", il.available(cid_pool, tasks.OUTPUT_DIR) == [] or "oldvid_candidate_1.jpg" not in il.available(cid_pool))

# ── H. failures: retried quietly, reported once ───────────────────────────
ap.scheduler_running = lambda: True
cid_f = mk_channel("owner@x.test", "Fail Ch", publish_time="12:00", timezone="UTC",
                   days=list(ap._DAY_INDEX), enabled=True, fresh_tracks=0)
soon = (datetime.now(timezone.utc) + timedelta(hours=20))
cfg_f = ch.get_channel(cid_f)["autopilot"]
cfg_f["publish_time"] = f"{soon.hour:02d}:{soon.minute:02d}"
c = ch.get_channel(cid_f); c["autopilot"] = cfg_f; ch.save_channel(cid_f, c)
connected["on"] = False
mail["failed"].clear()
ok, p = run([], cid=cid_f, scheduled_date=soon.date().isoformat(), autopilot_state="queued")
check("no YouTube connection: the run stops before spending", not ok and calls["loop"] == 0 and not p.get("ledger"))
check("the attempt is counted", p["autopilot_attempts"] == 1 and p["autopilot_state"] == "failed")
check("a failure the scheduler will retry sends no email yet", mail["failed"] == [])
for _ in range(ap.MAX_ATTEMPTS - 1):
    ap.run_project(p["id"])
p = state.get_project(p["id"])
check("after the last try the owner is emailed once", p["autopilot_attempts"] == ap.MAX_ATTEMPTS and len(mail["failed"]) == 1, mail["failed"])
connected["on"] = True

# ── I. the settings route and the Schedule page ───────────────────────────
import app as appmod
app = appmod.app
app.config["TESTING"] = True
client = app.test_client()
woken = {"n": 0}
ap.wake = lambda: woken.update(n=woken["n"] + 1)

def login(user, cid):
    with client.session_transaction() as s:
        s["user"] = user; s["channel_id"] = cid

cid_p = mk_channel("owner@x.test", "Page Ch")
login("owner@x.test", cid_p)
post = lambda **data: client.post(f"/api/channel/{cid_p}/autopilot", data=data).get_json()

r = client.get("/schedule")
html = r.get_data(as_text=True)
check("schedule page renders", r.status_code == 200 and "Autopilot Schedule" in html, r.status_code)
check("page offers the plan's loop models with the locked-camera default selected",
      'value="seedance_lite" data-cost="0.36" selected' in html)
check("page copy has no em dash", chr(0x2014) not in html)

j = post(enabled="1", days="mon,wed,fri", timezone="America/Los_Angeles")
check("turning on without a time is refused", not j["ok"] and "publish time" in j["error"], j)
j = post(enabled="1", days="", publish_time="06:00", timezone="America/Los_Angeles")
check("turning on without days is refused", not j["ok"] and "at least one day" in j["error"], j)
j = post(publish_time="6 in the morning")
check("an unreadable time is refused", not j["ok"])
j = post(timezone="Mars/Olympus")
check("an unknown time zone is refused", not j["ok"] and "Unknown time zone" in j["error"])
connected["on"] = False
j = post(enabled="1", days="mon,wed,fri", publish_time="06:00", timezone="America/Los_Angeles")
check("turning on without YouTube connected is refused", not j["ok"] and "Connect your YouTube" in j["error"], j)
check("a refused save leaves the schedule off", not (ch.get_channel(cid_p).get("autopilot") or {}).get("enabled"))
connected["on"] = True

j = post(enabled="1", days="fri,mon,wed", publish_time="6:00", timezone="America/Los_Angeles",
         lead_hours="24", loop_model="seedance_pro", fresh_tracks="3", tiktok_count="2")
saved = ch.get_channel(cid_p)["autopilot"]
check("a complete schedule saves and turns on", j["ok"] and saved["enabled"] is True, j)
check("days are stored in week order with the count", saved["days"] == ["mon", "wed", "fri"] and saved["videos_per_week"] == 3)
check("time and zone are stored normalized", saved["publish_time"] == "06:00" and saved["timezone"] == "America/Los_Angeles")
check("the other settings are stored", saved["lead_hours"] == 24 and saved["loop_model"] == "seedance_pro"
      and saved["fresh_tracks"] == 3 and saved["tiktok_count"] == 2, saved)
check("saving an enabled schedule wakes the scheduler", woken["n"] == 1)
check("the reply lists the next publish times", len(j["upcoming"]) == 6 and all(t.endswith("Z") for t in j["upcoming"]), j["upcoming"])
local_hours = {datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ap.ZoneInfo("America/Los_Angeles")).strftime("%a %H:%M") for t in j["upcoming"]}
check("every listed time is 6:00 on a picked day", local_hours == {"Mon 06:00", "Wed 06:00", "Fri 06:00"}, local_hours)

home = client.get("/").get_data(as_text=True)
check("Home shows the saved schedule in words", "Coming up" in home and "3 videos a week" in home
      and "Mon, Wed, Fri at 6:00 AM" in home and "Next video goes live" in home, home[home.find("Coming up"):][:400])
check("the old create-N-projects card is gone", "Content Scheduler" not in home and "ccCreateSchedule" not in home)
check("the old create-N-projects route is gone", client.post("/api/batch-schedule", data={"days": "monday"}).status_code in (404, 405))
j = post(enabled="0")
check("it can be turned off again", j["ok"] and ch.get_channel(cid_p)["autopilot"]["enabled"] is False and woken["n"] == 1)
home = client.get("/").get_data(as_text=True)
check("Home says so when the schedule is off", "Nothing is made or published automatically" in home and "Set a weekly schedule" in home)

login("starter@x.test", cid_sr)
j = client.post(f"/api/channel/{cid_sr}/autopilot", data={"loop_model": "seedance_pro"}).get_json()
check("a model outside the plan is refused", not j["ok"] and "Starter plan" in j["error"], j)
r = client.post(f"/api/channel/{cid_p}/autopilot", data={"enabled": "1"})
check("another account cannot change this channel's schedule", r.status_code == 403, r.status_code)
login("owner@x.test", cid_p)
j = post(loop_model="kling_v16")
check("Kling is refused even for the operator", not j["ok"], j)
check("the Schedule page no longer offers Kling", "kling" not in client.get("/schedule").get_data(as_text=True).lower())

# ── J. the project page shows the loop verdict ────────────────────────────
login("owner@x.test", cid_r)
for verdict, text in ((True, "Loop check passed."), (False, "Loop check failed.")):
    pr = state.create_project()
    f = tasks.OUTPUT_DIR / f"{pr['id']}_loop_a.mp4"; f.write_bytes(b"mp4")
    state.update_project(pr["id"], channel_id=cid_r, step=2, title="Deep Work",
                         files={"background": str(tmp / "bg.jpg"), "loop_a": str(f), "loop_a_model": "seedance_lite"},
                         loop_checks={"a": {"ok": verdict, "summary": "s", "reasons": ["The picture zooms in 2.0% during the clip"]}})
    html = client.get(f"/project/{pr['id']}").get_data(as_text=True)
    check(f"project page shows: {text}", text in html and (verdict or "zooms in 2.0%" in html))

# ── K. the review email ───────────────────────────────────────────────────
check("publish time is written in the channel's own time zone",
      notifications._local_time("2026-10-30T13:00:00Z", LA) == "Fri Oct 30, 6:00 AM (America/Los_Angeles)",
      notifications._local_time("2026-10-30T13:00:00Z", LA))
check("without a saved time zone the raw time is kept",
      notifications._local_time("2026-10-30T13:00:00Z", {}) == "2026-10-30T13:00:00Z")

# ── a run that crashes is failed where the owner sees it, not left "queued" ──
crash_ch = mk_channel("owner@x.test", "Crash Ch", **utc)
p_crash = state.create_project()["id"]
state.update_project(p_crash, channel_id=crash_ch, scheduled_date="2026-10-05", autopilot_state="queued")
real = (ap._due_projects, ap.run_project, ap._ensure_shells, ap._mark_missed, ap.ch.all_channels)
ap._due_projects = lambda cid, cfg, now=None: [p_crash] if cid == crash_ch else []
ap._ensure_shells = lambda *a, **k: None
ap._mark_missed = lambda *a, **k: []
ap.ch.all_channels = lambda: [{"id": crash_ch, "autopilot": dict(utc)}]
def boom(pid): raise AttributeError("'NoneType' object has no attribute 'get'")
ap.run_project = boom
ap.run_due_once()
ap._due_projects, ap.run_project, ap._ensure_shells, ap._mark_missed, ap.ch.all_channels = real
cp = state.get_project(p_crash)
check("a crashed run is marked failed with the reason in its log",
      cp.get("autopilot_state") == "failed" and "unexpected error" in cp["task"]["log"][-1], cp.get("autopilot_state"))

print(f"\n{passed} checks passed")
