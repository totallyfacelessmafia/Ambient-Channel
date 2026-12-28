"""
tasks.py — Background task runners for each pipeline step.

Each run_stepN function is executed in its own daemon thread so the
Flask server stays responsive during long-running operations.
"""

import io
import random
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import state

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

DASHBOARD_DIR    = Path(__file__).parent
ROOT             = DASHBOARD_DIR.parent
AUTOMATION_DIR   = ROOT / "UltraFocusZone_Automation"
OUTPUT_DIR       = ROOT / "images" / "generated"
VIDEOS_DIR       = ROOT / "Edited Videos"

# Inject the automation scripts into sys.path so we can import them directly
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

# ---------------------------------------------------------------------------
# Thread registry (prevents double-starts)
# ---------------------------------------------------------------------------

_active_threads: dict[str, threading.Thread] = {}
_registry_lock  = threading.Lock()


def is_running(pid: str) -> bool:
    with _registry_lock:
        t = _active_threads.get(pid)
        return t is not None and t.is_alive()


def _register(pid: str, thread: threading.Thread) -> None:
    with _registry_lock:
        _active_threads[pid] = thread


# ---------------------------------------------------------------------------
# Log capture — redirects stdout inside a task thread to the project log
# ---------------------------------------------------------------------------

class _LogCapture(io.StringIO):
    def __init__(self, pid: str, original_stdout):
        super().__init__()
        self._pid = pid
        self._orig = original_stdout

    def write(self, text: str) -> int:
        if text.strip():
            ts = datetime.now().strftime("%H:%M:%S")
            state.append_log(self._pid, f"[{ts}] {text.rstrip()}")
        return len(text)

    def flush(self):
        pass


