"""
seo_research.py — Evidence pack for research-driven SEO.

The SEO writer (seo_generator) must not invent titles from templates. It
writes from evidence about what is actually working on YouTube for this
channel's niche, which this module gathers and packages:

  1. Own channel      best and most recent titles, with views.
  2. Reference channels
                      top-performing titles, how far above each channel's
                      median they sit, durations, public tags.
  3. YouTube search   for the phrases top performers share, the videos that
                      rank right now (last 12 months): views, durations, tags.
  4. Patterns         recurring phrases, separators, format signals and tag
                      frequency, weighted toward top performers.

Everything lives in research_cache.json per channel (the same cache the
Research page uses) and is refreshed when older than REFRESH_HOURS, so a
generation only spends YouTube quota every few days.
"""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import research as rs

REFRESH_HOURS   = 72      # channel stats and search results both refresh at this age
SEARCH_QUERIES  = 5       # search.list costs 100 quota units per query
SEARCH_RESULTS  = 20

# Words that mark a phrase as a viewer search intent rather than filler.
_INTENT = {
    "music", "focus", "study", "work", "sleep", "chill", "ambient", "relax",
    "relaxing", "concentration", "productivity", "coding", "reading", "lofi",
    "meditation", "calm", "deep", "flow", "beats", "playlist", "mix",
}
_STOP_EDGE = {"the", "a", "an", "and", "of", "to", "in", "with", "your", "you", "for", "&",
              "like", "vs", "on", "at", "by", "from", "into", "as", "or", "is", "my", "our"}
# A search query needs a topic word; "music mix" or "music playlist" alone is too generic.
_TOPIC = _INTENT - {"music", "beats", "playlist", "mix"}


def _log_default(msg: str) -> None:
    print(msg)


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------

def _hours_since(iso: str) -> float:
    try:
        return (datetime.now() - datetime.fromisoformat(iso)).total_seconds() / 3600
    except Exception:
        return 9999.0


def ensure_fresh(cid: str, channel: dict, log=_log_default) -> dict:
    """
    Return this channel's research, refreshing the parts that are stale.
    Never raises on API trouble: logs it and returns whatever is cached.
    """
    research = rs.get_research(cid) or {}

    if _hours_since(research.get("fetched_at", "")) > REFRESH_HOURS:
        try:
            log("Research: refreshing reference-channel stats from YouTube…")
            research = rs.refresh_research(cid, channel)
        except Exception as e:
            log(f"Research: channel refresh failed ({e}); using cached data.")

    queries = seed_queries(channel, research)
    search  = research.get("search") or {}
    stale   = (_hours_since(search.get("fetched_at", "")) > REFRESH_HOURS
               or sorted(search.get("queries", {})) != sorted(queries))
    if queries and stale:
        try:
            log(f"Research: checking what ranks now for {len(queries)} searches…")
            research = refresh_search(cid, queries)
        except Exception as e:
            log(f"Research: search refresh failed ({e}); using cached results.")

    return research


def refresh_search(cid: str, queries: list) -> dict:
    """Run the seed searches and store them under research[cid]['search']."""
    import youtube_api as yt
    results = {}
    for q in queries:
        results[q] = yt.search_videos(q, n=SEARCH_RESULTS)
    cache = rs._load_cache()
    entry = cache.setdefault(cid, {})
    entry["search"] = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "queries":    results,
    }
    rs._save_cache(cache)
    return entry


# ---------------------------------------------------------------------------
# Seed queries: what viewers type to find the videos that perform
# ---------------------------------------------------------------------------

def _tokens(title: str) -> list:
    main = re.split(r"\s*[\|•·–—]\s*", title)[0]          # drop the suffix after a separator
    return [w for w in re.findall(r"[a-z&]+", main.lower()) if w != "&"]


def _phrases(tokens: list, sizes=(2, 3)) -> list:
    out = []
    for n in sizes:
        for i in range(len(tokens) - n + 1):
            ph = tokens[i:i + n]
            if ph[0] in _STOP_EDGE or ph[-1] in _STOP_EDGE:
                continue
            if not any(w in _INTENT for w in ph):
                continue
            out.append(" ".join(ph))
    return out


