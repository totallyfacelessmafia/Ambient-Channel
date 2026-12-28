"""
autopilot.py — Hands-free pipeline runner + cadence scheduler.

The auto-runner drives a project through every step with default decisions
(the clicks a human would make), a wall-time watchdog per stage, and a
usage/cost ledger recorded in project state. The scheduler creates project
shells to match each channel's cadence ("N videos per week on these days")
and runs the auto-runner with enough lead time that videos upload as
*private* with a publishAt — giving the user a veto window before anything
goes live.

Stage failure policies (decided 2026-07-17):
  images   -> retry once, then abort
  select   -> abort on hard failure (4K upscale inside already degrades)
  title    -> retry once, then abort
  loop     -> every clip is measured (loop_check): camera must be still and
              the loop point clean. A clip that fails is thrown away and
              the loop point clean, and the scene must visibly move. A clip
              that fails is thrown away and generated once more; if that
              fails too, the manager holds the video (a still image is not a
              video, owner 2026-10-30)
  music    -> continue with the channel's own library (recorded as quality warning)
  build    -> abort (local FFmpeg failures aren't transient)
  seo      -> abort
  upload   -> retry once, then abort
Aborts and degradations are recorded via tasks._record_quality and the
project lands in status="error" with the reason — never wedged.

A scheduled video that fails is run again by the scheduler (it resumes from
the last finished stage, so nothing is paid for twice) up to MAX_ATTEMPTS
times while its publish time is still far enough ahead. A run cut off by a
server restart is picked up the same way. The owner is emailed only when a
video is given up on, not on every attempt.
"""

import json
import shutil
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import channels as ch
import music_library as ml
import state
import tasks

# ---------------------------------------------------------------------------
# Stage wall-time caps (seconds)
# ---------------------------------------------------------------------------

STAGE_CAPS = {
    "images": 900,
    "select": 900,       # includes the 4K upscale pass
    "title":  300,
    "loop":   1800,
    "upscale": 3600,     # sharpening the approved loop on this machine
    "music":  3600,      # N tracks at up to ~6 min each
    "build":  5400,      # 1-hour render, CPU worst case
    "seo":    600,       # research refresh (YouTube) + Claude writer
    "tiktok": 1800,      # ~18 vertical renders at ~20 s each + one caption call
    "upload": 3600,
}

# Estimated cost per stage (USD) for the usage ledger.
LOOP_MODEL_COST = {
    "kling_v16":     0.25,
    "kling_v21":     0.28,
    "seedance_lite": 0.36,
    "hailuo_pro":    0.48,
    "seedance_pro":  1.24,
}
IMAGES_COST      = 0.24   # 4 FLUX Ultra candidates
UPSCALE_COST     = 0.05
MUSIC_TRACK_COST = ml.TRACK_COST_USD   # Stable Audio 2.5 per track ($0.20)

# Scheduled runs: how often a failed video is tried again, how long to wait
# between tries, and how close to its publish time a run may still start
# (a full run takes about 40 minutes; YouTube refuses a publish time that
# has already passed by the time the upload finishes).
MAX_ATTEMPTS     = 3
RETRY_WAIT_MIN   = 20
MIN_FINISH_HOURS = 1.5

# Out of generation credit: the video pauses (it is not failed and its tries
# are not used up), the owner is told once, and the scheduler tries again on
# its own every CREDIT_RETRY_MIN minutes. A try while the account is still
# empty costs nothing: the first paid call is refused straight away.
CREDIT_RETRY_MIN = 30
CREDIT_MIN_USD   = 3.0      # balance a full video needs (about $1.70 plus a redo)
_CREDIT_MARKERS  = ("exhausted balance", "insufficient balance", "insufficient credit",
                    "insufficient funds", "user is locked", "top up your balance")
_RUN_START_LINE  = "AUTOPILOT: starting hands-free run."

# Only one autopilot run at a time — serializes GPU/CPU load and avoids the
# known stdout-capture race between concurrent project threads.
_runner_lock = threading.Lock()
_current_run: dict = {"pid": None, "stage": None, "started_at": None}


def current_run() -> dict:
    return dict(_current_run)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _mark_running(pid: str, step_label) -> None:
    """Mimic the start_* wrappers so the dashboard shows live progress."""
    state.update_project(
        pid, status="running",
        task={"running": True, "step_running": step_label,
              "progress_pct": 0, "error": None},
    )


def stage_cap(name: str, pid: str = "") -> int:
    """Wall-time cap for a stage. The build scales with the video's length:
    the 90-minute cap was set for 1-hour renders, and a 2-hour render on a
    busy night ran past it (2026-10-26) while the encoder kept going."""
    cap = STAGE_CAPS[name]
    if name == "build" and pid:
        sc = (state.get_project(pid) or {}).get("song_config") or {}
        minutes = int(sc.get("target_minutes") or 0) or int(sc.get("count") or 18) * 190 // 60
        cap = max(cap, int(minutes * 60 * 1.5) + 1800)
    return cap


def _stage(pid: str, name: str, fn, args: tuple, step_label) -> str:
    """
    Run one pipeline stage under a wall-time cap.
    Returns "ok", "timeout", or "error".
    The _run_* functions manage project status themselves; a timeout leaves
    the stage thread orphaned (daemon) and we take over the state.
    """
    _current_run.update(pid=pid, stage=name)
    _mark_running(pid, step_label)

    err: list = []

    def _target():
        try:
            fn(*args)
        except BaseException as exc:
            err.append(exc)

    cap = stage_cap(name, pid)
    t = threading.Thread(target=_target, daemon=True, name=f"autopilot-{name}")
    t.start()
    t.join(cap)

    if t.is_alive():
        state.update_project(
            pid, status="error",
            task={"running": False, "step_running": None,
                  "error": f"Autopilot: stage '{name}' exceeded its "
                           f"{cap}s time cap."},
        )
        return "timeout"
    if err:
        # _run_* normally catch their own errors; this is a raise from a
        # direct helper call (e.g. ambient fallback).
        state.update_project(
            pid, status="error",
            task={"running": False, "step_running": None, "error": str(err[0])},
        )
        return "error"

    project = state.get_project(pid) or {}
    return "error" if project.get("status") == "error" else "ok"


