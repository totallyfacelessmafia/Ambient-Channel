"""
seo_generator.py — Research-driven YouTube SEO (title, description, tags).

Nothing here is a fill-in-the-blank template. For each video:

  1. seo_research assembles an evidence pack: what is performing on the
     channel, on the operator's reference channels, and in YouTube search
     right now for the phrases those top performers share, plus the pattern
     summary of the winners and what this specific video is.
  2. Claude writes the title, two alternatives, the description body, the
     hashtags and the tags from that evidence, under YouTube's limits and
     strict honesty rules (no medical claims, no audio-science claims the
     music does not have), and explains in one line which evidence decided
     the title.
  3. This module appends the parts that must be exact: real chapter
     timestamps from the rendered playlist, the AI disclosure YouTube
     requires, and the hashtags.

Requires ANTHROPIC_API_KEY (or another credential the Anthropic SDK resolves).
There is deliberately no template fallback: if the writer cannot run, Step 4
reports the error instead of shipping a generic title.
"""

import json
import os
import re
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

DASHBOARD_DIR = Path(__file__).parent
ROOT          = DASHBOARD_DIR.parent

SEO_MODEL = os.environ.get("SEO_MODEL", "claude-opus-5")

YT_TITLE_MAX     = 100    # YouTube hard limit
YT_TAGS_MAX_CHARS = 480   # YouTube counts ~500 incl. separators; keep margin
TAG_MAX_CHARS    = 30
TAG_MAX_COUNT    = 25

# USD per 1M tokens (input, output), used only for the cost line in the log/ledger.
_PRICES = {
    "claude-opus-5":    (5.00, 25.00),
    "claude-sonnet-5":  (2.00, 10.00),
    "claude-haiku-4-5": (1.00, 5.00),
}


# ---------------------------------------------------------------------------
# Output contract for the writer
# ---------------------------------------------------------------------------

class SeoDraft(BaseModel):
    title: str = Field(description="Final YouTube title, at most 100 characters.")
    alt_titles: list[str] = Field(description="Exactly two alternative titles taking a different angle.")
    description_body: str = Field(description="200-320 word description body. No chapters, hashtags, links or disclosure.")
    hashtags: list[str] = Field(description="Exactly three hashtags, each starting with '#'.")
    tags: list[str] = Field(description="15-25 lowercase tags without '#'.")
    rationale: str = Field(description="One or two plain-language sentences naming the evidence that decided the title.")


