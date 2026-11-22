"""
loop_check.py: is this loop clip safe to repeat for an hour?

A background loop is right only when the camera never moves and the end
joins the start without a visible jump. The AI video models get this wrong
often enough (slow push-in, tilt, sideways drift, a lighting change like a
time-lapse) that a person used to preview every clip. This module does that
preview by measurement so autopilot can decide on its own.

Three measurements, all on decoded frames:

  camera   Track fixed points from one frame into frames across the clip
           and fit one global move (zoom, rotation, shift) to them. Water,
           trees and rain move locally and are rejected as outliers; a
           camera move shifts everything together and is what the fit
           measures. Overall brightness drift is measured alongside.

  blend    The same fit between the two frames the loop's dissolve shows at
           equal strength. A mismatch there is a ghosted double image at
           every repeat.

  drift    The scenery itself, compared at points through the clip with its
           opening. Short-window medians remove waves and rain, so what is
           left is lasting change: cliffs, rocks or trees reshaping, fog
           lifting, the view sliding. Neither of the checks above sees this.

  seam     On the finished loop file, the jump from the last frame back to
           the first against the ordinary frame-to-frame change.

Limits are in percent of the frame so they hold at any resolution. They were
set against the 36 loop clips this channel had on 2026-10-01: every clip the
owner picked measured under 0.1% zoom, 0.1% shift and 1.1% brightness drift;
every clip with a visible push-in measured 1.2% zoom or more, and the
time-lapse lighting changes measured 4.4% or more. The limits sit in the gap.

    python loop_check.py <raw_clip.mp4> [<loop.mp4>]     prints the report
"""

import json
import math
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Limits. A clip fails when any measured value is above its limit.
# ---------------------------------------------------------------------------

LIMITS = {
    "zoom_pct":       0.50,   # scale change (push-in / pull-out)
    "shift_x_pct":    0.30,   # sideways move of the frame centre, % of width (pan)
    "shift_y_pct":    0.30,   # up/down move of the frame centre, % of height (tilt)
    "rotation_deg":   0.20,   # roll
    "brightness_pct": 3.0,    # overall brightness drift, % of full range (time-lapse)
    "seam_ratio":     4.0,    # last-to-first jump vs a normal frame step ...
    "seam_levels":    2.0,    # ... counted only when the jump is also this large (0-255)
    "motion_max_pct": 2.0,    # owner: 3.2 (Nov 4 try, clouds and mist racing) reads as a fast time-lapse
    "drift_pct":      8.0,    # share of the picture whose scenery has changed for good vs the opening (see measure_drift)
    "motion_min_pct": 0.05,   # share of the picture changing frame to frame; Oct 30 at 0.02 reads as a still, Lock In's original loop is 0.08 (2026-11-21: was 0.5, which rejected Lock In)
}

DRIFT_WINDOWS = 9        # points across the clip where the scenery is compared with the opening
DRIFT_HALF    = 3        # each point is the median of this many frames either side, so passing waves and spray cancel out
DRIFT_LEVEL   = 12       # a block whose median changes more than this (0-255) has changed shape

MOTION_WIDTH = 320       # motion is measured at this width, where encoder noise stays under MOTION_LEVEL
MOTION_LEVEL = 4         # a pixel that changes more than this (0-255) between frames is moving

SAMPLES        = 20      # frames compared against the reference frame
WORK_WIDTH     = 960     # analysis resolution (frames are downscaled to this width)
MIN_TRACKED    = 40      # fewer tracked points than this means no reliable fit
MIN_GOOD_FITS  = 0.8     # share of sampled frames that must yield a fit; every
                         # locked-camera clip in the reference set fit 20 of 20


class LoopCheckError(RuntimeError):
    """The clip could not be read or measured at all."""


def _cv():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:   # the check is optional equipment, say so plainly
        raise LoopCheckError(
            "loop check needs opencv-python-headless and numpy (pip install -r requirements.txt)"
        ) from exc
    return cv2, np


