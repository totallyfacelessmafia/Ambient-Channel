"""
live_stream.py: round-the-clock YouTube live streams of a villa scene.

A channel has one main stream, and can have more in named slots ("lounge").
Each slot is its own service with its own files (live/<channel id>/<slot>/), so
nothing done to one stream can cut another. Everywhere below, `cid` may be a
plain channel id (the main stream) or "<channel id>__<slot>".

It runs as its own service (scripts/install_live.sh), not inside the
dashboard: a dashboard crash or restart must never cut a stream that is on
the air. The two only talk through small files in live/<channel id>/:

  want.json     written by the dashboard: run or stop, scene, title, who can see it
  status.json   written by the streamer: state, viewers, reconnects, song
  history.csv   one line per check: time, viewers, YouTube's health verdict

How a stream is made:
  picture  the approved loop, encoded ONCE for live (keyframe every 2 s, no
           B-frames) and then sent as it is, so it costs almost no CPU.
  sound    songs from this channel's own library, shuffled, evened out in
           loudness and crossfaded, decoded one ahead. Never ends.
  ffmpeg   joins the two and sends them. If it stops or stalls it is started
           again and YouTube carries on with the same broadcast (auto-stop is
           off). Down for 2 minutes: Telegram. Back: Telegram.

The stream key is read from YouTube when needed. It is never saved or logged.
"""

import csv
import json
import os
import queue
import random
import re
import signal
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT     = Path(__file__).resolve().parents[1]
LIVE_DIR = ROOT / "live"

FPS, KEY_SEC   = 24, 2
VIDEO_KBPS     = 6000
FILE_SECONDS   = 300          # the picture file is the loop repeated to about this long
RATE           = 44100
CROSSFADE_SEC  = 4
LOUDNESS       = -16.0
STALL_SEC      = 25           # no progress for this long: start ffmpeg again
DOWN_ALERT_SEC = 120
CHECK_SEC      = 300          # YouTube checks; three small reads each
BACKOFF        = (2, 5, 10, 20, 30, 60)
PRIVACY        = ("private", "unlisted", "public")
SONG_SETS      = ("made_here", "all", "own")   # own: only the files in this slot's music folder
FINISHED       = ("ended", "failed")
DEFAULT_TITLE  = "Deep Work Music for Work, Study & Coding | 24/7 Night Villa"