def _weighted_videos(research: dict, include_own: bool = False) -> list:
    """Every cached video with weight = views / its channel's median."""
    out = []
    for ch in research.get("channels", []):
        if ch.get("is_own") and not include_own:
            continue
        med = max(ch.get("median_views") or 0, 1)
        for v in ch.get("videos", []):
            out.append({**v, "channel_name": ch.get("name", ""),
                        "x_median": round(v.get("view_count", 0) / med, 2)})
    return out


def seed_queries(channel: dict, research: dict) -> list:
    """
    Up to SEARCH_QUERIES phrases, scored by how much above-median traffic the
    titles carrying them earned across the reference channels.
    """
    score: Counter = Counter()
    for v in _weighted_videos(research):
        if v["x_median"] < 1.0:
            continue
        for ph in set(_phrases(_tokens(v.get("title", "")))):
            score[ph] += v["x_median"]

    picked: list = []
    for ph, _ in score.most_common(60):
        if not any(w in _TOPIC for w in ph.split()):
            continue
        # skip near-duplicates of something already picked
        if any(ph in p or p in ph for p in picked):
            continue
        picked.append(ph)
        if len(picked) >= SEARCH_QUERIES:
            break

    if len(picked) < 2:
        # No usable reference research yet: fall back to the channel's own words.
        style = (channel.get("music_style") or "ambient").split(",")[0].strip()
        picked = [f"{style} music for work", f"{style} focus music"]
    return picked


# ---------------------------------------------------------------------------
# Evidence pack
# ---------------------------------------------------------------------------

def _date(iso: str) -> str:
    return (iso or "")[:10]


def _minutes(v: dict) -> int:
    return round((v.get("duration_sec") or 0) / 60)


def title_leads(channel: dict) -> list:
    """The channel's lead phrases: one, or several separated by semicolons."""
    raw = str(channel.get("title_lead") or "")
    return [" ".join(p.split()) for p in raw.split(";") if p.strip()]


def lead_repeats(lead: str, scene: str) -> bool:
    """True when the lead already holds the thumbnail words, so the title
    would say them twice ("Deep Focus Music | Deep Focus | ...")."""
    words = lambda s: " " + " ".join(re.findall(r"[a-z0-9']+", s.lower())) + " "
    return bool(scene.strip()) and words(scene) in words(lead)


def pick_lead(leads: list, recent_titles: list, scene: str = "") -> str:
    """The lead for the next title: one the recent titles (newest first) have
    not opened with, else the one used longest ago, so back-to-back videos
    never open the same way. Ties go to the order the owner listed them.
    A lead that holds this video's thumbnail words is skipped while another
    lead is left."""
    leads = [l for l in leads if not lead_repeats(l, scene)] or leads
    if len(leads) <= 1:
        return leads[0] if leads else ""
    by_length = sorted(leads, key=len, reverse=True)      # "Focus Music for X" before "Focus Music"
    last_use = {lead: len(recent_titles) for lead in leads}
    for i in reversed(range(len(recent_titles))):
        t = (recent_titles[i] or "").lower()
        match = next((l for l in by_length if t.startswith(l.lower())), None)
        if match:
            last_use[match] = i
    return max(leads, key=lambda l: last_use[l])


def _recent_titles(cid: str, skip_pid: str = "") -> list:
    """This channel's video titles, newest first, not counting skip_pid nor
    anything that comes out after it (a video can be remade out of order)."""
    import state
    mine = (state.get_project(skip_pid) or {}).get("scheduled_date") or "" if skip_pid else ""
    rows = []
    for p in state.projects_for_channel(cid):
        if p.get("id") == skip_pid or (mine and (p.get("scheduled_date") or "") > mine):
            continue
        title = ((p.get("seo") or {}).get("title") or "").strip()
        if title:
            rows.append((p.get("scheduled_date") or p.get("created_at") or "", title))
    return [t for _, t in sorted(rows, reverse=True)]


