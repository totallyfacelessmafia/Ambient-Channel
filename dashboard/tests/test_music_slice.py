"""Run: .venv/bin/python dashboard/tests/test_music_slice.py

Unit-level checks for the music library slice. No fal calls, no real state:
every store is redirected to a temp dir and Stable Audio is a fake that writes
a 0.2 s silent MP3 with ffmpeg."""
import json, subprocess, sys, tempfile, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repo root
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-music-test-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tiers, tasks
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
(tmp / "users.json").write_text(json.dumps({"users": {
    "free@x.test": {"plan": "free"}, "starter@x.test": {"plan": "starter"},
    "pro@x.test": {"plan": "pro"}, "owner@x.test": {"plan": "owner"}}}))
assert tiers.plan_of("starter@x.test") == "starter", tiers.plan_of("starter@x.test")

import generate_assets as ga
calls = {"n": 0, "fail_on": set(), "durations": []}
def fake_gen(output_mp3, prompt, duration=180.0, seed=None):
    calls["n"] += 1; calls["durations"].append(duration)
    if calls["n"] in calls["fail_on"]:
        raise RuntimeError("simulated fal failure")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=44100:cl=stereo", "-t", "0.2", "-q:a", "9", str(output_mp3)], check=True)
ga.generate_music_stable_audio = fake_gen
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))