class LiveError(RuntimeError):
    """Something a retry will not fix. The text is shown to the owner."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt=None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def seconds_since(iso: str | None) -> float:
    try:
        return (_now() - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


# ---------------------------------------------------------------------------
# The two files
# ---------------------------------------------------------------------------

def split_key(key: str) -> tuple:
    """("ch_1", "lounge") from "ch_1__lounge"; the slot is empty for the main stream."""
    cid, _, slot = (key or "").partition("__")
    return cid, slot


def folder(cid: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", cid or ""):
        raise ValueError("bad channel id")
    base, slot = split_key(cid)
    return LIVE_DIR / base / slot if slot else LIVE_DIR / base


def slots(cid: str) -> list:
    """The extra streams this channel has been given, by name."""
    return sorted(f.parent.name for f in folder(cid).glob("*/want.json"))


def _read(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def read_want(cid: str) -> dict:
    return _read(folder(cid) / "want.json")


def read_status(cid: str) -> dict:
    return _read(folder(cid) / "status.json")


def is_active(cid: str) -> bool:
    """A run was asked for and has not finished."""
    w, s = read_want(cid), read_status(cid)
    if not w.get("run_id"):
        return False
    done = s.get("run_id") == w["run_id"] and s.get("state") in FINISHED
    if done:
        return False
    # Stopped before the streamer ever picked it up: nothing to finish.
    return bool(w.get("run")) or s.get("run_id") == w["run_id"]


def request_start(cid: str, loop: str, title: str = "", privacy: str = "private",
                  hours: float = 0, songs: str = "all", description: str = "",
                  thumbnail: str = "") -> dict:
    """Ask for a stream. hours=0 runs until stopped."""
    if privacy not in PRIVACY:
        raise ValueError("Choose private, unlisted or public.")
    if songs not in SONG_SETS:
        raise ValueError("Unknown song choice.")
    if not Path(loop or "").exists():
        raise ValueError("That scene's file is missing.")
    if is_active(cid):
        raise ValueError("A stream is already running. Stop it first.")
    if split_key(cid)[1] and privacy != "private" and songs != "own":
        raise ValueError("A second stream needs its own songs before others can see it.")
    if not song_files(cid, songs):
        raise ValueError("There are no songs to play.")
    w = {"run_id": uuid.uuid4().hex[:10], "run": True, "loop": str(loop),
         "title": (title or DEFAULT_TITLE).strip()[:100], "description": description,
         "privacy": privacy, "hours": max(0.0, float(hours or 0)), "songs": songs,
         "thumbnail": thumbnail, "asked_at": _iso()}
    _write(folder(cid) / "want.json", w)
    return w


def request_stop(cid: str) -> bool:
    w = read_want(cid)
    if not w.get("run"):
        return False
    _write(folder(cid) / "want.json", dict(w, run=False, stop_asked_at=_iso()))
    return True


def average_viewers(cid: str, days: float = 7, run_id: str = "") -> float | None:
    """Average people watching over the last `days`, for one run or all."""
    since, seen = _iso(_now() - timedelta(days=days)), []
    try:
        with (folder(cid) / "history.csv").open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["at"] >= since and (not run_id or r["run_id"] == run_id):
                    seen.append(int(r["viewers"] or 0))
    except (OSError, ValueError, KeyError):
        return None
    return round(sum(seen) / len(seen), 1) if seen else None


# ---------------------------------------------------------------------------
# Picture
# ---------------------------------------------------------------------------

def _ff(cmd: list, what: str, limit: int = 1800) -> str:
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                           timeout=limit, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise LiveError(f"{what} took too long")
    if r.returncode != 0:
        raise LiveError(f"{what} failed: {(r.stderr or '').strip()[-200:]}")
    return r.stdout


def sharp_loop(cid: str, loop: Path) -> Path:
    """The 1080p copy of a loop, made once and kept. Falls back to the loop."""
    if loop.stem.endswith("_hd"):
        return loop
    out = folder(cid) / f"{loop.stem}_hd.mp4"
    if out.exists():
        return out
    import video_upscale as vu
    raw = loop.with_name(loop.stem + "_raw.mp4")
    try:
        log("sharpening the scene (about 20 minutes, once)")
        return vu.upscale_loop(raw, loop, out, log=log)
    except Exception as exc:  # noqa: BLE001  a softer picture beats no stream
        log(f"scene not sharpened: {exc}")
        return loop


def stream_file(cid: str, loop: Path) -> Path:
    """The loop encoded for live, about FILE_SECONDS long, made once."""
    out = folder(cid) / f"{loop.stem}_live{VIDEO_KBPS}.mp4"
    if out.exists() and out.stat().st_mtime >= loop.stat().st_mtime:
        return out
    dur = float(_ff(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", loop],
                    "reading the scene").strip() or 0)
    if dur <= 0:
        raise LiveError("the scene file could not be read")
    out.parent.mkdir(parents=True, exist_ok=True)
    part, gop = out.with_suffix(".part.mp4"), FPS * KEY_SEC
    log("encoding the scene for live")
    _ff(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", max(0, round(FILE_SECONDS / dur) - 1), "-i", loop,
         "-an", "-vf", f"scale=1920:1080:flags=lanczos,setsar=1,fps={FPS},format=yuv420p",
         "-c:v", "libx264", "-preset", "medium", "-profile:v", "high",
         "-b:v", f"{VIDEO_KBPS}k", "-minrate", f"{VIDEO_KBPS}k", "-maxrate", f"{VIDEO_KBPS}k",
         "-bufsize", f"{VIDEO_KBPS * 2}k", "-x264-params", f"nal-hrd=cbr:keyint={gop}:min-keyint={gop}:scenecut=0:bframes=0",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", part], "encoding the scene")
    os.replace(part, out)
    return out


# ---------------------------------------------------------------------------
# Sound
# ---------------------------------------------------------------------------

def song_files(cid: str, which: str = "all") -> list:
    """This channel's own songs, minus any set aside in the library. made_here:
    only those AmbiHub generated. own: the songs kept for this stream alone, which
    no other stream plays. Never another channel's."""
    import channels as ch
    import music_library as ml
    base  = split_key(cid)[0]
    index = _read(Path(ch.music_library_file(base))).get("tracks") or {}
    rows  = index.items() if isinstance(index, dict) else [(t.get("file"), t) for t in index]
    out, kept_out = [], {str(n).lower() for n, t in rows if not ml.may_use(t)}
    if which == "own":
        return sorted(p for p in music_folder(cid).glob("*.mp3")
                      if not p.name.startswith("._") and p.name.lower() not in kept_out)
    # Songs handed to a second stream are not played on this one as well.
    kept_out |= {p.name.lower() for p in music_folder(base).parent.glob(f"{base}__*/*.mp3")}
    for name, t in rows:
        if not name or str(name).lower() in kept_out or (which == "made_here" and (t or {}).get("source") not in ("stable_audio", "beatoven")):
            continue
        p = music_folder(base) / Path(str(name)).name
        if p.exists():
            out.append(p)
    return sorted(out)