SYSTEM_PROMPT = """You are the YouTube SEO strategist for an ambient / focus-music channel. You write the title, description and tags for one new long-form video, and you write them from evidence, never from a template.

You receive a JSON evidence pack:
- channel: who this channel is (niche, music style, vibe) and its standing title_rules: lead (a phrase every title must open with, word for word), no_year (never put a calendar year in the title) and pattern (the shape of the title, for example "{lead} | {scene} | {description} ({length})", where {scene} is this_video.scene_name, the words shown on the thumbnail, {description} is three to six words naming the setting, and {length} is this_video.length_label). When title_rules are set they override the patterns you see in the evidence: follow them for the title and for both alternatives, and keep everything else (search phrase, promise, honesty) inside that shape.
- this_video: the scene name, the series it belongs to (may be empty), the image prompt the visuals were generated from, image_shows (when set, what the finished picture really shows; it is the truth, and weather, time of day or features in image_prompt that it does not mention are not in the video), the length in minutes, the exact wording for that length when a title states it (length_label, for example "2 Hours"), the track count, and fixed_title: when it is set, the owner has already decided the title. Return fixed_title unchanged as the title and write the alternatives, description, hashtags and tags to match it.
- own_channel: the channel's best and most recent titles with views.
- reference_channels: competitor channels chosen by the operator. Each has its median views and its top titles with x_median (views divided by that channel's median, so 3.0 is a breakout for that channel), duration in minutes and public tags.
- outliers_across_channels: the biggest breakouts among them.
- ranking_now_for_searches: for the phrases top performers share, the videos ranking on YouTube over the last 12 months, in YouTube's own ranking order.
- patterns_among_top_performers: recurring phrases, separators, format signals (share of top titles that carry a duration, a year, brackets, emoji), typical title length, common tags.
- titles_already_used_by_this_channel: do not reuse or near-duplicate these.

How to work:
1. Read the evidence for what the best-performing titles in this niche have in common right now: the search phrases they lead with, how they are structured, the promise they make, the format signals they carry. Weight x_median and current search rankings over raw view counts, and recent over old.
2. Choose the primary search phrase for this video from that evidence and the channel's identity, then write a title that leads with it. Everything in the title must be true of this video: an ambient focus-music mix of the stated length with the stated visuals.
3. Write the description and the tags from the same evidence.

Hard rules (YouTube limits and honesty):
- title: at most 100 characters. The primary search phrase and the core promise sit inside the first 55 characters (mobile truncation). At most one emoji. No ALL-CAPS words. No clickbait. Do not copy a competitor title; say it in this channel's voice. When the title states the length, use this_video.length_label word for word; never state a length the video does not have.
- Never claim anything about medical or psychological conditions or diagnoses (ADHD, anxiety, depression, autism, insomnia treatment and the like) unless channel.niche explicitly names that audience. Never claim audio technology that channel.music_style does not state (binaural beats, 40 Hz, alpha or theta waves, isochronic tones, 432 Hz, solfeggio).
- alt_titles: exactly two alternatives with a different angle each, same rules.
- description_body: 200 to 320 words, second person. The first sentence carries the primary search phrase naturally, inside the first 125 characters, because they become the search snippet. The second sentence asks the viewer to subscribe so they do not miss the next mix in this series. Say what the listener will hear, based on channel.music_style, and what it is for, using the use cases the evidence shows viewers search for. End with a short call to action (subscribe, save to a playlist). Do not include chapters, timestamps, hashtags, links or an AI disclosure; the app appends those.
- hashtags: exactly three, each starting with '#', drawn from the evidence phrases.
- tags: 15 to 25 tags, lowercase, no '#', each at most 30 characters, total under 480 characters. Mix broad niche phrases, the exact search phrases from the evidence, competitor tags that fit this video, and the channel name. No duplicates.
- rationale: one or two sentences for the channel owner, naming the specific evidence (phrases, patterns, breakouts) that decided the title.
"""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def generate_seo(project: dict, profile: dict, log=print) -> dict:
    """
    Research-driven SEO for one project. `profile` is the channel dict.
    Returns {title, description, tags, alt_titles, rationale, source, model,
             cost_usd, evidence}. Raises RuntimeError when the writer cannot run.
    """
    import seo_research as sr

    cid = project.get("channel_id", "")
    research = sr.ensure_fresh(cid, profile, log) if cid else {}
    evidence = sr.build_evidence(cid, profile, project, research)
    counts   = sr.evidence_counts(evidence)
    log(f"Research: {counts['competitor_titles']} reference-channel titles, "
        f"{counts['search_results']} current search results, "
        f"{len(evidence['titles_already_used_by_this_channel'])} titles to avoid.")
    if not counts["competitor_titles"] and not counts["search_results"]:
        log("Research: no reference data yet (add reference channels in Research). "
            "Writing from the channel profile alone.")

    draft, usage = write_with_claude(evidence, log)
    result = assemble(draft, project, profile)
    result.update({
        "source":   f"claude:{SEO_MODEL}",
        "model":    SEO_MODEL,
        "cost_usd": usage.get("cost_usd", 0.0),
        "evidence": counts,
    })
    return result


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------