def silent(path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=44100:cl=stereo", "-t", "0.2", "-q:a", "9", str(path)], check=True)

def mk_channel(owner, name):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True
    ch.save_channel(c["id"], c); return c["id"]

def mk_project(cid, count=18, title="Deep Work"):
    p = state.create_project(); state.update_project(p["id"], channel_id=cid, title=title, song_config={"count": count})
    return p["id"]

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

# A. duration math
check("20 tracks of 190 s fill an hour", ml.tracks_for() == 20, ml.tracks_for())
check("21 tracks of 180 s fill an hour", ml.tracks_for(track_seconds=180) == 21)
check("3 tracks of 180 s is about 9 min", abs((3*180 - 2*2) / 60 - 8.93) < 0.05)

# B. scan indexes existing files, ignores AppleDouble sidecars
cid = mk_channel("starter@x.test", "Starter Channel")
for n in ("Blue Midnight.mp3", "Algorithm Drift.mp3", "Absolute Zero.mp3"):
    silent(ch.music_dir(cid) / n)
(ch.music_dir(cid) / "._Blue Midnight.mp3").write_bytes(b"junk")
data = ml.scan(cid)
check("scan indexes 3 files as source=library", len(data["tracks"]) == 3 and all(r["source"] == "library" for r in data["tracks"].values()))
check("count skips ._ sidecars", ml.count(cid) == 3)
check("totals by_source", ml.totals(cid)["by_source"] == {"library": 3}, ml.totals(cid)["by_source"])

# C. tier semantics
pid_s = mk_project(cid)
check("starter: 5 fresh tracks per video", tiers.music_allowance("starter@x.test", pid_s) == 5)
check("starter: request of 18 clamps to 5", tiers.can_generate_music("starter@x.test", pid_s, 18) == (True, "", 5))
check("pro: full fresh = song count", tiers.fresh_tracks_allowed("pro@x.test", 18) == 18)
check("owner: unlimited", tiers.music_allowance("owner@x.test", pid_s) is None)
check("free: cap 4, 4 fresh", tiers.music_cap("free@x.test") == 4 and tiers.fresh_tracks_allowed("free@x.test", 18) == 4)
check("free/owner: no starter soundtrack; paid: yes", (not tiers.starter_soundtrack("free@x.test")) and (not tiers.starter_soundtrack("owner@x.test")) and tiers.starter_soundtrack("starter@x.test") and tiers.starter_soundtrack("pro@x.test"))
check("owner shortfall plan is all video allowance", tiers.shortfall_plan("owner@x.test", pid_s, cid, 7) == [("video", 7)])

# D. generator records, meters and ledgers actual saves
calls["fail_on"] = {2}
saved = tasks._generate_stable_tracks(cid, "style", 2, triggered_by="starter@x.test", allowance="video", pid=pid_s)
calls["fail_on"] = set()
p = state.get_project(pid_s)
check("one of two tracks failed -> saved 1", saved == 1)
check("project music_generated == 1", p.get("music_generated") == 1)
check("ledger has one $0.20 music entry", p["ledger"][0]["stage"] == "music" and p["ledger"][0]["est_cost"] == 0.2 and p["ledger_total"] == 0.2, p.get("ledger"))
check("library totals: generated 1, $0.20", ml.totals(cid)["generated"] == 1 and ml.totals(cid)["generated_cost_usd"] == 0.2)
check("tracks requested at 190 s", calls["durations"][-1] == 190.0)
rec = [r for r in ml.load(cid)["tracks"].values() if r["source"] == "stable_audio"][0]
check("record carries who/which/what", rec["triggered_by"] == "starter@x.test" and rec["project_id"] == pid_s and rec["allowance"] == "video" and rec["cost_usd"] == 0.2)
check("allowance left for this video: 4", tiers.music_allowance("starter@x.test", pid_s) == 4)

# E. shortfall guard: starter soundtrack covers the first hour
before = calls["n"]
files, n = tasks._ensure_tracks(pid_s, cid, 18)
check("guard generated the 14 missing tracks", calls["n"] - before == 14 and len(files) == 18 and n == 18, (calls["n"] - before, len(files), n))
check("...under the starter allowance (20 -> 6 left)", ml.starter_remaining(cid) == 6, ml.starter_remaining(cid))
p = state.get_project(pid_s)
check("...not against the video allowance", p["music_generated"] == 1)
check("...ledgered as starter soundtrack $2.80", p["ledger"][-1]["detail"] == "14 starter soundtrack tracks" and p["ledger"][-1]["est_cost"] == 2.8 and p["ledger_total"] == 3.0, p["ledger"][-1])
pid_s2 = mk_project(cid)
before = calls["n"]; files, n = tasks._ensure_tracks(pid_s2, cid, 18)
check("second video: library full, nothing generated", calls["n"] == before and len(files) == 18)
ml.record_use(cid, [f.name for f in files[:2]])
check("record_use counts plays", ml.load(cid)["tracks"][files[0].name]["use_count"] == 1)

# F. free tier: short preview, then blocked
cid_f = mk_channel("free@x.test", "Free Channel"); pid_f = mk_project(cid_f, 18)
before = calls["n"]; files, n = tasks._ensure_tracks(pid_f, cid_f, 18)
check("free: 18 requested -> 4 rendered, 4 generated", n == 4 and len(files) == 4 and calls["n"] - before == 4)
check("free: video allowance now exhausted", tiers.music_allowance("free@x.test", pid_f) == 0)
ok, why, cnt = tiers.can_generate_music("free@x.test", pid_f, 18)
check("free: Generate Music blocked with upgrade message", (not ok) and "Free plan" in why and cnt == 0, why)

# G. blocked BEFORE spending when neither allowance covers the gap
ml.set_seeding(cid, running=False)
with ml._lock:
    d = ml.load(cid); d["starter_tracks"] = 20; ml._save(cid, d)
state.update_project(pid_s, music_generated=5)
for f in ml.track_files(cid)[4:]:
    f.unlink()
ml.scan(cid)
before = calls["n"]
try:
    tasks._ensure_tracks(pid_s, cid, 18); check("guard should have raised", False)
except RuntimeError as e:
    check("guard refuses clearly, spends nothing", calls["n"] == before and "needs 18" in str(e) and "allows 0" in str(e), str(e))

# H. starter soundtrack seeding thread
cid_h = mk_channel("pro@x.test", "Pro Channel")
need = min(ml.starter_target() - ml.count(cid_h), ml.starter_remaining(cid_h))
check("new paid channel needs 20", need == 20)
check("seed starts", tasks.start_music_seed(cid_h, "lofi, warm", need, "pro@x.test"))
check("second start while running is refused", tasks.start_music_seed(cid_h, "lofi, warm", need, "pro@x.test") is False)
tasks._seed_threads[cid_h].join(120)
s = ml.seeding(cid_h); t = ml.totals(cid_h)
check("seed finished: 20 tracks, status done", (not s["running"]) and s["done"] == 20 and s["saved"] == 20 and s["error"] is None and ml.count(cid_h) == 20, s)
check("starter consumed and stamped", t["starter_remaining"] == 0 and t["starter_seeded_at"] and t["generated_cost_usd"] == 4.0, t)
pid_h = mk_project(cid_h, 20)
before = calls["n"]; files, n = tasks._ensure_tracks(pid_h, cid_h, 20)
check("pro first video renders from the seeded library", calls["n"] == before and len(files) == 20)
check("pro allowance = song count (20)", tiers.music_allowance("pro@x.test", pid_h) == 20)

# I. guard waits for an in-flight seed instead of double-generating
cid_i = mk_channel("starter@x.test", "Waiting Channel"); pid_i = mk_project(cid_i, 6)
before = calls["n"]
check("seed of 6 starts", tasks.start_music_seed(cid_i, "style", 6, "starter@x.test"))
files, n = tasks._ensure_tracks(pid_i, cid_i, 6)
check("guard waited, used the seeded 6, generated nothing extra", calls["n"] - before == 6 and len(files) == 6 and not tasks.music_seed_running(cid_i), (calls["n"] - before, len(files)))

# K. the hard rule: music is never reused across accounts
cid_a = mk_channel("starter@x.test", "Account A"); cid_b = mk_channel("pro@x.test", "Account B")
tasks._generate_stable_tracks(cid_a, "electronic, ambient, deep, slow, warm, instrumental", 5, triggered_by="a", allowance="starter")
tasks._generate_stable_tracks(cid_b, "electronic, ambient, deep, slow, warm, instrumental", 5, triggered_by="b", allowance="starter")
seeds_a = [r["seed"] for r in ml.load(cid_a)["tracks"].values()]
seeds_b = [r["seed"] for r in ml.load(cid_b)["tracks"].values()]
check("same default prompt, two accounts: every seed distinct", len(set(seeds_a + seeds_b)) == 10 and all(isinstance(x, int) for x in seeds_a + seeds_b), (seeds_a, seeds_b))
check("seeds come from the 31-bit space and are registered", all(1 <= x <= ml.SEED_MAX for x in seeds_a + seeds_b) and set(seeds_a + seeds_b) <= set(json.loads(ml._SEEDS_FILE.read_text())["used"]))
drawn = {ml.reserve_seed() for _ in range(300)}
check("300 reservations, 300 distinct seeds", len(drawn) == 300)
check("accounts' folders are disjoint", not ({f.name for f in ml.track_files(cid_a)} & {f.name for f in ml.track_files(cid_b)}) and ch.music_dir(cid_a) != ch.music_dir(cid_b))
pid_x = state.create_project()["id"]            # no channel_id at all
try:
    tasks._music_dir(pid_x); check("channel-less project must not get a shared folder", False)
except RuntimeError as e:
    check("channel-less project: no music dir, no shared fallback", "never shared" in str(e))
try:
    tasks._ensure_tracks(pid_x, "", 18); check("guard must refuse without a channel", False)
except RuntimeError as e:
    check("guard refuses a channel-less render", "never shared" in str(e))
check("no global music folder constant left in tasks", not hasattr(tasks, "MUSIC_DIR"))

# L. names: what the overlay shows must read like a title, never a seed
import re
cid_n = mk_channel("starter@x.test", "Named Channel")
silent(ch.music_dir(cid_n) / "Celestial Drift.mp3"); ml.scan(cid_n)
names = []
for _ in range(60):
    n = ml.ethereal_name(cid_n); names.append(n); silent(ch.music_dir(cid_n) / f"{n}.mp3"); ml.release_name(cid_n, n)
check("60 generated names, all distinct and title-cased", len(set(names)) == 60 and all(re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+( [IVX]+)?", n) for n in names), names[:5])
check("never collides with an existing track (case-insensitive)", "celestial drift" not in {n.lower() for n in names})
r1 = ml.ethereal_name(cid_n); r2 = ml.ethereal_name(cid_n)
check("two concurrent reservations differ", r1 != r2); ml.release_name(cid_n, r1); ml.release_name(cid_n, r2)
tasks._generate_stable_tracks(cid_n, "style", 1, triggered_by="n", allowance="video")
gen = [k for k, v in ml.load(cid_n)["tracks"].items() if v["source"] == "stable_audio"][0]
check("generated file carries an ethereal name, not a seed", not gen.startswith("stable_") and re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+( [IVX]+)?\.mp3", gen), gen)
seed_before = ml.load(cid_n)["tracks"][gen]["seed"]
new_name = ml.rename(cid_n, gen, "Aurora Veil")
check("rename moves file and record together, seed kept", new_name == "Aurora Veil.mp3" and (ch.music_dir(cid_n) / new_name).exists() and not (ch.music_dir(cid_n) / gen).exists() and ml.load(cid_n)["tracks"]["Aurora Veil.mp3"]["seed"] == seed_before and gen not in ml.load(cid_n)["tracks"])
ml.scan(cid_n)
check("scan after rename changes nothing", ml.load(cid_n)["tracks"]["Aurora Veil.mp3"]["source"] == "stable_audio")
try:
    ml.rename(cid_n, "Aurora Veil.mp3", "Celestial Drift"); check("rename onto an existing name must fail", False)
except FileExistsError:
    check("rename refuses to overwrite another track", True)
check("no pending names left over", not ml._pending_names.get(cid_n))

# J. housekeeping
ml.remove(cid_h, files[0].name)
check("remove drops the record", files[0].name not in ml.load(cid_h)["tracks"])
ml.set_seeding(cid_h, running=True)
ml.scan_all()
check("boot scan clears a seeding run cut off by a restart", (not ml.seeding(cid_h)["running"]) and "restart" in ml.seeding(cid_h)["error"])
check("fake generator was the only generator used", calls["n"] > 0)
print(f"\nALL {passed} CHECKS PASSED  (sandbox {tmp})")