def _read_frames(path: Path, indices=None, width: int = WORK_WIDTH):
    """Decode a clip to downscaled grayscale frames. indices=None keeps all."""
    cv2, np = _cv()
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise LoopCheckError(f"cannot open {Path(path).name}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    want = None if indices is None else set(indices)
    frames, i = {}, 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if want is None or i in want:
            h, w = frame.shape[:2]
            if w > width:
                frame = cv2.resize(frame, (width, round(h * width / w)), interpolation=cv2.INTER_AREA)
            frames[i] = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        i += 1
    cap.release()
    if i < 2:
        raise LoopCheckError(f"{Path(path).name} has no readable frames")
    return frames, i, fps


def _frame_count(path: Path) -> int:
    """Count decodable frames (container metadata is not trustworthy here)."""
    cv2, _ = _cv()
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise LoopCheckError(f"cannot open {Path(path).name}")
    n = 0
    while cap.grab():
        n += 1
    cap.release()
    return n


# ---------------------------------------------------------------------------
# Camera movement
# ---------------------------------------------------------------------------

class _Tracker:
    """Fits one global move (zoom, rotation, shift) from a reference frame to
    any other frame of the same clip."""

    def __init__(self, ref):
        cv2, np = _cv()
        self.cv2, self.np = cv2, np
        self.h, self.w = ref.shape[:2]
        # Local contrast equalisation: these are dark interiors, and corners
        # in shadow are otherwise too weak to track.
        self.clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        self.ref = self.clahe.apply(ref)
        self.luma = float(ref.mean())
        self.pts = cv2.goodFeaturesToTrack(self.ref, maxCorners=1500, qualityLevel=0.01,
                                           minDistance=8, blockSize=7)
        self.lk = dict(winSize=(31, 31), maxLevel=4,
                       criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 40, 0.01))

    @property
    def usable(self) -> bool:
        return self.pts is not None and len(self.pts) >= MIN_TRACKED

    def fit(self, frame) -> dict | None:
        cv2, np = self.cv2, self.np
        cur = self.clahe.apply(frame)
        p1, st, _ = cv2.calcOpticalFlowPyrLK(self.ref, cur, self.pts, None, **self.lk)
        if p1 is None:
            return None
        # Track back again; a point that does not return to where it started
        # was sitting on something that changed (water, foliage, a flicker).
        p0r, st2, _ = cv2.calcOpticalFlowPyrLK(cur, self.ref, p1, None, **self.lk)
        if p0r is None:
            return None
        back = np.linalg.norm((self.pts - p0r).reshape(-1, 2), axis=1)
        keep = (st.ravel() == 1) & (st2.ravel() == 1) & (back < 1.0)
        if int(keep.sum()) < MIN_TRACKED:
            return None
        a, b = self.pts[keep].reshape(-1, 2), p1[keep].reshape(-1, 2)
        m, inl = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC,
                                             ransacReprojThreshold=1.0, maxIters=3000,
                                             confidence=0.995)
        if m is None or inl is None or int(inl.sum()) < MIN_TRACKED:
            return None
        centre = np.array([self.w / 2.0, self.h / 2.0])
        moved = m[:, :2] @ centre + m[:, 2] - centre     # where the frame centre went
        return {
            "zoom_pct":     (math.hypot(m[0, 0], m[1, 0]) - 1.0) * 100.0,
            "shift_x_pct":  float(moved[0]) / self.w * 100.0,
            "shift_y_pct":  float(moved[1]) / self.h * 100.0,
            "rotation_deg": math.degrees(math.atan2(m[1, 0], m[0, 0])),
            "inlier_share": float(inl.sum()) / len(a),
            "brightness_pct": abs(float(frame.mean()) - self.luma) / 255.0 * 100.0,
        }


_MOVES = ("zoom_pct", "shift_x_pct", "shift_y_pct", "rotation_deg")


