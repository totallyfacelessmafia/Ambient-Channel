"""Run: .venv/bin/python dashboard/tests/test_live_stream.py

The live streamer with nothing real behind it: YouTube, Telegram and the
network are fakes. One part sends a few seconds of real video to a local file
to prove the picture loops and the sound keeps going."""
import json, subprocess, sys, tempfile, time
from datetime import timedelta
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
import numpy as np
import live_stream as ls

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

tmp = Path(tempfile.mkdtemp(prefix="ambihub-live-"))
ls.LIVE_DIR = tmp / "live"
import channels as ch
ch.music_library_file = lambda cid: tmp / f"lib_{cid}.json"
ls.music_folder = lambda cid: tmp / "music" / cid
import notifications
notifications.send_telegram = lambda t: (_ for _ in ()).throw(AssertionError("real Telegram"))

# ── songs ──
(tmp / "music" / "c1").mkdir(parents=True)
for n in ("a.mp3", "b.mp3", "old.mp3"):
    (tmp / "music" / "c1" / n).write_bytes(b"x")
(tmp / "lib_c1.json").write_text(json.dumps({"tracks": {
    "a.mp3": {"source": "stable_audio"}, "b.mp3": {"source": "stable_audio"},
    "gone.mp3": {"source": "stable_audio"}, "old.mp3": {"source": "library"},
    "bad.mp3": {"source": "library", "blocked": "owner dislikes it"}}}))
(tmp / "music" / "c1" / "bad.mp3").write_bytes(b"x")
check("only songs made here when asked", [p.name for p in ls.song_files("c1", "made_here")] == ["a.mp3", "b.mp3"])
check("the whole library by default, minus songs set aside", [p.name for p in ls.song_files("c1")] == ["a.mp3", "b.mp3", "old.mp3"])
check("another channel's songs are never used", ls.song_files("c2", "all") == [])

# ── requests ──
loop = tmp / "scene.mp4"; loop.write_bytes(b"x")
def refuses(**kw):
    try: ls.request_start("c1", **dict({"loop": str(loop)}, **kw)); return False
    except ValueError: return True
check("a missing scene is refused", refuses(loop=str(tmp / "no.mp4")))
check("an unknown privacy is refused", refuses(privacy="everyone"))
try: ls.folder("../x"); ok = False
except ValueError: ok = True
check("a bad channel id cannot leave the folder", ok)
w = ls.request_start("c1", str(loop))
check("private unless told otherwise", w["privacy"] == "private")
check("a second start is refused while one runs", refuses())
ls.request_stop("c1")
check("stopped before it began is not active", not ls.is_active("c1"))

# ── a second stream beside the main one ──
main = ls.request_start("c1", str(loop), privacy="public")
check("a slot has its own files", ls.folder("c1__lounge") == ls.folder("c1") / "lounge")
def slot_refuses(**kw):
    try: ls.request_start("c1__lounge", str(loop), **kw); return False
    except ValueError: return True
check("a public second stream may not reuse the main songs", slot_refuses(privacy="public", songs="all"))
check("nor start with no songs of its own", slot_refuses(privacy="public", songs="own"))
(tmp / "music" / "c1__lounge").mkdir(parents=True); (tmp / "music" / "c1__lounge" / "l.mp3").write_bytes(b"x")
check("its songs are its own", [p.name for p in ls.song_files("c1__lounge", "own")] == ["l.mp3"])
(tmp / "music" / "c1__lounge" / "b.mp3").write_bytes(b"x"); (tmp / "music" / "c1__lounge" / "bad.mp3").write_bytes(b"x")
check("a song given to the lounge leaves the main stream", [p.name for p in ls.song_files("c1")] == ["a.mp3", "old.mp3"])
check("a song set aside in the library is not played there either", [p.name for p in ls.song_files("c1__lounge", "own")] == ["b.mp3", "l.mp3"])
for n in ("b.mp3", "bad.mp3"): (tmp / "music" / "c1__lounge" / n).unlink()
check("and the main stream never plays them", "l.mp3" not in [p.name for p in ls.song_files("c1")])
ls.request_start("c1__lounge", str(loop), privacy="public", songs="own")
check("both can be active", ls.is_active("c1") and ls.is_active("c1__lounge") and ls.slots("c1") == ["lounge"])
ls.request_stop("c1__lounge")
check("stopping one leaves the other", ls.read_want("c1") == main and ls.is_active("c1") and not ls.is_active("c1__lounge"))
check("both use the channel's own YouTube sign-in", ls.YouTube("c1__lounge").cid == "c1")
picked = []
class OneRun:
    def __init__(self, cid, want): picked.append(cid)
    def go(self): ls._quit.set()
