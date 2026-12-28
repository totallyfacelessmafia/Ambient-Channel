"""
thumb_text.py: the words on the thumbnail, learned per channel.

Every channel has its own phrase list. It is not typed into the code and it
is not shared between channels: a sleep channel never sees focus-music
phrases. The list is learned from three things the system already holds:

  onboarding     what the owner said about the channel: niche, vibe, scenes,
                 colours, music style.
  competitors    the reference channels in Research. The writer reads the
                 words on the thumbnails of the videos that most outperform
                 their own channel's normal, and learns the length, tone and
                 casing that works in this niche. It learns the style; it
                 never copies a competitor's name or slogan.
  the channel    the words the owner has already used and approved.

Learned phrases arrive as suggestions. The owner keeps, removes or adds, so
the vocabulary is approved once instead of every video being approved.

For each video, pick() looks at the actual image and chooses the phrase that
suits it. Code, not the writer, enforces the rules: nothing reused within
the last RECENT videos, nothing the owner rejected, nothing that does not
fit the thumbnail, and in "list_only" mode nothing off the approved list.
If the writer cannot be reached the least recently used phrase is taken, so
a video is never held up.

Stored on the channel as channel["thumb_text"]:
  mode      "list_plus" (may add new phrases in the same style) | "list_only"
  phrases   [{text, status: approved|suggested|rejected, source, why, added_at}]
  style     one or two sentences on what works in this niche
  learned_at, learning {running, error}, spend_usd
"""

import base64
import io
import json
import re
import threading
from datetime import datetime
from pathlib import Path

import channels as ch
import state

RECENT        = 12      # a phrase is not reused within this many videos
RECENT_TITLES = 10      # nor when it appears in this many recent titles (the upload check compares these)
MAX_CHARS     = 22      # hard cap; fits() is the real test
MAX_WORDS     = 4
LEARN_IMAGES  = 12      # competitor thumbnails shown to the writer
LEARN_TARGET  = 18      # phrases asked for per learning run
MODES         = ("list_plus", "list_only")

# The owner's original list, from before lists were per channel. Used once,
# to seed channels that already had videos when this module arrived.
_LEGACY = [
    "Locked In", "Focus Zone", "Deep Focus", "Work Music", "Deep Work",
    "Zero Distractions", "Ultra Focus", "Flow State", "Hyper Focus",
    "Workflow Music", "Focus Mode", "Pure Focus", "Cosmic Chill",
]

_lock = threading.Lock()
_learning: dict = {}     # cid -> Thread


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------

def _blank() -> dict:
    return {"mode": "", "phrases": [], "style": "", "learned_at": "",
            "learning": {"running": False, "error": None}, "spend_usd": 0.0, "seeded": False}


def _norm(text: str) -> str:
    return " ".join((text or "").split()).strip(" \"'.,;:!").strip()


def _key(text: str) -> str:
    return _norm(text).lower()


def bank(cid: str) -> dict:
    """This channel's list, with defaults filled in. Read-only copy."""
    chan = ch.get_channel(cid) or {}
    data = dict(_blank(), **(chan.get("thumb_text") or {}))
    data["phrases"] = [dict(p) for p in data.get("phrases") or []]
    data["learning"] = dict(_blank()["learning"], **(data.get("learning") or {}))
    return data


def _update(cid: str, change) -> dict:
    """Read, change and save this channel's list in one step. The channel is
    re-read inside the lock so a slow learning run cannot overwrite edits
    made while it was working."""
    with _lock:
        chan = ch.get_channel(cid)
        if chan is None:
            return _blank()
        data = dict(_blank(), **(chan.get("thumb_text") or {}))
        data["phrases"] = [dict(p) for p in data.get("phrases") or []]
        change(data)
        chan["thumb_text"] = data
        ch.save_channel(cid, chan)
        return data


def default_mode(cid: str) -> str:
    """Owners who review every video get new ideas; a customer's channel only
    carries what they approved until they choose otherwise."""
    import branding
    owner = (ch.get_channel(cid) or {}).get("owner", "")
    return "list_plus" if branding.sees_vendors(owner) else "list_only"


def mode(cid: str) -> str:
    m = bank(cid).get("mode")
    return m if m in MODES else default_mode(cid)


def set_mode(cid: str, value: str) -> dict:
    if value not in MODES:
        raise ValueError("Unknown mode.")
    return _update(cid, lambda d: d.update(mode=value))


