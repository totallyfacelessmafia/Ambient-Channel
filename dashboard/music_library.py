"""
music_library.py — Per-channel music library index.

Every channel owns its tracks (music/<cid>/): that is the copyright and
tenancy boundary, and this module keeps it. On top of the folder it records
WHERE each track came from (generated, uploaded, found by the boot scan),
what it cost, who triggered it, which project it was made for, and how often
videos have used it, plus the running totals that metering reads.

The MP3 folder stays the source of truth for which files exist; scan()
reconciles the index with it, so files dropped in by hand are never lost.

Index lives in dashboard/music_library_<cid>.json (gitignored).
"""

import json
import math
import os
import random
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import channels as _ch

_lock = threading.RLock()   # upload_song holds it while it adds the record

# Stable Audio 2.5 via fal.ai: $0.20 per generation, up to 190 s per track.
# Measured 2026-07-17: a track takes 12 to 14 s end to end, sequential.
TRACK_COST_USD = 0.20
TRACK_SECONDS  = 190
CROSSFADE_SEC  = 2.0
TARGET_SECONDS = 3600       # a "1-hour" video

SOURCES = ("stable_audio", "upload", "suno", "beatoven", "library")

# Generation seeds are reserved from one instance-wide registry. Same prompt +
# same seed = same audio, and many channels keep the default music style, so a
# seed is never handed out twice: no two channels, and so no two accounts,
# can ever receive the same track. 31-bit space; the old 1..999999 range had a
# ~50% collision chance by the thousandth track.
_SEEDS_FILE = Path(__file__).parent / "music_seeds.json"
SEED_MAX = 2**31 - 1


def reserve_seed() -> int:
    """A seed no generation on this instance has used before."""
    with _lock:
        try:
            used = set(json.loads(_SEEDS_FILE.read_text(encoding="utf-8")).get("used", []))
        except (OSError, json.JSONDecodeError, AttributeError):
            used = set()
        while True:
            seed = random.randint(1, SEED_MAX)
            if seed not in used:
                break
        used.add(seed)
        tmp = _SEEDS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"used": sorted(used)}), encoding="utf-8")
        os.replace(str(tmp), str(_SEEDS_FILE))
    return seed


# Track names. The filename stem is what the video's Now Playing overlay and
# the SEO chapter list display, so generated tracks get a name that reads like
# the rest of the library ("Celestial Drift", "Velvet Ocean"), never a seed.
_NAME_FIRST = [
    "Celestial", "Lunar", "Astral", "Velvet", "Silver", "Amber", "Violet", "Quiet",
    "Hollow", "Distant", "Weightless", "Drifting", "Glass", "Pale", "Soft", "Silent",
    "Golden", "Midnight", "Orbital", "Stellar", "Crystal", "Frozen", "Hidden",
    "Infinite", "Gentle", "Faded", "Luminous", "Twilight", "Opal", "Ivory", "Cobalt",
    "Indigo", "Northern", "Ember", "Misty", "Radiant", "Slow", "Floating", "Boreal",
    "Sapphire", "Ethereal", "Pearl", "Dusk", "Hazy", "Still",
]
_NAME_SECOND = [
    "Drift", "Tide", "Horizon", "Echo", "Veil", "Hush", "Glow", "Current", "Orbit",
    "Haze", "Bloom", "Signal", "Passage", "Meadow", "Shoreline", "Lantern", "Mirror",
    "Field", "Harbor", "River", "Stillness", "Dawn", "Vapor", "Cloud", "Garden",
    "Cathedral", "Compass", "Pulse", "Season", "Reverie", "Nebula", "Aurora", "Sky",
    "Ocean", "Light", "Dream", "Silence", "Wave", "Window", "Voyage", "Atlas",
    "Breath", "Prism", "Lagoon", "Canopy",
]
_ROMAN = ["", " II", " III", " IV", " V", " VI", " VII", " VIII", " IX", " X"]
_pending_names: dict[str, set] = {}     # names handed out, file not on disk yet


def _taken_names(cid: str) -> set:
    names = {p.stem.lower() for p in track_files(cid)}
    names |= {Path(n).stem.lower() for n in load(cid)["tracks"]}
    names |= {n.lower() for n in _pending_names.get(cid, set())}
    return names


def ethereal_name(cid: str, rng: random.Random | None = None) -> str:
    """A display-worthy, channel-unique title for a new track. Reserved until
    release_name() so two generations running at once never pick the same."""
    rng = rng or random
    with _lock:
        taken = _taken_names(cid)
        for suffix in _ROMAN:
            for _ in range(400):
                name = f"{rng.choice(_NAME_FIRST)} {rng.choice(_NAME_SECOND)}{suffix}"
                if name.lower() not in taken:
                    _pending_names.setdefault(cid, set()).add(name)
                    return name
        name = f"Track {len(taken) + 1}"
        _pending_names.setdefault(cid, set()).add(name)
        return name