real_run, ls.Run = ls.Run, OneRun
real_popen0 = subprocess.Popen; subprocess.Popen = lambda *a, **k: None
ls._quit.clear(); ls.serve()
ls.request_stop("c1"); ls.request_start("c1__lounge", str(loop), privacy="public", songs="own")
ls._quit.clear(); ls.serve("lounge")
subprocess.Popen = real_popen0; ls.Run = real_run; ls._quit.clear(); ls.request_stop("c1__lounge")
check("each service only runs its own stream", picked == ["c1", "c1__lounge"], picked)

# ── shuffle and mix ──
songs = [Path(f"s{i}.mp3") for i in range(30)]
def tone(song):
    time.sleep(0.001); return np.full((ls.RATE * 13, 2), 1000 + int(song.stem[1:]), dtype=np.int16)
import random
r = ls.Radio(songs, random.Random(1), tone); r.stop = True
one, two = r.order(), r.order()
check("every song plays once per round", sorted(one) == sorted(songs) == sorted(two))
check("songs just heard do not open the next round", not set(one[-10:]) & set(two[:20]))
r = ls.Radio(songs[:3], random.Random(2), tone)
heard, got = [], b""
while len(heard) < 5:
    got += r.next_chunk()
    if not heard or heard[-1] != r.playing: heard.append(r.playing)
r.stop = True
pcm = np.frombuffer(got, dtype=np.int16).reshape(-1, 2)
check("the music goes on past the last song", len(heard) == 5, heard)
check("no gap or jump between songs", pcm[ls.RATE * 5:].min() > 900 and pcm.max() < 1600, (pcm[ls.RATE * 5:].min(), pcm.max()))
def broken(song): raise ls.LiveError("bad file")
r = ls.Radio(songs[:2], random.Random(3), broken)
try: r.next_chunk(); ok = False
except ls.LiveError: ok = True
check("all songs broken is reported, not a hang", ok)

# ── a real send, to a local file ──
src = tmp / "src.mp4"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=4",
                "-pix_fmt", "yuv420p", src], check=True)
ls.FILE_SECONDS = 4
pic = ls.stream_file("c1", src)
keys = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time,flags",
                       "-of", "csv=p=0", pic], capture_output=True, text=True).stdout.split()
k = [float(x.split(",")[0]) for x in keys if ",K" in x]
check("a keyframe every 2 seconds", k[:2] == [0.0, 2.0], k)
check("the picture is encoded once", ls.stream_file("c1", src).stat().st_mtime == pic.stat().st_mtime)
out = tmp / "SECRETKEY"
s = ls.Sender(pic, str(out), ls.Radio(songs, random.Random(4), tone))
time.sleep(11); trouble = s.problem(); s.close()
check("it keeps sending", trouble == "" and s.sent > 8, (trouble, s.sent, s.errors))
check("it sends in real time, not faster", s.sent < 13, s.sent)
pk = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=stream_index,dts_time", "-of", "csv=p=0", out],
                    capture_output=True, text=True).stdout.split()
for idx, name in (("0", "picture"), ("1", "sound")):
    d = [float(x.split(",")[1]) for x in pk if x.startswith(idx + ",")]
    gaps = [b - a for a, b in zip(d, d[1:])]
    check(f"{name}: no jump where the file loops", len(d) > 100 and min(gaps) >= 0 and max(gaps) < 0.1, (len(d), min(gaps), max(gaps)))
s = ls.Sender(pic, "rtmp://127.0.0.1:9/live2/SECRETKEY", ls.Radio(songs, random.Random(5), tone))
time.sleep(2)
check("a refused connection is noticed", "ffmpeg stopped" in s.problem(), s.problem())
check("the stream key is not in the error", "SECRETKEY" not in s.problem(), s.problem())
s.close()

