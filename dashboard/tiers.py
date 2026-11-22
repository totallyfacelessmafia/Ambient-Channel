"""
tiers.py — Subscription tiers, per-account plan storage, and quota/capability
enforcement.

Metering is by videos created per calendar month, counted across all of an
account's channels. The plan lives on the user record (auth.get_plan/set_plan);
billing (Stripe) will call set_plan() when a subscription/credit event lands —
this module is the enforcement layer it plugs into, with no payment rails yet.

Tier definitions come from the decided pricing plan:
  Starter $29 / 6 videos / 1 channel / Seedance Lite loops
  Growth  $69 / 15 videos / 3 channels / + mid models
  Pro     $129 / 25 videos / unlimited channels / all models incl. Seedance Pro
plus a watermarked Free trial tier and an internal Owner (operator) tier with
no limits. `None` means unlimited.

Pro is 25 (not 30) so the margin holds even when every video uses the most
expensive config (Seedance Pro + fresh music). Extra-video credit packs have
a $4.25 gross per-credit floor so they survive Stripe fees (credits TBD).
"""

from datetime import datetime

import auth
import channels as ch
import state

# Loop-model ids mirror generate_assets' AI_VIDEO_MODELS / LOOP_MODEL_COST.
# Kling (v1.6 and v2.1) is on no plan, the operator's included (owner decision
# 2026-10-01): it pans, zooms or drifts on most clips, 11 of 13 measured ones
# failed the loop check. Seedance Lite locks the camera and is the base model
# on every plan. The Kling entries stay in generate_assets only so projects
# made with it still read correctly.
_BASE  = ["seedance_lite"]
_MID   = _BASE + ["hailuo_pro"]
_ALL   = _MID + ["seedance_pro"]

TIERS = {
    "free":    {"label": "Free",    "videos_per_month": 1,    "max_channels": 1,    "loop_models": _BASE,         "can_publish": False, "watermark": True},
    "starter": {"label": "Starter", "videos_per_month": 6,    "max_channels": 1,    "loop_models": _BASE,         "can_publish": True,  "watermark": False},
    "growth":  {"label": "Growth",  "videos_per_month": 15,   "max_channels": 3,    "loop_models": _MID,          "can_publish": True,  "watermark": False},
    "pro":     {"label": "Pro",     "videos_per_month": 25,   "max_channels": None, "loop_models": _ALL,          "can_publish": True,  "watermark": False},
    "owner":   {"label": "Owner",   "videos_per_month": None, "max_channels": None, "loop_models": _ALL,          "can_publish": True,  "watermark": False},
}
DEFAULT_PLAN = "free"

# Music, per tier. Every Stable Audio track costs $0.20, so music is the
# one spend a customer could otherwise repeat without limit.
#   fresh_tracks         generated tracks allowed per video (None = as many as
#                        the video needs, the decided Pro "full fresh soundtrack";
#                        the Starter cost basis of ~$1.45/video assumes 5)
#   starter_soundtrack   onboarding seeds enough tracks for one full-length
#                        video, once per channel, counted as part of the first
#                        video's credit. Off for Free (no revenue to carry $4
#                        of music) and for the operator, whose channels fill
#                        on the first render instead of on a form save.
#   max_tracks_per_video cap on tracks per render. Free renders a short
#                        preview (4 tracks, about 12 minutes) rather than an
#                        hour nobody has paid for.
_MUSIC = {
    "free":    {"fresh_tracks": 4,    "starter_soundtrack": False, "max_tracks_per_video": 4},
    "starter": {"fresh_tracks": 5,    "starter_soundtrack": True,  "max_tracks_per_video": None},
    "growth":  {"fresh_tracks": 5,    "starter_soundtrack": True,  "max_tracks_per_video": None},
    "pro":     {"fresh_tracks": None, "starter_soundtrack": True,  "max_tracks_per_video": None},
    "owner":   {"fresh_tracks": None, "starter_soundtrack": False, "max_tracks_per_video": None},
}
for _k, _m in _MUSIC.items():
    TIERS[_k].update(_m)


def plan_of(email: str) -> str:
    return auth.get_plan(email) or DEFAULT_PLAN


def tier(email: str) -> dict:
    return TIERS.get(plan_of(email), TIERS[DEFAULT_PLAN])


def videos_used_this_month(email: str) -> int:
    """Video projects created this calendar month across the account's channels."""
    month = datetime.now().strftime("%Y-%m")
    cids = {c["id"] for c in ch.channels_for_user(email)}
    return sum(
        1 for p in state.all_projects()
        if p.get("channel_id") in cids and (p.get("created_at") or "")[:7] == month
    )


