"""Run: .venv/bin/python dashboard/tests/test_songs_page.py

New songs: checked, held for the owner, kept or rejected. Temp stores, songs
made with ffmpeg on the spot, no paid calls."""
import io, json, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-songs-"))
import channels as ch, state, auth, music_library as ml, tasks, live_stream as ls, song_check as sc
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
ch.music_dir = lambda cid: tmp / "music" / cid
state._PROJECTS_FILE = tmp / "projects.json"; ml._SEEDS_FILE = tmp / "music_seeds.json"; auth._USERS_FILE = tmp / "users.json"
ls.LIVE_DIR = tmp / "live"; ls.music_folder = ch.music_dir
(tmp / "users.json").write_text(json.dumps({"secret_key": "s", "users": {"a@x.test": {"plan": "starter"}, "b@x.test": {"plan": "starter"}}}))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")
def channel(owner):
    c = ch.create_channel(owner); c["channel_name"] = owner; c["completed"] = True
    cid = c.get("id") or c.get("channel_id"); ch.save_channel(cid, c); (tmp / "music" / cid).mkdir(parents=True); return cid
def approval(cid, on):
    c = ch.get_channel(cid); c["song_approval"] = on; ch.save_channel(cid, c)
def song(path, expr, secs=40):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=22050:d={secs}", "-q:a", "5", str(path)], check=True)
    return path
def wait(cid):
    for _ in range(200):
        if not sc.running(cid) and not sc.needed(cid): return
        time.sleep(.1)

GOOD = "0.5*sin(2*PI*60*t)*(0.35+0.65*exp(-9*mod(t,0.8)))+0.05*sin(2*PI*220*t)"
RING = "0.3*sin(2*PI*2500*t)+0.01*sin(2*PI*60*t)"
cid = channel("a@x.test"); other = channel("b@x.test"); mdir = ch.music_dir(cid)

# the measurements
good, ring = sc.measure(song(tmp / "good.mp3", GOOD)), sc.measure(song(tmp / "ring.mp3", RING))
check("a pulse is found", good["beat"] > .6, good)
check("bass and ringing are told apart", good["bass"] > 80 and good["ring"] < 5 and ring["bass"] < 5 and ring["ring"] > 95, (good, ring))
try: sc.measure(song(tmp / "short.mp3", GOOD, 5)); ok = False
except ValueError: ok = True
check("a short or broken file is refused", ok)
check("too few approved songs: no verdict", sc.limits([good] * 5) is None and sc.reasons(ring, None) == [])

# approval off: nothing changes for a channel
(mdir / "first.mp3").write_bytes((tmp / "good.mp3").read_bytes()); ml.scan(cid)
check("approval off: new songs are usable at once", [p.name for p in ml.usable_files(cid)] == ["first.mp3"])

# approval on
for i in range(24):
    (mdir / f"old {i}.mp3").write_bytes((tmp / "good.mp3").read_bytes())
ml.scan(cid); approval(cid, True)
check("songs already in the library stay usable", len(ml.usable_files(cid)) == 25)
(mdir / "loose.mp3").write_bytes((tmp / "good.mp3").read_bytes())
check("a file nobody indexed is not usable", "loose.mp3" not in [p.name for p in ml.usable_files(cid)])
ml.scan(cid)
(mdir / "Made Good.mp3").write_bytes((tmp / "good.mp3").read_bytes()); ml.add_generated(cid, mdir / "Made Good.mp3")
(mdir / "Made Ring.mp3").write_bytes((tmp / "ring.mp3").read_bytes()); ml.add_generated(cid, mdir / "Made Ring.mp3")
(mdir / "Broken.mp3").write_bytes(b"nope"); ml.add_generated(cid, mdir / "Broken.mp3")
check("three ways in, all wait", len(ml.usable_files(cid)) == 25 and len(ml.waiting(cid)) == 4)
sc.run(cid)
t = ml.load(cid)["tracks"]
check("a song like the others is ready to hear", t["Made Good.mp3"]["review"] == "ready", t["Made Good.mp3"])
check("a ringing song is held, with reasons", t["Made Ring.mp3"]["review"] == "held" and "ringing" in " ".join(t["Made Ring.mp3"]["review_note"]), t["Made Ring.mp3"])
check("a broken file is held", t["Broken.mp3"]["review"] == "held")
check("passing the check is not approval", len(ml.usable_files(cid)) == 25)
check("the live stream skips them too", len(ls.song_files(cid)) == 25)

