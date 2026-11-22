"""Run: .venv/bin/python dashboard/tests/test_music_routes.py

Route-level checks through the Flask test client. Stores are redirected to a
temp dir BEFORE app is imported (its boot migrations run at import), and
Stable Audio is the same fake generator."""
import json, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repo root
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-music-routes-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tiers, tasks
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {
    "free@x.test": {"plan": "free"}, "starter@x.test": {"plan": "starter"},
    "owner@x.test": {"plan": "owner"}}}))

def mk_channel(owner, name):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True
    ch.save_channel(c["id"], c); return c["id"]
cid_free = mk_channel("free@x.test", "Free Ch")       # channels.json now exists:
cid_st   = mk_channel("starter@x.test", "Starter Ch")  # migrate_from_singleton is a no-op
cid_own  = mk_channel("owner@x.test", "Owner Ch")

import generate_assets as ga
calls = {"n": 0}
def fake_gen(output_mp3, prompt, duration=180.0, seed=None):
    calls["n"] += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=44100:cl=stereo", "-t", "0.2", "-q:a", "9", str(output_mp3)], check=True)
ga.generate_music_stable_audio = fake_gen
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))

import app as appmod
app = appmod.app
app.config["TESTING"] = True
client = app.test_client()

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

def login(user, cid):
    with client.session_transaction() as s:
        s["user"] = user; s["channel_id"] = cid

def mk_project(cid, count=18):
    p = state.create_project(); state.update_project(p["id"], channel_id=cid, title="Deep Work", song_config={"count": count}, step=3)
    return p["id"]

# Project page renders with the new music context
login("starter@x.test", cid_st); pid = mk_project(cid_st)
r = client.get(f"/project/{pid}")
html = r.get_data(as_text=True)
check("project page renders", r.status_code == 200, r.status_code)
check("page shows library count + per-video allowance", "in this channel's library" in html and "Your plan includes 5 more generated tracks" in html)
check("stale 30-60 minute copy is gone", "30&mdash;60" not in html and "takes a few minutes" not in html)

# Generate Music: starter request of 18 is clamped to the plan's 5
r = client.post(f"/project/{pid}/step2b/start", data={"suno_prompt": "lofi", "track_count": "18"})
j = r.get_json()
check("starter: generate accepted, clamped to 5", j["ok"] and j["count"] == 5 and j["provider"] == "stable_audio", j)
for _ in range(100):
    if not tasks.is_running(pid): break
    time.sleep(0.2)
p = state.get_project(pid)
check("5 tracks generated, ledgered $1.00, metered", calls["n"] == 5 and p["music_generated"] == 5 and p["ledger_total"] == 1.0 and p["status"] == "idle", (calls["n"], p.get("music_generated"), p.get("ledger_total"), p.get("status")))
r = client.post(f"/project/{pid}/step2b/start", data={"suno_prompt": "lofi"})
j = r.get_json()
check("starter: second request blocked (allowance used)", (not j["ok"]) and "Starter plan" in j["error"], j)

# Status endpoint
r = client.get("/api/songs/status"); j = r.get_json()
check("/api/songs/status totals", j["ok"] and j["total"] == 5 and j["generated"] == 5 and j["generated_cost_usd"] == 1.0 and j["starter_remaining"] == 20, j)

# Delete keeps the index in step
name = ml.track_files(cid_st)[0].name
r = client.post(f"/api/songs/{name}/delete"); 
check("delete removes file and record", r.get_json()["ok"] and name not in ml.load(cid_st)["tracks"] and ml.count(cid_st) == 4)

# Free user: first click allowed (4), then blocked
login("free@x.test", cid_free); pid_f = mk_project(cid_free)
before = calls["n"]
r = client.post(f"/project/{pid_f}/step2b/start", data={"suno_prompt": "x", "track_count": "30"}); j = r.get_json()
check("free: 30 requested -> 4 allowed", j["ok"] and j["count"] == 4, j)
for _ in range(100):
    if not tasks.is_running(pid_f): break
    time.sleep(0.2)
r = client.post(f"/project/{pid_f}/step2b/start", data={"suno_prompt": "x"}); j = r.get_json()
check("free: blocked after 4 ($0.80 cap per video)", (not j["ok"]) and "Free plan" in j["error"] and calls["n"] - before == 4, j)
r = client.get(f"/project/{pid_f}"); html = r.get_data(as_text=True)
check("free page shows the 4-track cap", 'max="4"' in html and "renders up to 4 per video" in html)

# Onboarding save seeds a paid channel once, never an owner channel
login("starter@x.test", cid_st)
before = calls["n"]
form = {"channel_name": "Starter Ch", "music_style": "lofi, warm, slow", "overlay_style": "default"}
r = client.post("/onboarding/save", data=form)
check("onboarding save redirects", r.status_code == 302)
check("starter: seeding started for the 16 missing tracks", tasks.music_seed_running(cid_st) or ml.seeding(cid_st)["total"] == 16, ml.seeding(cid_st))
for _ in range(50):   # the seed thread writes its status a moment after starting
    j = client.get("/api/songs/status").get_json()
    if j["seeding"]["total"] == 16: break
    time.sleep(0.1)
check("status reports the seeding run", j["seeding"]["total"] == 16, j["seeding"])
tasks._seed_threads[cid_st].join(120)
t = ml.totals(cid_st)
check("library now 20, starter allowance 4 left (16 used)", t["total"] == 20 and t["starter_remaining"] == 4 and calls["n"] - before == 16, t)
r = client.post("/onboarding/save", data=form)
check("saving again does not seed again (library full)", calls["n"] - before == 16 and not tasks.music_seed_running(cid_st))
rec = [v for v in ml.load(cid_st)["tracks"].values() if v["allowance"] == "starter"][0]
check("starter tracks attributed to the user, no project", rec["triggered_by"] == "starter@x.test" and rec["project_id"] == "")

login("owner@x.test", cid_own); before = calls["n"]
r = client.post("/onboarding/save", data={"channel_name": "Owner Ch", "overlay_style": "default"})
check("owner: onboarding never auto-spends", calls["n"] == before and not tasks.music_seed_running(cid_own))

login("free@x.test", cid_free); before = calls["n"]
r = client.post("/onboarding/save", data={"channel_name": "Free Ch", "overlay_style": "default"})
check("free: no starter soundtrack", calls["n"] == before)

print(f"\nALL {passed} ROUTE CHECKS PASSED  (sandbox {tmp})")