def release_name(cid: str, name: str) -> None:
    with _lock:
        _pending_names.get(cid, set()).discard(name)


def rename(cid: str, old: str, new_stem: str) -> str:
    """Rename a track (file and record together). Returns the new filename."""
    import re
    stem = re.sub(r"[\\/:*?\"<>|]", "", str(new_stem)).strip().rstrip(".")
    if not stem:
        raise ValueError("Name cannot be empty.")
    old_name = Path(old).name
    new_name = f"{stem}.mp3"
    mdir = _ch.music_dir(cid)
    with _lock:
        src, dst = mdir / old_name, mdir / new_name
        if not src.exists():
            raise FileNotFoundError(old_name)
        if dst.exists() and src.resolve() != dst.resolve():
            raise FileExistsError(f"A track named {stem!r} already exists.")
        os.replace(str(src), str(dst))
        data = load(cid)
        rec = data["tracks"].pop(old_name, None) or _record()
        data["tracks"][new_name] = rec
        _save(cid, data)
    return new_name


def tracks_for(target_seconds: float = TARGET_SECONDS,
               track_seconds: float = TRACK_SECONDS,
               crossfade: float = CROSSFADE_SEC) -> int:
    """Tracks needed so the crossfaded playlist runs at least target_seconds.

    n tracks play n*track - (n-1)*crossfade seconds. 190 s tracks need 20
    for an hour; the old fixed 18 at 180 s gave 53 minutes.
    """
    if track_seconds <= crossfade:
        return 1
    n = math.ceil((target_seconds - crossfade) / (track_seconds - crossfade))
    return max(1, n)


def starter_target() -> int:
    """Tracks in a starter soundtrack: enough for one full-length video."""
    return tracks_for()


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _file(cid: str) -> Path:
    return _ch.music_library_file(cid)


def _default() -> dict:
    return {
        "tracks": {},
        "generated_count": 0,
        "generated_cost_usd": 0.0,
        "starter_tracks": 0,            # generated under the starter allowance
        "starter_seeded_at": "",
        "seeding": {"running": False, "total": 0, "done": 0, "saved": 0,
                    "error": None, "started_at": "", "finished_at": ""},
    }


def _record(source: str = "library", cost: float = 0.0, triggered_by: str = "",
            project_id: str = "", allowance: str = "", duration_sec=None,
            seed=None) -> dict:
    return {
        "source":       source,
        "seed":         seed,            # generation seed; unique across the instance
        "created_at":   datetime.now().isoformat(timespec="seconds"),
        "cost_usd":     round(float(cost), 2),
        "triggered_by": triggered_by,
        "project_id":   project_id,
        "allowance":    allowance,       # "starter" | "video" | "" (not metered)
        "duration_sec": duration_sec,
        "use_count":    0,
        "last_used_at": "",
    }


def approval_on(cid: str) -> bool:
    """The owner hears every new song before a video may use it."""
    return bool((_ch.get_channel(cid) or {}).get("song_approval")) if cid else False


def _new_record(cid: str, *args, **kw) -> dict:
    """A record for a song that just arrived. With approval on it starts as
    review = "new" and stays out of videos until the owner keeps it:
      new    not checked yet        ready  passed the check, waiting for the owner
      held   the check found a problem     kept  approved by the owner
    Songs without the field were in the library before approval was turned on."""
    rec = _record(*args, **kw)
    if approval_on(cid):
        rec["review"] = "new"
    return rec


def load(cid: str) -> dict:
    f = _file(cid)
    data = _default()
    if not f.exists():
        return data
    try:
        stored = json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return data
    for k, v in stored.items():
        if k == "seeding" and isinstance(v, dict):
            data["seeding"].update(v)
        else:
            data[k] = v
    return data


def _save(cid: str, data: dict) -> None:
    f = _file(cid)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(str(tmp), str(f))
            return
        except OSError:
            if attempt < 4:
                time.sleep(0.05)
            else:
                raise


# ---------------------------------------------------------------------------
# The folder (source of truth for which files exist)
# ---------------------------------------------------------------------------

def track_files(cid: str) -> list[Path]:
    """Real MP3s in the channel's library. Skips macOS AppleDouble '._x.mp3'
    sidecars, which glob returns but which are not audio."""
    if not cid:
        return []
    return sorted(p for p in _ch.music_dir(cid).glob("*.mp3")
                  if not p.name.startswith("._"))


def count(cid: str) -> int:
    return len(track_files(cid))


