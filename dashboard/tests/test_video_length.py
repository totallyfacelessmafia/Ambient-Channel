"""Run: .venv/bin/python dashboard/tests/test_video_length.py

Video length as a setting. Tracks are drawn least-used first and added until
the crossfaded mix reaches the target length, the SEO writer is told the real
length, and the schedule carries the setting through. Sandboxed: temp stores,
fake tracks with fake probed lengths, fake pipeline stages, no spend."""
import json, random, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-length-"))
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
    "owner@x.test": {"plan": "owner"}, "free@x.test": {"plan": "free"}}}))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

def mk_channel(owner, name, **autopilot_cfg):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True
    if autopilot_cfg:
        c["autopilot"] = dict(ch._channel_default()["autopilot"], **autopilot_cfg)
    ch.save_channel(c["id"], c); return c["id"]

# ── A. a small library with known lengths ─────────────────────────────────
cid = mk_channel("owner@x.test", "Length Ch")
LEN = {"a.mp3": 200, "b.mp3": 300, "c.mp3": 250, "d.mp3": 180, "e.mp3": 400, "f.mp3": 220}
mdir = ch.music_dir(cid); mdir.mkdir(parents=True, exist_ok=True)
for n in LEN:
    (mdir / n).write_bytes(b"mp3")
probes = {"n": 0}
real_probe = ml._probe_seconds
def fake_probe(p):
    probes["n"] += 1
    return float(LEN.get(Path(p).name, 0))
ml._probe_seconds = fake_probe
ml.scan(cid)
for _ in range(2):
    ml.record_use(cid, ["a.mp3", "b.mp3"])
ml.record_use(cid, ["c.mp3"])
files = ml.usable_files(cid)
check("six usable tracks", len(files) == 6)

order = [p.name for p in ml.least_used_first(cid, files, random.Random(1))]
check("never-used tracks come first", set(order[:3]) == {"d.mp3", "e.mp3", "f.mp3"}, order)
check("then the least played, most played last", order[3] == "c.mp3" and set(order[4:]) == {"a.mp3", "b.mp3"}, order)
orders = {tuple(p.name for p in ml.least_used_first(cid, files, random.Random(s))[:3]) for s in range(20)}
check("ties fall in a random order, so two videos do not start alike", len(orders) > 1, orders)

durs = ml.durations(cid, files)
check("lengths are probed once per track", probes["n"] == 6 and durs["e.mp3"] == 400.0, (probes, durs))
ml.durations(cid, files)
check("remembered lengths are not probed again", probes["n"] == 6, probes)
check("remembered in the library index", ml.load(cid)["tracks"]["e.mp3"]["duration_sec"] == 400.0)
(mdir / "broken.mp3").write_bytes(b"x"); ml.scan(cid)
d2 = ml.durations(cid, [mdir / "broken.mp3"])
check("a track that cannot be read is planned at the standard length and not remembered",
      d2["broken.mp3"] == float(ml.TRACK_SECONDS) and not ml.load(cid)["tracks"]["broken.mp3"].get("duration_sec"))
ml.remove(cid, "broken.mp3"); (mdir / "broken.mp3").unlink()
files = ml.usable_files(cid)

check("crossfaded playlist length", ml.playlist_seconds([200, 300], 2.0) == 498.0 and ml.playlist_seconds([], 2.0) == 0.0)

def mix_seconds(picked):
    return ml.playlist_seconds((LEN[p.name] for p in picked), 2.0)

picked = ml.pick_for_length(cid, files, 600, 2.0, random.Random(3))
check("tracks are added until the mix reaches the target", mix_seconds(picked) >= 600, mix_seconds(picked))
check("and not one more than needed", mix_seconds(picked[:-1]) < 600, mix_seconds(picked[:-1]))
used = {"a.mp3", "b.mp3", "c.mp3"}
check("never-used tracks are spent before any played one",
      not ({p.name for p in picked} & used) or {"d.mp3", "e.mp3", "f.mp3"} <= {p.name for p in picked}, [p.name for p in picked])
check("a target longer than the whole library returns every track", len(ml.pick_for_length(cid, files, 99999, 2.0)) == 6)