def approved(cid: str) -> list:
    return [p["text"] for p in bank(cid)["phrases"] if p.get("status") == "approved"]


def _find(data: dict, text: str):
    k = _key(text)
    return next((p for p in data["phrases"] if _key(p["text"]) == k), None)


def set_phrase(cid: str, text: str, status: str, source: str = "yours", why: str = "") -> dict:
    """Add a phrase or change its status. status: approved | suggested |
    rejected | removed (removed deletes it; rejected keeps it so learning
    never offers it again)."""
    text = _norm(text)
    problem = why_not(text)
    if status in ("approved", "suggested") and problem:
        raise ValueError(problem)

    def change(data):
        found = _find(data, text)
        if status == "removed":
            if found:
                data["phrases"].remove(found)
            return
        if found:
            found["status"] = status
            return
        data["phrases"].append({"text": text, "status": status, "source": source, "why": why,
                                "added_at": datetime.now().isoformat(timespec="seconds")})
    return _update(cid, change)


def _titled(cid: str, skip_pid: str = "") -> list:
    """Thumbnail text on this channel's videos, newest first. Projects made
    in the same second (a batch of scheduled shells) keep their creation
    order, which the stored timestamp alone cannot tell apart."""
    with state._lock:
        data = state._load_raw()
    rows = [(p.get("created_at", ""), i, _norm(p.get("title") or ""))
            for i, p in enumerate(data["projects"].values())
            if p.get("channel_id") == cid and p.get("id") != skip_pid]
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return [text for _, _, text in rows if text]


def used_texts(cid: str) -> list:
    """Every thumbnail text this channel has used, newest first."""
    return _titled(cid)


def recent(cid: str, n: int = RECENT, skip_pid: str = "") -> list:
    """The text on the last n videos, newest first."""
    return _titled(cid, skip_pid)[:n]


def _in_recent_titles(cid: str, skip_pid: str = "") -> str:
    """The channel's recent YouTube titles as one searchable text. The upload
    check compares a new title with these, so a phrase that already appears
    in one would get the finished video held."""
    rows = [p for p in state.projects_for_channel(cid)
            if p.get("id") != skip_pid and (p.get("seo") or {}).get("title")]
    rows.sort(key=lambda p: (p.get("scheduled_date") or "", p.get("created_at") or ""), reverse=True)
    words = (re.sub(r"[^a-z0-9]+", " ", p["seo"]["title"].lower()).strip() for p in rows[:RECENT_TITLES])
    return "".join(f" {w} |" for w in words)


def _titled_already(text: str, titles: str) -> bool:
    return f" {re.sub(r'[^a-z0-9]+', ' ', _key(text)).strip()} " in titles


def ordered(cid: str, skip_pid: str = "") -> list:
    """Approved phrases, the ones not used for longest first, then never-used
    ones in list order. What a person picking by hand is offered."""
    texts = approved(cid)
    last_used = {}
    for i, t in enumerate(recent(cid, n=10_000, skip_pid=skip_pid)):
        last_used.setdefault(_key(t), i)              # 0 = most recent
    never = [t for t in texts if _key(t) not in last_used]
    used  = sorted((t for t in texts if _key(t) in last_used),
                   key=lambda t: -last_used[_key(t)])
    return never + used


def seed_existing(cid: str) -> bool:
    """One-time, for a channel that had videos before lists were per channel:
    start its list with the words already on its videos plus the original
    shared list, all approved (the owner chose them). A channel with no
    videos is left empty and learns its own list instead."""
    if bank(cid).get("seeded"):
        return False
    used = used_texts(cid)

    def change(data):
        data["seeded"] = True
        if not used:
            return
        now = datetime.now().isoformat(timespec="seconds")
        for text in list(dict.fromkeys(reversed(used))) + _LEGACY:
            if not _find(data, text) and not why_not(text):
                data["phrases"].append({"text": _norm(text), "status": "approved", "source": "yours",
                                        "why": "", "added_at": now})
    _update(cid, change)
    return bool(used)


# ---------------------------------------------------------------------------
# Does it fit the thumbnail
# ---------------------------------------------------------------------------

def fits(text: str) -> bool:
    """True when the text fits across the thumbnail in the thumbnail's own
    font and size (measured, the same way generate_thumbnail draws it)."""
    try:
        import generate_assets as ga
        font = ga.load_font("Montserrat-Regular.ttf", 120)
        left, _, right, _ = font.getbbox(text)
        return (right - left) <= ga.THUMB_W * 0.90
    except Exception:
        return len(text) <= 18