def scan(cid: str, default_source: str = "library") -> dict:
    """Reconcile the index with the folder: index files it has not seen
    (source = default_source) and drop records whose file is gone."""
    with _lock:
        data = load(cid)
        names = {p.name for p in track_files(cid)}
        changed = False
        for name in sorted(names):
            if name not in data["tracks"]:
                data["tracks"][name] = _new_record(cid, source=default_source)
                changed = True
        for name in list(data["tracks"]):
            if name not in names:
                del data["tracks"][name]
                changed = True
        if changed:
            _save(cid, data)
    return data


def scan_all() -> None:
    """Boot: index every channel's folder, and clear a seeding run that a
    restart interrupted (its thread is gone; the guard would wait forever)."""
    for c in _ch.all_channels():
        cid = c["id"]
        scan(cid)
        if seeding(cid).get("running"):
            set_seeding(cid, running=False,
                        error="Interrupted by a server restart; the missing "
                              "tracks are generated before the first render.")


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

def add_generated(cid: str, path, *, source: str = "stable_audio",
                  cost: float = TRACK_COST_USD, triggered_by: str = "",
                  project_id: str = "", allowance: str = "video",
                  duration_sec=None, seed=None) -> None:
    """Record one freshly generated track and bump the channel's totals."""
    with _lock:
        data = load(cid)
        data["tracks"][Path(path).name] = _new_record(
            cid, source, cost, triggered_by, project_id, allowance, duration_sec, seed)
        data["generated_count"] = int(data.get("generated_count") or 0) + 1
        data["generated_cost_usd"] = round(
            float(data.get("generated_cost_usd") or 0.0) + float(cost), 2)
        if allowance == "starter":
            data["starter_tracks"] = int(data.get("starter_tracks") or 0) + 1
        _save(cid, data)


def add_uploaded(cid: str, path, *, triggered_by: str = "") -> None:
    """Record a track the customer brought in (never metered, rights stay
    auditable: the library shows what was generated and what was uploaded)."""
    with _lock:
        data = load(cid)
        data["tracks"][Path(path).name] = _new_record(
            cid, "upload", 0.0, triggered_by, "", "")
        _save(cid, data)


def record_use(cid: str, filenames) -> None:
    """A video used these tracks; counts feed least-used picking later."""
    names = [Path(n).name for n in filenames]
    if not names:
        return
    now = datetime.now().isoformat(timespec="seconds")
    with _lock:
        data = load(cid)
        for name in names:
            rec = data["tracks"].get(name)
            if rec is None:
                rec = data["tracks"][name] = _record()
            rec["use_count"] = int(rec.get("use_count") or 0) + 1
            rec["last_used_at"] = now
        _save(cid, data)


def block(cid: str, filename: str, reason: str) -> None:
    """Keep a track out of every future video (a Content ID claim, a track
    the owner dislikes) without deleting it or the record of why."""
    name = Path(filename).name
    with _lock:
        data = load(cid)
        rec = data["tracks"].get(name)
        if rec is None:
            rec = data["tracks"][name] = _record()
        rec["blocked"] = True
        rec["block_reason"] = (reason or "").strip()[:300]
        rec["blocked_at"] = datetime.now().isoformat(timespec="seconds")
        _save(cid, data)


def unblock(cid: str, filename: str) -> None:
    name = Path(filename).name
    with _lock:
        data = load(cid)
        rec = data["tracks"].get(name)
        if rec is not None and rec.get("blocked"):
            rec["blocked"] = False
            _save(cid, data)


def blocked(cid: str) -> dict:
    """{filename: reason} for every track kept out of future videos."""
    if not cid:
        return {}
    return {n: r.get("block_reason", "") for n, r in load(cid)["tracks"].items() if r.get("blocked")}


WAITING = ("new", "ready", "held")


def may_use(rec: dict | None) -> bool:
    """Not set aside, and not waiting for the owner to hear it."""
    rec = rec or {}
    return not rec.get("blocked") and rec.get("review") not in WAITING


def usable_files(cid: str) -> list[Path]:
    """Tracks a video may use: the library's files minus those set aside or
    still waiting for the owner. With approval on, a file nobody has indexed
    yet counts as waiting."""
    if not cid:
        return []
    tracks, strict = load(cid)["tracks"], approval_on(cid)
    return [p for p in track_files(cid)
            if may_use(tracks.get(p.name)) and not (strict and p.name not in tracks)]


def waiting(cid: str) -> list[str]:
    """Songs the owner has not decided on, newest first."""
    rows = [(r.get("created_at") or "", n) for n, r in load(cid)["tracks"].items()
            if r.get("review") in WAITING and not r.get("blocked")] if cid else []
    return [n for _, n in sorted(rows, reverse=True)]


def set_fields(cid: str, filename: str, only_if: str = "", **fields) -> bool:
    """Update one song's record. only_if: skip unless review is still that,
    so a slow check never overwrites what the owner just decided."""
    with _lock:
        data = load(cid)
        rec = data["tracks"].get(Path(filename).name)
        if rec is None or (only_if and rec.get("review") != only_if):
            return False
        rec.update(fields)
        _save(cid, data)
        return True


