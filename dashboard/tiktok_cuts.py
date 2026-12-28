"""
tiktok_cuts.py — One TikTok post per song.

For a rendered long-form project, produce one vertical (9:16) video per track
in its playlist, each paired with a different animated loop from the channel's
pool, so a single 1-hour production yields ~18 TikTok posts with no new
generation cost.

Decisions (operator, 2026-09-26, after the TikTok research in
docs/tiktok-cuts.md):
  - opt-in per long-form video: after Step 3 the operator chooses how many
    vertical videos to make (not all 18; playlists reuse songs across videos)
  - songs are chosen to avoid tracks that already have a vertical video
    anywhere on the channel (least-used first, then playlist order)
  - one song per post, the full track (~3 min), 1080x1920 at 24 fps
  - visuals: the channel's EXISTING 16:9 loops, rotated across the channel so
    no two posts share one while the pool lasts; full-screen center crop
    (the operator accepted the ~3x upscale over letterboxing)
  - no overlays, no music bar; audio fades out over the last 2 s
  - captions come from the SEO writer (seo_generator.write_tiktok_captions),
    one Claude call for the whole playlist, from the same research pack

Posting to TikTok itself is a later build (needs the TikTok developer app);
each cut carries a `tiktok` block ready for it.
"""

import re
import shutil
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

import state

ROOT       = Path(__file__).parent.parent
VIDEOS_DIR = ROOT / "Edited Videos"
ASSET_DIRS = [ROOT / "images" / "generated", VIDEOS_DIR]

WIDTH, HEIGHT, FPS = 1080, 1920, 24
FADE_OUT_SEC       = 2.0


# ---------------------------------------------------------------------------
# Paths that may have been written on the Windows machine
# ---------------------------------------------------------------------------

def _resolve(path: str) -> Path | None:
    """Return an existing Path for a stored path, resolving legacy Windows
    paths by basename inside the asset dirs (same rule as serve_file)."""
    if not path:
        return None
    p = Path(path)
    if p.exists():
        return p
    name = Path(path.replace("\\", "/")).name
    for d in ASSET_DIRS:
        cand = d / name
        if cand.exists():
            return cand
    return None


# ---------------------------------------------------------------------------
# Loop pool and rotation
# ---------------------------------------------------------------------------

def loop_pool(cid: str) -> list:
    """Every distinct animated loop the channel has generated, oldest project first."""
    seen, pool = set(), []
    projects = sorted(state.projects_for_channel(cid), key=lambda p: p.get("created_at", ""))
    for p in projects:
        files = p.get("files") or {}
        for key in ("loop_a", "loop_b", "loop"):
            if key == "loop" and files.get("loop_hd") and files["loop_hd"] == files.get("loop"):
                continue                       # the sharp copy of a loop already listed
            r = _resolve(files.get(key) or "")
            if r and str(r) not in seen:
                seen.add(str(r)); pool.append(str(r))
    return pool


def _channel_usage(cid: str) -> Counter:
    """How many cuts across the channel already use each loop."""
    usage: Counter = Counter()
    for p in state.projects_for_channel(cid):
        for c in p.get("tiktok_cuts") or []:
            if c.get("loop"):
                usage[c["loop"]] += 1
    return usage


def clean_track_name(path: str) -> str:
    stem = Path(path).stem
    stem = re.sub(r"^\d+[\s_\-\.]+", "", stem)
    return stem.replace("_", " ").replace("-", " ").strip().title()


def _song_key(path: str) -> str:
    """Songs are matched by file name: playlists reference the same tracks
    from different directories (legacy root pool vs per-channel dir)."""
    return Path((path or "").replace("\\", "/")).name.lower()


def song_usage(cid: str) -> Counter:
    """How many vertical videos across the channel already use each song."""
    usage: Counter = Counter()
    for p in state.projects_for_channel(cid):
        for c in p.get("tiktok_cuts") or []:
            if c.get("song"):
                usage[_song_key(c["song"])] += 1
    return usage


