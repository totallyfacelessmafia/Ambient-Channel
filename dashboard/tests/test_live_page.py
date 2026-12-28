"""Run: .venv/bin/python dashboard/tests/test_live_page.py

The Live page and its buttons. Every store is a temp folder, YouTube is a
stub, and no streamer runs: a start only writes a request file."""
import json, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-livepage-"))
import channels as ch, state, auth, music_library as ml, tasks, live_stream as ls
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"; ml._SEEDS_FILE = tmp / "music_seeds.json"; auth._USERS_FILE = tmp / "users.json"
ls.LIVE_DIR = tmp / "live"; ls.music_folder = lambda cid: tmp / "music" / cid
(tmp / "users.json").write_text(json.dumps({"secret_key": "s", "users": {
    "owner@x.test": {"plan": "owner"}, "client@x.test": {"plan": "starter"}}}))
c = ch.create_channel("owner@x.test"); c["channel_name"] = "Mine"; c["completed"] = True
cid = c.get("id") or c.get("channel_id"); ch.save_channel(cid, c)

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

import app as A, branding, youtube_upload as yu
A.app.config["TESTING"] = True
yu.is_connected = lambda cid="": True
branding.sees_vendors = lambda e: e == "owner@x.test"
A._is_operator = lambda: A.session.get("user") == "owner@x.test"
scene = tmp / "abc_loop_a.mp4"; scene.write_bytes(b"x")
A._live_scenes = lambda cid: [{"path": str(scene), "file": scene.name, "label": "Night Villa"}]
(tmp / "music" / cid).mkdir(parents=True, exist_ok=True); (tmp / "music" / cid / "a.mp3").write_bytes(b"x")
(tmp / f"music_library_{cid}.json").write_text(json.dumps({"tracks": {"a.mp3": {"source": "stable_audio"}}}))

def client(user):
    k = A.app.test_client()
    with k.session_transaction() as s: s["user"] = user; s["active_channel"] = cid; s["channel_id"] = cid
    return k
o, x = client("owner@x.test"), client("client@x.test")
r = o.get("/live"); page = r.get_data(as_text=True)
check("the owner sees the page", r.status_code == 200 and "Night Villa" in page and "songs made in AmbiHub (1)" in page, r.status_code)
check("private is the first choice", page.index('value="private"') < page.index('value="public"'))
check("a client is sent home", x.get("/live").status_code == 302)
check("a client cannot start one", x.post(f"/api/live/{cid}/start", data={"scene": scene.name}).status_code == 403)
check("a scene not on the list is refused", o.post(f"/api/live/{cid}/start", data={"scene": "/etc/passwd"}).get_json()["ok"] is False)
check("opening a start link does nothing", o.get(f"/api/live/{cid}/start").status_code == 404 and ls.read_want(cid) == {})
j = o.post(f"/api/live/{cid}/start", data={"scene": scene.name, "hours": "24"}).get_json()
w = ls.read_want(cid)
check("start writes a private 24-hour request", j["ok"] and w["privacy"] == "private" and w["hours"] == 24, (j, w))
check("a second start is refused", o.post(f"/api/live/{cid}/start", data={"scene": scene.name}).get_json()["ok"] is False)
v = o.get(f"/api/live/{cid}/status").get_json()
check("shown as waiting for the service", v["active"] and v["state"] == "waiting" and not v["stale"], v)
ls._write(ls.folder(cid) / "status.json", {"run_id": w["run_id"], "state": "live", "live_since": ls._iso(),
          "updated_at": "2026-01-01T00:00:00+00:00", "privacy": "private", "viewers": 2, "reconnects": 0})
check("a silent service is called out", o.get(f"/api/live/{cid}/status").get_json()["stale"] is True)
check("stop asks for a stop", o.post(f"/api/live/{cid}/stop").get_json()["ok"] and ls.read_want(cid)["run"] is False
      and o.get(f"/api/live/{cid}/status").get_json()["stopping"])
print(f"\nall {passed} checks passed")