# ── B. the render step's choice ───────────────────────────────────────────
needs = ml.tracks_for(120 * 60, crossfade=2.0)
chosen = tasks._select_tracks(cid, files, needs, 120, 2.0)
check("with a length target and no plan cap, every track is used when the library falls short", len(chosen) == 6)
chosen = tasks._select_tracks(cid, files, needs, 10, 2.0)
check("a ten-minute target takes the first tracks that reach it", mix_seconds(chosen) >= 600 and len(chosen) <= 4, [p.name for p in chosen])
capped = tasks._select_tracks(cid, files, 2, 120, 2.0)
check("a plan cap below what the length needs wins over the length", len(capped) == 2 and not ({p.name for p in capped} & used), [p.name for p in capped])
by_count = tasks._select_tracks(cid, files, 3, 0, 2.0)
check("without a target, the track count still draws least-used first", len(by_count) == 3 and {p.name for p in by_count} == {"d.mp3", "e.mp3", "f.mp3"})
check("a count of zero means every track", len(tasks._select_tracks(cid, files, 0, 0, 2.0)) == 6)

# ── C. what the SEO writer is told ────────────────────────────────────────
import seo_research as sr
p = state.create_project()
state.update_project(p["id"], channel_id=cid, song_config={"songs": [str(f) for f in files], "crossfade_sec": 2.0, "count": 6})
check("length is measured from the rendered tracks", sr._video_minutes(state.get_project(p["id"])) == 26)
check("a target stands in before the render", sr._video_minutes({"song_config": {"target_minutes": 120}}) == 120)
check("a bare track count is read at the standard track length", sr._video_minutes({"song_config": {"count": 18}}) == 56)
check("nothing known means an hour", sr._video_minutes({}) == 60)
labels = {60: "1 Hour", 64: "1 Hour", 69: "69 Minutes", 90: "1.5 Hours", 93: "1.5 Hours", 122: "2 Hours",
          150: "2.5 Hours", 180: "3 Hours", 30: "30 Minutes", 45: "45 Minutes", 240: "4 Hours"}
bad = {m: sr._length_label(m) for m, want in labels.items() if sr._length_label(m) != want}
check("the title wording for each length", not bad, bad)
ev = sr.build_evidence(cid, ch.get_channel(cid), {"channel_id": cid, "song_config": {"target_minutes": 120}}, {})
check("the evidence pack carries the length and its wording",
      ev["this_video"]["length_minutes"] == 120 and ev["this_video"]["length_label"] == "2 Hours", ev["this_video"])
import seo_generator as sg
check("the writer is told to use that wording", "length_label" in sg.SYSTEM_PROMPT and "word for word" in sg.SYSTEM_PROMPT)

# ── D. the schedule carries the setting into the render ───────────────────
import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
import youtube_upload as yu
yu.is_connected = lambda cid="": True
yu.upload_video = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no real upload in tests"))
import notifications
notifications.notify_failed    = lambda pid, reason: {"ok": True}
notifications.notify_scheduled = lambda pid: {"ok": True}
import thumb_text
thumb_text._ask = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no writer in tests"))
import channel_manager as cm    # the manager has its own suite; these runs test other things
cm.image_gate = cm.upload_gate = lambda pid, log=print: {"ok": True}
import autopilot as ap

seen = {}
def f_step1(pid):
    state.update_project(pid, candidate_images=[str(tmp / "c1.jpg")], title_suggestions=["Deep Focus"], status="idle")
def f_select(pid, chosen):
    bg = tmp / f"{pid}_bg.jpg"; bg.write_bytes(b"jpg")
    state.update_project(pid, files={"background": str(bg)}, status="idle")
def f_title(pid, title, pos):
    state.update_project(pid, title=title, status="idle")
def f_slot(pid, slot, model):
    f = tasks.OUTPUT_DIR / f"{pid}_loop_a.mp4"; f.write_bytes(b"mp4")
    state.update_project(pid, status="idle", files={"loop_a": str(f), "loop": str(f), "loop_a_model": model},
                         loop_checks={"a": {"ok": True, "reasons": [], "summary": "ok"}})
def f_build(pid):
    seen["song_config"] = dict(state.get_project(pid)["song_config"])
    state.update_project(pid, song_config={"count": 31}, files={"final_video": str(tmp / f"{pid}_1hr.mp4")}, status="idle")
def f_seo(pid):
    state.update_project(pid, seo={"title": "T", "generated": True}, status="idle")
def f_upload(pid):
    state.update_project(pid, youtube={"upload_status": "done", "video_id": "FAKE"}, status="done")