def write_with_claude(evidence: dict, log=print) -> tuple:
    """Ask Claude for a SeoDraft from the evidence pack. Returns (draft, usage)."""
    import anthropic

    try:
        client = anthropic.Anthropic()
    except anthropic.AnthropicError as e:
        raise RuntimeError(
            "SEO writer needs a Claude API key: set ANTHROPIC_API_KEY in .env.local "
            f"(research is gathered and cached). {e}"
        ) from e

    user_text = (
        "Write the YouTube title, alternatives, description body, hashtags and tags "
        "for the video in `this_video`, for the channel in `channel`, from the evidence "
        "below.\n\nEVIDENCE (JSON):\n"
        + json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
    )
    try:
        response = client.messages.parse(
            model=SEO_MODEL,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            system=[{"type": "text", "text": SYSTEM_PROMPT,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_text}],
            output_format=SeoDraft,
        )
    except anthropic.AuthenticationError as e:
        raise RuntimeError(
            "SEO writer: Claude rejected the API key. Check ANTHROPIC_API_KEY in .env.local."
        ) from e
    except anthropic.RateLimitError as e:
        raise RuntimeError("SEO writer: Claude rate limit hit. Try again in a minute.") from e
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"SEO writer: Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise RuntimeError(f"SEO writer: could not reach the Claude API ({e}).") from e
    except (TypeError, anthropic.AnthropicError) as e:
        # The SDK resolves credentials lazily and raises a plain TypeError when none exist.
        if "authentication" in str(e).lower() or "api_key" in str(e).lower():
            raise RuntimeError(
                "SEO writer needs a Claude API key: add ANTHROPIC_API_KEY to .env.local and "
                "restart. The research is gathered and cached; nothing else is missing."
            ) from e
        raise

    if response.stop_reason == "refusal":
        raise RuntimeError("SEO writer: Claude declined this request; edit the scene name or prompt and retry.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("SEO writer: response was cut off; retry.")
    draft = response.parsed_output
    if draft is None:
        raise RuntimeError("SEO writer: Claude returned no structured output; retry.")
    # Strip stray quotes/braces that occasionally leak into the last string field.
    draft.title      = _tidy(draft.title)
    draft.alt_titles = [_tidy(t) for t in draft.alt_titles]
    draft.rationale  = _tidy(draft.rationale)

    u = response.usage
    inp = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) \
        + (getattr(u, "cache_creation_input_tokens", 0) or 0)
    out = u.output_tokens or 0
    pin, pout = _PRICES.get(SEO_MODEL, (5.00, 25.00))
    cost = round((u.input_tokens or 0) * pin / 1e6 + out * pout / 1e6, 4)
    log(f"SEO writer ({SEO_MODEL}): {inp:,} tokens in, {out:,} out (~${cost:.2f}).")
    log(f"Why this title: {draft.rationale}")
    return draft, {"input_tokens": inp, "output_tokens": out, "cost_usd": cost}


# ---------------------------------------------------------------------------
# TikTok captions: one call for a whole playlist of single-song posts
# ---------------------------------------------------------------------------

class TikTokCaption(BaseModel):
    n: int = Field(description="The post number from the input list.")
    caption: str = Field(description="Caption text without hashtags, 60-280 characters.")
    hashtags: list[str] = Field(description="One to three specific hashtags, each starting with '#'.")


class TikTokCaptionSet(BaseModel):
    captions: list[TikTokCaption]
    rationale: str = Field(description="One or two sentences on the evidence behind the caption approach.")


TIKTOK_SYSTEM_PROMPT = """You write TikTok captions for an ambient / focus-music channel that posts one song per video: a full track (about 3 minutes) over a slow, looping scene from the channel's own visuals. Captions are written from evidence about what performs in this niche, never from a template.

You receive the same JSON evidence pack the channel's YouTube SEO is written from (own channel, reference channels, what ranks in search now, patterns among top performers, the channel's identity and music style) plus a list of posts: post number, track name and the exact length of that post. If you mention a length, use that post's exact length; never assume three minutes.

What a good caption does here (2026 TikTok behavior):
- The first 100 characters decide everything: TikTok truncates there, and the algorithm indexes them. Lead with a search phrase viewers actually use (from the evidence) or a concrete hook, then the use case (deep work, study, coding, late-night focus).
- Second person, calm, no hype, no emoji walls (at most one emoji). Mention the track name naturally so the sound is findable.
- Say once, in plain words and without a URL, that the full 1-hour session is on the channel's YouTube (use the channel name). Links are not clickable in captions, so never paste one.
- One to three specific hashtags. Never #fyp, #viral or anything unrelated.
- Vary the openings across the set: no two captions may start with the same three words, and the set should rotate through different use cases and hooks so a viewer who sees several never feels a pattern.
- Honesty: never claim medical or psychological effects (ADHD, anxiety and the like) unless channel.niche names that audience; never claim audio technology the music_style does not state (binaural beats, 40 Hz, alpha waves). The AI-content label is set by the app, do not mention AI.
- caption is 60 to 280 characters and contains no hashtags; hashtags go in their own field.
"""


