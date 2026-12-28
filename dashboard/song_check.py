"""
song_check.py: does a new song sound like the songs this channel already uses?

Four things are measured on this computer, at no cost:

  ring    share of the song where one narrow tone above 500 Hz stands out
  beat    how steady the pulse is, 0 to 1
  bass    share of the energy below 150 Hz, in percent
  swing   how far the volume moves inside the song, in dB

The limits are not typed in: they come from the channel's own approved songs
(the outer few percent of what the owner already accepted). A song outside
them is held back with the reason. It cannot tell whether music is pleasant,
so passing only means the song goes to the owner to be heard.

Why it exists: from Oct to Dec 2026 new songs went straight into videos. Most
had no beat or bass and many rang. The owner found out by listening to a
published video.
"""

import subprocess
import threading
from pathlib import Path

import music_library as ml

RATE     = 22050
MIN_REFS = 20            # fewer approved songs than this: no verdict, the owner just listens
EDGE     = 4             # percent of approved songs allowed to fall outside each limit
FIELDS   = ("ring", "beat", "bass", "swing")
VERSION  = 1

_running: set = set()
_guard = threading.Lock()


def measure(path) -> dict:
    """The four numbers for one song. Raises ValueError when it cannot be read."""
    import numpy as np
    r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-t", "600", "-i", str(path), "-vn",
                        "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True, timeout=180)
    x = np.frombuffer(r.stdout[:len(r.stdout) // 4 * 4], np.float32)
    if len(x) < RATE * 30:
        raise ValueError("the song could not be read or is under 30 seconds")

    def frames(n, hop):
        return np.lib.stride_tricks.sliding_window_view(x, n)[::hop] * np.hanning(n).astype(np.float32)

    # beat, bass, swing: short frames
    n, hop = 2048, 512
    mag, freq = [], np.fft.rfftfreq(n, 1 / RATE)
    f = frames(n, hop)
    flux, energy, low, prev = [], [], 0.0, None
    for i in range(0, len(f), 2000):                      # in pieces, to keep memory small
        m = np.abs(np.fft.rfft(f[i:i + 2000], axis=1)).astype(np.float32)
        p = m ** 2
        energy.append(p.sum(1)); low += float(p[:, freq < 150].sum())
        l = np.log1p(100 * m)
        full = np.vstack([prev, l]) if prev is not None else l
        flux.append(np.maximum(np.diff(full, axis=0), 0).mean(1)); prev = l[-1:]
    energy, flux = np.concatenate(energy) + 1e-9, np.concatenate(flux)
    on = flux - np.convolve(flux, np.ones(43) / 43, "same")
    size = 2 ** int(np.ceil(np.log2(2 * len(on))))
    ac = np.fft.irfft(np.abs(np.fft.rfft(on, size)) ** 2)[:len(on)]
    ac /= ac[0] + 1e-9
    lag = np.arange(1, len(ac)); bpm = 60 * RATE / hop / lag
    beat = float(ac[1:][(bpm >= 55) & (bpm <= 150)].max())
    db = 10 * np.log10(energy)

    # ring: long frames, weighted the way an ear hears (A-weighting)
    n = 8192
    fr = np.fft.rfftfreq(n, 1 / RATE); f2 = fr ** 2
    a = (12194 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194 ** 2) + 1e-9)
    p = (np.abs(np.fft.rfft(frames(n, n), axis=1)) * a) ** 2
    loud = p.sum(1); p = p[loud >= np.percentile(loud, 25)]
    total = p.sum(1) + 1e-12
    q = p[:, fr >= 500]; k = q.argmax(1)
    share = np.array([q[i, max(0, j - 2):j + 3].sum() for i, j in enumerate(k)]) / total
    return {"ring": round(float(100 * (share > .15).mean()), 1), "beat": round(max(0.0, beat), 2),
            "bass": round(float(100 * low / energy.sum()), 1),
            "swing": round(float(np.percentile(db, 90) - np.percentile(db, 10)), 1), "v": VERSION}


def limits(refs: list) -> dict | None:
    """The range the approved songs cover, minus the odd ones at the edge."""
    import numpy as np
    if len(refs) < MIN_REFS:
        return None
    v = {f: [r[f] for r in refs] for f in FIELDS}
    return {"ring": float(np.percentile(v["ring"], 100 - EDGE)), "swing": float(np.percentile(v["swing"], 100 - EDGE)),
            "beat": float(np.percentile(v["beat"], EDGE)), "bass": float(np.percentile(v["bass"], EDGE))}


def reasons(m: dict, lim: dict | None) -> list:
    if not lim:
        return []
    out = []
    if m["ring"] > lim["ring"]:
        out.append("A ringing tone runs through most of it")
    if m["beat"] < lim["beat"]:
        out.append("No steady beat")
    if m["bass"] < lim["bass"]:
        out.append("Very little bass")
    if m["swing"] > lim["swing"]:
        out.append("The volume jumps around")
    return out


def _good(rec: dict) -> bool:
    return isinstance(rec.get("check"), dict) and rec["check"].get("v") == VERSION


def run(cid: str, log=lambda m: None) -> dict:
    """Measure what is not measured yet, then judge every waiting song.
    Returns {"checked": n, "held": n}."""
    data = ml.load(cid)["tracks"]
    usable, waiting = {p.name for p in ml.usable_files(cid)}, set(ml.waiting(cid))
    paths = {p.name: p for p in ml.track_files(cid)}
    for name in sorted(usable) + sorted(waiting):
        if name in paths and not _good(data.get(name) or {}):
            try:
                ml.set_fields(cid, name, check=measure(paths[name]))
            except Exception as exc:  # noqa: BLE001  one bad file never stops the rest
                log(f"{name}: {exc}")
                if name in waiting:
                    ml.set_fields(cid, name, review="held", review_note=["This file could not be read"])
    data = ml.load(cid)["tracks"]
    lim = limits([data[n]["check"] for n in usable if _good(data.get(n) or {})])
    checked = held = 0
    for name in ml.waiting(cid):
        rec = data.get(name) or {}
        if rec.get("review") != "new" or not _good(rec):
            continue
        why = reasons(rec["check"], lim)
        ml.set_fields(cid, name, review="held" if why else "ready", review_note=why, only_if="new")
        checked += 1; held += bool(why)
    return {"checked": checked, "held": held}


def running(cid: str) -> bool:
    return cid in _running


def start(cid: str) -> bool:
    """Check in the background, one run per channel at a time."""
    with _guard:
        if cid in _running:
            return False
        _running.add(cid)

    def work():
        try:
            run(cid, log=lambda m: print(f"[song check {cid}] {m}"))
        except Exception as exc:  # noqa: BLE001  songs simply stay waiting
            print(f"[song check {cid}] {type(exc).__name__}: {exc}")
        finally:
            _running.discard(cid)
    threading.Thread(target=work, daemon=True, name="song-check").start()
    return True


def needed(cid: str) -> bool:
    data = ml.load(cid)["tracks"]
    return any((data.get(n) or {}).get("review") == "new" for n in ml.waiting(cid))