# ── the encrypted relay, against a TLS server on this computer ──
import socket, ssl, threading
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", tmp / "k.pem", "-out", tmp / "c.pem",
                "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
srv = socket.create_server(("127.0.0.1", 0)); sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); sctx.load_cert_chain(tmp / "c.pem", tmp / "k.pem")
got_tls = []
def far():
    while True:
        try: c = sctx.wrap_socket(srv.accept()[0], server_side=True)
        except ssl.SSLError: continue
        except OSError: return
        n = 0
        while n < 3_000_000: n += len(c.recv(65536))
        got_tls.append(n); c.sendall(b"thanks"); c.close()
threading.Thread(target=far, daemon=True).start()
trust = ssl.create_default_context(cafile=str(tmp / "c.pem"))
rl = ls.Relay("localhost", srv.getsockname()[1], trust)
c = socket.create_connection(("127.0.0.1", rl.port)); c.sendall(b"v" * 3_000_000); c.settimeout(10)
check("the relay carries data both ways over TLS", c.recv(20) == b"thanks" and got_tls == [3_000_000], got_tls)
c.close(); rl.close()
rl = ls.Relay("localhost", srv.getsockname()[1])
c = socket.create_connection(("127.0.0.1", rl.port)); c.settimeout(10); 
check("a server that is not who it claims is refused", c.recv(5) == b"" and "ertificate" in rl.problem, rl.problem)
c.close(); rl.close()
seen = []
real_popen = subprocess.Popen
class Popen(real_popen):
    def __init__(self, cmd, **k): seen.append(cmd); super().__init__(cmd, **k)
subprocess.Popen = Popen
s = ls.Sender(pic, "rtmps://localhost:9/live2/SECRETKEY", ls.Radio(songs, random.Random(6), tone))
subprocess.Popen = real_popen; time.sleep(2)
check("encrypted streams go through the relay", seen[-1][-1].startswith("rtmp://127.0.0.1:"), seen[-1][-1])
check("and a dead far end is noticed", "ffmpeg stopped" in s.problem() and "SECRETKEY" not in s.problem(), s.problem())
s.close()

# ── a whole run ──
clock = {"t": 1000.0}
ls.time = type("T", (), {"monotonic": staticmethod(lambda: clock["t"]), "sleep": staticmethod(lambda s: None)})
base = ls._now(); ls._now = lambda: base + timedelta(seconds=clock["t"] - 1000)
class FakeYT:
    def __init__(self): self.made, self.calls, self.life, self.offline, self.privacy = 0, [], "ready", False, None
    def create(self, title, d, privacy): self.made += 1; self.privacy = privacy; return "B1", "S1"
    def label_ai(self, vid): self.labelled = vid
    def set_thumbnail(self, *a): raise RuntimeError("no")
    def address(self, sid):
        if self.offline: raise OSError("offline")
        return "rtmp://x/KEY"
    def check(self, b, s):
        return {"broadcast": self.life, "privacy": "private", "stream": "active", "health": "good", "issues": [], "viewers": 4}
    def go(self, b, to): self.calls.append(to); self.life = to
class FakeSender:
    dead, made = False, 0
    def __init__(self, *a): FakeSender.made += 1; self.t0, self.fatal = clock["t"], ""
    @property
    def sent(self): return clock["t"] - self.t0
    def problem(self): return "gone" if FakeSender.dead else ""
    def close(self): pass
class FakeRadio: playing, stop = "Song", False
ls.stream_file = lambda cid, l: Path("pic"); ls.sharp_loop = lambda cid, l: l

def run(want, script=lambda t: None):
    yt, alerts = script.__self__ if hasattr(script, "__self__") else FakeYT(), []
    def sleep(s): clock["t"] += s; script(clock["t"] - start, yt)
    start = clock["t"]; FakeSender.dead = False
    ls.Run("c1", want, yt, FakeSender, FakeRadio(), alerts.append, sleep).go()
    return yt, alerts, ls.read_status("c1")