def measure_camera(raw_clip: Path, crossfade_sec: float = 1.5) -> dict:
    """
    How far the picture moves as a whole, in the parts of the raw clip that
    end up on screen.

    The finished loop plays the raw clip from `crossfade_sec` to the same
    distance before its end, then dissolves the tail into the head. So two
    things are measured:

      body    the largest move anywhere in that middle stretch, relative to
              its first frame. A clip that zooms in and back out still fails:
              the peak is what a viewer sees, not where the clip ends.
      blend   how far apart the two frames are that the dissolve shows at
              equal strength (its midpoint). A mismatch there is a ghosted
              double image every time the loop restarts.
    """
    n = _frame_count(raw_clip)
    probe, _, fps = _read_frames(raw_clip, {0})
    fps = fps if fps and fps > 1 else 24.0
    dur = n / fps
    xf = min(float(crossfade_sec), dur / 4.0)

    def at(t: float) -> int:
        return min(n - 1, max(0, round(t * fps)))

    first, last = at(xf), at(dur - xf)
    body = sorted({round(first + k * (last - first) / SAMPLES) for k in range(SAMPLES + 1)})
    pair = (at(xf / 2.0), at(dur - xf / 2.0))
    frames, _, _ = _read_frames(raw_clip, set(body) | set(pair))
    body = [i for i in body if i in frames]

    out = {"frames": n, "fps": round(fps, 2), "seconds": round(dur, 2)}
    tracker = _Tracker(frames[body[0]])
    if not tracker.usable:
        out.update(ok_to_judge=False, why="too few fixed points in the picture to follow")
        return out

    peaks = dict.fromkeys(_MOVES, 0.0)
    fits, shares, luma_peak = 0, [], 0.0
    for i in body[1:]:
        luma_peak = max(luma_peak, abs(float(frames[i].mean()) - tracker.luma) / 255.0 * 100.0)
        fit = tracker.fit(frames[i])
        if fit is None:
            continue
        fits += 1
        shares.append(fit["inlier_share"])
        for k in _MOVES:
            if abs(fit[k]) > abs(peaks[k]):
                peaks[k] = fit[k]

    out.update(fits=fits, sampled=len(body) - 1,
               inlier_share=round(sum(shares) / len(shares), 2) if shares else 0.0,
               brightness_pct=round(luma_peak, 2))
    if fits < MIN_GOOD_FITS * (len(body) - 1):
        out.update(ok_to_judge=False,
                   why="the picture changes too much to follow fixed points through the clip")
        return out
    out.update(ok_to_judge=True, **{k: round(v, 3) for k, v in peaks.items()})

    blend = None
    if pair[0] in frames and pair[1] in frames:
        bt = _Tracker(frames[pair[0]])
        blend = bt.fit(frames[pair[1]]) if bt.usable else None
    out["blend"] = ({k: round(v, 3) for k, v in blend.items()} if blend else None)
    return out


# ---------------------------------------------------------------------------
# Loop seam
# ---------------------------------------------------------------------------

def measure_seam(loop_clip: Path) -> dict:
    """
    Jump from the last frame back to the first, against the clip's ordinary
    frame-to-frame change. Measured per block and taken over the worst few
    blocks, because a pop in the water covers a small part of the frame and
    an average over the whole picture would hide it.
    """
    cv2, np = _cv()
    n = _frame_count(loop_clip)
    step_idx = sorted({round(k * (n - 2) / 12) for k in range(13)})
    want = {0, n - 1} | set(step_idx) | {i + 1 for i in step_idx}
    frames, _, fps = _read_frames(loop_clip, want, width=480)

    def blocks(a, b):
        # Mean of the six most-changed blocks out of 576: a small patch of
        # water popping is enough to register, one noisy block is not.
        d = cv2.absdiff(cv2.GaussianBlur(a, (5, 5), 0), cv2.GaussianBlur(b, (5, 5), 0))
        small = cv2.resize(d, (32, 18), interpolation=cv2.INTER_AREA).astype("float32")
        return float(np.sort(small, axis=None)[-6:].mean())

    if 0 not in frames or (n - 1) not in frames:
        raise LoopCheckError(f"{Path(loop_clip).name}: first or last frame unreadable")
    steps = [blocks(frames[i], frames[i + 1]) for i in step_idx
             if i in frames and (i + 1) in frames]
    if not steps:
        raise LoopCheckError(f"{Path(loop_clip).name}: no frame pairs to compare")
    step = float(np.median(steps))
    seam = blocks(frames[n - 1], frames[0])
    return {
        "frames": n, "fps": round(fps, 2),
        "seam_levels": round(seam, 2),
        "step_levels": round(step, 2),
        "seam_ratio":  round(seam / max(step, 0.5), 2),
    }


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Scene motion
# ---------------------------------------------------------------------------