def candidate_songs(pid: str) -> list:
    """
    Playlist tracks that do not yet have a vertical video in THIS project,
    ordered so the operator's next N picks are the ones least used across
    the channel (a song that already has a TikTok post elsewhere comes last),
    then playlist order.
    """
    project = state.get_project(pid)
    cid     = project.get("channel_id", "")
    songs   = (project.get("song_config") or {}).get("songs") or []
    already = {_song_key(c.get("song", "")) for c in (project.get("tiktok_cuts") or [])}
    usage   = song_usage(cid)
    import music_library as ml
    tracks  = ml.load(cid)["tracks"] if cid else {}
    out = []
    for i, s in enumerate(songs):
        r = _resolve(s)
        if not r or _song_key(s) in already or not ml.may_use(tracks.get(r.name)):
            continue
        out.append({"song": str(r), "track": clean_track_name(s),
                    "used_before": usage[_song_key(s)], "index": i})
    out.sort(key=lambda d: (d["used_before"], d["index"]))
    return out


def plan_new_cuts(pid: str, count: int) -> list:
    """
    Append `count` new cuts to the project's list: the least-used songs from
    candidate_songs(), each paired with the least-used loop in the channel
    (never reusing a loop within the project while the pool has unused ones).
    Returns the full list (existing cuts untouched, new ones 'planned').
    """
    project  = state.get_project(pid)
    cid      = project.get("channel_id", "")
    existing = list(project.get("tiktok_cuts") or [])
    picks    = candidate_songs(pid)[: max(0, int(count))]
    if not picks:
        raise RuntimeError("Every track in this playlist already has a vertical video.")
    pool = loop_pool(cid)
    if not pool:
        raise RuntimeError("This channel has no animated loops yet. Generate a loop in Step 2 first.")

    usage     = _channel_usage(cid)
    used_here = {c.get("loop") for c in existing}
    next_n    = max([c.get("n", 0) for c in existing], default=0) + 1
    for d in picks:
        candidates = [l for l in pool if l not in used_here] or pool
        loop = min(candidates, key=lambda l: (usage[l], pool.index(l)))
        usage[loop] += 1
        used_here.add(loop)
        existing.append({
            "n":        next_n,
            "song":     d["song"],
            "track":    d["track"],
            "loop":     loop,
            "file":     None,
            "poster":   None,
            "status":   "planned",
            "caption":  "",
            "hashtags": [],
            "tiktok":   {"status": "idle", "scheduled_at": None, "post_id": None, "url": None},
        })
        next_n += 1
    return existing


def remove_cut(pid: str, n: int) -> bool:
    """Delete one cut's files and entry. Numbers of the others stay stable."""
    project = state.get_project(pid)
    cuts = list(project.get("tiktok_cuts") or [])
    keep = []
    found = False
    for c in cuts:
        if c.get("n") == n:
            found = True
            for key in ("file", "poster"):
                try:
                    if c.get(key) and Path(c[key]).exists():
                        Path(c[key]).unlink()
                except OSError:
                    pass
        else:
            keep.append(c)
    if found:
        state.update_project(pid, tiktok_cuts=keep)
    return found


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

_encoder_cache: list | None = None


def encoder_args() -> list:
    """Hardware H.264 where available (Apple VideoToolbox, NVENC), else libx264."""
    global _encoder_cache
    if _encoder_cache is not None:
        return _encoder_cache
    try:
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=15).stdout
    except Exception:
        enc = ""
    if "h264_videotoolbox" in enc:
        _encoder_cache = ["-c:v", "h264_videotoolbox", "-b:v", "6M", "-maxrate", "8M", "-profile:v", "high"]
    elif "h264_nvenc" in enc:
        _encoder_cache = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21", "-b:v", "0"]
    else:
        _encoder_cache = ["-c:v", "libx264", "-preset", "medium", "-crf", "21"]
    return _encoder_cache


def media_duration(path: str) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, timeout=15).stdout.strip()
    return float(out) if out else 0.0


