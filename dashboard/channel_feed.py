"""
channel_feed.py: one read-only file per channel for the owner's CRM.

The CRM's Channels tab shows every brand in one place. For a channel made here
it reads <feed folder>/<channel id>.json, written every few minutes by the
health loop. Nothing here changes a project, a channel or a post.

  posts      videos this app put on YouTube or is making, and posts the owner
             scheduled by hand in another app (manual_posts.json)
  needs_you  what waits for the owner

It holds no keys, no email address and no cost. A post whose time has passed
is "due": this app does not know that it really went out. Only a hand-scheduled
post marked "posted": true in manual_posts.json, after someone saw it live, is
"posted".

Run by hand:  .venv/bin/python dashboard/channel_feed.py
"""

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import autopilot as ap
import channels as ch
import music_library as ml
import state

FEED_DIR    = Path.home() / "Library" / "Application Support" / "AmbiHub" / "channels"
MANUAL_FILE = Path(__file__).parent / "manual_posts.json"
VERSION     = 1
KEEP_DAYS   = 30        # how far back posts are listed
APP_URL     = "http://localhost:5057"


def _z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(s):
    return ap._parse_utc(str(s or "").replace("Z", "+00:00"))


def _youtube(chan: dict, now: datetime) -> tuple[list, list]:
    """(posts, needs_you) from this channel's own projects."""
    cfg, posts, needs = chan.get("autopilot") or {}, [], []
    for p in state.projects_for_channel(chan["id"]):
        yt = p.get("youtube") or {}
        ds = p.get("scheduled_date") or ""
        at = _time(yt.get("scheduled_publish_at")) or (ap.slot_utc(ds, cfg) if ds else None)
        if at is None or at < now - timedelta(days=KEEP_DAYS):
            continue
        stage, uploaded = p.get("autopilot_state") or "", bool(yt.get("video_id"))
        if not uploaded and at < now:
            continue                                   # never went up: not a post
        status = ("due" if at <= now else "scheduled") if uploaded else \
            {"held": "held", "failed": "failed", "credit": "paused"}.get(stage, "making")
        name = (p.get("seo") or {}).get("title") or p.get("title") or "Untitled"
        link = f"{APP_URL}/project/{p['id']}"
        posts.append({"id": p["id"], "platform": "youtube", "account": chan.get("channel_name", ""), "at": _z(at),
                      "status": status, "title": name, "source": "ambihub",
                      "url": yt.get("video_url") or "", "video_id": yt.get("video_id") or "", "manage_url": link})
        if status in ("held", "failed", "paused"):
            gates = [g for g in (p.get("manager") or {}).values() if isinstance(g, dict) and not g.get("ok", True)]
            why = " ".join(i for g in gates for i in g.get("issues") or [])
            needs.append({"kind": status, "title": name, "at": _z(at), "manage_url": link,
                          "why": why or {"failed": "The video failed.", "paused": "Out of credit."}.get(status, "On hold.")})
    return posts, needs


def _by_hand(cid: str, now: datetime) -> list:
    try:
        rows = json.loads(MANUAL_FILE.read_text(encoding="utf-8")).get(cid) or []
    except FileNotFoundError:
        rows = []
    out = []
    for r in rows:
        at = _time(r.get("at"))
        if at is None or at < now - timedelta(days=KEEP_DAYS):
            continue
        out.append({"id": f"{r['platform']}-{_z(at)}", "platform": r["platform"], "account": r.get("account", ""),
                    "at": _z(at), "title": r.get("title", ""),
                    "status": "scheduled" if at > now else "posted" if r.get("posted") else "due",
                    "source": "by_hand", "url": r.get("url", ""), "video_id": "", "manage_url": r.get("manage_url")
                    or ("https://www.tiktok.com/tiktokstudio/content" if r["platform"] == "tiktok" else "")})
    return out


def build(chan: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    posts, needs = _youtube(chan, now)
    tracks = ml.load(chan["id"])["tracks"]
    songs = [n for n in ml.waiting(chan["id"]) if (tracks.get(n) or {}).get("review") in ("ready", "held")]
    if songs:
        needs.append({"kind": "songs", "title": f"{len(songs)} song{'s' if len(songs) != 1 else ''} to listen to",
                      "at": "", "why": "New songs wait for your OK before a video uses them.",
                      "manage_url": f"{APP_URL}/songs"})
    return {"version": VERSION, "generated_at": _z(now), "channel": chan.get("channel_name", ""),
            "youtube_channel_id": chan.get("channel_id", ""),
            "posts": sorted(posts + _by_hand(chan["id"], now), key=lambda r: r["at"]), "needs_you": needs}


def write_all(now: datetime | None = None) -> list[Path]:
    """One file per finished channel, replaced in one move so a reader never
    sees half a file."""
    FEED_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for chan in ch.all_channels():
        if not chan.get("completed"):
            continue
        path = FEED_DIR / f"{chan['id']}.json"
        fd, tmp = tempfile.mkstemp(dir=FEED_DIR, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(build(chan, now), f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        out.append(path)
    return out


if __name__ == "__main__":
    for written in write_all():
        print(written)
