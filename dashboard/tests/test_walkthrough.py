"""Run: .venv/bin/python dashboard/tests/test_walkthrough.py

The view-only replay of a finished video. Every store is a temp folder."""
import re, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-walk-"))
import json
from PIL import Image
import channels as ch, state, auth
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"; auth._USERS_FILE = tmp / "users.json"
(tmp / "users.json").write_text(json.dumps({"secret_key": "s", "users": {
    "owner@x.test": {"plan": "owner"}, "other@x.test": {"plan": "starter"}}}))
c = ch.create_channel("owner@x.test"); cid = c.get("id") or c.get("channel_id")
c["channel_name"] = "Mine"; c["completed"] = True; ch.save_channel(cid, c)      # before the app loads: it sets up a first channel when there is none
import app as A
A.app.config["TESTING"] = True
pid = state.create_project()["id"]; state.update_project(pid, channel_id=cid, title="Night Work")
def pic(name, color):
    f = tmp / name; Image.new("RGB", (64, 36), color).save(f); return str(f)
for i, color in enumerate(["red", "blue", "green", "white"], 1): pic(f"{pid}_candidate_{i}.jpg", color)
for n in ("loop.mp4", "1hr.mp4"): (tmp / f"{pid}_{n}").write_bytes(b"x")
FILES = {"raw_image": pic(f"{pid}_raw.jpg", (10, 10, 240)), "background": pic(f"{pid}_background.png", "blue"),
         "thumbnail": pic(f"{pid}_thumbnail.jpg", "blue"), "loop": str(tmp / f"{pid}_loop.mp4"), "final_video": str(tmp / f"{pid}_1hr.mp4")}
state.update_project(pid, files=FILES, status="done", step=4, song_config={"songs": ["/m/Deep Tide.mp3"]},
    seo={"title": "Long title", "description": "First line.\nSecond."}, task={"running": False, "log": ["Seedance on fal.ai ~$0.36"]},
    youtube={"scheduled_publish_at": "2026-12-30T14:00:00Z", "video_id": "v"})
passed = 0
def check(label, cond, info=""):
    global passed
    if not cond: print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")
def client(user):
    k = A.app.test_client()
    with k.session_transaction() as s: s["user"] = user; s["active_channel"] = cid; s["channel_id"] = cid
    return k
before = (tmp / "projects.json").read_text()
r = client("owner@x.test").get(f"/project/{pid}/walkthrough"); page = r.get_data(as_text=True)
check("the owner sees it", r.status_code == 200, r.status_code)
check("all four pictures, the used one marked", re.findall(r'<div class="(pick|)"><img', page) == ["", "pick", "", ""])
check("songs, title and first description line", "Deep Tide" in page and "Long title" in page and "First line." in page and "Second." not in page)
check("no supplier, cost or email on the page", not re.search(r"seedance|fal\.ai|\$0|suno|@x\.test", page, re.I))
check("nothing on it can change anything", not re.search(r"fetch\(|<form|method=|/step|go-back", page, re.I))
check("looking changes nothing", (tmp / "projects.json").read_text() == before)
check("another account cannot open it", client("other@x.test").get(f"/project/{pid}/walkthrough").status_code in (302, 403, 404))
Path(FILES["final_video"]).unlink()
check("an unfinished video has no walkthrough", client("owner@x.test").get(f"/project/{pid}/walkthrough").status_code == 404)
print(f"all {passed} checks passed")