def why_not(text: str) -> str:
    """Reason a phrase cannot be used as thumbnail text, or ''."""
    text = _norm(text)
    if len(text) < 3:
        return "Thumbnail text needs at least 3 characters."
    if len(text) > MAX_CHARS or len(text.split()) > MAX_WORDS:
        return f"Keep thumbnail text to {MAX_WORDS} words and {MAX_CHARS} characters."
    if not fits(text):
        return "That is too wide to fit on the thumbnail."
    return ""


def best_position(image_path, text: str) -> str:
    """top, middle or bottom: where this text reads best on this image. White
    text wants a dark, calm patch, so each band is scored on brightness and
    busyness. Top is the house style and is kept unless another band is
    clearly better."""
    try:
        from PIL import Image, ImageFilter, ImageStat
        im = Image.open(image_path).convert("L")
        w, h = im.size
        scores = {}
        for name, centre in (("top", 0.26), ("middle", 0.50), ("bottom", 0.80)):
            box = (int(w * 0.12), int(h * (centre - 0.10)), int(w * 0.88), int(h * (centre + 0.10)))
            band = im.crop(box).resize((176, 40))
            bright = ImageStat.Stat(band).mean[0] / 255.0
            busy   = ImageStat.Stat(band.filter(ImageFilter.FIND_EDGES)).mean[0] / 255.0
            scores[name] = bright + 2.5 * busy
        best = min(scores, key=scores.get)
        return best if scores[best] < scores["top"] * 0.80 else "top"
    except Exception:
        return "top"


# ---------------------------------------------------------------------------
# The writer
# ---------------------------------------------------------------------------

def _image_block(data: bytes, width: int = 640):
    """A downscaled JPEG image block, or None if the bytes are not an image."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.standard_b64encode(buf.getvalue()).decode("ascii")}}
    except Exception:
        return None


def _fetch_image(url: str):
    try:
        import requests
        resp = requests.get(url, timeout=15)
        return _image_block(resp.content) if resp.status_code == 200 else None
    except Exception:
        return None


def _ask(system: str, content: list, schema, label: str, log=print):
    """One structured request to the writer. Returns (parsed, cost_usd).
    Raises RuntimeError with a plain reason when the writer cannot answer."""
    import anthropic
    import seo_generator as sg

    try:
        client = anthropic.Anthropic().with_options(timeout=180.0)
        response = client.messages.parse(
            model=sg.SEO_MODEL,
            max_tokens=8000,
            thinking={"type": "adaptive"},
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_format=schema,
        )
    except anthropic.AuthenticationError as e:
        raise RuntimeError(f"{label}: Claude rejected the API key. Check ANTHROPIC_API_KEY.") from e
    except anthropic.RateLimitError as e:
        raise RuntimeError(f"{label}: Claude rate limit hit. Try again in a minute.") from e
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"{label}: Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise RuntimeError(f"{label}: could not reach the Claude API ({e}).") from e
    except (TypeError, anthropic.AnthropicError) as e:
        # The SDK resolves credentials lazily and raises a plain TypeError when none exist.
        raise RuntimeError(f"{label} need a Claude API key: add ANTHROPIC_API_KEY to .env.local.") from e

    if response.stop_reason == "refusal":
        raise RuntimeError(f"{label}: Claude declined this request.")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise RuntimeError(f"{label}: no usable answer; retry.")
    u = response.usage
    pin, pout = sg._PRICES.get(sg.SEO_MODEL, (5.00, 25.00))
    cost = round((u.input_tokens or 0) * pin / 1e6 + (u.output_tokens or 0) * pout / 1e6, 4)
    log(f"{label} ({sg.SEO_MODEL}): {(u.input_tokens or 0):,} tokens in, "
        f"{(u.output_tokens or 0):,} out (~${cost:.2f}).")
    return response.parsed_output, cost


def _channel_brief(chan: dict) -> dict:
    return {
        "name":        chan.get("channel_name", ""),
        "niche":       chan.get("niche", ""),
        "tagline":     chan.get("subtitle", ""),
        "vibe":        chan.get("vibe_tags", []),
        "scenes":      chan.get("scene_notes", ""),
        "colours":     chan.get("color_notes", ""),
        "music_style": chan.get("music_style", ""),
    }


# ---------------------------------------------------------------------------
# Learning the list
# ---------------------------------------------------------------------------

LEARN_SYSTEM = """You build the thumbnail vocabulary for one YouTube channel: the short phrases printed on its thumbnails. The channel publishes long ambient or music videos; each thumbnail is one atmospheric image with a few words on it.