# videos
calls = []
tasks._generate_stable_tracks = lambda *a, **k: calls.append(a) or 0
pid = state.create_project()["id"]; state.update_project(pid, channel_id=cid, title="Night Focus")
files, _n = tasks._ensure_tracks(pid, cid, 20)
check("a video gets only kept songs", len(files) >= 20 and _n == 20 and not {f.name for f in files} & set(ml.waiting(cid)))
try: tasks._ensure_tracks(pid, cid, 40); msg = ""
except RuntimeError as e: msg = str(e)
check("too few kept songs stops the video and buys nothing", "Songs page" in msg and not calls, msg)

# the page
import app as A
A.app.config["TESTING"] = True
def client(user, c):
    k = A.app.test_client()
    with k.session_transaction() as s: s["user"] = user; s["channel_id"] = c
    return k
a, b = client("a@x.test", cid), client("b@x.test", other)
v = a.get("/api/songs/review").get_json()
check("the lists are right", [s["title"] for s in v["ready"]] == ["Made Good", "loose"] and len(v["held"]) == 2 and len(v["in_use"]) == 25, v)
check("the page opens", a.get("/songs").status_code == 200)
check("another account cannot see or decide", b.get("/api/songs/review").get_json()["ready"] == [] and b.post("/api/songs/Made Good.mp3/keep").status_code == 404
      and b.get("/api/songs/Made Good.mp3").status_code == 404)
a.post("/api/songs/Made Good.mp3/keep"); a.post("/api/songs/loose.mp3/reject")
use = [p.name for p in ml.usable_files(cid)]
check("Keep lets videos use it, Reject does not", "Made Good.mp3" in use and "loose.mp3" not in use and (mdir / "loose.mp3").exists())
a.post("/api/songs/loose.mp3/restore")
check("putting one back sends it to be heard, not to a video", "loose.mp3" in ml.waiting(cid) and "loose.mp3" not in [p.name for p in ml.usable_files(cid)])
sc.run(cid)
check("a finished check never overrides the owner", ml.keep(cid, "loose.mp3") and not ml.set_fields(cid, "loose.mp3", only_if="new", review="held") and "loose.mp3" in [p.name for p in ml.usable_files(cid)])

def up(k, name, data): return k.post("/api/songs/upload", data={"song": (io.BytesIO(data), name)}, content_type="multipart/form-data")
r = up(a, "../../New Tide.mp3", (tmp / "good.mp3").read_bytes()).get_json()
check("an added song lands in this channel and waits", r["ok"] and r["name"] == "New Tide.mp3" and (mdir / "New Tide.mp3").exists() and "New Tide.mp3" in ml.waiting(cid), r)
check("the same name never overwrites", up(a, "New Tide.mp3", (tmp / "good.mp3").read_bytes()).get_json()["name"] == "New Tide 2.mp3")
check("a fake MP3 is refused", up(a, "x.mp3", b"hello").status_code == 400 and up(a, "x.exe", b"hello").status_code == 400
      and not (mdir / "x.mp3").exists() and not list(mdir.glob(".upload-*")))
up(b, "Theirs.mp3", (tmp / "good.mp3").read_bytes())
check("added songs wait even with approval off", "Theirs.mp3" in ml.waiting(other) and not (mdir / "Theirs.mp3").exists())
a.get("/api/songs/review"); wait(cid)
check("opening the page checks what is new", ml.load(cid)["tracks"]["New Tide.mp3"]["review"] == "ready", ml.load(cid)["tracks"]["New Tide.mp3"])
b.get("/api/songs/review"); wait(other)
print(f"\nall {passed} checks passed")