def write_tiktok_captions(evidence: dict, cuts: list, existing_captions: list | None = None,
                          log=print) -> tuple:
    """Captions for the given cuts in one call. `existing_captions` are the
    channel's posts already written, so new openings and hooks differ from
    them. Returns (TikTokCaptionSet, usage)."""
    import anthropic

    def _len(c):
        s = int(c.get("duration_sec") or 0)
        return f"{s // 60}:{s % 60:02d}" if s else "unknown"
    posts = [{"n": c["n"], "track": c["track"], "length": _len(c)} for c in cuts]
    user_text = (
        "Write one caption per post for the posts below, for the channel in `channel`, "
        "from the evidence.\n\nPOSTS (JSON):\n" + json.dumps(posts, ensure_ascii=False)
    )
    if existing_captions:
        user_text += ("\n\nCAPTIONS ALREADY POSTED ON THIS CHANNEL (do not reuse their openings or hooks):\n"
                      + json.dumps(existing_captions, ensure_ascii=False))
    user_text += "\n\nEVIDENCE (JSON):\n" + json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
    try:
        client = anthropic.Anthropic()
        response = client.messages.parse(
            model=SEO_MODEL,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            system=[{"type": "text", "text": TIKTOK_SYSTEM_PROMPT,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_text}],
            output_format=TikTokCaptionSet,
        )
    except anthropic.AuthenticationError as e:
        raise RuntimeError("TikTok captions: Claude rejected the API key. Check ANTHROPIC_API_KEY.") from e
    except anthropic.RateLimitError as e:
        raise RuntimeError("TikTok captions: Claude rate limit hit. Try again in a minute.") from e
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"TikTok captions: Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise RuntimeError(f"TikTok captions: could not reach the Claude API ({e}).") from e
    except (TypeError, anthropic.AnthropicError) as e:
        if "authentication" in str(e).lower() or "api_key" in str(e).lower():
            raise RuntimeError("TikTok captions need a Claude API key: add ANTHROPIC_API_KEY to .env.local.") from e
        raise
    if response.stop_reason == "refusal":
        raise RuntimeError("TikTok captions: Claude declined this request.")
    result = response.parsed_output
    if result is None:
        raise RuntimeError("TikTok captions: no structured output; retry.")
    for c in result.captions:
        c.caption  = _tidy(c.caption)
        c.hashtags = _clean_hashtags(c.hashtags)[:3]
    result.rationale = _tidy(result.rationale)

    u = response.usage
    out = u.output_tokens or 0
    pin, pout = _PRICES.get(SEO_MODEL, (5.00, 25.00))
    cost = round((u.input_tokens or 0) * pin / 1e6 + out * pout / 1e6, 4)
    log(f"TikTok captions ({SEO_MODEL}): {len(result.captions)} captions, "
        f"{(u.input_tokens or 0):,} tokens in, {out:,} out (~${cost:.2f}).")
    return result, {"cost_usd": cost}


# ---------------------------------------------------------------------------
# Assembly: enforce limits, append the exact parts
# ---------------------------------------------------------------------------

def _tidy(s: str) -> str:
    """Collapse whitespace and drop JSON punctuation left at either end of a string."""
    s = " ".join((s or "").split())
    return s.strip(" \t\"'{}").rstrip(" \"}").strip()


def _fit_title(t: str) -> str:
    t = " ".join((t or "").split())
    if len(t) <= YT_TITLE_MAX:
        return t
    cut = t[:YT_TITLE_MAX - 1]
    return cut[:cut.rfind(" ")].rstrip(" ,;:-|") if " " in cut else cut