tasks._run_step1, tasks._run_step1_select, tasks._run_step1_set_title = f_step1, f_select, f_title
tasks._run_step2_slot, tasks._run_step3 = f_slot, f_build
tasks._run_step4_seo, tasks._run_step4_upload = f_seo, f_upload

cid_r = mk_channel("owner@x.test", "Two Hour Ch", fresh_tracks=0, target_minutes=120)
pr = state.create_project(); state.update_project(pr["id"], channel_id=cid_r)
ok = ap.run_project(pr["id"]); pr = state.get_project(pr["id"])
check("the run finishes", ok and pr["autopilot_state"] == "done")
check("the render is handed the channel's length target", seen["song_config"].get("target_minutes") == 120, seen)
build = [e for e in pr.get("ledger", []) if e["stage"] == "build"]
check("the ledger records the tracks used and the target", build and "31-track" in build[0]["detail"] and "120-minute" in build[0]["detail"], build)

cid_o = mk_channel("owner@x.test", "Old Style Ch", fresh_tracks=0)
po = state.create_project(); state.update_project(po["id"], channel_id=cid_o)
ap.run_project(po["id"]); po = state.get_project(po["id"])
check("a schedule saved before the setting existed still renders by track count",
      seen["song_config"].get("target_minutes") == 0 and seen["song_config"].get("count") == 18, seen)

# ── E. the settings route and the Schedule page ───────────────────────────
import app as appmod
app = appmod.app; app.config["TESTING"] = True
client = app.test_client()
ap.wake = lambda: None
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid_r
post = lambda **data: client.post(f"/api/channel/{cid_r}/autopilot", data=data).get_json()
j = post(target_minutes="90")
check("the length is saved", j["ok"] and ch.get_channel(cid_r)["autopilot"]["target_minutes"] == 90, j)
j = post(target_minutes="999")
check("and kept within four hours", ch.get_channel(cid_r)["autopilot"]["target_minutes"] == 240)
post(target_minutes="120")
html = client.get("/schedule").get_data(as_text=True)
check("the Schedule page offers the length", 'id="sched-length"' in html and ">1 hour<" in html and ">3 hours<" in html)
check("with the channel's setting selected", 'value="120" selected>2 hours<' in html)
check("the page no longer assumes an hour", "rest of the hour" not in html)

# ── F. disk: sized to real files, checked before anything is spent ────────
check("a 2-hour render asks for 7 GB, not 16", tasks.render_space_needed_gb(120) == 7, tasks.render_space_needed_gb(120))
check("a 1-hour render asks for the 4 GB floor", tasks.render_space_needed_gb(60) == 4)
check("a 3-hour render scales up", tasks.render_space_needed_gb(180) == 11)
check("an old track-count schedule is sized from its tracks", tasks.render_space_needed_gb(0, 18) == 4)
import shutil, collections
real_du = shutil.disk_usage
DU = collections.namedtuple("DU", "total used free")
shutil.disk_usage = lambda p: DU(2e12, 2e12 - 1.2e9, 1.2e9)
spent = {"n": 0}
real_s1 = tasks._run_step1
tasks._run_step1 = lambda pid: spent.update(n=spent["n"] + 1)
pf = state.create_project(); state.update_project(pf["id"], channel_id=cid_r)
ok = ap.run_project(pf["id"]); pf = state.get_project(pf["id"])
shutil.disk_usage = real_du; tasks._run_step1 = real_s1
check("a full drive stops the run before any stage runs", not ok and spent["n"] == 0 and not pf.get("ledger"), pf.get("ledger"))
check("and says why, and that nothing was spent",
      any("not enough free disk" in l and "nothing was spent" in l for l in pf["task"]["log"]), pf["task"]["log"][-3:])

pc = state.create_project(); state.update_project(pc["id"], song_config={"target_minutes": 120})
check("a 2-hour build gets 3.5 hours before it is cut off", ap.stage_cap("build", pc["id"]) == 12600, ap.stage_cap("build", pc["id"]))
state.update_project(pc["id"], song_config={"target_minutes": 0, "count": 18})
check("a 1-hour build gets about 2 hours", ap.stage_cap("build", pc["id"]) == 6930, ap.stage_cap("build", pc["id"]))
check("other stages keep their caps", ap.stage_cap("seo", pc["id"]) == ap.STAGE_CAPS["seo"])

ml._probe_seconds = real_probe
print(f"\nall {passed} checks passed")