def quota_status(email: str) -> dict:
    """Usage snapshot for display: plan label, used, limit, remaining."""
    t = tier(email)
    used = videos_used_this_month(email)
    limit = t["videos_per_month"]
    return {
        "plan": plan_of(email),
        "label": t["label"],
        "used": used,
        "limit": limit,
        "remaining": None if limit is None else max(0, limit - used),
        "watermark": t["watermark"],
        "can_publish": t["can_publish"],
    }


def can_create_video(email: str) -> tuple[bool, str]:
    t = tier(email)
    limit = t["videos_per_month"]
    if limit is None:
        return True, ""
    used = videos_used_this_month(email)
    if used >= limit:
        return False, (f"You've used all {limit} videos on the {t['label']} plan "
                       f"this month ({used}/{limit}). Upgrade for more, or wait "
                       f"for next month's reset.")
    return True, ""


def can_add_channel(email: str) -> tuple[bool, str]:
    t = tier(email)
    maxc = t["max_channels"]
    if maxc is None:
        return True, ""
    have = len(ch.channels_for_user(email))
    if have >= maxc:
        plural = "s" if maxc != 1 else ""
        return False, (f"The {t['label']} plan includes {maxc} channel{plural}. "
                       f"Upgrade to add more.")
    return True, ""


def model_allowed(email: str, model: str) -> bool:
    return model in tier(email)["loop_models"]


def can_publish(email: str) -> bool:
    return tier(email)["can_publish"]


def watermark(email: str) -> bool:
    return tier(email)["watermark"]


# ---------------------------------------------------------------------------
# Music metering
# ---------------------------------------------------------------------------

def _unlimited(t: dict) -> bool:
    """The operator tier: no video quota, so no music quota either."""
    return t["videos_per_month"] is None


def music_cap(email: str) -> int | None:
    """Max tracks a render may use on this plan (None = no cap)."""
    return tier(email)["max_tracks_per_video"]


def starter_soundtrack(email: str) -> bool:
    return bool(tier(email)["starter_soundtrack"])


def fresh_tracks_allowed(email: str, song_count: int) -> int | None:
    """Generated tracks one video may have on this plan (None = unlimited)."""
    t = tier(email)
    if _unlimited(t):
        return None
    ft = t["fresh_tracks"]
    return int(song_count) if ft is None else int(ft)


def _effective_song_count(email: str, project: dict) -> int:
    n = int((project.get("song_config") or {}).get("count") or 18)
    cap = music_cap(email)
    if cap is not None and (n <= 0 or n > cap):
        n = cap
    return n


def music_allowance(email: str, pid: str) -> int | None:
    """Fresh tracks this project may still generate (None = unlimited).
    Counts tracks already generated for it, from any path: the project page
    button, autopilot, or the shortfall guard before a render."""
    project = state.get_project(pid) or {}
    allowed = fresh_tracks_allowed(email, _effective_song_count(email, project))
    if allowed is None:
        return None
    return max(0, allowed - int(project.get("music_generated") or 0))


def can_generate_music(email: str, pid: str, count: int) -> tuple[bool, str, int]:
    """Gate for the Generate Music button. Returns (ok, why, count to run),
    clamping the request to what the plan still allows for this video."""
    count = max(0, int(count))
    remaining = music_allowance(email, pid)
    if remaining is None:
        return True, "", count
    if remaining <= 0:
        t = tier(email)
        project = state.get_project(pid) or {}
        allowed = fresh_tracks_allowed(email, _effective_song_count(email, project))
        plural = "s" if allowed != 1 else ""
        return False, (f"This video has used its {allowed} generated track{plural} "
                       f"on the {t['label']} plan. Add your own tracks, or upgrade "
                       f"for more fresh music per video."), 0
    return True, "", min(count, remaining)


def shortfall_plan(email: str, pid: str, cid: str, short: int) -> list[tuple[str, int]]:
    """How a render's missing tracks may be generated, in order: the channel's
    one-time starter soundtrack first, then this video's fresh-track
    allowance. The sum may be less than `short`; the caller decides."""
    import music_library as ml
    plan: list[tuple[str, int]] = []
    short = max(0, int(short))
    if short and starter_soundtrack(email):
        n = min(short, ml.starter_remaining(cid))
        if n > 0:
            plan.append(("starter", n))
            short -= n
    if short:
        remaining = music_allowance(email, pid)
        n = short if remaining is None else min(short, remaining)
        if n > 0:
            plan.append(("video", n))
    return plan