def _clean_tags(tags: list) -> list:
    out, seen, total = [], set(), 0
    for raw in tags or []:
        t = re.sub(r"\s+", " ", str(raw).replace("#", "")).strip().lower()
        if not t or t in seen or len(t) > TAG_MAX_CHARS:
            continue
        if total + len(t) + 1 > YT_TAGS_MAX_CHARS or len(out) >= TAG_MAX_COUNT:
            break
        out.append(t); seen.add(t); total += len(t) + 1
    return out


def _clean_hashtags(tags: list) -> list:
    out = []
    for raw in tags or []:
        t = re.sub(r"[^A-Za-z0-9]", "", str(raw))
        if t and ("#" + t) not in out:
            out.append("#" + t)
    return out[:3]


_YEAR = re.compile(r"\s*[\(\[]?\b(?:19|20)\d\d\b[\)\]]?")
_LENGTH = re.compile(r"\s*\(?\b\d+(?:\.\d+)?\s*(?:hours?|hrs?|minutes?|mins?)\b\)?", re.I)
_SEPS = " \t|~•·:;,-\u2013\u2014"


def _apply_title_rules(title: str, rules: dict, length_label: str = "") -> str:
    """Hold a title to the channel's standing rules after the writer is done:
    no calendar year when the channel bans it, the lead phrase first, and
    the length stated with the exact label. The writer is told the same
    rules; this is the backstop, so a slip never reaches YouTube."""
    t = " ".join((title or "").split())
    if not t:
        return t
    if rules.get("no_year"):
        t = _YEAR.sub("", t)
    if length_label:
        # A stated length must be the real one. Only the pattern adds one
        # that the writer left out; other channels may title without it.
        want = f"({length_label})"
        if want.lower() not in t.lower():
            if _LENGTH.search(t):
                t = _LENGTH.sub(f" {want}", t, count=1)
            elif "{length}" in (rules.get("pattern") or ""):
                t = f"{t} {want}"
    t = re.sub(r"\s+", " ", t).strip(_SEPS)
    t = re.sub(r"(?:\s*[|~•·]\s*){2,}", lambda m: f" {m.group(0).strip()[0]} ", t)   # a separator doubled by a removal
    lead = (rules.get("lead") or "").strip()
    if lead:
        if not t.lower().startswith(lead.lower()):
            t = f"{lead} | {t}"
        else:
            t = lead + t[len(lead):]                          # the channel's own casing
    return " ".join(t.split())


def assemble(draft: SeoDraft, project: dict, profile: dict) -> dict:
    import seo_research as sr
    rules = sr.title_rules(profile, project)
    label = sr._length_label(sr._video_minutes(project))
    fixed = " ".join(str((project.get("plan") or {}).get("title") or "").split())
    candidates = ([fixed] if fixed else []) + [draft.title] + list(draft.alt_titles or [])
    titles = [_fit_title(_apply_title_rules(t, rules, label)) for t in candidates if t and t.strip()]
    title  = titles[0] if titles else (project.get("title") or "Focus Music")
    alts   = [t for t in titles[1:] if t and t != title][:2]

    channel = profile.get("channel_name", "Ultra Focus Zone")
    handle  = "@" + channel.replace(" ", "")
    parts = [draft.description_body.strip()]
    chapters = _chapters(project)
    if chapters:
        parts.append(chapters)
    parts.append("─" * 40 + "\n"
                 f"Assets substantively edited and curated by {handle} | "
                 "AI-generated auditory/visual content.")
    hashtags = _clean_hashtags(draft.hashtags)
    if hashtags:
        parts.append(" ".join(hashtags))

    return {
        "title":       title,
        "alt_titles":  alts,
        "description": "\n\n".join(parts),
        "tags":        _clean_tags(draft.tags),
        "rationale":   " ".join((draft.rationale or "").split()),
    }