def _log(pid: str, msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    state.append_log(pid, f"[{ts}] {msg}")


def _music_dir(pid: str) -> Path:
    """This project's channel music library (music/<cid>/). Songs are private
    to the channel that created them — the copyright/tenancy boundary. There
    is no shared folder to fall back to: music is never reused across accounts,
    so a project without a channel has no music at all."""
    import channels as ch
    p = state.get_project(pid) or {}
    cid = p.get("channel_id", "")
    if not cid:
        raise RuntimeError("This project has no channel. Music is private to a channel "
                           "and never shared, so there is nothing to draw from.")
    return ch.music_dir(cid)


def _record_quality(pid: str, key: str, ok: bool, warning: str | None = None) -> None:
    """
    Merge one quality flag into project state, keeping warnings from other
    stages intact (state.update_project's dict merge is shallow, so writing
    `warnings` directly would clobber the other stages' entries).
    """
    project = state.get_project(pid) or {}
    q = dict(project.get("quality") or {})
    warns = [w for w in q.get("warnings", []) if not w.startswith(f"[{key}]")]
    if not ok and warning:
        warns.append(f"[{key}] {warning}")
    q[key] = ok
    q["warnings"] = warns
    state.update_project(pid, quality=q)


# ---------------------------------------------------------------------------
# Step 1a — Generate 4 candidate images + title suggestions
# ---------------------------------------------------------------------------

def _run_step1(pid: str) -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import generate_assets as ga
        import channel_profile as cp
        import channels as ch

        project = state.get_project(pid)
        if project is None:
            return

        slug = project["slug"]
        cid  = project.get("channel_id", "")
        generation = project.get("generation", {})
        manual_prompt = str(generation.get("prompt", "")).strip()
        use_channel_style = generation.get("use_channel_style", True)

        # Respect manual prompt first; otherwise auto-build based on style toggle.
        # The style is this channel's own notes. (It used to come from the
        # single pre-multi-channel profile file, so edits in Channel Setup
        # never reached the images and every channel got the same look.)
        prompt = manual_prompt
        if not prompt:
            if use_channel_style:
                prefix = ch.build_prompt_prefix(cid) if cid else cp.build_prompt_prefix()
                prompt = (prefix + ", " if prefix else "") + \
                         "warm ambient lighting, cinematic architectural photography, ultra realistic"
            else:
                prompt = "ambient cinematic focus workspace, atmospheric lighting, ultra realistic"

        state.update_project(pid, prompt=prompt)
        _log(pid, f"Scene prompt: {prompt[:120]}...")
        state.set_progress(pid, 5)

        # ── Generate 4 candidate images (model limit) ───────────────────
        _log(pid, "Generating 4 candidate images via fal.ai FLUX Pro…")
        paths = ga.generate_ai_images(prompt, OUTPUT_DIR, slug, count=4,
                                      style=ch.image_style(cid))
        state.set_progress(pid, 85)

        # Detect the FLUX Ultra→Pro fallback — reduced-resolution candidates
        # are the same class of silent degradation as an upscale failure.
        try:
            from PIL import Image as _PILImage
            with _PILImage.open(paths[0]) as _im:
                _w = _im.width
            if _w < 2000:
                _log(pid, f"WARNING: FLUX Ultra fallback — candidates at reduced resolution ({_w}px wide).")
            _record_quality(pid, "flux_ultra", _w >= 2000,
                            f"FLUX Ultra fallback — candidates at reduced resolution ({_w}px wide)")
        except Exception:
            pass

        # Save all candidates to this channel's Image Library so nothing is wasted
        try:
            import image_library as il
            il.add_batch(cid, prompt, paths)
        except Exception as _ile:
            _log(pid, f"(Image Library save skipped: {_ile})")

        # ── Generate title suggestions from channel profile ─────────────
        _log(pid, "Building title suggestions from channel profile…")
        suggestions  = ch.suggest_titles(cid, n=12) if cid else cp.suggest_titles(cp.load(), n=12)
        _log(pid, f"Suggestions: {', '.join(suggestions)}")

        state.set_progress(pid, 100)
        state.update_project(
            pid,
            candidate_images=[str(p) for p in paths],
            title_suggestions=suggestions,
            status="idle",
            task={"running": False, "step_running": None, "error": None},
        )
        _log(pid, f"Generated {len(paths)} images. Pick one to continue.")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step1(pid: str) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        status="running",
        candidate_images=[],
        title_suggestions=[],
        task={"running": True, "step_running": 1, "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step1, args=(pid,), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Step 1b — User selected an image; generate background only (no thumbnail yet)
# ---------------------------------------------------------------------------

def _run_step1_select(pid: str, chosen_path: str) -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import generate_assets as ga
        import channel_profile as cp
        import channels as ch
        import shutil

        project = state.get_project(pid)
        if project is None:
            return

        slug = project["slug"]
        cid  = project.get("channel_id", "")
        source = Path(chosen_path)

        raw_path = OUTPUT_DIR / f"{slug}_raw.jpg"
        bg_path  = OUTPUT_DIR / f"{slug}_background.png"

        shutil.copy2(source, raw_path)
        # The chosen image is spent; its batch-mates stay in the pool.
        if project.get("channel_id"):
            try:
                import image_library as il
                il.mark_image_used(project["channel_id"], source.name)
            except Exception as _ile:
                _log(pid, f"(Image Library update skipped: {_ile})")

        state.set_progress(pid, 15)
        _log(pid, "Upscaling selected image to a 4K master (AI detail pass)...")
        try:
            ga.upscale_image(raw_path)
            _record_quality(pid, "upscaled_4k", True)
        except Exception as ue:
            # Recorded in project state — the task log is transient, and
            # autopilot's veto notification must flag reduced-quality videos.
            warn = f"4K upscale failed — assets use original resolution ({ue})"
            _log(pid, f"WARNING: {warn}")
            _record_quality(pid, "upscaled_4k", False, warn)

        state.set_progress(pid, 40)
        _log(pid, "Creating 1920x1080 background from the 4K master...")
        ga.generate_background(raw_path, bg_path)

        state.set_progress(pid, 80)
        _log(pid, "Building title suggestions from channel profile...")
        suggestions = ch.suggest_titles(cid, n=12) if cid else cp.suggest_titles(cp.load(), n=12)
        _log(pid, f"Suggestions: {', '.join(suggestions)}")

        state.set_progress(pid, 100)
        state.update_project(
            pid,
            status="idle",
            candidate_images=[str(raw_path)],
            title_suggestions=suggestions,
            files={
                "raw_image":  str(raw_path),
                "background": str(bg_path),
                "thumbnail":  None,   # generated after title is chosen
            },
            task={"running": False, "step_running": None, "error": None},
        )
        _log(pid, "Background ready. Pick a title to continue.")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step1_select(pid: str, chosen_path: str) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        status="running",
        task={"running": True, "step_running": 1, "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step1_select, args=(pid, chosen_path), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Step 1c — User picked a title; generate thumbnail with that title
# ---------------------------------------------------------------------------

def _run_step1_set_title(pid: str, title: str, text_position: str = "top") -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import generate_assets as ga

        project = state.get_project(pid)
        if project is None:
            return

        slug     = project["slug"]
        raw_path = Path(project["files"]["raw_image"])
        th_path  = OUTPUT_DIR / f"{slug}_thumbnail.jpg"

        state.set_progress(pid, 30)
        _log(pid, f"Generating thumbnail with title: {title} (position: {text_position})")
        ga.generate_thumbnail(raw_path, title, th_path, text_position=text_position)

        state.set_progress(pid, 100)
        state.update_project(
            pid,
            title=title,
            status="idle",
            files={"thumbnail": str(th_path)},
            thumbnail_config={"text_position": text_position},
            task={"running": False, "step_running": None, "error": None},
        )
        _log(pid, "Thumbnail ready. Approve to continue to Step 2.")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step1_set_title(pid: str, title: str, text_position: str = "top") -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        status="running",
        task={"running": True, "step_running": 1, "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step1_set_title, args=(pid, title, text_position), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Step 2 — AI image-to-video animation (Kling, Seedance, Hailuo, …)
# ---------------------------------------------------------------------------

# Valid model keys (must match ga.AI_VIDEO_MODELS). Routes validate against this.
LOOP_MODELS = {"kling_v16", "kling_v21", "seedance_lite", "seedance_pro", "hailuo_pro"}

# Model preselected for a fresh Step 2 run when neither the project nor the
# channel has a preference. Kling (v1.6 / v2.1) has a strong learned prior
# toward time-lapse / forward drift on architectural and ocean scenes that
# prompting alone cannot suppress. Seedance has a hard camera_fixed=True API
# param plus the end_image_url loop trick, and Lite is the cheapest fixed-camera
# option. Every model stays selectable from the dashboard dropdown.
DEFAULT_LOOP_MODEL = "seedance_lite"


def _check_loop(pid: str, slot: str, loop_file: Path) -> dict:
    """Measure a fresh loop for camera movement and a clean loop point
    (loop_check), store the verdict in project state as loop_checks[slot],
    and log it. Never raises: a check that cannot run is recorded with
    ok=None, which the project page shows as unchecked and autopilot treats
    as not passed."""
    import generate_assets as ga
    import loop_check as lc

    raw = loop_file.with_name(loop_file.stem + "_raw.mp4")
    try:
        rep = lc.check_loop(raw, loop_file, crossfade_sec=ga.CROSSFADE_DURATION)
        verdict = {
            "ok":      bool(rep["ok"]),
            "reasons": rep["reasons"],
            "summary": lc.summary(rep),
            "camera":  {k: v for k, v in (rep.get("camera") or {}).items() if k != "blend"},
            "seam":    rep.get("seam"),
            "drift_pct": rep.get("drift_pct"),
        }
        _log(pid, f"Loop check {'passed' if verdict['ok'] else 'FAILED'}: {verdict['summary']}")
    except Exception as exc:
        verdict = {"ok": None, "reasons": [f"The loop check could not run: {exc}"],
                   "summary": f"not checked ({exc})"}
        _log(pid, f"Loop check could not run: {exc}")
    verdict["checked_at"] = datetime.now().isoformat(timespec="seconds")
    state.update_project(pid, loop_checks={slot: verdict})
    return verdict


def _gen_slot(pid: str, slot: str, model: str, bg_path: Path, slug: str) -> bool:
    """
    Generate one loop slot in-place.  Returns True on success.
    Logs errors but does NOT update overall task state — caller decides.
    """
    import generate_assets as ga

    cfg   = ga.AI_VIDEO_MODELS.get(model, {})
    label = cfg.get("label", model)
    loop_file = OUTPUT_DIR / f"{slug}_loop_{slot}.mp4"

    _log(pid, f"Slot {slot.upper()} — {label}…")
    # The model's own fixed prompt, as on Lock In and Work Music (owner,
    # 2026-11-21: restore the original look). The per-image motion planner
    # (channel_manager.motion_plan, 2026-10-31) is no longer used here.
    try:
        ga.generate_animated_loop_ai(source=bg_path, output=loop_file, model=model)
    except Exception as e:
        _log(pid, f"Slot {slot.upper()} ERROR: {e}")
        state.update_project(pid, files={
            f"loop_{slot}":       None,
            f"loop_{slot}_model": model,
        }, loop_checks={slot: None})
        return False

    _check_loop(pid, slot, loop_file)

    files_update = {
        f"loop_{slot}":       str(loop_file) if loop_file.exists() else None,
        f"loop_{slot}_model": model,
    }
    if slot == "a":   # keep legacy loop/loop30 pointing at slot A
        files_update["loop"]  = files_update["loop_a"]
        files_update["loop30"] = files_update["loop_a"]
    state.update_project(pid, files=files_update)
    _log(pid, f"Slot {slot.upper()} — {label} done ✓")
    return True


def _run_step2_slot(pid: str, slot: str, model: str) -> None:
    """Generate (or regenerate) one loop slot with the chosen model.

    Step 2 makes ONE clip per run on purpose: the operator previews it and
    only pays for another run if it isn't right. Slot "b" exists only so
    projects created under the old two-clip comparison keep working."""
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        project = state.get_project(pid)
        if project is None:
            return

        slug    = project["slug"]
        bg_path = Path(project["files"]["background"])

        state.set_progress(pid, 5)
        ok = _gen_slot(pid, slot, model, bg_path, slug)
        state.set_progress(pid, 100)

        if ok:
            _log(pid, "Loop ready. Preview it, then use it or regenerate.")
            state.update_project(
                pid, status="idle",
                task={"running": False, "step_running": None, "error": None},
            )
        else:
            state.update_project(
                pid, status="error",
                task={"running": False, "step_running": None,
                      "error": f"Slot {slot.upper()} generation failed. Check the logs."},
            )

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid, status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def _run_loop_upscale(pid: str) -> None:
    """Sharpen the approved loop to 1080p. Never fails the video: when it
    cannot be done the loop stays as it is and a quality warning says so."""
    import time as _time
    import video_upscale as vu
    p    = state.get_project(pid)
    loop = Path((p.get("files") or {}).get("loop") or "")
    raw  = loop.with_name(loop.stem + "_raw.mp4")
    out  = loop.with_name(f"{p['slug']}_loop_hd.mp4")
    _log(pid, "Sharpening the animation to full HD (about 15 minutes)...")
    t0 = _time.time()
    try:
        vu.upscale_loop(raw, loop, out, log=lambda m: _log(pid, m))
    except Exception as exc:
        _log(pid, f"WARNING: the animation was not sharpened: {exc}")
        _record_quality(pid, "loop_hd", False, "The animation was not sharpened; the video uses the normal clip")
        return
    state.update_project(pid, files={"loop_hd": str(out), "loop": str(out), "loop30": str(out)})
    _record_quality(pid, "loop_hd", True)
    _log(pid, f"Animation sharpened to 1920x1080 in {(_time.time() - t0) / 60:.0f} min.")


def start_step2_slot(pid: str, slot: str, model: str) -> bool:
    """Generate or regenerate a single loop slot with the chosen model."""
    if slot not in ("a", "b") or model not in LOOP_MODELS:
        return False
    if is_running(pid):
        return False
    state.update_project(
        pid, status="running",
        task={"running": True, "step_running": 2, "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step2_slot, args=(pid, slot, model), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Step 2b — Suno music generation (optional, between Step 2 approval and Step 3)
# ---------------------------------------------------------------------------

def _run_step2b(pid: str, suno_prompt: str) -> None:
    """
    Launch Suno Chrome bot to generate music into the music/ folder.
    Chrome opens visibly — Suno detects headless browsers.
    """
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        from suno_automation import SunoAutomation

        _log(pid, f"Starting Suno music generation: '{suno_prompt}'")
        _log(pid, "Chrome will open on your desktop. Do not close it.")
        _log(pid, "This takes 10–30 minutes depending on track count.")
        state.set_progress(pid, 5)

        MUSIC_DIR = _music_dir(pid)
        MUSIC_DIR.mkdir(parents=True, exist_ok=True)

        sa = SunoAutomation(headless=False, download_dir=str(MUSIC_DIR))
        outputs = []
        try:
            if not sa.setup_driver():
                raise RuntimeError("Suno Chrome driver setup failed.")
            sa.login()
            state.set_progress(pid, 15)
            _log(pid, "Generating tracks (9 clicks × 2 tracks = ~18 songs)...")
            outputs = sa.generate(suno_prompt, repeats=9, per_click=2)
            if not outputs:
                raise RuntimeError("Suno returned no tracks. Check the Chrome window.")
        finally:
            sa.close()

        state.set_progress(pid, 100)
        state.update_project(
            pid,
            status="idle",
            task={
                "running":      False,
                "step_running": None,
                "error":        None,
                "suno_tracks":  len(outputs),
            },
        )
        _log(pid, f"Suno done. {len(outputs)} tracks saved to music/ folder.")
        _cid = (state.get_project(pid) or {}).get("channel_id", "")
        if _cid:
            import music_library as ml
            ml.scan(_cid, default_source="suno")   # index the new files

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def _run_step2b_beatoven(pid: str, prompt: str, count: int) -> None:
    """Generate `count` ambient tracks via Beatoven (fal.ai) and save as MP3s."""
    import random
    import generate_assets as ga

    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        _log(pid, f"Beatoven: generating {count} tracks (30s each)...")
        _log(pid, f"Style: {prompt}")
        MUSIC_DIR = _music_dir(pid)
        MUSIC_DIR.mkdir(parents=True, exist_ok=True)

        saved = 0
        for i in range(1, count + 1):
            import music_library as ml
            seed = ml.reserve_seed()
            _cid = (state.get_project(pid) or {}).get("channel_id", "")
            out_mp3 = MUSIC_DIR / f"{ml.ethereal_name(_cid)}.mp3"
            _log(pid, f"Track {i}/{count}…")
            try:
                ga.generate_music_beatoven(
                    output_mp3=out_mp3,
                    prompt=prompt,
                    duration=30.0,
                    seed=seed,
                )
                saved += 1
            except Exception as e:
                _log(pid, f"  Track {i} failed: {e}")
            state.set_progress(pid, int(i / count * 100))

        if saved == 0:
            raise RuntimeError("No tracks were generated. Check fal.ai balance and logs.")

        state.update_project(
            pid, status="idle",
            task={"running": False, "step_running": None, "error": None,
                  "beatoven_tracks": saved},
        )
        _log(pid, f"Beatoven done. {saved}/{count} tracks saved to music/ folder.")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid, status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step2b(pid: str, suno_prompt: str) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        status="running",
        task={"running": True, "step_running": "2b", "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step2b, args=(pid, suno_prompt), daemon=True)
    _register(pid, t)
    t.start()
    return True


def start_step2b_beatoven(pid: str, prompt: str, count: int = 18) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid, status="running",
        task={"running": True, "step_running": "2b_beatoven", "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step2b_beatoven, args=(pid, prompt, count), daemon=True)
    _register(pid, t)
    t.start()
    return True


def _generate_stable_tracks(cid: str, prompt: str, count: int, *,
                            triggered_by: str = "", allowance: str = "video",
                            pid: str | None = None, on_progress=None) -> int:
    """Generate `count` Stable Audio tracks into the channel's library.

    Every saved track is recorded in the music library (source, cost, who
    triggered it, which project, which allowance) and, when there is a
    project, its cost lands in that project's ledger and its count in the
    project's music_generated, which the per-video allowance meters.
    Sequential on purpose: a track takes 12 to 14 s end to end (measured
    2026-07-17), so twenty take about five minutes. Returns the number saved.
    """
    import generate_assets as ga
    import channels as ch
    import music_library as ml

    mdir = ch.music_dir(cid)
    saved = 0
    for i in range(1, count + 1):
        seed = ml.reserve_seed()          # never reused: no two channels get the same audio
        name = ml.ethereal_name(cid)      # the stem is shown in the video's Now Playing overlay
        out_mp3 = mdir / f"{name}.mp3"
        if pid:
            _log(pid, f"Track {i}/{count}: {name}…")
        try:
            ga.generate_music_stable_audio(
                output_mp3=out_mp3,
                prompt=prompt,
                duration=float(ml.TRACK_SECONDS),
                seed=seed,
            )
        except Exception as e:
            if pid:
                _log(pid, f"  Track {i} failed: {e}")
            else:
                print(f"[music {cid}] track {i} failed: {e}")
        else:
            saved += 1
            ml.add_generated(cid, out_mp3, source="stable_audio", cost=ml.TRACK_COST_USD,
                             triggered_by=triggered_by, project_id=pid or "",
                             allowance=allowance, duration_sec=ml.TRACK_SECONDS, seed=seed)
            if pid and allowance == "video":
                p = state.get_project(pid) or {}
                state.update_project(pid, music_generated=int(p.get("music_generated") or 0) + 1)
        finally:
            ml.release_name(cid, name)
        if on_progress:
            on_progress(i, count, saved)

    if pid and saved:
        what = "starter soundtrack tracks" if allowance == "starter" else "fresh Stable Audio tracks"
        state.add_ledger(pid, "music", f"{saved} {what}", ml.TRACK_COST_USD * saved)
    return saved


def _run_step2b_stable_audio(pid: str, prompt: str, count: int,
                             triggered_by: str = "") -> None:
    """Generate `count` tracks via fal.ai Stable Audio into the project's channel library."""
    import music_library as ml

    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        cid = (state.get_project(pid) or {}).get("channel_id", "") or ""
        if not cid:
            raise RuntimeError("This project has no channel; music libraries are per channel.")
        _log(pid, f"Stable Audio: generating {count} tracks ({ml.TRACK_SECONDS} s each, "
                  f"about 15 s per track)...")
        _log(pid, f"Style: {prompt}")

        saved = _generate_stable_tracks(
            cid, prompt, count, triggered_by=triggered_by, allowance="video", pid=pid,
            on_progress=lambda i, n, _s: state.set_progress(pid, int(i / n * 100)),
        )
        if saved == 0:
            raise RuntimeError("No tracks were generated. Check fal.ai balance and logs.")

        state.update_project(
            pid, status="idle",
            task={"running": False, "step_running": None, "error": None,
                  "stable_audio_tracks": saved},
        )
        _log(pid, f"Stable Audio done. {saved}/{count} tracks saved; the channel library "
                  f"now holds {ml.count(cid)}.")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid, status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step2b_stable_audio(pid: str, prompt: str, count: int = 18,
                              triggered_by: str = "") -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid, status="running",
        task={"running": True, "step_running": "2b_stable_audio", "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step2b_stable_audio,
                         args=(pid, prompt, count, triggered_by), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Starter soundtrack — channel-level music seeding (no project involved)
# ---------------------------------------------------------------------------

_seed_threads: dict[str, threading.Thread] = {}


def music_seed_running(cid: str) -> bool:
    with _registry_lock:
        t = _seed_threads.get(cid)
        return t is not None and t.is_alive()


def _run_music_seed(cid: str, prompt: str, count: int, triggered_by: str) -> None:
    import music_library as ml
    ml.set_seeding(cid, running=True, total=count, done=0, saved=0, error=None,
                   started_at=datetime.now().isoformat(timespec="seconds"), finished_at="")
    try:
        saved = _generate_stable_tracks(
            cid, prompt, count, triggered_by=triggered_by, allowance="starter",
            on_progress=lambda i, n, s: ml.set_seeding(cid, done=i, saved=s),
        )
        err = None if saved else "No tracks were generated. Check the fal.ai key and balance."
        ml.set_seeding(cid, running=False, error=err,
                       finished_at=datetime.now().isoformat(timespec="seconds"))
        if ml.starter_remaining(cid) == 0:
            ml.mark_starter_done(cid)
    except Exception as exc:
        ml.set_seeding(cid, running=False, error=str(exc),
                       finished_at=datetime.now().isoformat(timespec="seconds"))


def start_music_seed(cid: str, prompt: str, count: int, triggered_by: str = "") -> bool:
    """Generate a channel's starter soundtrack in the background. One run per
    channel at a time; progress lives in music_library.seeding(cid)."""
    if count <= 0:
        return False
    with _registry_lock:
        t = _seed_threads.get(cid)
        if t is not None and t.is_alive():
            return False
        t = threading.Thread(target=_run_music_seed, args=(cid, prompt, count, triggered_by),
                             daemon=True, name=f"music-seed-{cid}")
        _seed_threads[cid] = t
    t.start()
    return True


# ---------------------------------------------------------------------------
# FFmpeg progress helper — parses stderr for real-time progress bar updates
# ---------------------------------------------------------------------------

_TIME_PAT = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")


def _ffmpeg_with_progress(
    cmd: list,
    pid: str,
    total_seconds: float,
    base_pct: int = 50,
    end_pct: int = 95,
    cwd: str = None,
) -> None:
    """
    Run an FFmpeg command and update project progress from stderr time= output.
    base_pct → end_pct defines the percentage range this call occupies.
    Raises RuntimeError on non-zero exit code.
    """
    proc = subprocess.Popen(
        cmd,
        stderr=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        text=True,
        cwd=cwd,
        encoding="utf-8",
        errors="replace",
    )
    for line in proc.stderr:
        line = line.strip()
        if not line:
            continue
        if not line.startswith("frame=") and not line.startswith("size="):
            _log(pid, line[:300])
        m = _TIME_PAT.search(line)
        if m and total_seconds > 0:
            h  = float(m.group(1))
            mn = float(m.group(2))
            s  = float(m.group(3))
            elapsed  = h * 3600 + mn * 60 + s
            fraction = min(elapsed / total_seconds, 1.0)
            pct = int(base_pct + fraction * (end_pct - base_pct))
            state.set_progress(pid, pct)
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg exited with code {proc.returncode}")


# ---------------------------------------------------------------------------
# Step 3 — Build 1-hour video
# ---------------------------------------------------------------------------

def _ensure_tracks(pid: str, cid: str, song_count: int) -> tuple[list[Path], int]:
    """The channel's tracks for a render, generating any shortfall first.

    Step 3 used to shuffle whatever was in the folder and take up to
    song_count: a customer with three tracks got a nine-minute "one hour"
    video with no warning, and an empty library failed deep inside ffmpeg.
    Now the plan's cap is applied, the missing tracks are generated before
    the render (starter soundtrack first, then this video's fresh-track
    allowance), and a render that would still come up short fails with a
    clear message before any money is spent.

    Returns (files, effective song count).
    """
    import time as _time
    import channels as ch
    import music_library as ml
    import tiers

    if not cid:   # no channel, no music: there is no shared folder to fall back to
        raise RuntimeError("This project has no channel. Music is private to a channel "
                           "and never shared, so there is nothing to render with.")

    chan  = ch.get_channel(cid) or {}
    owner = chan.get("owner", "")
    name  = chan.get("channel_name") or "This channel"

    cap = tiers.music_cap(owner) if owner else None
    if cap is not None and (song_count <= 0 or song_count > cap):
        mins = int(round((cap * ml.TRACK_SECONDS - (cap - 1) * ml.CROSSFADE_SEC) / 60))
        _log(pid, f"{tiers.tier(owner)['label']} plan renders up to {cap} tracks per video "
                  f"(about {mins} minutes); using {cap}.")
        song_count = cap

    # A starter soundtrack still generating (kicked off at onboarding) is
    # about to add tracks: wait for it rather than generating twice.
    if music_seed_running(cid):
        _log(pid, "Starter soundtrack is still generating — waiting for it before the render...")
        waited = 0
        while music_seed_running(cid) and waited < 1800:
            _time.sleep(5)
            waited += 5

    have = ml.usable_files(cid)
    kept_out = ml.blocked(cid)
    if kept_out:
        _log(pid, f"{len(kept_out)} track(s) are kept out of videos (claimed or set aside): "
                  + ", ".join(Path(n).stem for n in list(kept_out)[:5]) + ("..." if len(kept_out) > 5 else ""))
    if song_count <= 0:
        if not have:
            raise RuntimeError(f"{name} has no music tracks yet. Generate music or add "
                               f"tracks, then build.")
        return have, song_count

    short = song_count - len(have)
    if short <= 0:
        return have, song_count

    if ml.approval_on(cid):      # a new song could not be used anyway until the owner hears it
        raise RuntimeError(f"{name} has {len(have)} approved song(s) but this video needs {song_count}. "
                           f"Approve or add {short} more on the Songs page, or make the video shorter.")

    plan = tiers.shortfall_plan(owner, pid, cid, short) if owner else [("video", short)]
    planned = sum(n for _, n in plan)
    if planned < short:
        raise RuntimeError(
            f"{name} has {len(have)} track(s) but this video needs {song_count}. "
            f"Your plan allows {planned} more generated track(s) for this video. "
            f"Lower the song count, add your own tracks, or upgrade for more fresh music.")

    _log(pid, f"Library has {len(have)} track(s); this video needs {song_count}. "
              f"Generating {short} before the render (about 15 s per track).")
    prompt = chan.get("music_style") or ""
    if not prompt:
        try:
            import seo_generator as sg
            prompt = sg.build_music_prompt((state.get_project(pid) or {}).get("title") or "Deep Focus")
        except Exception:
            prompt = "ambient, deep, slow, instrumental"
    for allowance, n in plan:
        label = ("the channel's starter soundtrack" if allowance == "starter"
                 else "this video's fresh-track allowance")
        _log(pid, f"Generating {n} track(s) under {label}...")
        _generate_stable_tracks(cid, prompt, n, triggered_by=owner, allowance=allowance, pid=pid)

    have = ml.usable_files(cid)
    if len(have) < song_count:
        raise RuntimeError(
            f"{name} has {len(have)} track(s) after generating; this video needs {song_count}. "
            f"Some tracks failed to generate — check the fal.ai key and balance, then re-run.")
    return have, song_count


def render_space_needed_gb(target_min: int = 0, song_count: int = 18) -> int:
    """Free disk a render needs, in GB. Measured 2026-10: finished 2-hour
    videos are 1.9 to 2.3 GB and 1-hour ones 1.5 to 2.1 GB, plus a temporary
    audio file of about 0.2 GB. About 3.5 GB per hour of video is roughly
    three times that, with a 4 GB floor. (The first version asked for 8 GB
    per hour, which refused 2-hour renders with 7.8 GB free.)"""
    hours = (target_min / 60.0) if target_min > 0 else (max(song_count, 1) * 190 / 3600.0)
    return max(4, int(-(-3.5 * hours // 1)))


def _select_tracks(cid: str, files: list, song_count: int, target_min: int,
                   crossfade: float) -> list:
    """Which of the channel's tracks go into this render, in play order.

    Least-used tracks come first, so a library rotates instead of a random
    shuffle repeating the same songs across videos. With a target length,
    tracks are added until the crossfaded playlist reaches it; otherwise the
    first song_count are taken (0 = all). A plan cap, which shows up as a
    song_count below what the length needs, wins over the length."""
    import music_library as ml
    needs = ml.tracks_for(target_min * 60, crossfade=crossfade) if target_min > 0 else 0
    if target_min > 0 and (song_count <= 0 or song_count >= needs):
        chosen = ml.pick_for_length(cid, files, target_min * 60, crossfade)
    else:
        ordered = ml.least_used_first(cid, files)
        chosen = ordered[:song_count] if song_count > 0 else ordered
    random.shuffle(chosen)
    return chosen


def _run_step3(pid: str) -> None:
    import tempfile

    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import build_video as bv

        project     = state.get_project(pid)
        if project is None:
            return

        slug        = project["slug"]
        # Prefer the approved AI-animated loop (chosen in Step 2) as the background.
        # build_assemble_cmd auto-detects image vs video and applies -stream_loop -1
        # for video files so the clip loops seamlessly for the full hour.
        # Fall back to the static background image if no loop was generated.
        _loop_video = project["files"].get("loop")
        _bg_frame = (project["files"].get("bg_frame") or
                     project["files"].get("background") or
                     project["files"].get("raw_image"))
        _bg_source = _loop_video or _bg_frame
        if not _bg_source:
            raise RuntimeError("No background found. Complete Step 1 (and optionally Step 2) before running Step 3.")
        if _loop_video:
            _log(pid, f"Using approved animated loop: {Path(_loop_video).name}")
        else:
            _log(pid, f"No animated loop found — using static background image.")
        loop_path   = Path(_bg_source)
        song_cfg    = project["song_config"]
        song_count     = int(song_cfg.get("count", 18))
        target_min     = int(song_cfg.get("target_minutes") or 0)   # 0 = use the track count
        crossfade      = float(song_cfg.get("crossfade_sec", 2.0))
        channel        = song_cfg.get("channel_name", "Ultra Focus Zone")
        overlay_style  = song_cfg.get("overlay_style", "default")   # "default"|"minimal"|"none"
        logo_path_str  = song_cfg.get("logo_path", None)
        logo_path_val  = Path(logo_path_str) if logo_path_str and Path(logo_path_str).exists() else None
        no_overlay     = (overlay_style == "none")

        VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
        final_out = VIDEOS_DIR / f"{slug}_1hr.mp4"

        # Preflight: a 1-hour 1080p render needs several GB — fail in one
        # second with a clear message, not 79s in with an empty ffmpeg error.
        import shutil as _shutil
        need_gb = render_space_needed_gb(target_min, song_count)
        free_gb = _shutil.disk_usage(VIDEOS_DIR).free / 1e9
        if free_gb < need_gb:
            raise RuntimeError(
                f"Not enough disk space to render: {free_gb:.1f} GB free on "
                f"{VIDEOS_DIR}; a video this long needs about {need_gb} GB. "
                f"Free up space and re-run."
            )

        # The channel's private library, with any shortfall generated first:
        # a render never silently comes out shorter than the song count asks.
        cid = project.get("channel_id", "") or ""
        import music_library as ml
        if target_min > 0:
            # The length is the setting; the count is only the shortfall
            # guard's estimate of how many tracks that takes.
            song_count = ml.tracks_for(target_min * 60, crossfade=crossfade)
        mp3_files, song_count = _ensure_tracks(pid, cid, song_count)
        mp3_files = _select_tracks(cid, mp3_files, song_count, target_min, crossfade)
        song_count = len(mp3_files)
        if target_min > 0:
            durs = ml.durations(cid, mp3_files)
            mins = ml.playlist_seconds((durs[p.name] for p in mp3_files), crossfade) / 60
            _log(pid, f"Target length {target_min} minutes; these {song_count} tracks "
                      f"run about {mins:.0f} minutes.")

        # Record the actual playlist: SEO chapters must reflect THIS video's
        # order, not an alphabetical guess at the channel's library.
        state.update_project(pid, song_config={"songs": [str(p) for p in mp3_files],
                                               "count": song_count,
                                               "target_minutes": target_min})
        if cid:
            import music_library as ml
            ml.record_use(cid, [p.name for p in mp3_files])

        _log(pid, f"Using {len(mp3_files)} tracks from {_music_dir(pid).name}/")
        _log(pid, f"Output: {final_out.name}")

        state.set_progress(pid, 5)

        _log(pid, "Merging audio tracks...")
        with tempfile.NamedTemporaryFile(suffix=".m4a", delete=False) as tmp:
            master_audio = Path(tmp.name)

        panel_png_path = None
        try:
            bv.merge_audio(mp3_files, master_audio, crossfade)
            state.set_progress(pid, 40)

            overlay_filter = None
            if not no_overlay:
                _log(pid, "Computing Now Playing timings...")
                timings = bv.get_song_timings(mp3_files, crossfade)
                overlay_filter = bv.build_overlay_filter(timings, channel)

                if overlay_style != "minimal":
                    _, _ptmp = tempfile.mkstemp(suffix=".png")
                    panel_png_path = Path(_ptmp)
                    bv.generate_panel_png(panel_png_path)

            state.set_progress(pid, 50)
            total_seconds = bv.ffprobe_duration(str(master_audio))
            est_min = max(5, round(total_seconds / 3600 * 20))     # measured: about 20 min per hour of video here
            _log(pid, f"Encoding final video ({total_seconds / 60:.0f} minutes of audio; "
                      f"roughly {est_min} minutes to encode)...")

            if hasattr(bv, "build_assemble_cmd"):
                ffmpeg_cmd = bv.build_assemble_cmd(
                    loop_path, master_audio, final_out, overlay_filter, panel_png_path
                )
                _ffmpeg_with_progress(
                    ffmpeg_cmd, pid, total_seconds,
                    base_pct=50, end_pct=95,
                    cwd=str(AUTOMATION_DIR),
                )
            else:
                bv.assemble_video(loop_path, master_audio, final_out, overlay_filter, panel_png_path, logo_path_val)

            state.set_progress(pid, 100)
            state.update_project(
                pid,
                status="done",
                files={"final_video": str(final_out)},
                task={"running": False, "step_running": None, "error": None},
            )
            _log(pid, f"Done! Final video: {final_out.name}")

        finally:
            master_audio.unlink(missing_ok=True)
            if panel_png_path is not None:
                try:
                    panel_png_path.unlink(missing_ok=True)
                except PermissionError:
                    pass

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step3(pid: str, song_count: int, crossfade_sec: float,
                channel_name: str, overlay_style: str = "default",
                logo_path: str | None = None) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        song_config={
            "count": song_count,
            "crossfade_sec": crossfade_sec,
            "channel_name": channel_name,
            "overlay_style": overlay_style,
            "logo_path": logo_path,
        },
        status="running",
        task={"running": True, "step_running": 3, "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step3, args=(pid,), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Step 4a — Generate SEO metadata (runs in background thread)
# ---------------------------------------------------------------------------

def _run_step4_seo(pid: str) -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import seo_generator as sg
        import channel_profile as cp
        import channels as ch

        project = state.get_project(pid)
        if project is None:
            return

        _log(pid, "Generating SEO from research (channel, reference channels, YouTube search)…")
        cid     = project.get("channel_id", "")
        profile = ch.get_channel(cid) if cid else cp.load()
        seo     = sg.generate_seo(project, profile, log=lambda m: _log(pid, m))

        state.set_progress(pid, 100)
        state.update_project(
            pid,
            status="idle",
            seo={
                "title":       seo["title"],
                "description": seo["description"],
                "tags":        seo["tags"],
                "alt_titles":  seo.get("alt_titles", []),
                "rationale":   seo.get("rationale", ""),
                "source":      seo.get("source", ""),
                "cost_usd":    seo.get("cost_usd", 0.0),
                "evidence":    seo.get("evidence", {}),
                "generated":   True,
            },
            task={"running": False, "step_running": None, "error": None},
        )
        _log(pid, f"SEO ready: {seo['title']}")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


# ---------------------------------------------------------------------------
# Step 3b — TikTok cuts: one vertical post per song, captions from research
# ---------------------------------------------------------------------------

def _tiktok_captions(pid: str, project: dict, cuts: list, only_missing: bool = True) -> list:
    """Write captions from the research pack (one Claude call). By default only
    cuts without a caption are written; the channel's existing captions are
    shown to the writer so openings keep varying across posts."""
    from datetime import datetime
    import seo_generator as sg
    import seo_research as sr
    import channels as ch

    cid      = project.get("channel_id", "")
    profile  = ch.get_channel(cid) or {}
    targets  = [c for c in cuts if c.get("status") == "rendered" and (not only_missing or not c.get("caption"))]
    if not targets:
        _log(pid, "Captions: nothing to write.")
        return cuts
    existing = []
    for p in state.projects_for_channel(cid):
        for c in p.get("tiktok_cuts") or []:
            if c.get("caption") and c not in targets:
                existing.append(c["caption"])
    research = sr.ensure_fresh(cid, profile, log=lambda m: _log(pid, m))
    evidence = sr.build_evidence(cid, profile, project, research)
    result, usage = sg.write_tiktok_captions(evidence, targets, existing_captions=existing[-40:],
                                             log=lambda m: _log(pid, m))
    by_n = {c.n: c for c in result.captions}
    for c in cuts:
        w = by_n.get(c["n"])
        if w:
            c["caption"]  = w.caption
            c["hashtags"] = w.hashtags
    state.update_project(
        pid, tiktok_cuts=cuts,
        tiktok_captions={"rationale": result.rationale, "cost_usd": usage["cost_usd"],
                         "written_at": datetime.now().isoformat(timespec="seconds")},
    )
    _log(pid, f"Caption approach: {result.rationale}")
    return cuts


def _finish_task(pid: str, error: str | None = None) -> None:
    """Restore the project's pre-task status (a rendered Step 3 stays 'done')."""
    project = state.get_project(pid) or {}
    resume  = (project.get("task") or {}).get("resume_status") or "idle"
    state.update_project(
        pid, status="error" if error else resume,
        task={"running": False, "step_running": None, "error": error, "resume_status": None},
    )


def _run_tiktok_cuts(pid: str, count: int = 3, with_captions: bool = True) -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import tiktok_cuts as tc
        project = state.get_project(pid)
        if project is None:
            return
        cuts = tc.create_cuts(pid, count, log=lambda m: _log(pid, m),
                              progress=lambda pct: state.set_progress(pid, pct))
        if with_captions:
            try:
                _tiktok_captions(pid, project, cuts)
            except Exception as e:
                _log(pid, f"Captions skipped: {e}")
        _finish_task(pid)
    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        _finish_task(pid, error=str(exc))
    finally:
        sys.stdout = orig_stdout


def _run_tiktok_captions(pid: str) -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        project = state.get_project(pid)
        if project is None:
            return
        cuts = project.get("tiktok_cuts") or []
        if not cuts:
            raise RuntimeError("No vertical videos yet. Create some first.")
        _tiktok_captions(pid, project, cuts, only_missing=False)
        _finish_task(pid)
    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        _finish_task(pid, error=str(exc))
    finally:
        sys.stdout = orig_stdout


def _start_side_task(pid: str, label: str, target, args: tuple) -> bool:
    """Start a task that must not disturb the project's step/status when done."""
    if is_running(pid):
        return False
    project = state.get_project(pid) or {}
    resume  = project.get("status") if project.get("status") in ("idle", "done") else "idle"
    state.update_project(
        pid, status="running",
        task={"running": True, "step_running": label, "progress_pct": 0, "log": [],
              "error": None, "resume_status": resume},
    )
    t = threading.Thread(target=target, args=args, daemon=True)
    _register(pid, t)
    t.start()
    return True


def start_tiktok_cuts(pid: str, count: int = 3) -> bool:
    return _start_side_task(pid, "3b_tiktok", _run_tiktok_cuts, (pid, count))


def start_tiktok_captions(pid: str) -> bool:
    return _start_side_task(pid, "3b_captions", _run_tiktok_captions, (pid,))


def start_step4_seo(pid: str) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        status="running",
        task={"running": True, "step_running": "4seo", "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step4_seo, args=(pid,), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Step 4b — Upload to YouTube
# ---------------------------------------------------------------------------

def _run_step4_upload(pid: str) -> None:
    orig_stdout = sys.stdout
    sys.stdout = _LogCapture(pid, orig_stdout)
    try:
        import youtube_upload as yu

        project = state.get_project(pid)
        if project is None:
            return

        final_video = project["files"].get("final_video")
        if not final_video or not Path(final_video).exists():
            raise RuntimeError("Final video file not found. Complete Step 3 first.")

        seo         = project.get("seo", {})
        yt          = project.get("youtube", {})
        cid         = project.get("channel_id", "") or ""
        title       = seo.get("title") or project.get("title") or "Deep Focus Music"
        description = seo.get("description", "")
        tags        = seo.get("tags", [])
        publish_at  = yt.get("scheduled_publish_at") or None
        thumbnail   = project["files"].get("thumbnail")

        _log(pid, f"Uploading to YouTube: {title[:60]}…")
        _log(pid, f"Requested channel credentials: {cid or 'default'}")
        if publish_at:
            _log(pid, f"Scheduled for: {publish_at}")
        else:
            _log(pid, "No publish time set — video will go public immediately.")
        if thumbnail and Path(thumbnail).exists():
            _log(pid, f"Thumbnail: {Path(thumbnail).name}")
        else:
            _log(pid, "No thumbnail file found — skipping thumbnail upload.")
        state.set_progress(pid, 5)

        # Update upload status before starting
        state.update_project(pid, youtube={"upload_status": "uploading", "upload_error": None})

        def _progress_cb(sent, total):
            if total and total > 0:
                pct = int(5 + 90 * sent / total)
                try:
                    state.set_progress(pid, min(pct, 95))
                except Exception:
                    pass    # a progress bar is not worth an upload: one failed save once aborted an upload midway

        for _i, _t in enumerate(tags):
            _bad = [c for c in str(_t) if c in '<>"&' or ord(c) > 127]
            _log(pid, f"  tag[{_i}] {repr(_t)}" + (f" BAD:{_bad}" if _bad else ""))
        _log(pid, f"Tags total chars: {sum(len(str(t)) for t in tags)}")
        result = yu.upload_video(
            video_path=final_video,
            title=title,
            description=description,
            tags=tags,
            publish_at=publish_at,
            thumbnail_path=thumbnail,
            progress_callback=_progress_cb,
            cid=cid,
        )

        if result["ok"]:
            if result.get("warning"):
                _log(pid, f"WARNING: {result['warning']}")
            state.set_progress(pid, 100)

            # Sync calendar date from YouTube's confirmed publishAt
            # (takes priority over whatever was stored locally)
            confirmed_pub = result.get("publish_at") or ""
            if confirmed_pub:
                cal_date = utc_to_local_date(confirmed_pub)
            else:
                project = state.get_project(pid)
                pub_at = (project or {}).get("youtube", {}).get("scheduled_publish_at") or ""
                cal_date = utc_to_local_date(pub_at) if pub_at else datetime.now().strftime("%Y-%m-%d")

            update_kwargs = dict(
                step=4,
                status="done",
                scheduled_date=cal_date,
                youtube={
                    "upload_status": "done",
                    "video_id":      result["video_id"],
                    "video_url":     result["video_url"],
                    "scheduled_publish_at": confirmed_pub or None,
                    "upload_error":  None,
                    "upload_progress_pct": 100,
                },
                task={"running": False, "step_running": None, "error": None},
            )

            state.update_project(pid, **update_kwargs)
            _log(pid, f"Uploaded! {result['video_url']}")
        else:
            raise RuntimeError(result["error"] or "Upload failed.")

    except Exception as exc:
        _log(pid, f"ERROR: {exc}")
        state.update_project(
            pid,
            status="error",
            youtube={"upload_status": "error", "upload_error": str(exc)},
            task={"running": False, "step_running": None, "error": str(exc)},
        )
    finally:
        sys.stdout = orig_stdout


def start_step4_upload(pid: str) -> bool:
    if is_running(pid):
        return False
    state.update_project(
        pid,
        status="running",
        task={"running": True, "step_running": "4upload", "progress_pct": 0, "log": [], "error": None},
    )
    t = threading.Thread(target=_run_step4_upload, args=(pid,), daemon=True)
    _register(pid, t)
    t.start()
    return True


# ---------------------------------------------------------------------------
# Utility — suggest next available publish slot
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Image Library — standalone image generation (not tied to a project)
# ---------------------------------------------------------------------------

def _run_library_generate(cid: str, prompt: str, count: int) -> None:
    import time as _time
    import image_library as il
    try:
        import generate_assets as ga
        import channels as ch

        if not prompt:                        # this channel's own notes
            prefix = ch.build_prompt_prefix(cid) if cid else ""
            prompt = (prefix + ", " if prefix else "") + \
                     "warm ambient lighting, cinematic architectural photography, ultra realistic"

        slug = f"lib_{int(_time.time())}"
        paths = ga.generate_ai_images(prompt, OUTPUT_DIR, slug, count=count,
                                      style=ch.image_style(cid))
        il.add_batch(cid, prompt, paths)

    except Exception as exc:
        il.set_generating(cid, False, error=str(exc))


def start_library_generate(cid: str, prompt: str, count: int = 4) -> None:
    """Generate images for this channel's image library in a background thread."""
    t = threading.Thread(target=_run_library_generate, args=(cid, prompt, count), daemon=True)
    t.start()


# ---------------------------------------------------------------------------
def utc_to_local_date(utc_iso: str) -> str:
    """
    Convert a genuine-UTC ISO string to the local calendar day (YYYY-MM-DD).

    The dashboard runs on the user's own machine, so the server-local day is
    the day they see in the browser — truncating the UTC string instead puts
    evening schedules on the wrong calendar day.
    """
    from datetime import timezone

    try:
        dt = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().date().isoformat()
    except ValueError:
        return utc_iso[:10]


def suggest_next_slot() -> str:
    """
    Return an ISO 8601 UTC datetime string for the next sensible publish slot:
      - At least 7 days from the most recently scheduled video
      - Falls on a weekday (Mon–Fri)
      - At 14:00 UTC
    """
    from datetime import date, timedelta, timezone
    import state as _state

    # Find the latest scheduled date across all projects
    latest = date.today()
    for p in _state.all_projects():
        ds = p.get("scheduled_date")
        if ds:
            try:
                d = date.fromisoformat(ds)
                if d > latest:
                    latest = d
            except ValueError:
                pass

    # Start 7 days after the latest scheduled date
    candidate = latest + timedelta(days=7)

    # Push forward to a weekday (Mon=0 … Fri=4)
    while candidate.weekday() > 4:
        candidate += timedelta(days=1)

    return candidate.isoformat() + "T14:00:00Z"