yt, al, st = run(ls.request_start("c1", str(loop), hours=1), lambda t, y: None)
check("it goes live when auto-start does not fire, then ends", yt.calls == ["live", "complete"], yt.calls)
check("a 1-hour run ends after an hour", st["state"] == "ended" and "1-hour" in st["reason"] and 3500 < clock["t"] - 1000 < 3800, st)
check("the AI label is set on the new stream", getattr(yt, "labelled", "") == "B1")
check("told once on air and once ended", len(al) == 2 and "on air" in al[0] and "ended" in al[1], al)
check("viewers are kept for the average", ls.average_viewers("c1") == 4.0 and st["average"] == 4.0)
check("a finished run does not start again", not ls.is_active("c1"))

def drop(t, y):
    FakeSender.dead = 600 < t < 900
yt, al, st = run(ls.request_start("c1", str(loop), hours=1), drop)
check("a 5-minute drop keeps the same broadcast", yt.made == 1 and st["state"] == "ended")
check("counted as one reconnect", st["reconnects"] == 1, st["reconnects"])
check("alerted when down and when back", sum("down for 2" in a for a in al) == 1 and sum("back on" in a for a in al) == 1, al)

def blip(t, y): FakeSender.dead = 600 < t < 606
yt, al, st = run(ls.request_start("c1", str(loop), hours=1), blip)
check("a short blip is fixed quietly", st["reconnects"] == 1 and len(al) == 2, al)

def net(t, y): y.offline = FakeSender.dead = 600 < t < 1000
yt, al, st = run(ls.request_start("c1", str(loop), hours=1), net)
check("no internet: waits and comes back", st["state"] == "ended" and yt.made == 1 and any("back on" in a for a in al), al)

yt, al, st = run(ls.request_start("c1", str(loop)), lambda t, y: t > 5000 and ls.request_stop("c1"))
check("no hours: runs until stopped", st["reason"].startswith("Stopped by you") and yt.calls[-1] == "complete", st)
def studio(t, y):
    if t > 2000: y.life = "complete"
yt, al, st = run(ls.request_start("c1", str(loop)), studio)
check("ended in YouTube Studio: it stays ended", st["state"] == "ended" and "on YouTube" in st["reason"] and yt.calls == ["live"], (st, yt.calls))

# service restarted mid-stream
want = ls.request_start("c1", str(loop), hours=1)
def quit_at(t, y):
    if t > 1000: ls._quit.set()
yt, al, st = run(want, quit_at)
check("a service restart does not end the broadcast", st["state"] == "live" and "complete" not in yt.calls and ls.is_active("c1"), st)
ls._quit.clear(); clock["t"] += 600
al = []; yt.made = 0
def sl(s): clock["t"] += s
ls.Run("c1", want, yt, FakeSender, FakeRadio(), al.append, sl).go()
st = ls.read_status("c1")
check("after the restart it carries on with the same broadcast", yt.made == 0 and st["broadcast_id"] == "B1" and st["reconnects"] == 1, st)
check("and says it was down", any("was down for 10 min" in a for a in al), al)

class NoYT(FakeYT):
    def create(self, *a): raise ls.LiveError("YouTube is not connected for this channel.")
al = []; w = ls.request_start("c1", str(loop))
ls.Run("c1", w, NoYT(), FakeSender, FakeRadio(), al.append, sl).go()
check("a setup failure is reported and not repeated", ls.read_status("c1")["state"] == "failed" and len(al) == 1 and not ls.is_active("c1"), al)

# YouTube must not make it more visible than asked
class Call:
    def __init__(self, v): self.v = v
    def execute(self): return self.v
class Res:
    def __init__(self, v, log): self.v, self.log = v, log
    def insert(self, **k): self.log.append(("insert", k)); return Call(self.v)
    def delete(self, **k): self.log.append(("delete", k)); return Call({})
    def bind(self, **k): self.log.append(("bind", k)); return Call({})
calls = []
class Api:
    def liveStreams(self): return Res({"id": "S"}, calls)
    def liveBroadcasts(self): return Res({"id": "B", "status": {"privacyStatus": "public"}}, calls)
y = ls.YouTube("c1"); y._api = lambda: Api()
try: y.create("t", "", "private"); ok = False
except ls.LiveError: ok = True
check("wrong privacy from YouTube: removed, never started", ok and calls[-1] == ("delete", {"id": "B"}))
check("auto-stop is off so a drop does not end it", calls[1][1]["body"]["contentDetails"]["enableAutoStop"] is False)
print(f"\nall {passed} checks passed")
