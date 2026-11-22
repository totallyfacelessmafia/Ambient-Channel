"""Run: .venv/bin/python dashboard/tests/test_music_block.py

A track kept out of future videos (after a Content ID claim) is skipped by
the render's track selection but keeps its file and record. Sandboxed."""
import json, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-music-block-"))
import channels as ch, state, auth, music_library as ml, tasks
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"; ml._SEEDS_FILE = tmp / "seeds.json"; auth._USERS_FILE = tmp / "users.json"
(tmp / "users.json").write_text(json.dumps({"secret_key": "s", "users": {"owner@x.test": {"plan": "owner"}}}))
import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("no fal in tests"))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

c = ch.create_channel("owner@x.test"); c["channel_name"] = "C"; c["completed"] = True; ch.save_channel(c["id"], c); cid = c["id"]
for n in ("Midnight Drift.mp3", "Still Hush.mp3", "Neon Haze.mp3"):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.2", "-q:a", "9",
                    str(ch.music_dir(cid) / n)], check=True)
ml.scan(cid)
p = state.create_project(); state.update_project(p["id"], channel_id=cid, title="T"); pid = p["id"]

ml.block(cid, "Midnight Drift.mp3", "Content ID claim: Endless Calm (WMG on behalf of Naply)")
check("the track is recorded as blocked with its reason", ml.blocked(cid) == {"Midnight Drift.mp3": "Content ID claim: Endless Calm (WMG on behalf of Naply)"})
check("the file is still there", (ch.music_dir(cid) / "Midnight Drift.mp3").exists())
check("usable tracks leave it out", [f.name for f in ml.usable_files(cid)] == ["Neon Haze.mp3", "Still Hush.mp3"])
files, n = tasks._ensure_tracks(pid, cid, 2)
check("a render never picks it", "Midnight Drift.mp3" not in [f.name for f in files] and n == 2, [f.name for f in files])
log = " ".join(state.get_project(pid)["task"]["log"])
check("the project log says a track is kept out", "kept out of videos" in log and "Midnight Drift" in log)
try:
    tasks._ensure_tracks(pid, cid, 3); short_ok = False
except RuntimeError as e:
    short_ok = "has 2 track(s)" in str(e)
check("a blocked track does not count toward what the video needs", short_ok)
ml.unblock(cid, "Midnight Drift.mp3")
check("unblocking brings it back", ml.blocked(cid) == {} and len(ml.usable_files(cid)) == 3)

import app as appmod
appmod.app.config["TESTING"] = True
client = appmod.app.test_client()
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid
j = client.post("/api/songs/Midnight%20Drift.mp3/block", data={"reason": "claimed"}).get_json()
check("the block route works", j["ok"] and j["blocked"] == {"Midnight Drift.mp3": "claimed"})
j = client.get("/api/songs").get_json()
check("the songs list shows what is usable", j["total"] == 3 and j["usable"] == 2 and "Midnight Drift.mp3" in j["blocked"])
check("blocking a missing file is a 404", client.post("/api/songs/Nope.mp3/block").status_code == 404)
print(f"\n{passed} checks passed")