def measure_motion(clip: Path, crossfade_sec: float = 1.5) -> float:
    """
    How much of the picture moves: the average share of pixels that change
    by more than MOTION_LEVEL from one frame to the next, over the part of
    the clip that is on screen. The camera check alone passes a clip in
    which nothing moves: the 2026-10-30 loop measured 0.02% and the owner saw
    a still image. Seedance loops of surf and cloud measure 0.3% to 1%, and
    the owner judged a 0.79% one good (2026-10-31); older Kling loops
    measured 5% to 8%, with the camera drift that ruled Kling out.
    """
    _, np = _cv()
    frames, n, fps = _read_frames(clip, None, width=MOTION_WIDTH)
    fps = fps if fps and fps > 1 else 24.0
    skip = min(round(crossfade_sec * fps), n // 4)
    seq = [frames[i].astype(np.int16) for i in range(skip, n - skip) if i in frames]
    if len(seq) < 2:
        raise LoopCheckError(f"{Path(clip).name} is too short to measure motion")
    shares = [(np.abs(b - a) > MOTION_LEVEL).mean() for a, b in zip(seq, seq[1:])]
    return round(float(np.mean(shares)) * 100, 3)


def measure_drift(clip: Path, crossfade_sec: float = 1.5) -> float:
    """
    How much of the scenery changes for good during the on-screen part of
    the clip: the largest share of picture blocks whose short-window median
    differs from the opening's by more than DRIFT_LEVEL.

    Measured 2026-11-21: every Seedance loop published since 2026-09-26
    stays at 4.3% or under (Lock In 1.6%); the test loop whose cliff grew
    trees and whose rocks reshaped measured 12.3%; the 2026-11-02 loop whose
    view slid sideways measured 36%.
    """
    cv2, np = _cv()
    frames, n, fps = _read_frames(clip, None, width=MOTION_WIDTH)
    fps = fps if fps and fps > 1 else 24.0
    skip = min(round(crossfade_sec * fps), n // 4)
    a, b = skip + DRIFT_HALF, n - 1 - skip - DRIFT_HALF
    if b <= a:
        raise LoopCheckError(f"{Path(clip).name} is too short to measure scenery drift")
    centres = sorted({round(a + k * (b - a) / (DRIFT_WINDOWS - 1)) for k in range(DRIFT_WINDOWS)})

    def scene(c):
        win = [frames[i].astype(np.float32) for i in range(c - DRIFT_HALF, c + DRIFT_HALF + 1)
               if i in frames]
        if not win:
            return None
        m = cv2.GaussianBlur(np.median(np.stack(win), axis=0), (0, 0), 2)
        return cv2.resize(m, (32, 18), interpolation=cv2.INTER_AREA)

    scenes = [s for s in (scene(c) for c in centres) if s is not None]
    if len(scenes) < 2:
        raise LoopCheckError(f"{Path(clip).name}: not enough readable frames to measure scenery drift")
    worst = max(float((np.abs(s - scenes[0]) > DRIFT_LEVEL).mean()) for s in scenes[1:])
    return round(worst * 100, 1)


def _move_reasons(vals: dict, lim: dict) -> list:
    """Plain sentences for each kind of global move that is over its limit."""
    out = []
    z, x, y, r = (vals.get(k, 0.0) for k in _MOVES)
    if abs(z) > lim["zoom_pct"]:
        out.append(f"zooms {'in' if z > 0 else 'out'} {abs(z):.1f}%")
    if abs(x) > lim["shift_x_pct"]:
        out.append(f"slides {'right' if x > 0 else 'left'} {abs(x):.1f}% of the width")
    if abs(y) > lim["shift_y_pct"]:
        out.append(f"slides {'down' if y > 0 else 'up'} {abs(y):.1f}% of the height")
    if abs(r) > lim["rotation_deg"]:
        out.append(f"rotates {abs(r):.2f} degrees")
    return out


def check_loop(raw_clip, loop_clip=None, crossfade_sec: float = 1.5,
               limits: dict | None = None) -> dict:
    """
    Full report for one generated loop.

      raw_clip       the model's output, before the loop point is blended
      loop_clip      the finished loop file (optional; adds the seam check)
      crossfade_sec  length of the dissolve the loop is built with

    Returns {"ok": bool, "reasons": [plain sentences], "camera": {...},
             "seam": {...} | None, "limits": {...}}.
    Raises LoopCheckError only when a file cannot be read. A clip that can
    be read but not measured (nothing fixed to follow) is reported as not
    ok: an unattended run must not use a clip nobody could vouch for.
    """
    lim = dict(LIMITS, **(limits or {}))
    reasons = []

    cam = measure_camera(Path(raw_clip), crossfade_sec)
    if not cam.get("ok_to_judge"):
        reasons.append("Could not confirm the camera is still: " + cam.get("why", "unknown"))
    else:
        reasons += [f"The picture {m} during the clip" for m in _move_reasons(cam, lim)]
        blend = cam.get("blend")
        if blend is None:
            reasons.append("The end of the clip does not line up with its start")
        else:
            reasons += [f"The end of the clip does not line up with its start (it {m})"
                        for m in _move_reasons(blend, lim)]
            if blend["brightness_pct"] > lim["brightness_pct"]:
                reasons.append(f"The end of the clip is {blend['brightness_pct']:.1f}% "
                               f"brighter or darker than its start")
    if cam.get("brightness_pct", 0.0) > lim["brightness_pct"]:
        reasons.append(f"Brightness changes {cam['brightness_pct']:.1f}% during the clip")

    motion = measure_motion(Path(raw_clip), crossfade_sec)
    if motion < lim["motion_min_pct"]:
        reasons.append(f"Almost nothing moves ({motion:.2f}% of the picture changes, "
                       f"a loop needs {lim['motion_min_pct']:.2f}% or more): it would play as a still image")
    elif motion > lim.get("motion_max_pct", 100.0):
        reasons.append(f"Too much moves ({motion:.2f}% of the picture changes, "
                       f"a calm loop stays under {lim['motion_max_pct']:.1f}%): it would play as a fast time-lapse")

    drift = measure_drift(Path(raw_clip), crossfade_sec)
    if drift > lim["drift_pct"]:
        reasons.append(f"The scenery changes shape during the clip ({drift:.0f}% of the picture "
                       f"no longer matches the opening, a calm loop stays under {lim['drift_pct']:.0f}%): "
                       f"cliffs, rocks or the view reform instead of only water and sky moving")

    seam = None
    if loop_clip and Path(loop_clip).exists():
        seam = measure_seam(Path(loop_clip))
        if seam["seam_ratio"] > lim["seam_ratio"] and seam["seam_levels"] > lim["seam_levels"]:
            reasons.append(f"Visible jump where the loop restarts "
                           f"({seam['seam_ratio']:.0f}x a normal frame step)")

    return {"ok": not reasons, "reasons": reasons, "camera": cam, "motion_pct": motion,
            "drift_pct": drift, "seam": seam, "limits": lim}


def summary(report: dict) -> str:
    """One line for a project log."""
    if report.get("ok"):
        cam = report.get("camera") or {}
        shift = max(abs(cam.get("shift_x_pct", 0)), abs(cam.get("shift_y_pct", 0)))
        return (f"camera still (zoom {abs(cam.get('zoom_pct', 0)):.2f}%, shift {shift:.2f}%, "
                f"brightness {cam.get('brightness_pct', 0):.1f}%), scene moving "
                f"({report.get('motion_pct', 0):.1f}%), scenery steady "
                f"({report.get('drift_pct', 0):.1f}% drift), loop point clean")
    return "; ".join(report.get("reasons") or ["failed"])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python loop_check.py <raw_clip.mp4> [<loop.mp4>]")
    rep = check_loop(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(rep, indent=2))
    print("PASS" if rep["ok"] else "FAIL", "-", summary(rep))