def music_folder(cid: str) -> Path:
    return ROOT / "music" / cid


def _gain(song: Path) -> float:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(song), "-vn", "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=120)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    return max(-20.0, min(12.0, LOUDNESS - float(m[-1]))) if m else 0.0


def decode(song: Path):
    """One song as int16 stereo, evened out, with a silent start trimmed."""
    import numpy as np
    af = (f"silenceremove=start_periods=1:start_threshold=-50dB,volume={_gain(song):.1f}dB,"
          "alimiter=limit=0.89:level=0")
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-i", str(song), "-vn", "-af", af,
                        "-ar", str(RATE), "-ac", "2", "-f", "s16le", "-"], capture_output=True, timeout=180)
    pcm = np.frombuffer(r.stdout[:len(r.stdout) // 4 * 4], dtype=np.int16).reshape(-1, 2)
    if r.returncode != 0 or len(pcm) < RATE * 3 * CROSSFADE_SEC:
        raise LiveError(f"could not play {song.name}")
    return pcm


class Radio:
    """Endless shuffled, crossfaded music. Keeps its place across reconnects."""

    def __init__(self, songs: list, rng=None, decoder=decode):
        if not songs:
            raise LiveError("there are no songs to play")
        self.songs, self.rng, self.decoder = list(songs), rng or random.Random(), decoder
        self.playing, self.played, self.stop = "", 0, False
        self._last: list = []
        self._lock = threading.Lock()
        self._ready: queue.Queue = queue.Queue(maxsize=1)
        self._chunks = self._mix()
        threading.Thread(target=self._decode_ahead, daemon=True, name="live-decode").start()

    def order(self) -> list:
        """A new shuffle. Songs heard at the end of the last round do not open this one."""
        o = self.songs[:]
        self.rng.shuffle(o)
        keep = min(len(o) // 3, 10)
        recent = set(self._last[-keep:]) if keep else set()
        o = [s for s in o if s not in recent] + [s for s in o if s in recent]
        self._last = o
        return o

    def _decode_ahead(self) -> None:
        bad = 0
        while not self.stop:
            for s in self.order():
                if self.stop:
                    return
                try:
                    item = (s, self.decoder(s)); bad = 0
                except Exception as exc:  # noqa: BLE001  skip a broken song
                    log(f"skipping a song: {exc}"); bad += 1
                    if bad >= max(5, len(self.songs)):
                        self._ready.put((None, None)); return
                    continue
                self._ready.put(item)

    def _mix(self):
        import numpy as np
        n = RATE * CROSSFADE_SEC
        t = np.linspace(0, np.pi / 2, n, dtype=np.float32)[:, None]
        rise, fall, tail = np.sin(t), np.cos(t), None
        while True:
            song, pcm = self._ready.get()
            if song is None:
                raise LiveError("none of the songs could be played")
            self.playing = Path(song).stem; self.played += 1
            head = pcm[:n].astype(np.float32)
            head = head * rise + tail * fall if tail is not None else head
            yield np.clip(head, -32768, 32767).astype(np.int16).tobytes()
            body = pcm[n:-n]
            for i in range(0, len(body), RATE):
                yield body[i:i + RATE].tobytes()
            tail = pcm[-n:].astype(np.float32)

    def next_chunk(self) -> bytes:
        with self._lock:
            return next(self._chunks)


# ---------------------------------------------------------------------------
# YouTube
# ---------------------------------------------------------------------------

class YouTube:
    def __init__(self, cid: str):
        self.cid = split_key(cid)[0]

    def _api(self):
        import youtube_upload as yu
        from googleapiclient.discovery import build
        creds = yu._get_valid_credentials(self.cid)
        if creds is None:
            raise LiveError("YouTube is not connected for this channel.")
        return build("youtube", "v3", credentials=creds, cache_discovery=False)

    def create(self, title: str, description: str, privacy: str) -> tuple:
        """A new broadcast and its stream, joined. Returns (broadcast id, stream id)."""
        yt = self._api()
        s = yt.liveStreams().insert(part="snippet,cdn,contentDetails", body={
            "snippet": {"title": f"AmbiHub {title}"[:128]},
            "cdn": {"ingestionType": "rtmp", "resolution": "1080p", "frameRate": "30fps"},
            "contentDetails": {"isReusable": True}}).execute()
        b = yt.liveBroadcasts().insert(part="snippet,status,contentDetails", body={
            "snippet": {"title": title, "description": description, "scheduledStartTime": _iso()},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
            "contentDetails": {"enableAutoStart": True, "enableAutoStop": False, "enableDvr": True,
                               "recordFromStart": True, "latencyPreference": "normal",
                               "monitorStream": {"enableMonitorStream": False}}}).execute()
        got = b.get("status", {}).get("privacyStatus")
        if got != privacy:
            yt.liveBroadcasts().delete(id=b["id"]).execute()
            raise LiveError(f"YouTube made the stream {got}, not {privacy}, so it was not started")
        yt.liveBroadcasts().bind(id=b["id"], part="id", streamId=s["id"]).execute()
        return b["id"], s["id"]

    def label_ai(self, video_id: str) -> None:
        """Turn on YouTube's altered or synthetic content label: the scenes are
        AI made and look real. The rest of the status is sent back unchanged."""
        yt = self._api()
        items = yt.videos().list(part="status", id=video_id).execute().get("items") or []
        if not items:
            raise LiveError("the stream's video was not found")
        keep = ("privacyStatus", "embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids")
        st = {k: v for k, v in items[0]["status"].items() if k in keep}
        yt.videos().update(part="status", body={"id": video_id, "status": dict(st, containsSyntheticMedia=True)}).execute()

    def set_thumbnail(self, video_id: str, path: str) -> None:
        from googleapiclient.http import MediaFileUpload
        self._api().thumbnails().set(videoId=video_id, media_body=MediaFileUpload(path)).execute()

    def address(self, stream_id: str) -> str:
        items = self._api().liveStreams().list(part="cdn", id=stream_id).execute().get("items") or []
        if not items:
            raise LiveError("the stream no longer exists on YouTube")
        i = items[0]["cdn"]["ingestionInfo"]
        return f"{i.get('rtmpsIngestionAddress') or i['ingestionAddress']}/{i['streamName']}"

    def check(self, broadcast_id: str, stream_id: str) -> dict:
        yt = self._api()
        b = (yt.liveBroadcasts().list(part="status", id=broadcast_id).execute().get("items") or [{}])[0]
        s = (yt.liveStreams().list(part="status", id=stream_id).execute().get("items") or [{}])[0]
        v = (yt.videos().list(part="liveStreamingDetails", id=broadcast_id).execute().get("items") or [{}])[0]
        st, h = s.get("status", {}), s.get("status", {}).get("healthStatus", {})
        return {"broadcast": b.get("status", {}).get("lifeCycleStatus", "gone"),
                "privacy": b.get("status", {}).get("privacyStatus", ""),
                "stream": st.get("streamStatus", ""), "health": h.get("status", ""),
                "issues": [i.get("type", "") for i in h.get("configurationIssues") or []],
                "viewers": int(v.get("liveStreamingDetails", {}).get("concurrentViewers", 0))}

    def go(self, broadcast_id: str, to: str) -> None:
        self._api().liveBroadcasts().transition(broadcastStatus=to, id=broadcast_id, part="status").execute()


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

class Relay:
    """Encrypts the stream on its way out. The macOS build of ffmpeg freezes on
    rtmps:// as soon as YouTube accepts the key (its TLS read never returns),
    and plain rtmp:// would send the key in the clear. So ffmpeg sends to this
    relay on this computer only, and the relay talks TLS to YouTube."""

    def __init__(self, host: str, port: int = 443, tls=None):
        import asyncio
        import ssl
        self.host, self.remote, self.tls = host, port, tls or ssl.create_default_context()
        self.port, self.problem = 0, ""
        self.loop, ready = asyncio.new_event_loop(), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True, name="live-relay")
        self._thread.start()
        if not ready.wait(10) or not self.port:
            raise OSError("the relay did not start")

    def _run(self, ready):
        import asyncio

        async def copy(r, w):
            while data := await r.read(65536):
                w.write(data)
                await w.drain()

        async def serve_one(r, w):
            up = None
            try:
                ur, up = await asyncio.wait_for(asyncio.open_connection(
                    self.host, self.remote, ssl=self.tls, server_hostname=self.host), 15)
                tasks = [asyncio.ensure_future(copy(r, up)), asyncio.ensure_future(copy(ur, w))]
                done, left = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in left:
                    t.cancel()
                for t in done:
                    t.result()
            except (OSError, asyncio.TimeoutError) as exc:
                self.problem = f"{type(exc).__name__}: {exc}"[:200]
            finally:
                for x in (w, up):
                    if x:
                        x.close()

        async def start():
            self._server = await asyncio.start_server(serve_one, "127.0.0.1", 0)
            self.port = self._server.sockets[0].getsockname()[1]
            ready.set()

        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(start())
            self.loop.run_forever()
            for t in asyncio.all_tasks(self.loop):
                t.cancel()
            self.loop.run_until_complete(asyncio.sleep(0.1))
        finally:
            ready.set()
            self.loop.close()

    def close(self):
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._server.close)
            self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(5)


def send_cmd(picture: Path, target: str) -> list:
    return ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostats", "-progress", "pipe:1",
            "-re", "-stream_loop", "-1", "-i", str(picture),
            "-thread_queue_size", "1024", "-f", "s16le", "-ar", str(RATE), "-ac", "2", "-i", "pipe:0",
            "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
            "-shortest", "-f", "flv", "-flvflags", "no_duration_filesize", target]