def title_rules(channel: dict, project: dict | None = None) -> dict:
    """The channel's standing title rules, as the writer and the assembler
    both read them: a lead phrase every title opens with, whether a calendar
    year is banned, and an optional pattern of segments. With several leads,
    this video's lead is the one the channel's recent titles used longest ago."""
    leads = title_leads(channel)
    lead = leads[0] if leads else ""
    if len(leads) > 1:
        cid = channel.get("id") or (project or {}).get("channel_id") or ""
        lead = pick_lead(leads, _recent_titles(cid, (project or {}).get("id", "")),
                         (project or {}).get("title") or "")
    return {
        "lead":    lead,
        "no_year": bool(channel.get("title_no_year")),
        "pattern": " ".join(str(channel.get("title_pattern") or "").split()),
    }


def _video_minutes(project: dict) -> int:
    """How long this video runs: measured from the tracks Step 3 rendered,
    else the length setting, else the track count at the standard length."""
    sc  = project.get("song_config") or {}
    cid = project.get("channel_id") or ""
    cf  = float(sc.get("crossfade_sec") or 2.0)
    songs = [p for p in (sc.get("songs") or []) if Path(p).exists()]
    if songs and cid:
        try:
            import music_library as ml
            durs  = ml.durations(cid, songs)
            total = ml.playlist_seconds((durs[Path(p).name] for p in songs), cf)
            if total > 0:
                return max(1, round(total / 60))
        except Exception:
            pass
    for key in ("target_minutes", "duration_minutes"):
        if int(sc.get(key) or 0) > 0:
            return int(sc[key])
    n = int(sc.get("count") or 0)
    if n:
        return max(1, round((n * 190 - (n - 1) * cf) / 60))
    return int((project.get("generation") or {}).get("duration_minutes") or 60)


def _length_label(minutes: int) -> str:
    """How a title should state the length: whole hours when within eight
    minutes of one, a half hour when within five, otherwise minutes."""
    hours = round(minutes / 60)
    if hours >= 1 and abs(minutes - hours * 60) <= 8:
        return "1 Hour" if hours == 1 else f"{hours} Hours"
    halves = round(minutes / 30)
    if halves >= 3 and halves % 2 == 1 and abs(minutes - halves * 30) <= 5:
        return f"{halves / 2:g} Hours"
    return f"{minutes} Minutes"


def _title_row(v: dict, with_channel: bool = False) -> dict:
    row = {
        "title":     v.get("title", ""),
        "views":     v.get("view_count", 0),
        "published": _date(v.get("published_at", "")),
    }
    if "x_median" in v:
        row["x_median"] = v["x_median"]
    if _minutes(v):
        row["minutes"] = _minutes(v)
    if v.get("tags"):
        row["tags"] = v["tags"][:10]
    if with_channel:
        row["channel"] = v.get("channel_name") or v.get("channel_title", "")
    return row


