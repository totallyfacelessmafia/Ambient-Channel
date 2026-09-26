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
    return {
        "channel": {
            "name":        channel.get("channel_name", ""),
            "niche":       channel.get("niche", ""),
            "music_style": channel.get("music_style", ""),
            "vibe_tags":   channel.get("vibe_tags", []),
        },
        "this_video": {
            "scene_name":   project.get("title") or "",
            "image_prompt": (project.get("prompt") or "")[:300],
            "length_minutes": int((project.get("song_config") or {}).get("duration_minutes")
                                  or (project.get("generation") or {}).get("duration_minutes") or 60),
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