def render_cut(loop: str, song: str, out: Path) -> float:
    """Center-crop the 16:9 loop to 9:16, loop it for the full track, fade the
    audio out at the end. Returns the output duration in seconds."""
    dur = media_duration(song)
    if dur <= 0:
        raise RuntimeError(f"Could not read duration of {Path(song).name}")
    fade_start = max(0.0, dur - FADE_OUT_SEC)
    vf = (f"[0:v]crop=ih*{WIDTH}/{HEIGHT}:ih:(iw-ih*{WIDTH}/{HEIGHT})/2:0,"
          f"scale={WIDTH}:{HEIGHT}:flags=lanczos,fps={FPS},format=yuv420p[v];"
          f"[1:a]afade=t=out:st={fade_start:.2f}:d={FADE_OUT_SEC}[a]")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-stream_loop", "-1", "-i", str(loop), "-i", str(song),
           "-filter_complex", vf, "-map", "[v]", "-map", "[a]",
           "-t", f"{dur:.3f}", *encoder_args(),
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if res.returncode != 0 or not out.exists():
        raise RuntimeError(f"ffmpeg failed: {res.stderr.strip()[-400:]}")
    return dur


def make_poster(video: Path) -> Path | None:
    """A JPEG frame from the cut, shown as the <video> poster in the panel."""
    poster = video.with_suffix(".jpg")
    res = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", "1", "-i", str(video),
         "-frames:v", "1", "-vf", "scale=360:640", "-q:v", "4", str(poster)],
        capture_output=True, text=True, timeout=60)
    return poster if res.returncode == 0 and poster.exists() else None


def ensure_posters(pid: str) -> int:
    """Create missing posters for already-rendered cuts. Returns how many were made."""
    project = state.get_project(pid)
    cuts = project.get("tiktok_cuts") or []
    made = 0
    for c in cuts:
        if c.get("file") and Path(c["file"]).exists() and not (c.get("poster") and Path(c["poster"]).exists()):
            poster = make_poster(Path(c["file"]))
            if poster:
                c["poster"] = str(poster); made += 1
    if made:
        state.update_project(pid, tiktok_cuts=cuts)
    return made


def create_cuts(pid: str, count: int, log=print, progress=None) -> list:
    """Plan `count` new cuts and render everything still pending, saving state
    as each one finishes so a crash keeps the finished ones."""
    project = state.get_project(pid)
    slug    = project.get("slug") or pid
    cuts    = plan_new_cuts(pid, count)
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    free_gb = shutil.disk_usage(VIDEOS_DIR).free / 1e9
    if free_gb < 4:
        raise RuntimeError(f"Not enough disk space: {free_gb:.1f} GB free, need ~4 GB.")

    pending = [c for c in cuts if c.get("status") in ("planned", "error")]
    pool_n  = len(loop_pool(project.get("channel_id", "")))
    log(f"Vertical videos: {len(pending)} to render (songs not yet used on this channel first), "
        f"loops rotated from the pool of {pool_n}; {WIDTH}x{HEIGHT} center crop, {encoder_args()[1]}.")
    state.update_project(pid, tiktok_cuts=cuts)

    for i, c in enumerate(pending):
        out = VIDEOS_DIR / f"{slug}_tt{c['n']:02d}.mp4"
        log(f"[{i + 1}/{len(pending)}] {c['track']}  ←  {Path(c['loop']).name}")
        try:
            dur = render_cut(c["loop"], c["song"], out)
            poster = make_poster(out)
            c.update(file=str(out), status="rendered", duration_sec=round(dur, 1),
                     poster=str(poster) if poster else None, error=None,
                     rendered_at=datetime.now().isoformat(timespec="seconds"))
        except Exception as e:
            c.update(file=None, status="error", error=str(e))
            log(f"   ERROR: {e}")
        state.update_project(pid, tiktok_cuts=cuts)
        if progress:
            progress(int(100 * (i + 1) / len(pending)))
    ok = sum(1 for c in pending if c["status"] == "rendered")
    log(f"Vertical videos: {ok}/{len(pending)} rendered.")
    return cuts
