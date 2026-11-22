"""
branding.py: what a customer sees in place of our suppliers' names.

Which image, video, music and writing services sit behind AmbiHub is ours to
know (owner decision 2026-10-01). Customers get the result and a neutral
name for each choice; they never see a supplier's name or what a clip costs
us. The operator account (the internal Owner plan) sees everything as it is.

Three things live here:

  loop models   Each model has a customer-facing alias and label. Customers
                send the alias back; resolve_loop() turns it into the real
                id, so supplier ids never reach a customer's browser.

  free text     Logs, errors and quality notes are written by code that names
                suppliers freely. client_text() rewrites them at the point
                they leave the server, so new messages are covered without
                anyone remembering to word them carefully.

  project_view  The copy of a project that is safe to render or return as
                JSON for the signed-in user.
"""

import copy
import re

import tiers

# internal id -> (alias sent to and from the browser, label shown)
_LOOP = {
    "seedance_lite": ("standard", "Standard"),
    "hailuo_pro":    ("plus",     "Plus"),
    "seedance_pro":  ("premium",  "Premium (full HD)"),
    "kling_v16":     ("earlier",  "Earlier model"),
    "kling_v21":     ("earlier",  "Earlier model"),
    "ambient":       ("still",    "Still image"),
}
_ALIAS_TO_ID = {"standard": "seedance_lite", "plus": "hailuo_pro", "premium": "seedance_pro"}


def sees_vendors(email: str) -> bool:
    """Only the operator account sees supplier names and our costs."""
    return bool(email) and tiers.plan_of(email) == "owner"


# ---------------------------------------------------------------------------
# Loop models
# ---------------------------------------------------------------------------

def loop_value(model_id, email: str):
    """What the browser is given to identify a loop model."""
    if not model_id or sees_vendors(email):
        return model_id
    return _LOOP.get(model_id, ("standard", ""))[0]


def loop_label(model_id, email: str) -> str:
    """What the user reads for a loop model."""
    if not model_id:
        return ""
    if sees_vendors(email):
        import generate_assets as ga
        return (ga.AI_VIDEO_MODELS.get(model_id) or {}).get("label") or model_id
    return _LOOP.get(model_id, ("", "Loop"))[1]


def resolve_loop(value: str) -> str:
    """The real model id for whatever the browser sent (an alias or an id)."""
    return _ALIAS_TO_ID.get(value, value)


def loop_options(email: str) -> list:
    """[(value, label)] for the models on this user's plan, in registry order."""
    import generate_assets as ga
    allowed = tiers.tier(email)["loop_models"]
    return [(loop_value(m, email), loop_label(m, email))
            for m in ga.AI_VIDEO_MODELS if m in allowed]


def loop_names(email: str) -> dict:
    """value -> label for every model a project may carry, for display tags."""
    return {loop_value(m, email): loop_label(m, email) for m in _LOOP}


# ---------------------------------------------------------------------------
# Free text
# ---------------------------------------------------------------------------

_I = re.IGNORECASE
_RULES = [
    # Links into a supplier's systems.
    (re.compile(r"https?://\S*\bfal\.(?:ai|run|media)\S*", _I), "(link)"),
    # Problems that are ours to fix: say so, without the plumbing.
    (re.compile(r"fal(?:\.ai)? balance exhausted[^\n]*", _I),
     "Generation is paused on our side. Please try again shortly."),
    (re.compile(r"fal API key not set[^\n]*", _I), "Generation is not available right now."),
    (re.compile(r"\s*Check fal\.ai balance and logs\.?", _I), " Please try again shortly."),
    (re.compile(r"\s*(?:Check ANTHROPIC_API_KEY|add ANTHROPIC_API_KEY to \.env\.local)\.?", _I), ""),
    (re.compile(r"\bneed a Claude API key\b:?", _I), "are not available right now"),
    # What a clip costs us, and how it is configured.
    (re.compile(r"\s*\(~\$[\d.]+[^)]*\)"), ""),
    (re.compile(r"camera_fixed", _I), "locked camera"),
    # Loop models, longest names first.
    (re.compile(r"Seedance v1 Lite|Seedance Lite|seedance_lite", _I), "the Standard loop model"),
    (re.compile(r"Seedance v1 Pro|Seedance Pro|seedance_pro", _I), "the Premium loop model"),
    (re.compile(r"Hailuo-02 Pro|hailuo_pro|Hailuo", _I), "the Plus loop model"),
    (re.compile(r"Kling v\d\.\d(?: Standard)?|kling_v\d+|\bKling\b", _I), "an earlier loop model"),
    (re.compile(r"\bSeedance\b", _I), "the loop model"),
    # Images and upscaling. "Clarity" alone is left: it is a likely title word.
    (re.compile(r"(?:fal\.ai )?FLUX(?: 1\.1)?(?: Pro)?(?: Ultra)?"), "the image model"),
    (re.compile(r"\bvia Clarity\b", _I), "with detail enhancement"),
    (re.compile(r"\bClarity (?=upscal|4K)", _I), ""),
    (re.compile(r"\bAura-?SR\b", _I), "the backup upscaler"),
    # Music and writing.
    (re.compile(r"Stable Audio(?: 2\.5)?|\bBeatoven\b", _I), "the music generator"),
    (re.compile(r"\bSuno\b", _I), "the music tool"),
    (re.compile(r"(?:the )?Claude API|\bClaude\b|\bAnthropic\b", _I), "the writing service"),
    # The platform itself, last so the longer phrases above match first.
    (re.compile(r"\bfal\.ai\b", _I), "the AI service"),
    (re.compile(r"\bfal\b"), "the AI service"),
]
_SENTENCE_START = re.compile(r"(^\s*|\]\s+|[.!?:]\s+)(the|an) (?=[a-z])")


def client_text(text):
    """A log line, error or note with supplier names taken out."""
    if not isinstance(text, str) or not text:
        return text
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    text = re.sub(r"\bthe the\b", "the", text)
    return _SENTENCE_START.sub(lambda m: m.group(1) + m.group(2).capitalize() + " ", text)


def text_for(email: str, text):
    """client_text for customers, unchanged for the operator."""
    return text if sees_vendors(email) else client_text(text)


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

def project_view(project: dict, email: str) -> dict:
    """The project as this user may see it. The operator gets it untouched;
    a customer gets a copy with supplier names removed from every text field
    and loop model ids replaced by their aliases. The stored project is never
    modified."""
    if project is None or sees_vendors(email):
        return project
    p = copy.deepcopy(project)

    task = p.get("task") or {}
    task["log"]   = [client_text(line) for line in (task.get("log") or [])]
    task["error"] = client_text(task.get("error"))

    files = p.get("files") or {}
    for key in ("loop_a_model", "loop_b_model"):
        if files.get(key):
            files[key] = loop_value(files[key], email)

    yt = p.get("youtube") or {}
    if yt.get("upload_error"):
        yt["upload_error"] = client_text(yt["upload_error"])

    quality = p.get("quality") or {}
    if quality.get("warnings"):
        quality["warnings"] = [client_text(w) for w in quality["warnings"]]

    for verdict in (p.get("loop_checks") or {}).values():
        if isinstance(verdict, dict):
            verdict["reasons"] = [client_text(r) for r in (verdict.get("reasons") or [])]
            verdict["summary"] = client_text(verdict.get("summary"))

    # What each stage cost us is not the customer's business.
    p.pop("ledger", None)
    p.pop("ledger_total", None)
    return p