def keep(cid: str, filename: str) -> bool:
    """The owner heard it and wants it: videos may use it from now on."""
    return set_fields(cid, filename, review="kept", blocked=False,
                      reviewed_at=datetime.now().isoformat(timespec="seconds"))


def remove(cid: str, filename: str) -> None:
    with _lock:
        data = load(cid)
        if data["tracks"].pop(Path(filename).name, None) is not None:
            _save(cid, data)


# ---------------------------------------------------------------------------
# Starter soundtrack + seeding status
# ---------------------------------------------------------------------------

def starter_remaining(cid: str) -> int:
    """Tracks the channel may still generate under its one-time starter
    soundtrack allowance (enough for one full-length video)."""
    data = load(cid)
    return max(0, starter_target() - int(data.get("starter_tracks") or 0))


def mark_starter_done(cid: str) -> None:
    with _lock:
        data = load(cid)
        if not data.get("starter_seeded_at"):
            data["starter_seeded_at"] = datetime.now().isoformat(timespec="seconds")
            _save(cid, data)


def seeding(cid: str) -> dict:
    return dict(load(cid)["seeding"])


def set_seeding(cid: str, **fields) -> None:
    with _lock:
        data = load(cid)
        data["seeding"].update(fields)
        _save(cid, data)


def totals(cid: str) -> dict:
    """Snapshot for the UI and metering."""
    data = load(cid)
    by_source: dict[str, int] = {}
    for rec in data["tracks"].values():
        src = rec.get("source") or "library"
        by_source[src] = by_source.get(src, 0) + 1
    return {
        "total":              count(cid),
        "by_source":          by_source,
        "generated":          int(data.get("generated_count") or 0),
        "generated_cost_usd": round(float(data.get("generated_cost_usd") or 0.0), 2),
        "starter_target":     starter_target(),
        "starter_tracks":     int(data.get("starter_tracks") or 0),
        "starter_remaining":  starter_remaining(cid),
        "starter_seeded_at":  data.get("starter_seeded_at") or "",
        "seeding":            dict(data["seeding"]),
    }


# ---------------------------------------------------------------------------
# Picking tracks for a video: least-used first, up to a target length
# ---------------------------------------------------------------------------

def _probe_seconds(path) -> float:
    """Track length from ffprobe; 0.0 when it cannot be read."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=30).stdout.strip()
        return max(0.0, float(out))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def durations(cid: str, files) -> dict:
    """Seconds per track name. Tracks the index has not measured yet are
    probed once and remembered, so a render never probes the same file
    twice. A track that cannot be read is planned at the standard length."""
    files = [Path(f) for f in files]
    with _lock:
        data = load(cid)
        missing = [p for p in files
                   if not float((data["tracks"].get(p.name) or {}).get("duration_sec") or 0)]
        for p in missing:
            sec = _probe_seconds(p)
            if sec > 0:
                rec = data["tracks"].get(p.name)
                if rec is None:
                    rec = data["tracks"][p.name] = _record()
                rec["duration_sec"] = round(sec, 2)
        if missing:
            _save(cid, data)
        out = {}
        for p in files:
            sec = float((data["tracks"].get(p.name) or {}).get("duration_sec") or 0)
            out[p.name] = sec if sec > 0 else float(TRACK_SECONDS)
        return out


def least_used_first(cid: str, files, rng=None) -> list:
    """The channel's tracks in the order a new video should draw them:
    never-used tracks first, then the least played, oldest play first. Ties
    fall in random order, so two videos built the same day do not start
    from the same tracks."""
    rng = rng or random
    data = load(cid)
    rows = []
    for p in (Path(f) for f in files):
        rec = data["tracks"].get(p.name) or {}
        rows.append((int(rec.get("use_count") or 0), rec.get("last_used_at") or "", rng.random(), p))
    rows.sort(key=lambda r: r[:3])
    return [r[3] for r in rows]


def playlist_seconds(seconds, crossfade: float = CROSSFADE_SEC) -> float:
    """How long these crossfaded tracks play back to back."""
    seconds = list(seconds)
    if not seconds:
        return 0.0
    return sum(seconds) - crossfade * (len(seconds) - 1)


def pick_for_length(cid: str, files, target_seconds: float,
                    crossfade: float = CROSSFADE_SEC, rng=None) -> list:
    """Least-used tracks until the crossfaded playlist reaches target_seconds.
    When every track together still falls short, all of them are returned."""
    ordered = least_used_first(cid, files, rng)
    durs = durations(cid, ordered)
    chosen = []
    for p in ordered:
        chosen.append(p)
        if playlist_seconds((durs[q.name] for q in chosen), crossfade) >= target_seconds:
            break
    return chosen