def _chapters(project: dict) -> str:
    """Real chapter timestamps from the playlist Step 3 rendered (ffprobe)."""
    stored = (project.get("song_config") or {}).get("songs") or []
    mp3s = [Path(p) for p in stored if Path(p).exists()]
    if not mp3s:
        # Legacy projects rendered before the playlist was recorded: use the
        # project's own channel music dir, never the shared global one.
        import channels as _ch
        cid   = project.get("channel_id", "")
        mdir  = _ch.music_dir(cid) if cid else None   # no shared folder: music is never cross-account
        mp3s  = sorted(p for p in mdir.glob("*.mp3") if not p.name.startswith("._")) if mdir else []
        count = (project.get("song_config") or {}).get("count", 18)
        if count and count > 0:
            mp3s = mp3s[:count]
    if not mp3s:
        return ""
    crossfade = float((project.get("song_config") or {}).get("crossfade_sec", 2.0))
    lines, elapsed = ["⏱️ CHAPTERS"], 0.0
    for mp3, dur in zip(mp3s, _get_durations(mp3s, crossfade)):
        lines.append(f"{_fmt_ts(elapsed)} {_clean_stem(mp3.stem)}")
        elapsed += dur
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Music prompt helper (used by Step 2b and autopilot; unrelated to SEO text)
# ---------------------------------------------------------------------------

def build_music_prompt(scene: str = "Deep Focus", style: str = "ambient") -> str:
    """
    Technically-detailed music generation prompt (2026 prompting framework).
    """
    slw = scene.lower()

    if any(k in slw for k in ["sleep", "night", "drift"]):
        return (
            "warm modular drone pads, low rising and falling waves, distant ocean "
            "at night, slow harmonic breathing texture, tempo aligned with slow "
            "resting breathing at 50-60 bpm, no beats, no sharp highs, no sudden "
            "changes, minimal evolution, soft introspective outro, ambient sleep"
        )
    if any(k in slw for k in ["coding", "code", "tech"]):
        return (
            "warm modular synth arps at medium-low tempo, subtle sub-bass pulse, "
            "clean atmospheric pads, distant city at night, no sharp highs, no "
            "sudden changes, no lyrics, steady consistent energy through full "
            "session, slight slow build then stable plateau, ambient electronic "
            "focus, technical thinking soundscape"
        )
    if any(k in slw for k in ["relax", "calm", "chill"]):
        return (
            "warm acoustic guitar harmonics, soft piano, light natural reverb, "
            "slow rising and falling waves, golden afternoon light texture, "
            "no sharp highs, no sudden transitions, tempo aligned with calm "
            "breathing at 60-70 bpm, gradual energy release, introspective outro, "
            "ambient relaxation"
        )
    if any(k in slw for k in ["pomodoro"]):
        return (
            "steady rhythmic ambient pulse, warm modular synth arps, subtle "
            "forward momentum without urgency, clean mid-tempo at 70-80 bpm, "
            "no sharp highs, no sudden changes, structured energy with soft "
            "transition points every 25 minutes, focus and productivity soundscape"
        )
    return (
        "warm modular synth arps, low rising and falling atmospheric pads, "
        "subtle sub-bass grounding texture, distant rain on glass, no sharp highs, "
        "no sudden changes, no lyrics, no beats, slow build with focused "
        "mid-section and introspective outro, tempo aligned with calm deliberate "
        "breathing, deep work ambient, ultra focus"
    )


# ---------------------------------------------------------------------------
# FFprobe duration helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Duration / naming helpers for chapters
# ---------------------------------------------------------------------------

def _get_durations(mp3s: list, crossfade: float) -> list:
    durations = []
    for mp3 in mp3s:
        try:
            result = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(mp3),
                ],
                capture_output=True, text=True, timeout=10,
            )
            raw = result.stdout.strip()
            dur = float(raw) if raw else 210.0
        except Exception:
            dur = 210.0
        durations.append(max(0.0, dur - crossfade))
    return durations


def _fmt_ts(seconds: float) -> str:
    total = int(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _clean_stem(stem: str) -> str:
    stem = re.sub(r"^\d+[\s_\-\.]+", "", stem)
    return stem.replace("_", " ").replace("-", " ").title()
