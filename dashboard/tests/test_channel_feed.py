"""Run: .venv/bin/python dashboard/tests/test_channel_feed.py

The file the owner's CRM reads. Every store is a temp folder."""
import json, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-feed-"))
import channels as ch, state, music_library as ml, channel_feed as cf
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"; ml._SEEDS_FILE = tmp / "music_seeds.json"
cf.FEED_DIR = tmp / "feed"; cf.MANUAL_FILE = tmp / "manual.json"
NOW = datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc)
CHAN = {"id": "c1", "channel_name": "Mine", "channel_id": "UC1", "completed": True, "owner": "owner@x.test",
        "autopilot": {"enabled": True, "days": ["mon"], "time": "06:00", "timezone": "America/Los_Angeles"}}

def up(day, vid="v"):
    return {"scheduled_publish_at": f"{day}T14:00:00Z", "video_id": vid, "video_url": f"https://y/{vid}"}
PROJECTS = [
    {"id": "past", "scheduled_date": "2026-12-25", "autopilot_state": "done", "youtube": up("2026-12-25"), "seo": {"title": "Long title"}, "title": "Short"},
    {"id": "next", "scheduled_date": "2026-12-28", "autopilot_state": "done", "youtube": up("2026-12-28", "n"), "title": "Next"},
    {"id": "held", "scheduled_date": "2027-01-04", "autopilot_state": "held", "title": "Held", "ledger_total": 9.5,
     "manager": {"image": {"ok": False, "issues": ["Words do not match."]}, "upload": {"ok": True, "issues": []}}},
    {"id": "make", "scheduled_date": "2027-01-06", "autopilot_state": "running", "title": "Making"},
    {"id": "oldheld", "scheduled_date": "2026-12-21", "autopilot_state": "held", "title": "Old hold"},
    {"id": "ancient", "scheduled_date": "2026-10-01", "autopilot_state": "done", "youtube": up("2026-10-01"), "title": "Ancient"},
    {"id": "draft", "title": "No date"}]
state.projects_for_channel = lambda cid: PROJECTS
ch.all_channels = lambda: [CHAN, {"id": "c2", "completed": False}]
ch.get_channel = lambda cid: CHAN
tmp.joinpath("music_library_c1.json").write_text(json.dumps({"tracks": {
    "a.mp3": {"review": "ready"}, "b.mp3": {"review": "new"}, "c.mp3": {"review": "kept"}}}))
cf.MANUAL_FILE.write_text(json.dumps({"c1": [{"platform": "tiktok", "account": "@m", "at": "2026-12-28T01:00:00Z", "title": "One"},
                                             {"platform": "tiktok", "account": "@m", "at": "2026-12-30T01:00:00Z", "title": "Two"}]}))
passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

paths = cf.write_all(NOW); d = json.loads(paths[0].read_text()); by = {p["id"]: p for p in d["posts"]}
check("one file, for the finished channel only", [p.name for p in paths] == ["c1.json"])
check("no half-written files are left", [p.name for p in cf.FEED_DIR.iterdir()] == ["c1.json"])
check("a past upload is due, never called posted", by["past"]["status"] == "due")
check("the full title is used", by["past"]["title"] == "Long title")
check("a coming upload is scheduled at its own time", by["next"]["status"] == "scheduled" and by["next"]["at"] == "2026-12-28T14:00:00Z")
check("a video in production keeps its slot", by["make"]["status"] == "making" and by["make"]["at"] == "2027-01-06T14:00:00Z", by["make"])
check("old holds, old posts and drafts are left out", not {"oldheld", "ancient", "draft"} & set(by))
check("posts scheduled by hand are listed", [p["status"] for p in d["posts"] if p["source"] == "by_hand"] == ["due", "scheduled"])
check("posts are in time order", [p["at"] for p in d["posts"]] == sorted(p["at"] for p in d["posts"]))
hold = next(n for n in d["needs_you"] if n["kind"] == "held")
check("a hold says why and where to fix it", hold["why"] == "Words do not match." and hold["manage_url"].endswith("/project/held"))
check("only checked songs wait for the owner", next(n for n in d["needs_you"] if n["kind"] == "songs")["title"] == "1 song to listen to")
check("no email address or cost in the file", "owner@" not in paths[0].read_text() and "9.5" not in paths[0].read_text())
cf.MANUAL_FILE.write_text(json.dumps({"c1": [
    {"platform": "tiktok", "at": "2026-12-28T01:00:00Z", "title": "Seen", "posted": True},
    {"platform": "tiktok", "at": "2026-12-30T01:00:00Z", "title": "Early", "posted": True}]}))
check("posted only when seen live and its time has passed",
      [p["status"] for p in cf.build(CHAN, NOW)["posts"] if p["source"] == "by_hand"] == ["posted", "scheduled"])
cf.MANUAL_FILE.unlink()
check("works with no hand-made list", len(cf.build(CHAN, NOW)["posts"]) == 4)
print(f"all {passed} checks passed")