You are given what the owner said about the channel when they set it up, the phrases the channel already uses, and the best-performing recent videos from the competitor channels the owner follows. Each competitor video comes with its title, how many times its views exceed that channel's median (x_median), and its thumbnail image.

Work in this order:
1. Read the words printed on each competitor thumbnail image and report them exactly (empty string when a thumbnail has no words). Weigh what you learn from a thumbnail by its x_median: a video at 10x its channel's median says more than one at 1.5x.
2. Say in one or two sentences what the thumbnails that outperform have in common: how many words, the casing, the tone, what they promise.
3. Write new phrases for THIS channel in that style.

Rules for the phrases:
- 1 to 3 words, at most 20 characters, no punctuation, no emoji, no numbers used as claims.
- Each must be true of this channel's videos and sit inside its niche and voice as the owner described them. A phrase that suits a different kind of channel is wrong even if it performs well elsewhere.
- Learn the style from competitors; do not copy them. Never use a competitor's channel name, brand, or a distinctive slogan that belongs to one channel. Ordinary words of the genre that many channels use are fine.
- Do not repeat or lightly reword a phrase the channel already has, and never offer one from the rejected list.
- Make the set varied: different lead words, moods and use cases, so that consecutive videos do not look alike. No more than three phrases may share a first word.
- For each phrase give one short sentence naming the evidence behind it (which pattern, which thumbnails, or which part of the owner's description)."""


def _competitor_tops(cid: str, limit: int = LEARN_IMAGES) -> list:
    """The reference channels' videos that most outperform their own channel's
    median, a few per channel first so one big channel does not crowd out the
    rest."""
    import research as rs
    data = rs.get_research(cid) or {}
    names = []
    per_channel = []
    for c in data.get("channels") or []:
        if c.get("is_own"):
            continue
        names.append(c.get("name", ""))
        vids = [v for v in c.get("videos") or [] if v.get("view_count") and v.get("thumbnail_url")]
        if len(vids) < 3:
            continue
        counts = sorted(v["view_count"] for v in vids)
        median = counts[len(counts) // 2] or 1
        ranked = sorted(vids, key=lambda v: v["view_count"], reverse=True)
        per_channel.append([{
            "channel": c.get("name", ""), "title": v.get("title", ""),
            "x_median": round(v["view_count"] / median, 1), "views": v["view_count"],
            "thumbnail_url": v["thumbnail_url"],
        } for v in ranked[:6]])
    picked, depth = [], 0
    while len(picked) < limit and any(depth < len(rows) for rows in per_channel):
        for rows in per_channel:
            if depth < len(rows) and len(picked) < limit:
                picked.append(rows[depth])
        depth += 1
    return sorted(picked, key=lambda v: -v["x_median"]), names


def learn(cid: str, log=print) -> dict:
    """Learn phrases for this channel from its onboarding answers and its
    competitors' best thumbnails, and add them to the list as suggestions.
    Returns {"added": [...], "style": str, "cost_usd": float, "read": int}."""
    from pydantic import BaseModel, Field

    class ReadText(BaseModel):
        thumbnail: int = Field(description="The thumbnail number from the input.")
        text: str = Field(description="The words printed on it, exactly; empty if none.")

    class Phrase(BaseModel):
        text: str = Field(description="1 to 3 words, at most 20 characters.")
        why: str = Field(description="One short sentence naming the evidence.")

    class Learned(BaseModel):
        thumbnails_read: list[ReadText]
        style: str = Field(description="One or two sentences on what the outperforming thumbnails share.")
        phrases: list[Phrase]

    chan = ch.get_channel(cid)
    if chan is None:
        raise RuntimeError("Channel not found.")
    seed_existing(cid)
    tops, competitor_names = _competitor_tops(cid)
    if not tops and (chan.get("ref_channels") or chan.get("channel_id")):
        # Reference channels are set but never fetched: fetch their stats once.
        try:
            import research as rs
            log("Thumbnail text: fetching reference-channel stats...")
            rs.refresh_research(cid, chan)
            tops, competitor_names = _competitor_tops(cid)
        except Exception as exc:
            log(f"Thumbnail text: reference channels unavailable ({exc}); learning from the channel description alone.")

    data = bank(cid)
    have     = [p["text"] for p in data["phrases"] if p.get("status") in ("approved", "suggested")]
    rejected = [p["text"] for p in data["phrases"] if p.get("status") == "rejected"]

    content, shown = [], []
    for v in tops:
        block = _fetch_image(v["thumbnail_url"])
        if block is None:
            continue
        shown.append(v)
        content.append({"type": "text", "text":
                        f"Thumbnail {len(shown)}: channel \"{v['channel']}\", title \"{v['title']}\", "
                        f"{v['x_median']}x that channel's median ({v['views']:,} views)."})
        content.append(block)
    content.append({"type": "text", "text":
                    f"Write {LEARN_TARGET} thumbnail phrases for this channel.\n\nCHANNEL (from the owner's setup):\n"
                    + json.dumps(_channel_brief(chan), ensure_ascii=False)
                    + "\n\nPHRASES THE CHANNEL ALREADY HAS (do not repeat):\n" + json.dumps(have, ensure_ascii=False)
                    + "\n\nREJECTED BY THE OWNER (never offer):\n" + json.dumps(rejected, ensure_ascii=False)
                    + "\n\nCOMPETITOR CHANNEL NAMES (never use):\n" + json.dumps(competitor_names, ensure_ascii=False)
                    + ("" if shown else "\n\nNo competitor thumbnails are available; work from the owner's description.")})

    log(f"Thumbnail text: learning from {len(shown)} competitor thumbnails and the channel setup...")
    learned, cost = _ask(LEARN_SYSTEM, content, Learned, "Thumbnail text", log)

    blocked = {_key(n) for n in competitor_names if n} | {_key(chan.get("channel_name", ""))}
    added = []

    def change(d):
        d["style"] = _norm(learned.style)[:400]
        d["learned_at"] = datetime.now().isoformat(timespec="seconds")
        d["spend_usd"] = round(float(d.get("spend_usd") or 0) + cost, 4)
        if not d.get("mode"):
            d["mode"] = default_mode(cid)
        for item in learned.phrases:
            text = _norm(item.text)
            if why_not(text) or _find(d, text) or _key(text) in blocked:
                continue
            if any(name and name in _key(text) for name in blocked if len(name) > 5):
                continue
            d["phrases"].append({"text": text, "status": "suggested", "source": "learned",
                                 "why": _norm(item.why)[:240],
                                 "added_at": d["learned_at"]})
            added.append(text)
    _update(cid, change)
    return {"added": added, "style": _norm(learned.style), "cost_usd": cost, "read": len(shown),
            "thumbnails_read": [{"text": _norm(r.text), **shown[r.thumbnail - 1]}
                                for r in learned.thumbnails_read if 1 <= r.thumbnail <= len(shown)]}


def is_learning(cid: str) -> bool:
    t = _learning.get(cid)
    return t is not None and t.is_alive()


def start_learning(cid: str) -> bool:
    """Run learn() in the background. False if a run is already going."""
    if is_learning(cid):
        return False

    def run():
        try:
            learn(cid, log=lambda m: None)
            _update(cid, lambda d: d.update(learning={"running": False, "error": None}))
        except Exception as exc:
            _update(cid, lambda d: d.update(learning={"running": False, "error": str(exc)}))

    _update(cid, lambda d: d.update(learning={"running": True, "error": None}))
    t = threading.Thread(target=run, daemon=True, name=f"thumb-text-{cid}")
    _learning[cid] = t
    t.start()
    return True


# ---------------------------------------------------------------------------
# Choosing the text for one video
# ---------------------------------------------------------------------------

PICK_SYSTEM = """You choose the few words printed on one YouTube thumbnail. You are shown the image the thumbnail is made from, the channel it belongs to, and the channel's approved phrase list.

Choose the phrase that suits THIS image best: its place, time of day, weather, mood and energy. A calm blue dusk and a bright skyline office should not get the same words. The phrase must also be true of the video, which is a long ambient or music video in the channel's style.

Return three choices, best first, so there is a spare if one cannot be used. Take them from the approved list. Only when new phrases are allowed, and only if nothing on the list suits the image well, you may offer a new phrase written in exactly the style of the list (same length, casing and tone): 1 to 3 words, at most 20 characters, no punctuation. Mark each choice as from the list or new, and give one short reason that names what in the image decided it."""


def _lru(cid: str, pool: list, skip_pid: str = "") -> str:
    order = ordered(cid, skip_pid)
    return next((t for t in order if t in pool), pool[0] if pool else "")


def pick(cid: str, image_path, skip_pid: str = "", log=print, avoid=()) -> dict:
    """The thumbnail text and position for one video. avoid: words already
    turned down for this video, never chosen again for it.
    Returns {"text", "position", "source": "writer"|"rotation", "new": bool,
             "why": str, "cost_usd": float}. Never raises: without a writer it
    rotates through the approved list."""
    from pydantic import BaseModel, Field

    class Choice(BaseModel):
        text: str
        from_list: bool = Field(description="True when taken from the approved list.")
        why: str = Field(description="One short reason naming what in the image decided it.")

    class Picked(BaseModel):
        choices: list[Choice]

    seed_existing(cid)
    data = bank(cid)
    chan = ch.get_channel(cid) or {}
    allow_new = mode(cid) == "list_plus"
    texts = [p["text"] for p in data["phrases"] if p.get("status") == "approved"]
    if not texts:
        # Nothing approved yet: better a phrase learned for this channel than
        # a placeholder. (A schedule cannot be turned on in this state.)
        texts = [p["text"] for p in data["phrases"] if p.get("status") == "suggested"]
        if texts:
            log("Thumbnail text: no phrases are approved yet, so a suggested one is used.")
    rejected = {_key(p["text"]) for p in data["phrases"] if p.get("status") == "rejected"}

    # Keep at least a third of the list in play so a short list still rotates.
    window = min(RECENT, max(0, len(texts) - max(1, len(texts) // 3)))
    recent_keys = {_key(t) for t in recent(cid, n=window, skip_pid=skip_pid)}
    avoid_keys = {_key(t) for t in avoid}
    texts = [t for t in texts if _key(t) not in avoid_keys] or texts
    pool = [t for t in texts if _key(t) not in recent_keys] or texts
    recent_keys |= avoid_keys
    titles = _in_recent_titles(cid, skip_pid)
    pool = [t for t in pool if not _titled_already(t, titles)] or pool   # a short list still rotates

    def done(text, source, new=False, why="", cost=0.0):
        return {"text": text, "position": best_position(image_path, text), "source": source,
                "new": new, "why": why, "cost_usd": cost}

    if not pool and not allow_new:
        name = _norm(chan.get("channel_name", ""))
        log("Thumbnail text: this channel has no approved phrases yet.")
        return done(name if name and not why_not(name) else "Deep Focus", "rotation")

    cost = 0.0
    try:
        block = _image_block(Path(image_path).read_bytes(), width=1024)
        if block is None:
            raise RuntimeError("the image could not be read")
        content = [block, {"type": "text", "text":
                   "CHANNEL:\n" + json.dumps(_channel_brief(chan), ensure_ascii=False)
                   + "\n\nAPPROVED LIST (choose from these):\n" + json.dumps(pool, ensure_ascii=False)
                   + "\n\nUSED ON RECENT VIDEOS (do not use):\n" + json.dumps(sorted(recent_keys), ensure_ascii=False)
                   + f"\n\nNEW PHRASES ALLOWED: {'yes' if allow_new else 'no'}"
                   + ("\nSTYLE THAT WORKS IN THIS NICHE: " + data["style"] if data.get("style") else "")}]
        picked, cost = _ask(PICK_SYSTEM, content, Picked, "Thumbnail text", log)
        by_key = {_key(t): t for t in pool}
        for c in picked.choices:
            text = _norm(c.text)
            k = _key(text)
            if k in by_key:
                log(f"Thumbnail text: \"{by_key[k]}\". {_norm(c.why)}")
                return done(by_key[k], "writer", why=_norm(c.why), cost=cost)
            is_new = (allow_new and k not in rejected and k not in recent_keys
                      and not _titled_already(text, titles) and not _find(data, text) and not why_not(text))
            if is_new:
                set_phrase(cid, text, "approved", source="picked", why=_norm(c.why)[:240])
                log(f"Thumbnail text: \"{text}\" (new, added to this channel's list). {_norm(c.why)}")
                return done(text, "writer", new=True, why=_norm(c.why), cost=cost)
        log("Thumbnail text: none of the writer's choices could be used; taking the next phrase in rotation.")
    except Exception as exc:
        log(f"Thumbnail text: the writer was not available ({exc}); taking the next phrase in rotation.")

    fallback = _lru(cid, pool, skip_pid)
    return done(fallback or "Deep Focus", "rotation", cost=cost)