def _ledger_add(pid: str, stage: str, detail: str, cost: float) -> None:
    state.add_ledger(pid, stage, detail, cost)


def _will_retry(project: dict) -> bool:
    """True when the scheduler will run this failed video again on its own."""
    chan = ch.get_channel(project.get("channel_id", "") or "") or {}
    cfg  = chan.get("autopilot") or {}
    if not cfg.get("enabled") or not scheduler_running():
        return False
    if int(project.get("autopilot_attempts") or 0) >= MAX_ATTEMPTS:
        return False
    slot = slot_utc(project.get("scheduled_date") or "", cfg)
    if slot is None:
        return False
    now = datetime.now(timezone.utc)
    return now + timedelta(hours=MIN_FINISH_HOURS, minutes=RETRY_WAIT_MIN) < slot


def credit_problem(pid: str) -> str:
    """The line that says generation credit ran out during this run, or ""."""
    p = state.get_project(pid) or {}
    task = p.get("task") or {}
    log = list(task.get("log") or [])
    start = max((i for i, line in enumerate(log) if _RUN_START_LINE in line), default=-1)
    for text in [task.get("error") or ""] + log[start + 1:]:
        if any(m in str(text).lower() for m in _CREDIT_MARKERS):
            return str(text)
    return ""


def fal_balance():
    """The fal account balance in USD, or None when it can't be read. Needs
    an admin-scoped key (fal.admin_key in config.json, or FAL_ADMIN_KEY): the
    ordinary generation key is not allowed to read billing."""
    import json, os, urllib.request
    key = os.environ.get("FAL_ADMIN_KEY", "")
    if not key:
        try:
            cfg = json.loads((Path(__file__).resolve().parent.parent
                              / "UltraFocusZone_Automation" / "config.json").read_text())
            key = (cfg.get("fal") or {}).get("admin_key", "")
        except (OSError, ValueError):
            key = ""
    if not key:
        return None
    req = urllib.request.Request("https://api.fal.ai/v1/account/billing?expand=credits",
                                 headers={"Authorization": f"Key {key}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            credits = (json.loads(r.read()) or {}).get("credits") or {}
        return float(credits.get("current_balance"))
    except Exception:
        return None


def pause_for_credit(pid: str, detail: str = "") -> None:
    """Generation credit ran out: pause the video where it is. Finished stages
    are kept, so nothing is paid for twice when it continues."""
    p = state.get_project(pid) or {}
    first = p.get("autopilot_state") != "credit"
    tasks._log(pid, "AUTOPILOT: paused, generation credit ran out"
                    + (f" ({detail.strip()[:160]})" if detail else "")
                    + f". It tries again every {CREDIT_RETRY_MIN} minutes, or press Continue after topping up.")
    state.update_project(
        pid, status="idle", autopilot_state="credit",
        # this try never really ran: give it back
        autopilot_attempts=max(0, int(p.get("autopilot_attempts") or 1) - 1),
        credit_paused_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        task={"running": False, "step_running": None,
              "error": "Paused: fal balance exhausted. Top up, then press Continue."},
    )
    if first:
        try:
            import notifications
            notifications.notify_credit(pid)
        except Exception:
            pass
        _alert_fal_empty(p.get("title") or "", pid)


# Operator alerts on the fal balance (Telegram). The empty alert fires when a
# paid call is refused; the low alert needs an admin key to read the balance.
FAL_EMPTY_REPEAT_H = 6        # one "empty" alert per this many hours, not one per video
FAL_LOW_REPEAT_H   = 12       # while it stays low, remind this often
BALANCE_WATCH_MIN  = 30
_fal_alerts = {"empty": None, "low": None}


def _alert_fal_empty(title: str = "", pid: str = "", now=None) -> bool:
    now = now or datetime.now(timezone.utc)
    last = _fal_alerts["empty"]
    if last and now - last < timedelta(hours=FAL_EMPTY_REPEAT_H):
        return False
    try:
        import notifications
        if not notifications.telegram_fal_empty(title, pid).get("ok"):
            return False
    except Exception:
        return False
    _fal_alerts["empty"] = now
    return True


def check_fal_balance(now=None):
    """Read the balance (admin key only) and alert when it is low or empty.
    Re-arms once it is topped up above the threshold. Returns the balance."""
    import notifications
    now = now or datetime.now(timezone.utc)
    balance = fal_balance()
    if balance is None:
        return None
    threshold = notifications.telegram_config()["low_balance_usd"]
    if balance <= 0:
        _alert_fal_empty(now=now)
    elif balance < threshold:
        last = _fal_alerts["low"]
        if not last or now - last >= timedelta(hours=FAL_LOW_REPEAT_H):
            if notifications.telegram_fal_low(balance, threshold).get("ok"):
                _fal_alerts["low"] = now
    else:
        _fal_alerts["low"] = None
        _fal_alerts["empty"] = None
    return balance


def _balance_watch_loop() -> None:
    while True:
        try:
            check_fal_balance()
        except Exception as exc:
            print(f"[fal balance watch] error: {exc}")
        time.sleep(BALANCE_WATCH_MIN * 60)


def _fail(pid: str, msg: str) -> None:
    detail = credit_problem(pid)
    if detail:
        pause_for_credit(pid, detail)
        return
    tasks._log(pid, f"AUTOPILOT ABORT: {msg}")
    state.update_project(
        pid, status="error", autopilot_state="failed",
        task={"running": False, "step_running": None, "error": f"Autopilot: {msg}"},
    )
    project = state.get_project(pid) or {}
    if _will_retry(project):
        n = int(project.get("autopilot_attempts") or 0)
        tasks._log(pid, f"AUTOPILOT: will try again in about {RETRY_WAIT_MIN} minutes "
                        f"(attempt {n} of {MAX_ATTEMPTS} used).")
        return
    try:
        import notifications
        notifications.notify_failed(pid, msg)
    except Exception:
        pass


def _ambient_fallback(pid: str, why: str = "") -> bool:
    """Loop degrade path: zero-AI ambient loop from the background still."""
    import generate_assets as ga
    project = state.get_project(pid) or {}
    bg = project.get("files", {}).get("background")
    if not bg or not Path(bg).exists():
        return False
    slug = project["slug"]
    out = tasks.OUTPUT_DIR / f"{slug}_loop_a.mp4"
    try:
        ga.generate_ambient_loop(Path(bg), out, duration=30)
    except Exception as exc:
        tasks._log(pid, f"Ambient fallback failed too: {exc}")
        return False
    state.update_project(
        pid, files={"loop_a": str(out), "loop_a_model": "ambient"},
        loop_checks={"a": {"ok": True, "reasons": [], "source": "ambient",
                           "summary": "still-image loop, no camera to move"}},
    )
    tasks._record_quality(
        pid, "ai_loop", False,
        "The animated loop was replaced with a still-image loop"
        + (f" ({why})" if why else ""))
    return True


# ---------------------------------------------------------------------------
# The auto-runner
# ---------------------------------------------------------------------------

def run_project(pid: str) -> bool:
    """
    Drive one project from wherever it is to uploaded-private-with-publishAt.
    Returns True on full success. Serialized: one autopilot run at a time.
    """
    with _runner_lock:
        try:
            return _run_project_inner(pid)
        finally:
            _current_run.update(pid=None, stage=None, started_at=None)


def _plan_for(cfg: dict, project: dict) -> dict:
    """What the owner planned for this video, if anything: title, thumbnail
    text, scene and series. Kept on the channel's schedule by publish date
    (so it can be written before the video's project exists) or on the
    project itself, which wins."""
    date  = project.get("scheduled_date") or ""
    dated = ((cfg.get("planned") or {}).get(date) or {}) if date else {}
    own   = project.get("plan") or {}
    plan  = {**dated, **{k: v for k, v in own.items() if v}}
    return {k: " ".join(str(v).split()) for k, v in plan.items() if v and str(v).strip()}


def _run_project_inner(pid: str) -> bool:
    project = state.get_project(pid)
    if project is None:
        return False
    # "Already running" must not match ourselves: start_run_async registers
    # the autopilot thread under this pid before it starts.
    with tasks._registry_lock:
        existing = tasks._active_threads.get(pid)
    if (existing is not None and existing.is_alive()
            and existing is not threading.current_thread()):
        tasks._log(pid, "AUTOPILOT: project already has a running task — skipping.")
        return False

    _current_run.update(pid=pid, started_at=datetime.now(timezone.utc).isoformat())
    cid  = project.get("channel_id", "") or ""
    chan = ch.get_channel(cid) or {}
    cfg  = dict(chan.get("autopilot") or {})
    plan = _plan_for(cfg, project)
    if plan:
        state.update_project(pid, plan=plan, series=plan.get("series") or project.get("series") or "")
        tasks._log(pid, "AUTOPILOT: following the plan for this date: "
                        + "; ".join(f"{k} = {v}" for k, v in plan.items()))

    # Counted before the pre-flight so a video that can never start stops
    # being retried once its tries are used up.
    state.update_project(
        pid,
        autopilot_attempts=int(project.get("autopilot_attempts") or 0) + 1,
        autopilot_last_try=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )

    # Pre-flight: don't spend money on generation if the video can't be
    # uploaded at the end. This also protects the cadence scheduler.
    import youtube_upload as yu
    if not yu.is_connected(cid):
        _fail(pid, "YouTube is not connected for this channel — connect it "
                   "before autopilot runs (no credits were spent).")
        return False

    # Pre-flight: a render needs free disk. Checked before anything is paid
    # for, so a full drive costs nothing (it used to fail at the build step,
    # after the images, loop and music were bought).
    if not (state.get_project(pid) or {}).get("files", {}).get("final_video"):
        import shutil
        need = tasks.render_space_needed_gb(int(cfg.get("target_minutes") or 0),
                                            int(cfg.get("song_count", 18) or 18))
        try:
            tasks.VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(tasks.VIDEOS_DIR).free / 1e9
        except OSError:
            free = None
        if free is not None and free < need:
            _fail(pid, f"not enough free disk to render ({free:.1f} GB free, about {need} GB needed). "
                       f"Free up space on the drive; nothing was spent.")
            return False

    balance = fal_balance()
    if balance is not None and balance < CREDIT_MIN_USD:
        pause_for_credit(pid, f"balance ${balance:.2f}, a video needs about ${CREDIT_MIN_USD:.2f}; nothing was spent")
        return False

    state.update_project(pid, autopilot_state="running")
    tasks._log(pid, _RUN_START_LINE)

    # ── Stage 1: the scene image ────────────────────────────────────────
    # Every generation returns four images and a video uses one, so the
    # other three wait in the channel's Image Library. A new video takes the
    # newest waiting image first and only generates when none is left
    # (owner decision 2026-10-02). An image deleted from the library is gone.
    project = state.get_project(pid)
    if not project.get("candidate_images") or project.get("step", 1) < 2:
        import image_library as il
        pooled = None
        if not project.get("candidate_images") and cid:
            try:
                import channel_manager as cm
                pooled = cm.take_pool_image(cid, cm.settings(chan)["min_brightness"],
                                            log=lambda m: tasks._log(pid, m))
            except Exception as exc:
                tasks._log(pid, f"AUTOPILOT: could not read the Image Library ({exc}); generating instead.")
        if pooled is not None:
            left = len(il.available(cid, tasks.OUTPUT_DIR))
            tasks._log(pid, f"AUTOPILOT: using {pooled.name} from the Image Library "
                            f"({left} more waiting; nothing generated)."
                            + (f" The plan's scene ({plan['scene']}) was not used: the pool comes first."
                               if plan.get("scene") else ""))
            state.update_project(pid, candidate_images=[str(pooled)],
                                 prompt=project.get("prompt") or "from the Image Library")
        else:
            tasks._log(pid, "AUTOPILOT: the Image Library has no unused images; generating four.")
            # The channel's own style prompt, as before 2026-10-10 (owner,
            # 2026-11-21: restore the original look). A planned scene is not
            # added: it once replaced the channel's ocean glass office with
            # city and mountain desks.
            for attempt in (1, 2):
                if _stage(pid, "images", tasks._run_step1, (pid,), 1) == "ok":
                    break
                if credit_problem(pid):
                    _fail(pid, "image generation: out of credit")   # pauses, not fails
                    return False
                if attempt == 2:
                    _fail(pid, "image generation failed twice")
                    return False
                tasks._log(pid, "AUTOPILOT: image generation failed — retrying once.")
            _ledger_add(pid, "images", "4x FLUX Ultra candidates", IMAGES_COST)

        # ── 4K master + background from the chosen image ────────────────
        project = state.get_project(pid)
        candidates = project.get("candidate_images") or []
        if not candidates:
            _fail(pid, "no candidate images produced")
            return False
        if _stage(pid, "select", tasks._run_step1_select, (pid, candidates[0]), 1) != "ok":
            _fail(pid, "image selection / 4K upscale stage failed")
            return False
        _ledger_add(pid, "upscale", "Clarity 4K master", UPSCALE_COST)

        # ── Thumbnail text: the phrase from this channel's own list that
        #    suits this image, never one used on a recent video ───────────
        import thumb_text
        project = state.get_project(pid)
        image = (project.get("files") or {}).get("raw_image") or candidates[0]
        chosen = None
        if plan.get("thumb_text"):
            problem = thumb_text.why_not(plan["thumb_text"])
            if problem:
                tasks._log(pid, f"AUTOPILOT: the planned thumbnail text cannot be used ({problem}); "
                                f"choosing from the channel's list instead.")
            else:
                try:
                    position = thumb_text.best_position(image, plan["thumb_text"])
                except Exception:
                    position = "top"
                try:
                    thumb_text.set_phrase(cid, plan["thumb_text"], "approved", source="plan",
                                          why="planned for this date")
                except Exception:
                    pass
                chosen = {"text": plan["thumb_text"], "position": position, "source": "plan",
                          "new": False, "why": "planned for this date", "cost_usd": 0.0}
                tasks._log(pid, f"AUTOPILOT: thumbnail text follows the plan: {plan['thumb_text']} ({position}).")
        if chosen is None:
            chosen = thumb_text.pick(cid, image, skip_pid=pid, log=lambda m: tasks._log(pid, m))
        title = chosen["text"]
        if chosen.get("cost_usd"):
            _ledger_add(pid, "thumb_text", "thumbnail text (writer)", chosen["cost_usd"])
        state.update_project(pid, thumb_text={k: chosen[k] for k in ("source", "new", "why")})
        if _stage(pid, "title", tasks._run_step1_set_title,
                  (pid, title, chosen["position"]), 1) != "ok":
            _fail(pid, "thumbnail generation failed")
            return False
        state.update_project(pid, step=2)

    # ── Manager: image check, before the loop is paid for ───────────────
    import channel_manager as cm
    project = state.get_project(pid)
    if not (project.get("step", 1) >= 3 and project.get("files", {}).get("loop")) \
            and not ((project.get("manager") or {}).get("image") or {}).get("ok"):
        verdict = cm.image_gate(pid, log=lambda m: tasks._log(pid, m))
        if not verdict["ok"]:
            cm.hold(pid, "image", verdict)
            return False

    # ── Stage 2: video loop (measured; regenerate once, then hold) ──────
    # Skipped once a loop is approved (step 3+), whether a person approved it
    # or an earlier run of this stage did. A clip left over from a run that
    # died before approving it is used only if its check passed.
    project = state.get_project(pid)
    if not (project.get("step", 1) >= 3 and project.get("files", {}).get("loop")):
        model = cfg.get("loop_model") or tasks.DEFAULT_LOOP_MODEL
        import tiers
        owner = chan.get("owner", "")
        if owner and not tiers.model_allowed(owner, model):
            allowed = tiers.tier(owner)["loop_models"]
            model = (tasks.DEFAULT_LOOP_MODEL if tasks.DEFAULT_LOOP_MODEL in allowed or not allowed
                     else allowed[0])
            tasks._log(pid, f"AUTOPILOT: plan doesn't include the configured model — using {model}.")

        def _verdict() -> dict:
            p = state.get_project(pid) or {}
            if not p.get("files", {}).get("loop_a"):
                return {}
            return (p.get("loop_checks") or {}).get("a") or {}

        existing = (state.get_project(pid) or {}).get("files", {}).get("loop_a")
        if existing and Path(existing).exists() and not _verdict():
            tasks._check_loop(pid, "a", Path(existing))   # made before checks existed
        accepted = _verdict().get("ok") is True
        why = ""
        if accepted:
            tasks._log(pid, "AUTOPILOT: the existing loop already passed its check, so it is used.")
        rejected = False    # the last clip came back and failed its check
        attempts = LOOP_TRIES * (1 + LOOP_PICTURE_SWAPS)
        if not accepted and project.get("loop_picture_rejected"):
            # Held here before and started again: begin with another picture.
            verdict = cm.swap_still_picture(pid, log=lambda m: tasks._log(pid, m))
            if verdict is not None and not verdict["ok"]:
                cm.hold(pid, "image", verdict)
                return False
        for attempt in (() if accepted else range(1, attempts + 1)):
            if attempt > 1 and (attempt - 1) % LOOP_TRIES == 0:
                # Two rejected clips from one picture usually mean the picture
                # is the problem (too little water in view), so a third try on
                # it is money wasted: change the picture instead.
                if not rejected:
                    break
                verdict = cm.swap_still_picture(pid, log=lambda m: tasks._log(pid, m))
                if verdict is None:
                    break
                if not verdict["ok"]:
                    cm.hold(pid, "image", verdict)
                    return False
            rejected = False
            if _stage(pid, "loop", tasks._run_step2_slot, (pid, "a", model), 2) != "ok":
                detail = credit_problem(pid)
                if detail:
                    pause_for_credit(pid, detail)
                    return False
                why = "the video model did not return a clip"
                tasks._log(pid, f"AUTOPILOT: loop attempt {attempt} failed.")
                continue
            # Paid for whether or not the clip is good enough to use.
            _ledger_add(pid, "loop", f"{model} (attempt {attempt})",
                        LOOP_MODEL_COST.get(model, 0.5))
            check = _verdict()
            if check.get("ok") is True:
                accepted = True
                break
            rejected = True
            why = check.get("summary") or "the loop check did not pass"
            tasks._log(pid, f"AUTOPILOT: loop attempt {attempt} rejected: {why}")
        if not accepted:
            # A still image is not a video (owner, 2026-10-30): no still-image
            # fallback on an unattended run. The owner sees why and can release.
            state.update_project(pid, loop_picture_rejected=rejected)
            cm.hold(pid, "loop", {"issues": [f"No usable animated loop after {attempt} tries: {why}"]})
            return False
        project = state.get_project(pid)
        chosen = project["files"].get("loop_a")
        state.update_project(pid, step=3, status="idle",
                             files={"loop": chosen, "loop30": chosen,
                                    "loop_chosen_slot": "a"})

    # ── Stage 2a: sharpen the approved loop (optional; degrade to the loop as it is) ──
    project = state.get_project(pid)
    if _upscale_wanted(cfg, project):
        if _stage(pid, "upscale", tasks._run_loop_upscale, (pid,), 2) != "ok":
            tasks._log(pid, "AUTOPILOT: continuing with the loop as it is.")
        state.update_project(pid, step=3, status="idle",
                             task={"running": False, "step_running": None, "error": None})

    # ── Stage 2b: fresh music (optional; degrade to pool) ───────────────
    # Skipped when the video is already built — new tracks can't get into a
    # finished render, they'd just be spend into the pool.
    fresh = int(cfg.get("fresh_tracks", 5) or 0)
    owner = chan.get("owner", "")
    if fresh > 0 and ml.approval_on(chan.get("id", "") or (state.get_project(pid) or {}).get("channel_id", "")):
        tasks._log(pid, "AUTOPILOT: new songs wait for approval on this channel, so this video uses approved songs.")
        fresh = 0
    if fresh > 0 and owner:
        # The plan's per-video allowance wins over the channel setting; tracks
        # the shortfall guard generates at render time count against it too.
        import tiers
        allowed = tiers.music_allowance(owner, pid)
        if allowed is not None and allowed < fresh:
            if allowed <= 0:
                tasks._log(pid, f"AUTOPILOT: no fresh-track allowance left for this video "
                                f"on the {tiers.tier(owner)['label']} plan — using library tracks.")
            else:
                tasks._log(pid, f"AUTOPILOT: plan allows {allowed} fresh track(s) for this "
                                f"video (channel setting {fresh}).")
            fresh = allowed
    project = state.get_project(pid)
    if (fresh > 0 and not project.get("autopilot_music_done")
            and not project.get("files", {}).get("final_video")):
        import seo_generator as sg
        # The channel's own style decides. It used to be overwritten by a prompt
        # picked from words in the video title ("calm" meant guitar and piano,
        # the usual one said "no beats"), which made songs that did not belong.
        prompt = chan.get("music_style") or sg.build_music_prompt(project.get("title") or "Deep Focus")
        # The generator writes the ledger entry itself, for the tracks actually saved.
        if _stage(pid, "music", tasks._run_step2b_stable_audio,
                  (pid, prompt, fresh, owner), "2b_stable_audio") != "ok":
            detail = credit_problem(pid)
            if detail:
                pause_for_credit(pid, detail)
                return False
            tasks._record_quality(pid, "fresh_music", False,
                                  "fresh music generation failed — using library tracks only")
            tasks._log(pid, "AUTOPILOT: continuing with library music.")
        state.update_project(pid, autopilot_music_done=True, status="idle")

    # ── Stage 3: build the video ────────────────────────────────────────
    project = state.get_project(pid)
    if not project.get("files", {}).get("final_video"):
        song_count = int(cfg.get("song_count", 18) or 18)
        target_min = int(cfg.get("target_minutes") or 0)      # 0 = the track count decides
        logo = chan.get("logo_filename", "")
        logo_path = str(ch.logos_dir(cid) / logo) if (cid and logo) else None
        state.update_project(pid, song_config={
            "count": song_count, "target_minutes": target_min, "crossfade_sec": 2.0,
            "channel_name": chan.get("channel_name") or "Ultra Focus Zone",
            "overlay_style": chan.get("overlay_style", "default"),
            "logo_path": logo_path,
        })
        if _stage(pid, "build", tasks._run_step3, (pid,), 3) != "ok":
            _fail(pid, "video build failed")
            return False
        made = int(((state.get_project(pid) or {}).get("song_config") or {}).get("count") or song_count)
        _ledger_add(pid, "build", f"{made}-track render"
                    + (f" to a {target_min}-minute target" if target_min else ""), 0.0)
    state.update_project(pid, step=4, status="idle")

    # ── Stage 3b: vertical videos (channel autopilot setting; 0 = off) ──
    tt_count = int(cfg.get("tiktok_count") or 0)
    if tt_count > 0:
        if _stage(pid, "tiktok", tasks._run_tiktok_cuts, (pid, tt_count), "3b_tiktok") != "ok":
            tasks._record_quality(pid, "tiktok_cuts", False, "TikTok cuts failed; YouTube path continues")
            tasks._log(pid, "AUTOPILOT: TikTok cuts failed; continuing with the YouTube path.")
        else:
            cap_cost = float(((state.get_project(pid) or {}).get("tiktok_captions") or {}).get("cost_usd") or 0)
            if cap_cost:
                _ledger_add(pid, "tiktok_captions", "TikTok captions (Claude)", cap_cost)
        state.update_project(pid, step=4, status="idle")

    # ── Stage 4a: SEO ───────────────────────────────────────────────────
    if _stage(pid, "seo", tasks._run_step4_seo, (pid,), "4seo") != "ok":
        _fail(pid, "SEO generation failed")
        return False
    seo_cost = float(((state.get_project(pid) or {}).get("seo") or {}).get("cost_usd") or 0)
    if seo_cost:
        _ledger_add(pid, "seo", "research-driven SEO (Claude)", seo_cost)

    # ── Manager: upload check. Nothing uploads without it ───────────────
    verdict = cm.upload_gate(pid, log=lambda m: tasks._log(pid, m))
    if not verdict["ok"]:
        cm.hold(pid, "upload", verdict)
        return False

    # ── Publish time: use the shell's slot, else the next sensible one ──
    # Free/no-publish plans: build the video but stop before upload.
    import tiers
    owner = chan.get("owner", "")
    if owner and not tiers.can_publish(owner):
        tasks._log(pid, "AUTOPILOT: your plan doesn't allow publishing — the video "
                        "is built and saved as a draft. Upgrade to publish it.")
        state.update_project(pid, autopilot_state="done")
        return True

    project = state.get_project(pid)
    pub_at = (project.get("youtube") or {}).get("scheduled_publish_at")
    if not pub_at:
        pub_at = _slot_for_project(project, cfg)
        state.update_project(pid, youtube={"scheduled_publish_at": pub_at},
                             scheduled_date=tasks.utc_to_local_date(pub_at))
    tasks._log(pid, f"AUTOPILOT: will publish at {pub_at} (uploads private — "
                    "delete or edit before then to veto).")

    # ── Stage 4b: upload (retry once) ───────────────────────────────────
    for attempt in (1, 2):
        if _stage(pid, "upload", tasks._run_step4_upload, (pid,), "4upload") == "ok":
            break
        if attempt == 2:
            _fail(pid, "upload failed twice")
            return False
        tasks._log(pid, "AUTOPILOT: upload failed — retrying once.")

    state.update_project(pid, autopilot_state="done")
    q = (state.get_project(pid) or {}).get("quality") or {}
    warn_note = f" ({len(q.get('warnings', []))} quality warning(s))" if q.get("warnings") else ""
    tasks._log(pid, f"AUTOPILOT: complete{warn_note}. Video is scheduled.")
    # Tell the owner to review it before it goes live (the veto window).
    try:
        import notifications
        notifications.notify_scheduled(pid)
    except Exception as _nexc:  # never let a notify failure fail the run
        tasks._log(pid, f"(notification skipped: {_nexc})")
    return True


def _upscale_wanted(cfg: dict, project: dict) -> bool:
    """The channel sharpens loops for videos published on or after
    upscale_loop_from (YYYY-MM-DD), once per loop, before the video is built."""
    start = str(cfg.get("upscale_loop_from") or "")
    files = project.get("files") or {}
    if not start or (project.get("scheduled_date") or "") < start or files.get("final_video"):
        return False
    done = files.get("loop_hd")
    return bool(files.get("loop")) and not (done and done == files["loop"] and Path(done).exists())


def _slot_for_project(project: dict, cfg: dict) -> str:
    """Publish instant for a shell: its scheduled_date at the schedule's time."""
    slot = slot_utc(project.get("scheduled_date") or "", cfg)
    if slot is not None and slot > datetime.now(timezone.utc):
        return slot.isoformat().replace("+00:00", "Z")
    return tasks.suggest_next_slot()


# ---------------------------------------------------------------------------
# Publishing schedule
#
# A channel's schedule is "these weekdays, at this time of day, in this time
# zone" (channel["autopilot"]: days, publish_time "HH:MM", timezone as an
# IANA name). Weekdays and scheduled_date are calendar days in that time
# zone, and the clock time is converted per date, so a 6:00 AM slot stays at
# 6:00 AM across daylight-saving changes. Channels saved before the time
# zone existed carry only publish_hour_utc and are read as UTC days.
# ---------------------------------------------------------------------------

_DAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_scheduler_thread: threading.Thread | None = None
_wake = threading.Event()


def _zone(cfg: dict):
    name = (cfg or {}).get("timezone") or ""
    if name and (cfg or {}).get("publish_time"):
        try:
            return ZoneInfo(name)
        except Exception:
            return None
    return None


def valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return False


def parse_time(text: str):
    """'HH:MM' (24-hour) -> (hour, minute), or None."""
    try:
        hh, mm = str(text).strip().split(":")[:2]
        hh, mm = int(hh), int(mm)
    except (ValueError, AttributeError):
        return None
    return (hh, mm) if 0 <= hh <= 23 and 0 <= mm <= 59 else None


def slot_utc(date_str: str, cfg: dict):
    """The instant a video scheduled for this calendar day goes live, in UTC.
    None when the date is unreadable."""
    try:
        d = date.fromisoformat(date_str)
    except (TypeError, ValueError):
        return None
    tz, hm = _zone(cfg), parse_time((cfg or {}).get("publish_time", ""))
    if tz is not None and hm is not None:
        local = datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=tz)
        return local.astimezone(timezone.utc)
    hour = int((cfg or {}).get("publish_hour_utc", 14) or 14)
    return datetime(d.year, d.month, d.day, hour, tzinfo=timezone.utc)


def _today(cfg: dict, now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    tz = _zone(cfg)
    return now.astimezone(tz).date() if tz is not None else now.date()


def _upcoming_slots(cfg: dict, horizon_days: int = 8, now: datetime | None = None) -> list:
    """Next publish dates (YYYY-MM-DD) on the channel's schedule. Today counts
    only while there is still time to finish a video before its slot."""
    days = [d for d in (cfg.get("days") or []) if d in _DAY_INDEX]
    if not days:
        return []
    wanted = {_DAY_INDEX[d] for d in days}
    now = now or datetime.now(timezone.utc)
    today = _today(cfg, now)
    out = []
    for i in range(0, horizon_days + 1):
        d = today + timedelta(days=i)
        if d.weekday() not in wanted:
            continue
        slot = slot_utc(d.isoformat(), cfg)
        if slot is not None and slot > now + timedelta(hours=MIN_FINISH_HOURS):
            out.append(d.isoformat())
    return out


def upcoming(cfg: dict, count: int = 6, now: datetime | None = None) -> list:
    """The next publish instants as UTC ISO strings, for display."""
    out = []
    for ds in _upcoming_slots(cfg, horizon_days=28, now=now)[:count]:
        out.append(slot_utc(ds, cfg).isoformat().replace("+00:00", "Z"))
    return out


MAKE_AHEAD_MAX_DAYS = 45
LOOP_TRIES         = 2    # clips paid for per picture
LOOP_PICTURE_SWAPS = 1    # other pictures tried when a picture's clips are all rejected


def _make_ahead_date(cfg: dict):
    """cfg["make_ahead_until"] ("YYYY-MM-DD") as a date, or None. Every video
    on the schedule up to and including that day is made now instead of
    waiting for lead_hours, so finished videos sit on YouTube with their
    publish times and a Mac that is off costs nothing. Once the day has
    passed the normal lead time is all that applies."""
    try:
        return date.fromisoformat(str(cfg.get("make_ahead_until") or ""))
    except ValueError:
        return None


def _shell_horizon(cfg: dict, now: datetime | None = None) -> int:
    """How many days ahead shells are made: 8, or up to make_ahead_until."""
    until = _make_ahead_date(cfg)
    if until is None:
        return 8
    return max(8, min(MAKE_AHEAD_MAX_DAYS, (until - _today(cfg, now)).days))


def _ensure_shells(cid: str, chan: dict, cfg: dict) -> None:
    """Create scheduled project shells so the schedule always has work queued.
    A shell is a video against the account's monthly plan, so none is made
    once the plan is used up."""
    import tiers
    owner = chan.get("owner", "")
    existing_dates = {
        p.get("scheduled_date")
        for p in state.all_projects()
        if p.get("channel_id") == cid and p.get("scheduled_date")
    }
    for ds in _upcoming_slots(cfg, horizon_days=_shell_horizon(cfg)):
        if ds in existing_dates:
            continue
        if owner and not tiers.can_create_video(owner)[0]:
            break
        project = state.create_project()
        state.update_project(
            project["id"],
            channel_id=cid,
            scheduled_date=ds,
            autopilot_state="queued",
            song_config={"channel_name": chan.get("channel_name") or ""},
            generation={"prompt": "", "use_channel_style": True, "quantity": 4},
        )


def _retry_due(project: dict, now: datetime) -> bool:
    """A failed or interrupted video may run again: tries left, and (after a
    failure) the wait since the last try is over."""
    if int(project.get("autopilot_attempts") or 0) >= MAX_ATTEMPTS:
        return False
    if project.get("autopilot_state") == "interrupted":
        return True
    try:
        last = datetime.fromisoformat(project.get("autopilot_last_try") or "")
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return now - last >= timedelta(minutes=RETRY_WAIT_MIN)


def _credit_retry_due(project: dict, now: datetime) -> bool:
    """A video paused for credit is tried again once CREDIT_RETRY_MIN has passed."""
    try:
        last = datetime.fromisoformat(project.get("autopilot_last_try") or "")
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return now - last >= timedelta(minutes=CREDIT_RETRY_MIN)


def _due_projects(cid: str, cfg: dict, now: datetime | None = None) -> list:
    """Videos to produce now: publish slot within lead_hours (or on a day up
    to make_ahead_until), still far enough ahead to finish, and not yet
    produced. Failed and interrupted
    ones come back while they have tries left."""
    lead = float(cfg.get("lead_hours", 36) or 36)
    now = now or datetime.now(timezone.utc)
    until = _make_ahead_date(cfg)
    ahead = until.isoformat() if until and until <= _today(cfg, now) + timedelta(days=MAKE_AHEAD_MAX_DAYS) else ""
    due = []
    for p in state.all_projects():
        if p.get("channel_id") != cid:
            continue
        st = p.get("autopilot_state")
        if st in ("running", "done", "missed", "held"):    # held waits for the owner
            continue
        if (p.get("youtube") or {}).get("upload_status") == "done":
            continue
        slot = slot_utc(p.get("scheduled_date") or "", cfg)
        if slot is None:
            continue
        if st in ("failed", "interrupted") and not _retry_due(p, now):
            continue
        if st == "credit" and not _credit_retry_due(p, now):
            continue
        early = bool(ahead) and p["scheduled_date"] <= ahead
        if now + timedelta(hours=MIN_FINISH_HOURS) < slot and (early or slot <= now + timedelta(hours=lead)):
            due.append((slot, p["id"]))
    due.sort()
    return [pid for _, pid in due]


def _mark_missed(cid: str, cfg: dict, now: datetime | None = None) -> list:
    """Scheduled videos whose slot can no longer be met are closed out as
    missed and the owner is told, so a slot never passes in silence. Only
    touches videos autopilot owns (queued, failed or interrupted)."""
    now = now or datetime.now(timezone.utc)
    missed = []
    for p in state.all_projects():
        if p.get("channel_id") != cid:
            continue
        if p.get("autopilot_state") not in ("queued", "failed", "interrupted", "credit"):
            continue
        slot = slot_utc(p.get("scheduled_date") or "", cfg)
        if slot is None or now + timedelta(hours=MIN_FINISH_HOURS) < slot:
            continue
        started = int(p.get("autopilot_attempts") or 0) > 0
        state.update_project(p["id"], autopilot_state="missed")
        tasks._log(p["id"], "AUTOPILOT: this video's publish time can no longer be met. Skipped.")
        missed.append(p["id"])
        if started:   # an untouched shell is just an empty placeholder
            try:
                import notifications
                reason = ((p.get("task") or {}).get("error")
                          or "The video was not finished before its publish time.")
                notifications.notify_failed(p["id"], reason)
            except Exception:
                pass
    return missed


def recover_interrupted() -> list:
    """After a restart: runs that were in flight are marked interrupted so the
    scheduler resumes them (completed stages are skipped, nothing is paid
    for twice). Called once at scheduler start, before any run begins."""
    resumed = []
    for p in state.all_projects():
        if p.get("autopilot_state") == "running":
            state.update_project(p["id"], autopilot_state="interrupted")
            tasks._log(p["id"], "AUTOPILOT: the run was cut off by a restart and will resume.")
            resumed.append(p["id"])
    return resumed


def run_due_once() -> None:
    """One scheduler pass over every channel with its schedule turned on."""
    for chan in ch.all_channels():
        cfg = chan.get("autopilot") or {}
        if not cfg.get("enabled"):
            continue
        cid = chan["id"]
        _ensure_shells(cid, chan, cfg)
        _mark_missed(cid, cfg)
        for pid in _due_projects(cid, cfg):
            try:
                run_project(pid)   # serialized by _runner_lock
            except Exception as exc:   # a crash fails the video where the owner sees it, never a silent "queued"
                _fail(pid, f"unexpected error: {exc}")


def _scheduler_loop(poll_seconds: int = 600) -> None:
    while True:
        try:
            run_due_once()
        except Exception as exc:
            print(f"[autopilot scheduler] error: {exc}")
        _wake.wait(poll_seconds)   # a saved schedule wakes the loop early
        _wake.clear()


def scheduler_running() -> bool:
    return _scheduler_thread is not None and _scheduler_thread.is_alive()


def wake() -> None:
    """Ask the scheduler to look again now (called when a schedule is saved)."""
    _wake.set()


# ---------------------------------------------------------------------------
# Heartbeat and health alerts. AmbiHub was down from Nov 25 to Dec 20 2026
# after a reboot and nothing said so. Now: a heartbeat file every few minutes,
# a Telegram message on every start (with the downtime and missed uploads),
# and alerts when the drive fills up or the scheduler thread dies.
# ---------------------------------------------------------------------------

HEARTBEAT_FILE    = Path(__file__).parent / "heartbeat.json"
HEARTBEAT_MIN     = 5
DOWN_AFTER_MIN    = 20      # a gap longer than this counts as downtime
START_ALERT_GAP_M = 15      # a crash loop sends at most one start alert per this
DISK_REPEAT_H     = 12
_health = {"disk": None, "sched_down": False}


def _read_heartbeat() -> dict:
    try:
        return json.loads(HEARTBEAT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_heartbeat(**extra) -> None:
    data = _read_heartbeat()
    data.update(extra)
    data["at"] = datetime.now(timezone.utc).isoformat()
    try:
        tmp = HEARTBEAT_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(HEARTBEAT_FILE)
    except OSError as exc:
        print(f"[heartbeat] could not write: {exc}")


def _parse_utc(s):
    try:
        dt = datetime.fromisoformat(str(s))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def missed_between(since: datetime, now: datetime) -> list:
    """Publish slots of channels with the schedule on that fell between since
    and now with no finished video. Returned as 'Nov 27' style labels."""
    done = {(p.get("channel_id"), p.get("scheduled_date")) for p in state.all_projects()
            if p.get("autopilot_state") == "done" or p.get("status") == "done"}
    out = []
    for chan in ch.all_channels():
        cfg = chan.get("autopilot") or {}
        if not cfg.get("enabled"):
            continue
        wanted = {_DAY_INDEX[d] for d in (cfg.get("days") or []) if d in _DAY_INDEX}
        d, last = _today(cfg, since), _today(cfg, now)
        while d <= last:
            slot = slot_utc(d.isoformat(), cfg)
            if (d.weekday() in wanted and slot is not None and since < slot <= now
                    and (chan["id"], d.isoformat()) not in done):
                out.append((slot, f"{d:%b} {d.day}"))
            d += timedelta(days=1)
    return [label for _, label in sorted(out)]


def startup_report(now: datetime | None = None) -> bool:
    """Called once at start, before the first heartbeat is written. Sends the
    'AmbiHub is running' Telegram message. Returns True if it was sent."""
    import notifications
    now = now or datetime.now(timezone.utc)
    beat = _read_heartbeat()
    last = _parse_utc(beat.get("at"))
    last_alert = _parse_utc(beat.get("start_alert"))
    if last_alert and now - last_alert < timedelta(minutes=START_ALERT_GAP_M):
        return False
    down_since = last if last and now - last > timedelta(minutes=DOWN_AFTER_MIN) else None
    missed = missed_between(down_since, now) if down_since else []
    nxt = ""
    for chan in ch.all_channels():
        cfg = chan.get("autopilot") or {}
        if cfg.get("enabled"):
            up = upcoming(cfg, count=1, now=now)
            if up:
                nxt = notifications._pt(_parse_utc(up[0].replace("Z", "+00:00")))
                break
    ok = notifications.telegram_started(down_since, missed, nxt).get("ok", False)
    if ok:
        _write_heartbeat(start_alert=now.isoformat())
    return ok


def check_disk(now: datetime | None = None) -> float:
    """Alert when the render drive has less room than two videos need.
    Repeats every DISK_REPEAT_H while low; re-arms once space is freed."""
    import notifications
    now = now or datetime.now(timezone.utc)
    target = max([int((c.get("autopilot") or {}).get("target_minutes") or 0)
                  for c in ch.all_channels() if (c.get("autopilot") or {}).get("enabled")] or [0])
    need = tasks.render_space_needed_gb(target)
    free = shutil.disk_usage(tasks.VIDEOS_DIR).free / 1e9
    if free < need * 2:
        last = _health["disk"]
        if not last or now - last >= timedelta(hours=DISK_REPEAT_H):
            if notifications.telegram_disk_low(free, need, str(tasks.VIDEOS_DIR)).get("ok"):
                _health["disk"] = now
    else:
        _health["disk"] = None
    return free


def check_scheduler() -> bool:
    """Alert once if the scheduler thread has died; re-arms when it runs."""
    import notifications
    alive = scheduler_running()
    if not alive and not _health["sched_down"]:
        if notifications.telegram_scheduler_down().get("ok"):
            _health["sched_down"] = True
    elif alive:
        _health["sched_down"] = False
    return alive


def _write_channel_feeds() -> None:
    """The files the owner's CRM reads (channel_feed.py)."""
    import channel_feed
    channel_feed.write_all()


def _health_loop() -> None:
    while True:
        _write_heartbeat()
        for fn in (check_disk, check_scheduler, _write_channel_feeds):
            try:
                fn()
            except Exception as exc:
                print(f"[health] {fn.__name__} error: {exc}")
        time.sleep(HEARTBEAT_MIN * 60)


def start_scheduler() -> None:
    """Idempotent background scheduler start (called from app boot)."""
    global _scheduler_thread
    if scheduler_running():
        return
    try:
        startup_report()
    except Exception as exc:
        print(f"[autopilot scheduler] startup report error: {exc}")
    try:
        recover_interrupted()
    except Exception as exc:
        print(f"[autopilot scheduler] recovery error: {exc}")
    _scheduler_thread = threading.Thread(
        target=_scheduler_loop, daemon=True, name="autopilot-scheduler")
    _scheduler_thread.start()
    # its own thread: the scheduler is busy for hours while a video builds
    threading.Thread(target=_balance_watch_loop, daemon=True, name="fal-balance-watch").start()
    threading.Thread(target=_health_loop, daemon=True, name="health-watch").start()


def start_run_async(pid: str) -> bool:
    """Manual 'run this project hands-free now' trigger from the UI."""
    if tasks.is_running(pid) or _current_run.get("pid"):
        return False
    t = threading.Thread(target=run_project, args=(pid,), daemon=True,
                         name=f"autopilot-{pid}")
    tasks._register(pid, t)
    t.start()
    return True