def _patterns(videos: list) -> dict:
    """Recurring phrases, separators, format signals and tags among top performers."""
    top = sorted(videos, key=lambda v: v.get("x_median", v.get("view_count", 0)), reverse=True)
    top = top[: max(10, len(top) // 3)]
    phrase_score: Counter = Counter()
    seps: Counter = Counter()
    fmt: Counter = Counter()
    tags: Counter = Counter()
    lengths = []
    for v in top:
        t = v.get("title", "")
        w = v.get("x_median", 1.0)
        for ph in set(_phrases(_tokens(t))):
            phrase_score[ph] += w
        for s in (" | ", " — ", " - ", " • ", ": ", " ~ "):
            if s in t:
                seps[s.strip() or s] += 1
        low = t.lower()
        if re.search(r"\b\d+\s*(hour|hr|h)\b", low):   fmt["duration in title"] += 1
        if re.search(r"\b20\d\d\b", low):              fmt["year in title"] += 1
        if "[" in t or "(" in t:                        fmt["bracketed suffix"] += 1
        if re.search(r"[\U0001F300-\U0001FAFF]", t):    fmt["emoji"] += 1
        if "no ads" in low or "no ad" in low:           fmt["'no ads'"] += 1
        lengths.append(len(t))
        for tag in v.get("tags") or []:
            tags[tag.lower()] += 1
    n = max(len(top), 1)
    return {
        "sample_size":       len(top),
        "top_phrases":       [p for p, _ in phrase_score.most_common(20)],
        "separators":        dict(seps.most_common(4)),
        "format_signals":    {k: f"{round(100 * c / n)}%" for k, c in fmt.most_common()},
        "title_length_chars": {"median": sorted(lengths)[len(lengths) // 2] if lengths else 0,
                               "max": max(lengths) if lengths else 0},
        "common_tags":       [t for t, c in tags.most_common(30) if c >= 2],
    }


def _own_seo_titles(cid: str) -> list:
    """Titles this app has already published or drafted for the channel."""
    import state
    out = []
    for p in state.projects_for_channel(cid):
        t = (p.get("seo") or {}).get("title")
        if t:
            out.append(t)
    return out


def build_evidence(cid: str, channel: dict, project: dict, research: dict) -> dict:
    own = next((c for c in research.get("channels", []) if c.get("is_own")), {})
    own_videos = sorted(own.get("videos", []), key=lambda v: -v.get("view_count", 0))
    own_recent = sorted(own.get("videos", []), key=lambda v: v.get("published_at", ""), reverse=True)

    competitors = []
    for ch in research.get("channels", []):
        if ch.get("is_own") or not ch.get("videos"):
            continue
        med = max(ch.get("median_views") or 0, 1)
        vids = [{**v, "x_median": round(v.get("view_count", 0) / med, 2)} for v in ch["videos"]]
        vids.sort(key=lambda v: -v["x_median"])
        competitors.append({
            "channel":      ch.get("name", ""),
            "median_views": ch.get("median_views", 0),
            "top":          [_title_row(v) for v in vids[:8]],
        })

    search_out = {}
    seen = set(v.get("video_id") for v in own.get("videos", []))
    own_yt = channel.get("channel_id", "")
    for q, vids in (research.get("search") or {}).get("queries", {}).items():
        rows = []
        for v in vids:                      # YouTube's relevance order = what ranks now
            if v.get("video_id") in seen or v.get("channel_id") == own_yt:
                continue
            seen.add(v.get("video_id"))
            rows.append(_title_row(v, with_channel=True))
            if len(rows) >= 8:
                break
        search_out[q] = rows

    all_comp = _weighted_videos(research)
    search_vids = [v for vids in (research.get("search") or {}).get("queries", {}).values() for v in vids]

    songs = (project.get("song_config") or {}).get("songs") or []
    minutes = _video_minutes(project)
    return {
        "channel": {
            "name":        channel.get("channel_name", ""),
            "niche":       channel.get("niche", ""),
            "music_style": channel.get("music_style", ""),
            "vibe_tags":   channel.get("vibe_tags", []),
            "title_rules": title_rules(channel, project),
        },
        "this_video": {
            "scene_name":   project.get("title") or "",
            "series":       project.get("series") or (project.get("plan") or {}).get("series") or "",
            "fixed_title":  " ".join(str((project.get("plan") or {}).get("title") or "").split()),
            "image_prompt": (project.get("prompt") or "")[:300],
            "image_shows":  (project.get("loop_motion") or {}).get("scene", ""),
            "length_minutes": minutes,
            "length_label":   _length_label(minutes),
            "track_count":  len(songs),
        },
        "own_channel": {
            "median_views": own.get("median_views", 0),
            "best":         [_title_row(v) for v in own_videos[:8]],
            "recent":       [v.get("title", "") for v in own_recent[:8]],
        },
        "reference_channels": competitors,
        "outliers_across_channels": [
            _title_row(v, with_channel=True) for v in research.get("all_outliers", [])[:8]
        ],
        "ranking_now_for_searches": search_out,
        "patterns_among_top_performers": _patterns(all_comp + search_vids),
        "titles_already_used_by_this_channel": sorted(set(
            [v.get("title", "") for v in own.get("videos", [])] + _own_seo_titles(cid)
        )),
        "research_fetched_at": research.get("fetched_at", ""),
        "search_fetched_at":   (research.get("search") or {}).get("fetched_at", ""),
    }


def evidence_counts(evidence: dict) -> dict:
    """Small summary stored with the SEO so the UI can say what it was based on."""
    comp = sum(len(c["top"]) for c in evidence.get("reference_channels", []))
    srch = sum(len(v) for v in evidence.get("ranking_now_for_searches", {}).values())
    return {
        "competitor_titles":   comp,
        "search_results":      srch,
        "research_fetched_at": evidence.get("research_fetched_at", ""),
        "search_fetched_at":   evidence.get("search_fetched_at", ""),
    }