class Sender:
    """One ffmpeg process, its music feed and its pulse."""

    def __init__(self, picture: Path, target: str, radio: Radio):
        self.secret, self.radio = target.rsplit("/", 1)[-1], radio
        self.started = self.pulse = time.monotonic()
        self.sent, self.errors, self.fatal, self.relay = 0.0, [], "", None
        if target.startswith("rtmps://"):
            host, path = target[len("rtmps://"):].split("/", 1)
            name, _, port = host.partition(":")
            self.relay = Relay(name, int(port or 443))
            target = f"rtmp://127.0.0.1:{self.relay.port}/{path}"
        self.proc = subprocess.Popen(send_cmd(picture, target), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._threads = [threading.Thread(target=f, daemon=True) for f in (self._feed, self._progress, self._stderr)]
        for t in self._threads:
            t.start()

    def _feed(self):
        try:
            while True:
                self.proc.stdin.write(self.radio.next_chunk())
        except LiveError as exc:
            self.fatal = str(exc)
        except (OSError, ValueError):
            pass
        except Exception as exc:  # noqa: BLE001
            self.fatal = f"the music stopped: {exc}"

    def _progress(self):
        for line in self.proc.stdout:
            if line.startswith(b"out_time_us="):
                try:
                    at = int(line.split(b"=")[1]) / 1e6
                except ValueError:
                    continue
                if at > self.sent:
                    self.sent, self.pulse = at, time.monotonic()

    def _stderr(self):
        for line in self.proc.stderr:
            text = line.decode("utf-8", "replace").strip().replace(self.secret, "[key]")
            self.errors = (self.errors + [text])[-5:]

    def problem(self) -> str:
        if self.proc.poll() is not None:
            return f"ffmpeg stopped ({self.proc.returncode}): {' / '.join(self.errors[-2:] + ([self.relay.problem] if self.relay and self.relay.problem else []))}"
        if time.monotonic() - self.pulse > STALL_SEC:
            return "nothing was sent for a while"
        return ""

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                self.proc.kill(); self.proc.wait(5)
        if self.relay:
            self.relay.close()
        self._threads[0].join(5)          # the next sender must not share the music with this one


# ---------------------------------------------------------------------------
# One run, start to finish
# ---------------------------------------------------------------------------

_quit = threading.Event()        # the service is being shut down


class Run:
    def __init__(self, cid: str, want: dict, youtube=None, sender=Sender, radio=None, alert=None, sleep=None):
        self.cid, self.want = cid, want
        self.yt, self.sender_cls, self.radio = youtube or YouTube(cid), sender, radio
        self.alert_fn, self.sleep = alert, sleep or _quit.wait
        old = read_status(cid)
        self.st = old if old.get("run_id") == want["run_id"] else {
            "run_id": want["run_id"], "state": "starting", "reconnects": 0, "started_at": _iso(),
            "title": want["title"], "privacy": want["privacy"], "loop": want["loop"]}

    def save(self, **kw) -> None:
        self.st.update(kw, updated_at=_iso(), pid=os.getpid())
        _write(folder(self.cid) / "status.json", self.st)

    def alert(self, text: str) -> None:
        log(f"alert: {text}")
        try:
            if self.alert_fn:
                self.alert_fn(text)
            else:
                import notifications
                notifications.send_telegram(f"AmbiHub live{f' ({split_key(self.cid)[1]})' if split_key(self.cid)[1] else ''}: {text}")
        except Exception as exc:  # noqa: BLE001
            log(f"alert not sent: {exc}")

    def wanted(self) -> bool:
        w = read_want(self.cid)
        return bool(w.get("run")) and w.get("run_id") == self.want["run_id"]

    def link(self) -> str:
        return f"https://youtu.be/{self.st['broadcast_id']}" if self.st.get("broadcast_id") else ""

    def _try(self, what: str, fn, tries: int = 5):
        """A YouTube or network call, tried a few times. LiveError is final."""
        for i in range(tries):
            try:
                return fn()
            except LiveError:
                raise
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)[:300]
                log(f"{what} did not work: {msg}")
                if i == tries - 1:
                    raise LiveError(f"{what} did not work: {msg}")
                self.sleep(BACKOFF[i])
                if _quit.is_set():
                    raise LiveError("shutting down")

    def finish(self, state: str, why: str = "") -> None:
        if self.st.get("broadcast_id"):
            try:
                now = self.yt.check(self.st["broadcast_id"], self.st["stream_id"])
                if now["broadcast"] in ("live", "testing", "liveStarting"):
                    self.yt.go(self.st["broadcast_id"], "complete")
            except Exception as exc:  # noqa: BLE001
                log(f"could not end the broadcast on YouTube: {exc}")
                why = (why + " It may still show as live: end it in YouTube Studio.").strip()
        avg = average_viewers(self.cid, 3650, self.st["run_id"])
        self.save(state=state, ended_at=_iso(), reason=why, playing="", average=avg)
        n = self.st.get("reconnects", 0)
        self.alert(f"stream {'failed' if state == 'failed' else 'ended'}. {why}".strip()
                   + f"\nReconnects: {n}. {self.link()}")

    def prepare(self) -> Path:
        if not self.st.get("live_since"):
            self.save(state="preparing")
        pic = stream_file(self.cid, sharp_loop(self.cid, Path(self.want["loop"])))
        self.radio = self.radio or Radio(song_files(self.cid, self.want.get("songs", "all")))
        if not self.st.get("broadcast_id") and self.wanted():
            # Tried once: a retry after a lost reply would leave a second broadcast behind.
            b, s = self._try("Setting up the stream on YouTube", lambda: self.yt.create(
                self.want["title"], self.want.get("description", ""), self.want["privacy"]), tries=1)
            self.save(broadcast_id=b, stream_id=s)
            try:
                self.yt.label_ai(b)
            except Exception as exc:  # noqa: BLE001
                log(f"AI label not set: {exc}")
                self.alert(f"the AI content label could not be set. Turn it on in YouTube Studio. {self.link()}")
            thumb = self.want.get("thumbnail")
            if thumb and Path(thumb).exists():
                try:
                    self.yt.set_thumbnail(b, thumb)
                except Exception as exc:  # noqa: BLE001
                    log(f"thumbnail not set: {exc}")
        return pic

    def check_youtube(self) -> str:
        """Record what YouTube sees. Returns a reason when the run is over."""
        try:
            c = self.yt.check(self.st["broadcast_id"], self.st["stream_id"])
        except Exception as exc:  # noqa: BLE001  a failed look is not a failed stream
            log(f"could not check YouTube: {exc}")
            return ""
        if c["broadcast"] == "ready" and c["stream"] == "active":
            try:                                   # auto-start did not fire
                self.yt.go(self.st["broadcast_id"], "live")
            except Exception as exc:  # noqa: BLE001
                log(f"could not switch to live yet: {exc}")
        if c["broadcast"] == "live" and not self.st.get("live_since"):
            self.save(live_since=_iso())
            self.alert(f"on air ({c['privacy']}). {self.link()}")
        self.save(youtube=c, viewers=c["viewers"], checked_at=_iso())
        if c["broadcast"] == "live":
            f, new = folder(self.cid) / "history.csv", not (folder(self.cid) / "history.csv").exists()
            with f.open("a", newline="", encoding="utf-8") as h:
                w = csv.writer(h)
                if new:
                    w.writerow(["at", "run_id", "viewers", "health", "reconnects"])
                w.writerow([_iso(), self.st["run_id"], c["viewers"], c["health"], self.st.get("reconnects", 0)])
        if c["broadcast"] in ("complete", "revoked", "gone"):
            return "It was ended on YouTube."
        return ""

    def due(self) -> bool:
        h, since = self.want.get("hours") or 0, self.st.get("live_since")
        return bool(h and since and _now() >= datetime.fromisoformat(since) + timedelta(hours=h))

    def go(self) -> None:
        sender = None
        try:
            before, seen = self.st.get("live_since"), self.st.get("updated_at")
            pic = self.prepare()
            if before:                              # the service itself was restarted mid-stream
                gap = (_now() - datetime.fromisoformat(seen)).total_seconds() if seen else 0
                self.save(state="reconnecting", reconnects=self.st.get("reconnects", 0) + 1,
                          last_problem="the live service restarted", last_problem_at=_iso())
                if gap > DOWN_ALERT_SEC:
                    self.alert(f"the live service was down for {gap / 60:.0f} min and is starting the stream again. {self.link()}")
            fails, down_since, alerted, next_check = 0, None, False, 0.0
            while not _quit.is_set():
                if not self.wanted():
                    if sender: sender.close(); sender = None
                    return self.finish("ended", "Stopped by you.")
                if self.due():
                    if sender: sender.close(); sender = None
                    return self.finish("ended", f"The {self.want['hours']:g}-hour run is complete.")
                if sender is None:
                    try:
                        target = self.yt.address(self.st["stream_id"])
                        sender = self.sender_cls(pic, target, self.radio)
                    except LiveError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        trouble = f"could not reach YouTube: {type(exc).__name__}"
                    else:
                        trouble = ""
                else:
                    if sender.fatal:
                        raise LiveError(sender.fatal)
                    trouble = sender.problem()
                if trouble:
                    log(trouble)
                    if sender: sender.close(); sender = None
                    down_since = down_since or time.monotonic()
                    self.save(state="reconnecting", reconnects=self.st.get("reconnects", 0) + (fails == 0),
                              last_problem=trouble[:300], last_problem_at=_iso())
                    wait = BACKOFF[min(fails, len(BACKOFF) - 1)]; fails += 1
                else:
                    steady = sender.sent > 15
                    if steady and (down_since or fails):
                        if alerted:
                            self.alert(f"back on after {(time.monotonic() - down_since) / 60:.0f} min. {self.link()}")
                        fails, down_since, alerted = 0, None, False
                    self.save(state="live" if steady else "connecting", playing=self.radio.playing,
                              sent_hours=round(sender.sent / 3600, 2))
                    if steady and time.monotonic() >= next_check:
                        over = self.check_youtube()
                        next_check = time.monotonic() + (CHECK_SEC if self.st.get("live_since") else 20)
                        if over:
                            sender.close(); sender = None
                            return self.finish("ended", over)
                    wait = 5
                if down_since and not alerted and time.monotonic() - down_since > DOWN_ALERT_SEC:
                    alerted = True
                    self.alert(f"the stream has been down for 2 minutes and keeps trying. "
                               f"{self.st.get('last_problem', '')[:200]}\n{self.link()}")
                self.sleep(wait)
        except LiveError as exc:
            if not _quit.is_set():
                if sender: sender.close(); sender = None
                self.finish("failed", str(exc))
        finally:
            if sender:
                sender.close()
            if self.radio and self.st.get("state") in FINISHED:
                self.radio.stop = True


def serve(slot: str = "") -> None:
    """The service: wait for a request, run it, wait for the next. One service
    per slot; the main one never looks inside a slot, and the other way round."""
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: _quit.set())
    try:                                  # keep the Mac awake for as long as this runs
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
    except OSError:
        pass
    log(f"live service ready{f' ({slot})' if slot else ''}")
    while not _quit.is_set():
        for f in sorted(LIVE_DIR.glob(f"*/{slot}/want.json" if slot else "*/want.json")):
            cid = f"{f.parent.parent.name}__{slot}" if slot else f.parent.name
            if is_active(cid):
                log(f"starting run {read_want(cid)['run_id']} for {cid}")
                try:
                    Run(cid, read_want(cid)).go()
                except Exception as exc:  # noqa: BLE001  try the same run again shortly
                    log(f"run crashed: {type(exc).__name__}: {exc}")
                    _quit.wait(20)
        _quit.wait(3)
    log("live service stopped")


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
    try:
        import envload
        envload.load_env()
    except Exception as exc:  # noqa: BLE001
        log(f"env not loaded: {exc}")
    serve(sys.argv[1] if len(sys.argv) > 1 else "")
