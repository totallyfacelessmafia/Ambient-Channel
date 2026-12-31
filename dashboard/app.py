"""
app.py — Flask dashboard for the UltraFocusZone video pipeline.

Run:
    cd "d:\\TFC\\Ultra Focus\\dashboard"
    py app.py

Then open http://localhost:5000
"""

import calendar as _calendar
import json
import mimetypes
import re
import subprocess
import uuid
from datetime import date, timedelta
from pathlib import Path

from flask import (Flask, abort, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)

import auth
import autopilot
import envload
envload.load_env()   # .env / .env.local → os.environ (before config readers run)

import billing
import branding
import channel_profile
import channels as ch
import state
import tasks
import tiers

import os

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or auth.get_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_ENV") == "production"
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024   # 20 MB max upload
_is_dev = os.environ.get("FLASK_ENV") != "production"
# Always serve static uncached from Flask itself: hour-long browser caching
# made CSS/JS updates invisibly stale (cost us repeated ghost-bug rounds).
# Long-lived caching belongs to a CDN or front proxy at real deployment.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

def _fname(p) -> str | None:
    """Basename of a stored path, for building a /files/ URL. Backslashes are
    normalized first: projects made on the Windows machine store paths like
    'd:\\TFC\\...\\<pid>_thumbnail.jpg', and Path(...).name on POSIX would
    return the whole string (serve_file applies the same rule when resolving)."""
    if not p:
        return None
    return os.path.basename(str(p).replace("\\", "/"))


# Jinja2 helper: extract filename from an absolute path string
app.jinja_env.filters["basename"] = lambda p: _fname(p) or ""


def _format_views(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


app.jinja_env.filters["format_views"] = _format_views

_CONFIG_PATH = Path(__file__).parent.parent / "UltraFocusZone_Automation" / "config.json"
_CONFIG_DEFAULT = _CONFIG_PATH.with_name("config.default.json")

# First-run: copy config.default.json → config.json if it doesn't exist
if not _CONFIG_PATH.exists() and _CONFIG_DEFAULT.exists():
    import shutil
    shutil.copy2(str(_CONFIG_DEFAULT), str(_CONFIG_PATH))
    print("[setup] Created config.json from defaults.")


def _is_operator() -> bool:
    """Return True if this instance has Suno enabled (operator account only)."""
    try:
        cfg = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        return bool(cfg.get("suno", {}).get("enabled", False))
    except Exception:
        return False

# Allowed asset directories (security: only serve files from these)
ASSET_DIRS = [
    Path(__file__).parent.parent / "images" / "generated",
    Path(__file__).parent.parent / "Edited Videos",
    Path(__file__).parent.parent / "Edited Videos" / "remake",   # finished videos remade with other songs
]

MUSIC_DIR = Path(__file__).parent.parent / "music"


# ---------------------------------------------------------------------------
# Server start hook — called by the dev server (__main__) and wsgi.py only.
# NOT at import: importing this module from a script or test must not mark
# tasks that are running in the real server process as interrupted.
# ---------------------------------------------------------------------------

def on_server_start() -> None:
    """Recover any tasks that were running when the server last died."""
    state.recover_crashed_tasks()


ch.migrate_from_singleton()   # idempotent; runs once to create channels.json


def _migrate_ownership():
    """One-time: assign any ownerless channel to the sole existing user.
    Only runs when there is exactly one account (the pre-multi-tenant case);
    with multiple users an ownerless channel can't be attributed safely, so it
    is left ownerless (invisible), which is the safe default."""
    emails = list(auth._load().get("users", {}).keys())
    if len(emails) != 1:
        return
    owner = emails[0]
    for c in ch.all_channels():
        if not c.get("owner"):
            ch.backfill_owner(c["id"], owner)


def _migrate_media():
    """One-time: move the legacy GLOBAL music library + image-library file into
    the sole channel's private, per-tenant location. Only runs with exactly one
    user AND one channel (unambiguous); idempotent (skips if already moved)."""
    import shutil as _sh
    emails = list(auth._load().get("users", {}).keys())
    if len(emails) != 1:
        return
    chans = ch.channels_for_user(emails[0])
    if len(chans) != 1:
        return
    cid = chans[0]["id"]

    # Root-level music/*.mp3 → music/<cid>/
    dest = ch.music_dir(cid)
    moved = 0
    for f in MUSIC_DIR.glob("*.mp3"):
        target = dest / f.name
        if not target.exists():
            _sh.move(str(f), str(target))
            moved += 1
    for junk in MUSIC_DIR.glob("._*"):          # macOS AppleDouble sidecars
        if junk.is_file():
            try:
                junk.unlink()
            except OSError:
                pass
    if moved:
        print(f"[migrate] moved {moved} songs into music/{cid}/")

    # Legacy global image_library.json → image_library_<cid>.json
    legacy_lib = Path(__file__).parent / "image_library.json"
    per_channel_lib = ch.image_library_file(cid)
    if legacy_lib.exists() and not per_channel_lib.exists():
        _sh.move(str(legacy_lib), str(per_channel_lib))
        print(f"[migrate] image library → {per_channel_lib.name}")


_migrate_ownership()
_migrate_media()


def _migrate_thumb_text():
    """One-time per channel: a channel that already has videos starts its own
    thumbnail phrase list from the words on those videos (thumb_text). New
    channels start empty and learn theirs."""
    import thumb_text
    for c in ch.all_channels():
        try:
            thumb_text.seed_existing(c["id"])
        except Exception as exc:
            print(f"[thumb_text] could not seed {c.get('id')}: {exc}")


_migrate_thumb_text()


def _migrate_image_pool():
    """One-time catch-up per channel: candidate images that earlier videos
    left behind join the channel's Image Library pool, and each video's
    chosen image is marked used (image_library.import_leftovers)."""
    import image_library as il
    projects = state.all_projects()
    for c in ch.all_channels():
        try:
            r = il.import_leftovers(c["id"], projects, tasks.OUTPUT_DIR)
            if r["added"] or r["marked_used"]:
                print(f"[image pool] {c['id']}: {r['added']} images added, {r['marked_used']} marked used")
        except Exception as exc:
            print(f"[image pool] could not import for {c.get('id')}: {exc}")


_migrate_image_pool()
auth.migrate_plans()   # stamp the pre-billing operator account as 'owner'

import music_library
music_library.scan_all()   # index each channel's tracks; clear a seeding run a restart cut off


# ---------------------------------------------------------------------------
# Channel helpers
# ---------------------------------------------------------------------------

def _require_channel():
    """Return (cid, channel_dict) for the session's active channel, or (None, None).
    Only returns a channel the current user owns — otherwise clears it."""
    cid = session.get("channel_id")
    user = session.get("user", "")
    channel = ch.get_channel(cid) if cid else None
    if channel is not None and channel.get("owner") != user:
        # Session points at someone else's / an ownerless channel — drop it.
        session.pop("channel_id", None)
        return None, None
    return cid, channel


def _looks_like_pid(v: str) -> bool:
    return len(v) == 8 and all(c in "0123456789abcdef" for c in v)


@app.before_request
def enforce_ownership():
    """Multi-tenancy guard: a user may only touch resources they own.

    Name-INDEPENDENT: it inspects the ID *values* in the URL (any project id
    or ch_ channel id, whatever the route names the param), so a future route
    like /project/<id> can't silently escape the guard. Aborts 403 only when
    the referenced resource exists and the user doesn't own it."""
    user = session.get("user")
    if not user:
        return
    for val in (request.view_args or {}).values():
        if not isinstance(val, str):
            continue
        if _looks_like_pid(val):
            proj = state.get_project(val)
            if proj is not None and not ch.user_owns_channel(proj.get("channel_id", ""), user):
                abort(403)
        elif val.startswith("ch_"):
            if ch.get_channel(val) is not None and not ch.user_owns_channel(val, user):
                abort(403)


@app.before_request
def inject_channel_context():
    """Inject g.active_channel, g.active_cid, g.all_channels into every request."""
    user = session.get("user")
    if not user:
        return
    all_chs = ch.channels_for_user(user)     # only this user's channels
    cid = session.get("channel_id")
    # Drop a stale/foreign active channel; auto-select the sole owned one.
    if cid and not any(c["id"] == cid for c in all_chs):
        session.pop("channel_id", None)
        cid = None
    if not cid and len(all_chs) == 1:
        cid = all_chs[0]["id"]
        session["channel_id"] = cid
    g.active_channel = ch.get_channel(cid) if cid else None
    g.active_cid     = cid or ""
    g.all_channels   = all_chs
    # Research outlier badge — quick check (only reads cache file if it exists)
    try:
        import research as rs
        g.research_unseen = rs.get_unseen_outlier_count(cid) if cid else 0
    except Exception:
        g.research_unseen = 0
    g.sees_vendors = branding.sees_vendors(user)
    # The Suno tool needs this machine's Chrome; it is the operator's alone.
    g.is_operator = _is_operator() and g.sees_vendors


# ---------------------------------------------------------------------------
# Channel routes
# ---------------------------------------------------------------------------

@app.route("/channels/switch/<cid>", methods=["POST"])
@auth.login_required
def channel_switch(cid):
    if not ch.user_owns_channel(cid, session.get("user", "")):
        return jsonify(ok=False, error="Unknown channel"), 404
    session["channel_id"] = cid
    return jsonify(ok=True)


@app.route("/channels/new", methods=["POST"])
@auth.login_required
def channel_new():
    allowed, why = tiers.can_add_channel(session.get("user", ""))
    if not allowed:
        return redirect(url_for("index", err=why))
    new_ch = ch.create_channel(owner=session.get("user", ""))
    session["channel_id"] = new_ch["id"]
    return redirect(url_for("onboarding"))


@app.route("/api/channels")
@auth.login_required
def api_channels():
    return jsonify(channels=[
        {"id": c["id"], "channel_name": c.get("channel_name", ""), "completed": c.get("completed", False)}
        for c in ch.channels_for_user(session.get("user", ""))
    ])


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login_page():
    if session.get("user"):
        return redirect(url_for("index"))

    error = None
    if request.method == "POST":
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if auth.verify_password(email, password):
            session["user"] = email
            session.pop("channel_id", None)   # never inherit a prior user's channel
            # Auto-select single channel; redirect to onboarding if none complete
            all_chs = ch.channels_for_user(email)
            if not all_chs:
                return redirect(url_for("onboarding"))
            if len(all_chs) == 1:
                session["channel_id"] = all_chs[0]["id"]
            cid = session.get("channel_id", "")
            if not ch.is_complete(cid):
                return redirect(url_for("onboarding"))
            return redirect(url_for("index"))
        else:
            error = "Invalid email or password."

    return render_template("login.html", error=error)


@app.route("/register", methods=["GET", "POST"])
def register_page():
    if session.get("user"):
        return redirect(url_for("index"))

    error = None
    email = ""
    if request.method == "POST":
        email     = request.form.get("email", "").strip().lower()
        password  = request.form.get("password", "")
        password2 = request.form.get("password2", "")

        if not email or not password:
            error = "Email and password are required."
        elif password != password2:
            error = "Passwords do not match."
        else:
            try:
                auth.create_user(email, password)
                session["user"] = email
                # Auto-create their first channel and go to onboarding
                new_ch = ch.create_channel(owner=email)
                session["channel_id"] = new_ch["id"]
                return redirect(url_for("onboarding"))
            except ValueError as e:
                error = str(e)

    return render_template("register.html", error=error, email=email)


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password_page():
    error = None
    success = None
    reset_link = None

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not email:
            error = "Please enter your email address."
        elif not auth.user_exists(email):
            # Don't reveal whether the email exists — just show success
            success = "If an account exists with that email, a reset link has been generated."
        else:
            token = auth.generate_reset_token(email)
            if token:
                reset_url = url_for("reset_password_page", token=token, _external=True)
                success = "Reset link generated. Valid for 1 hour."
                reset_link = reset_url
            else:
                error = "Could not generate reset token. Please try again."

    return render_template("forgot_password.html", error=error, success=success, reset_link=reset_link)


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password_page(token):
    email = auth.find_email_by_reset_token(token)
    if not email:
        return render_template("reset_password.html", expired=True, token=token, email=None, error=None)

    error = None
    if request.method == "POST":
        password  = request.form.get("password", "")
        password2 = request.form.get("password2", "")
        if not password or len(password) < 6:
            error = "Password must be at least 6 characters."
        elif password != password2:
            error = "Passwords do not match."
        else:
            if auth.reset_with_token(token, password):
                session["user"] = email
                return redirect(url_for("index"))
            else:
                return render_template("reset_password.html", expired=True, token=token, email=None, error=None)

    return render_template("reset_password.html", expired=False, token=token, email=email, error=error)


@app.route("/terms")
def terms_page():
    return render_template("terms.html")


@app.route("/privacy")
def privacy_page():
    return render_template("privacy.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login_page"))


# ---------------------------------------------------------------------------
# Onboarding
# ---------------------------------------------------------------------------

@app.route("/onboarding", methods=["GET"])
@auth.login_required
def onboarding():
    cid, profile = _require_channel()
    if not cid:
        # No channel yet — create a blank one to onboard into
        new_ch = ch.create_channel(owner=session.get("user", ""))
        session["channel_id"] = new_ch["id"]
        cid, profile = new_ch["id"], new_ch
    import youtube_upload as yu
    yt_status = yu.get_auth_status(cid or "")
    return render_template(
        "onboarding.html",
        profile=profile,
        cid=cid,
        vibe_options=ch.VIBE_OPTIONS,
        is_new_channel=not profile.get("completed"),
        yt_connected=yt_status.get("connected", False),
        yt_configured=yt_status.get("configured", False),
    )


def _maybe_seed_music(cid: str, profile: dict, user: str) -> bool:
    """Kick off the channel's starter soundtrack: enough tracks for one
    full-length video, generated in the background in the channel's music
    style, once per channel (the starter allowance) on plans that include it.
    By the time the first images and loop are done, the music is there."""
    if not (cid and user and tiers.starter_soundtrack(user)):
        return False
    need = min(music_library.starter_target() - music_library.count(cid),
               music_library.starter_remaining(cid))
    if need <= 0 or tasks.music_seed_running(cid):
        return False
    prompt = (profile or {}).get("music_style") or "ambient, deep, slow, instrumental"
    return tasks.start_music_seed(cid, prompt, need, triggered_by=user)


def _maybe_learn_thumb_text(cid: str) -> bool:
    """After setup is saved: if this channel has never had its thumbnail
    phrases learned, learn them now in the background (from the setup answers
    and the reference channels). One paid writer call per channel, so it is
    skipped under test."""
    import thumb_text
    if app.config.get("TESTING"):
        return False
    data = thumb_text.bank(cid)
    if data.get("learned_at") or thumb_text.is_learning(cid):
        return False
    return thumb_text.start_learning(cid)


@app.route("/onboarding/save", methods=["POST"])
@auth.login_required
def onboarding_save():
    """Save the channel profile form."""
    cid, profile = _require_channel()
    if not cid:
        return redirect(url_for("onboarding"))

    profile["channel_name"]  = request.form.get("channel_name", "").strip()
    profile["subtitle"]      = request.form.get("subtitle", "").strip()
    profile["channel_url"]   = request.form.get("channel_url", "").strip()
    profile["niche"]         = request.form.get("niche", "").strip()
    profile["color_notes"]   = request.form.get("color_notes", "").strip()
    profile["scene_notes"]   = request.form.get("scene_notes", "").strip()
    profile["vibe_tags"]     = request.form.getlist("vibe_tags")
    profile["music_style"]   = request.form.get("music_style", "").strip() or profile.get("music_style", "")
    profile["title_lead"]    = " ".join(request.form.get("title_lead", "").split())[:200]
    profile["title_no_year"] = request.form.get("title_no_year") == "1"
    profile["title_pattern"] = " ".join(request.form.get("title_pattern", "").split())[:120]
    profile["overlay_style"] = request.form.get("overlay_style", "default")
    profile["completed"]     = True

    # The phrase list is edited through its own routes while this form is
    # open; take the saved copy so this save cannot overwrite those edits.
    profile["thumb_text"] = (ch.get_channel(cid) or {}).get("thumb_text") or profile.get("thumb_text") or {}
    ch.save_channel(cid, profile)
    _maybe_seed_music(cid, profile, session.get("user", ""))
    _maybe_learn_thumb_text(cid)
    return redirect(url_for("index"))


@app.route("/onboarding/fetch-channel", methods=["POST"])
@auth.login_required
def onboarding_fetch_channel():
    """Resolve a channel URL → channel ID + info + recent thumbnails."""
    import youtube_api as ya

    url = request.form.get("channel_url", "").strip()
    if not url:
        return jsonify(ok=False, error="No URL provided.")

    try:
        channel_id = ya.resolve_channel_id(url)
        info       = ya.fetch_channel_info(channel_id)
        thumbnails = ya.fetch_channel_thumbnails(channel_id, n=8)
    except RuntimeError as e:
        return jsonify(ok=False, error=str(e))

    cid, profile = _require_channel()
    if profile is None:
        profile = {}
    profile["channel_id"]         = channel_id
    profile["channel_thumbnails"] = thumbnails
    if info.get("name") and not profile.get("channel_name"):
        profile["channel_name"] = info["name"]
    if cid:
        ch.save_channel(cid, profile)

    return jsonify(
        ok=True,
        channel_id=channel_id,
        name=info.get("name", ""),
        description=info.get("description", ""),
        thumbnails=thumbnails,
    )


@app.route("/onboarding/fetch-ref-channel", methods=["POST"])
@auth.login_required
def onboarding_fetch_ref_channel():
    """Fetch thumbnails from a reference channel (for style inspiration)."""
    import youtube_api as ya

    url = request.form.get("channel_url", "").strip()
    if not url:
        return jsonify(ok=False, error="No URL provided.")

    try:
        channel_id = ya.resolve_channel_id(url)
        info       = ya.fetch_channel_info(channel_id)
        thumbnails = ya.fetch_channel_thumbnails(channel_id, n=6)
    except RuntimeError as e:
        return jsonify(ok=False, error=str(e))

    cid, profile = _require_channel()
    if profile is None:
        profile = {}
    ref_channels = profile.get("ref_channels", [])
    ref_channels = [r for r in ref_channels if r.get("channel_id") != channel_id]
    ref_channels.append({
        "name":       info.get("name", url),
        "channel_id": channel_id,
        "thumbnails": thumbnails,
    })
    profile["ref_channels"] = ref_channels
    if cid:
        ch.save_channel(cid, profile)

    return jsonify(
        ok=True,
        name=info.get("name", url),
        channel_id=channel_id,
        thumbnails=thumbnails,
    )


@app.route("/onboarding/upload-ref", methods=["POST"])
@auth.login_required
def onboarding_upload_ref():
    """Upload a thumbnail image as a style reference."""
    files = request.files.getlist("images")
    if not files:
        return jsonify(ok=False, error="No files uploaded.")

    cid, profile = _require_channel()
    if not cid:
        return jsonify(ok=False, error="No active channel.")
    if profile is None:
        profile = {}

    saved = []
    for f in files:
        if f and f.filename:
            fname = ch.save_style_ref(cid, f)
            saved.append(fname)
            if fname not in profile.get("style_refs", []):
                profile.setdefault("style_refs", []).append(fname)
    ch.save_channel(cid, profile)

    return jsonify(ok=True, files=saved)


@app.route("/onboarding/delete-ref", methods=["POST"])
@auth.login_required
def onboarding_delete_ref():
    """Remove a style reference image."""
    filename = request.form.get("filename", "")
    if not filename:
        return jsonify(ok=False, error="No filename.")
    cid, profile = _require_channel()
    if not cid:
        return jsonify(ok=False, error="No active channel.")
    ch.delete_style_ref(cid, filename)
    if profile is None:
        profile = {}
    profile["style_refs"] = [r for r in profile.get("style_refs", []) if r != filename]
    ch.save_channel(cid, profile)
    return jsonify(ok=True)


@app.route("/onboarding/delete-ref-channel", methods=["POST"])
@auth.login_required
def onboarding_delete_ref_channel():
    """Remove a reference channel from the profile."""
    channel_id = request.form.get("channel_id", "")
    cid, profile = _require_channel()
    if not cid or profile is None:
        return jsonify(ok=False, error="No active channel.")
    profile["ref_channels"] = [
        r for r in profile.get("ref_channels", [])
        if r.get("channel_id") != channel_id
    ]
    ch.save_channel(cid, profile)
    return jsonify(ok=True)


# ---------------------------------------------------------------------------
# Channel logo upload / delete / serve
# ---------------------------------------------------------------------------

@app.route("/onboarding/upload-logo", methods=["POST"])
@auth.login_required
def onboarding_upload_logo():
    """Upload a PNG or GIF logo for the channel."""
    cid, profile = _require_channel()
    if not cid:
        return jsonify(ok=False, error="No active channel.")
    f = request.files.get("logo")
    if not f or not f.filename:
        return jsonify(ok=False, error="No file received.")
    ext = Path(f.filename).suffix.lower()
    if ext not in {".png", ".gif"}:
        return jsonify(ok=False, error="Only PNG or GIF logos are supported.")
    # Delete old logo file if any
    old = profile.get("logo_filename", "")
    if old:
        ch.delete_logo(cid, old)
    filename = ch.save_logo(cid, f)
    profile["logo_filename"] = filename
    ch.save_channel(cid, profile)
    return jsonify(ok=True, filename=filename)


@app.route("/onboarding/delete-logo", methods=["POST"])
@auth.login_required
def onboarding_delete_logo():
    """Remove the channel logo."""
    cid, profile = _require_channel()
    if not cid or profile is None:
        return jsonify(ok=False, error="No active channel.")
    filename = profile.get("logo_filename", "")
    if filename:
        ch.delete_logo(cid, filename)
        profile["logo_filename"] = ""
        ch.save_channel(cid, profile)
    return jsonify(ok=True)


@app.route("/channel-logo/<path:filename>")
@auth.login_required
def serve_channel_logo(filename):
    from flask import send_file
    cid, _ = _require_channel()
    if not cid:
        return ("", 404)
    target = ch.logos_dir(cid) / Path(filename).name
    if not target.exists() or not target.is_file():
        return ("", 404)
    return send_file(str(target))


# ---------------------------------------------------------------------------
# Style reference file serving
# ---------------------------------------------------------------------------

@app.route("/style-refs/<path:filename>")
@auth.login_required
def serve_style_ref(filename):
    fname = Path(filename).name
    cid, _ = _require_channel()
    # Try channel-scoped dir first, then fall back to the legacy flat dir
    if cid:
        target = ch.style_refs_dir(cid) / fname
    else:
        target = channel_profile.STYLE_REFS_DIR / fname
    if not target.exists() or not target.is_file():
        # Legacy fallback
        target = channel_profile.STYLE_REFS_DIR / fname
    if not target.exists() or not target.is_file():
        abort(404)
    mime, _ = mimetypes.guess_type(str(target))
    return send_file(str(target), mimetype=mime or "image/jpeg")


# ---------------------------------------------------------------------------
# Public homepage
# ---------------------------------------------------------------------------

@app.route("/home")
def homepage():
    if session.get("user"):
        return redirect(url_for("index"))
    return render_template("home.html")


# ---------------------------------------------------------------------------
# Page routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    if not session.get("user"):
        return render_template("home.html")
    cid, profile = _require_channel()
    if not cid or not ch.is_complete(cid):
        return redirect(url_for("onboarding"))

    # Parse requested month from query params (default = this month)
    today = date.today()
    try:
        year  = int(request.args.get("y", today.year))
        month = int(request.args.get("m", today.month))
        # Clamp to valid range
        if month < 1:  month = 12; year -= 1
        if month > 12: month = 1;  year += 1
    except ValueError:
        year, month = today.year, today.month

    # Prev / next month links
    prev = date(year, month, 1) - timedelta(days=1)
    nxt  = date(year, month, 28) + timedelta(days=4)
    nxt  = nxt.replace(day=1)

    # Build calendar grid (list of 6 weeks, each 7 days; 0 = padding)
    cal_weeks = _calendar.monthcalendar(year, month)

    # Bucket projects by scheduled_date (scoped to active channel)
    all_proj    = state.projects_for_channel(cid)
    scheduled   = {}   # "YYYY-MM-DD" → [project, ...]
    unscheduled = []
    for p in all_proj:
        d = p.get("scheduled_date")
        is_uploaded = p.get("youtube", {}).get("upload_status") == "done"
        if d:
            scheduled.setdefault(d, []).append(p)
        elif not is_uploaded:
            # Not yet uploaded and no date → show in the pipeline sidebar
            unscheduled.append(p)
        # Already uploaded with no date → omit from calendar (they're done)

    month_name = _calendar.month_name[month]
    prompt_suggestions = []
    if profile.get("niche"):
        prompt_suggestions.append(profile["niche"])
    prompt_suggestions.extend(profile.get("vibe_tags", []))
    if profile.get("scene_notes"):
        prompt_suggestions.extend([s.strip() for s in profile["scene_notes"].split(",") if s.strip()])
    # preserve order while deduplicating
    seen = set()
    prompt_suggestions = [s for s in prompt_suggestions if not (s in seen or seen.add(s))]

    # Serialise all projects for the list-view JS variable (basenames only)
    projects_data = []
    for p in all_proj:
        files_out = {k: _fname(v) for k, v in p["files"].items()}
        projects_data.append({
            "id":             p["id"],
            "title":          p.get("title", ""),
            "step":           p["step"],
            "status":         p["status"],
            "scheduled_date": p.get("scheduled_date"),
            "files":          files_out,
            "seo":            p.get("seo", {}),
            "youtube":        p.get("youtube", {}),
        })

    # Quick stats for the right sidebar
    stats = {
        "total":     len(all_proj),
        "active":    sum(1 for p in all_proj if p.get("status") == "running"),
        "published": sum(1 for p in all_proj if p.get("youtube", {}).get("upload_status") == "done"),
        "scheduled": sum(1 for p in all_proj if p.get("scheduled_date")),
    }

    # ── Concept-shell overview data ─────────────────────────────────────────
    from datetime import datetime as _dt, timezone as _tz
    now_utc = _dt.now(_tz.utc)
    week_end = today + timedelta(days=7)

    _basename = _fname

    awaiting, this_week = [], []
    for p in all_proj:
        yt = p.get("youtube", {})
        pub = yt.get("scheduled_publish_at")
        # Awaiting your OK: uploaded private, publish time still in the future
        if yt.get("upload_status") == "done" and pub:
            try:
                pub_dt = _dt.fromisoformat(pub.replace("Z", "+00:00"))
                if pub_dt > now_utc:
                    awaiting.append({
                        "id": p["id"],
                        "title": (p.get("seo", {}).get("title") or p.get("title") or "Untitled"),
                        "publish_at": pub,
                        "thumbnail": _basename(p["files"].get("thumbnail")),
                    })
            except ValueError:
                pass
        # This week: scheduled within the next 7 days
        sd = p.get("scheduled_date")
        if sd:
            try:
                d = date.fromisoformat(sd)
                if today <= d <= week_end:
                    if yt.get("upload_status") == "done":
                        st = ("live" if not p.get("youtube", {}).get("scheduled_publish_at") else "scheduled")
                    elif p.get("status") == "running":
                        st = "rendering"
                    elif p.get("status") == "error":
                        st = "error"
                    else:
                        st = "queued"
                    this_week.append({
                        "id": p["id"], "date": sd,
                        "title": p.get("title") or "Untitled", "state": st,
                    })
            except ValueError:
                pass
    awaiting.sort(key=lambda a: a["publish_at"])
    this_week.sort(key=lambda w: w["date"])

    # Recent / active projects strip (most recently touched, unfinished first)
    def _proj_status_label(p):
        yt = p.get("youtube", {})
        if yt.get("upload_status") == "done":
            pub = yt.get("scheduled_publish_at")
            return f"Scheduled · {tasks.utc_to_local_date(pub)}" if pub else "Published"
        if p.get("status") == "running":
            step = p.get("task", {}).get("step_running")
            return f"Running · step {step}" if step else "Running"
        if p.get("status") == "error":
            return "Needs attention"
        return f"Draft · step {p.get('step', 1)} of 4"

    recent = sorted(all_proj, key=lambda p: p.get("updated_at", ""), reverse=True)[:3]
    recent_projects = [{
        "id": p["id"],
        "title": p.get("title") or "Untitled",
        "status_label": _proj_status_label(p),
        "thumbnail": _basename(p["files"].get("thumbnail") or p["files"].get("raw_image")),
    } for p in recent]

    # Usage this month (real ledger where present)
    month_prefix = f"{year:04d}-{month:02d}"
    month_projs = [p for p in all_proj if (p.get("scheduled_date") or "").startswith(month_prefix)]
    costs = [p.get("ledger_total") for p in all_proj if p.get("ledger_total")]
    qs = tiers.quota_status(session.get("user", ""))
    usage = {
        "count": qs["used"],
        "target": qs["limit"] if qs["limit"] is not None else max(qs["used"], 1),
        "unlimited": qs["limit"] is None,
        "plan_label": qs["label"],
        "avg_cost": round(sum(costs) / len(costs), 2) if costs else None,
        "published": stats["published"],
    }

    # ── Cinema home: one hero (what needs you, else what goes live next),
    # the next few scheduled videos, and the latest uploads. ──────────────
    def _short_reason(p):
        man = p.get("manager") or {}
        gate = man.get("upload") if (man.get("upload") or {}).get("ok") is False else man.get("image")
        issues = (gate or {}).get("issues") or []
        if not issues:
            return "The channel manager stopped this one before upload."
        first = str(issues[0]).strip().replace(" \u2014 ", ", ").replace("\u2014", ", ")
        for cut in (". ", ": ", " ("):
            if cut in first:
                first = first.split(cut, 1)[0]
        first = first.rstrip(".")
        if len(first) > 84:
            first = first[:84].rsplit(" ", 1)[0].rstrip(",;") + "…"
        return first

    def _day_label(sd):
        try:
            return date.fromisoformat(sd).strftime("%a, %b %-d")
        except (TypeError, ValueError):
            return sd or ""

    def _thumb(p):
        f = p.get("files") or {}
        return _basename(f.get("thumbnail") or f.get("raw_image"))

    def _tile_state(p):
        yt = p.get("youtube") or {}
        if p.get("autopilot_state") == "held":
            return ("hold", "On hold")
        if p.get("autopilot_state") == "credit":
            return ("hold", "Paused")
        if yt.get("upload_status") == "done":
            return ("live", "Uploaded")
        if p.get("status") == "running":
            return ("running", "Making")
        if p.get("status") == "error":
            return ("error", "Needs a look")
        return ("queued", "Queued")

    upcoming_p = sorted(
        [p for p in all_proj if p.get("scheduled_date") and p["scheduled_date"] >= today.isoformat()
         and (p.get("youtube") or {}).get("upload_status") != "done"],
        key=lambda p: p["scheduled_date"])
    # A hold whose date already passed is a missed slot, not today's job.
    held_p = [p for p in all_proj if p.get("autopilot_state") in ("held", "credit")
              and (p.get("scheduled_date") or "9999") >= today.isoformat()]
    hero_p = (sorted(held_p, key=lambda p: p.get("scheduled_date") or "9999")[0] if held_p
              else (upcoming_p[0] if upcoming_p else None))
    hero = None
    if hero_p:
        kind, label = _tile_state(hero_p)
        hero = {
            "id": hero_p["id"],
            "title": ((hero_p.get("seo") or {}).get("title") or (hero_p.get("plan") or {}).get("title")
                      or hero_p.get("title") or "Untitled"),
            "day": _day_label(hero_p.get("scheduled_date")),
            # the clean picture, not the thumbnail: its baked-in title would sit under the card
            "thumb": _basename((hero_p.get("files") or {}).get("raw_image")) or _thumb(hero_p),
            "held": kind == "hold",
            "credit": hero_p.get("autopilot_state") == "credit",
            "state": label,
            "reason": (("Out of generation credit. Top up, then press Continue." if g.sees_vendors
                        else "Paused for a short while. It continues on its own.")
                       if hero_p.get("autopilot_state") == "credit"
                       else _short_reason(hero_p) if kind == "hold" else ""),
        }
    coming_up = []
    for p in upcoming_p:
        if hero and p["id"] == hero["id"]:
            continue
        kind, label = _tile_state(p)
        coming_up.append({"id": p["id"], "title": p.get("title") or "", "day": _day_label(p["scheduled_date"]),
                          "thumb": _thumb(p), "kind": kind, "label": label})
        if len(coming_up) == 3:
            break
    uploaded = sorted(
        [p for p in all_proj if (p.get("youtube") or {}).get("upload_status") == "done"],
        key=lambda p: ((p.get("youtube") or {}).get("scheduled_publish_at") or p.get("scheduled_date")
                       or p.get("updated_at") or ""), reverse=True)[:3]
    recent_uploads = [{
        "id": p["id"],
        "title": ((p.get("seo") or {}).get("title") or p.get("title") or "Untitled"),
        "day": _day_label(p.get("scheduled_date")) if p.get("scheduled_date") else "",
        "thumb": _thumb(p),
    } for p in uploaded]

    return render_template(
        "index.html",
        schedule=_schedule_summary(profile),
        year=year, month=month,
        month_name=month_name,
        cal_weeks=cal_weeks,
        scheduled=scheduled,
        unscheduled=unscheduled,
        prev_y=prev.year, prev_m=prev.month,
        next_y=nxt.year,  next_m=nxt.month,
        today=today.isoformat(),
        prompt_suggestions=prompt_suggestions[:12],
        projects_data=projects_data,
        stats=stats,
        channel_name=(profile.get("channel_name") or "Your Channel"),
        awaiting=awaiting,
        this_week=this_week,
        recent_projects=recent_projects,
        usage=usage,
        hero=hero,
        coming_up=coming_up,
        recent_uploads=recent_uploads,
    )


@app.route("/autopilot/new", methods=["POST"])
@auth.login_required
def autopilot_new():
    """Create a fresh project on the active channel and run autopilot on it."""
    cid, channel = _require_channel()
    if not cid or not ch.is_complete(cid):
        return jsonify(ok=False, error="Complete channel setup first",
                       redirect=url_for("onboarding"))
    # Pre-flight: autopilot spends real money on generation before it ever
    # reaches the upload step. Refuse to start if YouTube isn't connected.
    import youtube_upload as yu
    if not yu.is_connected(cid):
        return jsonify(ok=False,
                       error="Connect your YouTube channel before running Autopilot — "
                             "otherwise it would spend AI credits and then fail at upload.",
                       connect_url=url_for("oauth_start"))
    allowed, why = tiers.can_create_video(session.get("user", ""))
    if not allowed:
        return jsonify(ok=False, error=why)
    project = state.create_project()
    channel_name = (channel or {}).get("channel_name", "")
    state.update_project(
        project["id"], channel_id=cid,
        song_config={"channel_name": channel_name},
        generation={"prompt": "", "use_channel_style": True, "quantity": 4},
    )
    if not autopilot.start_run_async(project["id"]):
        return jsonify(ok=False, error="Autopilot is already running a video. "
                       "Let it finish, then try again.")
    return jsonify(ok=True, pid=project["id"])


def _video_state(p: dict) -> dict:
    """One unified state descriptor for a project, for the My Videos list."""
    yt = p.get("youtube", {})
    from datetime import datetime as _dt, timezone as _tz
    if yt.get("upload_status") == "done":
        pub = yt.get("scheduled_publish_at")
        if pub:
            future = True
            try:
                future = _dt.fromisoformat(pub.replace("Z", "+00:00")) > _dt.now(_tz.utc)
            except ValueError:
                pass
            return {"key": "scheduled", "label": "Scheduled", "sort": 2} if future \
                else {"key": "live", "label": "Live", "sort": 1}
        if yt.get("privacy") == "public":
            return {"key": "live", "label": "Live", "sort": 1}
        return {"key": "private", "label": "Private draft", "sort": 3}
    if p.get("status") == "running":
        return {"key": "working", "label": "Working…", "sort": 0}
    if p.get("status") == "error":
        return {"key": "error", "label": "Needs attention", "sort": 0}
    return {"key": "draft", "label": f"Draft · step {p.get('step', 1)} of 4", "sort": 4}


@app.route("/videos")
@auth.login_required
def my_videos():
    """One place to see every video and its state."""
    cid, _ = _require_channel()
    if not cid or not ch.is_complete(cid):
        return redirect(url_for("onboarding"))
    rows = []
    for p in state.projects_for_channel(cid):
        st = _video_state(p)
        yt = p.get("youtube", {})
        rows.append({
            "id": p["id"],
            "title": p.get("title") or "Untitled",
            "thumbnail": _fname(p["files"].get("thumbnail") or p["files"].get("raw_image")),
            "state": st,
            "scheduled_date": p.get("scheduled_date"),
            "publish_at": yt.get("scheduled_publish_at"),
            "video_id": yt.get("video_id"),
            "cost": p.get("ledger_total") if g.get("sees_vendors") else None,   # our cost: operator only
            "updated_at": p.get("updated_at", ""),
        })
    # Working/error first, then live, scheduled, private, drafts; newest within each.
    # Two stable passes: newest-first, then group — the group sort preserves
    # the newest-first order inside each group.
    rows.sort(key=lambda r: r["updated_at"], reverse=True)
    rows.sort(key=lambda r: r["state"]["sort"])
    return render_template("my_videos.html", rows=rows)


@app.route("/api/calendar")
@auth.login_required
def api_calendar():
    """Return scheduled project chips for a given month as JSON."""
    today = date.today()
    try:
        year  = int(request.args.get("y", today.year))
        month = int(request.args.get("m", today.month))
        if month < 1:  month = 12; year -= 1
        if month > 12: month = 1;  year += 1
    except ValueError:
        year, month = today.year, today.month

    cid = session.get("channel_id", "")
    all_proj  = state.projects_for_channel(cid) if cid else []
    scheduled = {}
    for p in all_proj:
        d = p.get("scheduled_date")
        if d:
            scheduled.setdefault(d, []).append(p)
        # Already uploaded with no date → omit from calendar (they're done)

    chips = {}
    for ds, projs in scheduled.items():
        chips[ds] = [
            {
                "id":        p["id"],
                "title":     p.get("title") or "",
                "status":    p["status"],
                "thumbnail": _fname(p["files"].get("thumbnail")),
            }
            for p in projs
        ]

    stats = {
        "total":     len(all_proj),
        "active":    sum(1 for p in all_proj if p.get("status") == "running"),
        "published": sum(1 for p in all_proj if p.get("youtube", {}).get("upload_status") == "done"),
        "scheduled": sum(1 for p in all_proj if p.get("scheduled_date")),
    }

    return jsonify(ok=True, chips=chips, stats=stats, year=year, month=month)


@app.route("/project/new", methods=["POST"])
@auth.login_required
def new_project_form():
    """AJAX: create a new project, optionally scheduled for a date. Returns JSON."""
    cid, channel = _require_channel()
    if not cid or not ch.is_complete(cid):
        return jsonify(ok=False, error="Complete channel setup first", redirect=url_for("onboarding"))
    allowed, why = tiers.can_create_video(session.get("user", ""))
    if not allowed:
        return jsonify(ok=False, error=why)
    project = state.create_project()
    scheduled_date = request.form.get("scheduled_date", "").strip()
    prompt = request.form.get("prompt", "").strip()
    use_channel_style = request.form.get("use_channel_style", "true").strip().lower() != "false"
    quantity = request.form.get("quantity", "").strip()
    try:
        quantity_num = max(1, min(20, int(quantity))) if quantity else 5
    except ValueError:
        quantity_num = 5
    if scheduled_date:
        state.update_project(project["id"], scheduled_date=scheduled_date)
    # Stamp channel_id and channel_name onto the new project
    channel_name = (channel or {}).get("channel_name", "Ultra Focus Zone")
    state.update_project(
        project["id"],
        channel_id=cid,
        song_config={"channel_name": channel_name},
        generation={
            "prompt": prompt,
            "use_channel_style": use_channel_style,
            "quantity": quantity_num,
        },
    )
    return jsonify(ok=True, pid=project["id"])


def _default_loop_model(project: dict) -> str:
    """Model preselected in the Step 2 dropdown: the project's last loop model,
    else the global default. If that isn't on the user's plan, fall back to the
    plan's best model. (The channel's autopilot loop_model is deliberately not
    consulted: it is a code default, not an operator choice.)"""
    prefs = [(project.get("files") or {}).get("loop_a_model"), tasks.DEFAULT_LOOP_MODEL]
    allowed = tiers.tier(session.get("user", ""))["loop_models"]
    for m in prefs:
        if m in tasks.LOOP_MODELS and m in allowed:
            return m
    return allowed[0] if allowed else tasks.DEFAULT_LOOP_MODEL


@app.route("/project/<pid>")
@auth.login_required
def project_detail(pid):
    project = state.get_project(pid)
    if project is None:
        abort(404)
    # The project's own channel library only; a channel-less project has no music.
    song_total = len(music_library.usable_files(project.get("channel_id", "") or ""))
    tt_candidates = []
    if project.get("step", 0) >= 3 and (project.get("song_config") or {}).get("songs"):
        import tiktok_cuts as tc
        try:
            tt_candidates = tc.candidate_songs(pid)
        except Exception:
            tt_candidates = []
    _user = session.get("user", "")
    _cid  = project.get("channel_id", "") or ""
    music = {
        "allowance": tiers.music_allowance(_user, pid),   # None = unlimited
        "cap":       tiers.music_cap(_user),
        "seeding":   music_library.seeding(_cid) if _cid else music_library._default()["seeding"],
    }
    return render_template("project.html", project=branding.project_view(project, _user),
                           song_total=song_total,
                           default_loop_model=branding.loop_value(_default_loop_model(project), _user),
                           tt_candidates=tt_candidates, music=music)


def _picked_picture(raw: str, pictures: list) -> int:
    """Which of the pictures became the video: the one closest to the master."""
    from PIL import Image, ImageChops, ImageStat
    small = lambda f: Image.open(f).convert("RGB").resize((48, 27))
    master = small(raw)
    return min(range(len(pictures)),
               key=lambda i: sum(ImageStat.Stat(ImageChops.difference(master, small(pictures[i]))).mean))


@app.route("/project/<pid>/walkthrough")
@auth.login_required
def project_walkthrough(pid):
    """A finished video, screen by screen, for filming a demo. It only shows
    files that exist: nothing on it makes, changes or uploads anything."""
    project = state.get_project(pid)
    if project is None:
        abort(404)
    files = project.get("files") or {}
    raw = files.get("raw_image") or ""
    pictures = sorted(Path(raw).parent.glob(f"{pid}_candidate_*.jpg")) if raw else []
    loop = files.get("loop") or files.get("loop_a")
    needed = [raw, files.get("background"), files.get("thumbnail"), loop, files.get("final_video")]
    if not pictures or not all(f and os.path.isfile(f) for f in needed):
        abort(404)
    url = lambda f: url_for("serve_file", fp=_fname(f))
    picked, seo = _picked_picture(raw, pictures), project.get("seo") or {}
    return render_template("walkthrough.html", w={
        "title": project.get("title", ""),
        "pictures": [{"url": url(f), "picked": i == picked} for i, f in enumerate(pictures)],
        "background": url(files["background"]), "thumbnail": url(files["thumbnail"]),
        "loop": url(loop), "video": url(files["final_video"]),
        "songs": [{"name": Path(_fname(f)).stem, "url": url(f)}
                  for f in (project.get("song_config") or {}).get("songs") or []],
        "seo_title": seo.get("title") or project.get("title", ""),
        "description": (seo.get("description") or "").strip().split("\n")[0],
        "publish_at": (project.get("youtube") or {}).get("scheduled_publish_at") or ""})


# ---------------------------------------------------------------------------
# Action routes — return JSON
# ---------------------------------------------------------------------------

@app.route("/project/<pid>/delete", methods=["POST"])
@auth.login_required
def delete_project(pid):
    state.delete_project(pid)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(ok=True)
    return redirect(url_for("index"))


# ── Step 1 ──────────────────────────────────────────────────────────────────

@app.route("/project/<pid>/step1/start", methods=["POST"])
@auth.login_required
def step1_start(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    tasks.start_step1(pid)
    return jsonify(ok=True)


@app.route("/project/<pid>/step1/select", methods=["POST"])
@auth.login_required
def step1_select(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    # Accept full path OR bare basename — resolve to full path
    raw = request.form.get("image_path", "").strip()
    if not raw:
        return jsonify(ok=False, error="No image path provided")

    # If it's just a basename, search candidate_images for the full path
    chosen = raw
    if not Path(raw).is_absolute():
        basename = _fname(raw)
        for cp in project.get("candidate_images", []):
            if _fname(cp) == basename:
                chosen = cp
                break
        else:
            # Fall back: look in OUTPUT_DIR
            candidate = tasks.OUTPUT_DIR / basename
            if candidate.exists():
                chosen = str(candidate)
            else:
                return jsonify(ok=False, error=f"Image not found: {basename}")

    tasks.start_step1_select(pid, chosen)
    return jsonify(ok=True, project_ids=[pid])


@app.route("/project/<pid>/step1/set-title", methods=["POST"])
@auth.login_required
def step1_set_title(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    if not project["files"].get("raw_image"):
        return jsonify(ok=False, error="Select an image first")
    title = request.form.get("title", "").strip()
    text_position = request.form.get("text_position", "top").strip().lower()
    if not title:
        return jsonify(ok=False, error="No title provided")
    # Allow custom user-entered thumbnail text/title (not only suggestions).
    if len(title) > 90:
        return jsonify(ok=False, error="Title is too long (max 90 characters)")
    if text_position not in {"top", "middle", "bottom"}:
        return jsonify(ok=False, error="Invalid text position")
    tasks.start_step1_set_title(pid, title, text_position)
    return jsonify(ok=True)


@app.route("/project/<pid>/step1/approve", methods=["POST"])
@auth.login_required
def step1_approve(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    state.update_project(pid, step=2, status="idle")
    return jsonify(ok=True)


@app.route("/project/<pid>/step1/regenerate", methods=["POST"])
@auth.login_required
def step1_regenerate(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    tasks.start_step1(pid)
    return jsonify(ok=True)


@app.route("/project/<pid>/step1/refresh-suggestions", methods=["POST"])
@auth.login_required
def step1_refresh_suggestions(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")

    project_cid = project.get("channel_id", "")
    profile = ch.get_channel(project_cid) if project_cid else channel_profile.load()
    if profile is None:
        profile = channel_profile.load()

    # Re-pull latest channel thumbnails when possible to keep vocab current.
    try:
        import youtube_api as ya
        channel_id = profile.get("channel_id", "").strip()
        channel_url = profile.get("channel_url", "").strip()
        if not channel_id and channel_url:
            channel_id = ya.resolve_channel_id(channel_url)
        if channel_id:
            profile["channel_id"] = channel_id
            profile["channel_thumbnails"] = ya.fetch_channel_thumbnails(channel_id, n=16)
            if project_cid:
                ch.save_channel(project_cid, profile)
            else:
                channel_profile.save(profile)
    except Exception:
        pass

    suggestions = ch.suggest_titles(project_cid, n=12) if project_cid else channel_profile.suggest_titles(profile, n=12)
    state.update_project(pid, title_suggestions=suggestions)
    return jsonify(ok=True, suggestions=suggestions)


# ── Step 2 ──────────────────────────────────────────────────────────────────

def _loop_model_error(model: str):
    """JSON error response if `model` is unknown or not on the user's plan, else None."""
    if model not in tasks.LOOP_MODELS:
        return jsonify(ok=False, error=f"Unknown video model: {model}"), 400
    if not tiers.model_allowed(session.get("user", ""), model):
        t = tiers.tier(session.get("user", ""))
        return jsonify(ok=False, error=f"The {t['label']} plan doesn't include that "
                       f"video model. Upgrade to use it, or pick an included one.")
    return None


def _start_loop_slot(pid: str, slot: str):
    """Shared body of the Step 2 generate/regenerate routes: one clip, one model."""
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    model = branding.resolve_loop(request.form.get("model") or tasks.DEFAULT_LOOP_MODEL)
    err = _loop_model_error(model)
    if err:
        return err
    tasks.start_step2_slot(pid, slot, model)
    return jsonify(ok=True)


@app.route("/project/<pid>/step2/start", methods=["POST"])
@auth.login_required
def step2_start(pid):
    """Generate the loop (slot A) with the model chosen in the dropdown."""
    return _start_loop_slot(pid, "a")


@app.route("/project/<pid>/step2/approve", methods=["POST"])
@auth.login_required
def step2_approve(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    slot = request.form.get("slot", "a")
    if slot not in ("a", "b"):
        slot = "a"
    files = project.get("files", {})
    chosen = files.get(f"loop_{slot}")
    if not chosen:
        return jsonify(ok=False, error=f"Slot {slot.upper()} has no video yet"), 400
    # Point the canonical loop fields at the chosen slot so Step 3 picks it up
    state.update_project(pid,
        step=3, status="idle",
        files={"loop": chosen, "loop30": chosen, "loop_chosen_slot": slot},
    )
    return jsonify(ok=True)


@app.route("/project/<pid>/step2/slot/<slot>", methods=["POST"])
@auth.login_required
def step2_slot_start(pid, slot):
    """Regenerate one slot. Slot B only exists on legacy two-clip projects."""
    if slot not in ("a", "b"):
        return jsonify(ok=False, error="Invalid slot"), 400
    return _start_loop_slot(pid, slot)


# ── Step 3b — TikTok cuts (one vertical post per song) ───────────────────────

@app.route("/project/<pid>/tiktok/render", methods=["POST"])
@auth.login_required
def tiktok_render(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    if not (project.get("song_config") or {}).get("songs"):
        return jsonify(ok=False, error="Render the long-form video first (Step 3) so the playlist is known.")
    import tiktok_cuts as tc
    available = len(tc.candidate_songs(pid))
    if available == 0:
        return jsonify(ok=False, error="Every track in this playlist already has a vertical video.")
    try:
        count = int(request.form.get("count", 3))
    except (TypeError, ValueError):
        count = 3
    count = max(1, min(count, available))
    tasks.start_tiktok_cuts(pid, count)
    return jsonify(ok=True, count=count)


@app.route("/project/<pid>/tiktok/<int:n>/remove", methods=["POST"])
@auth.login_required
def tiktok_remove(pid, n):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    import tiktok_cuts as tc
    if not tc.remove_cut(pid, n):
        return jsonify(ok=False, error="No such cut"), 404
    return jsonify(ok=True)


@app.route("/project/<pid>/tiktok/captions", methods=["POST"])
@auth.login_required
def tiktok_captions(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    if not project.get("tiktok_cuts"):
        return jsonify(ok=False, error="No cuts yet. Render the cuts first.")
    tasks.start_tiktok_captions(pid)
    return jsonify(ok=True)


@app.route("/project/<pid>/tiktok/<int:n>/caption", methods=["POST"])
@auth.login_required
def tiktok_save_caption(pid, n):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    cuts = project.get("tiktok_cuts") or []
    for c in cuts:
        if c.get("n") == n:
            c["caption"]  = request.form.get("caption", "").strip()
            c["hashtags"] = [h if h.startswith("#") else "#" + h
                             for h in request.form.get("hashtags", "").replace(",", " ").split() if h.strip("#")]
            state.update_project(pid, tiktok_cuts=cuts)
            return jsonify(ok=True, hashtags=c["hashtags"])
    return jsonify(ok=False, error="No such cut"), 404


# ── Step 2b — Music generation ────────────────────────────────────────────────
# Operator account (suno.enabled=true in config.json): Suno or Stable Audio
# Subscriber accounts: Stable Audio only

@app.route("/project/<pid>/step2b/start", methods=["POST"])
@auth.login_required
def step2b_start(pid):
    import seo_generator as sg
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")

    scene          = project.get("title", "Deep Focus")
    default_prompt = sg.build_music_prompt(scene)
    prompt         = request.form.get("suno_prompt", "").strip() or default_prompt
    count          = max(1, min(30, int(request.form.get("track_count", 18) or 18)))
    provider       = request.form.get("provider", "stable_audio")

    user = session.get("user", "")
    if provider == "suno" and _is_operator() and branding.sees_vendors(user):
        tasks.start_step2b(pid, prompt)
        return jsonify(ok=True, provider="suno")

    # Default for all subscribers (and operator fallback). Every track costs
    # money, so the plan's per-video allowance gates and clamps the request.
    ok, why, count = tiers.can_generate_music(user, pid, count)
    if not ok:
        return jsonify(ok=False, error=why)
    tasks.start_step2b_stable_audio(pid, prompt, count, triggered_by=user)
    return jsonify(ok=True, provider="stable_audio", count=count)


# ── Step 3 ──────────────────────────────────────────────────────────────────

@app.route("/project/<pid>/step3/start", methods=["POST"])
@auth.login_required
def step3_start(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")

    song_count   = int(request.form.get("song_count", 18))
    crossfade    = float(request.form.get("crossfade_sec", 2.0))

    # Pull channel-level overlay settings; allow per-render override from the panel
    cid, profile = _require_channel()
    channel_name   = (profile or {}).get("channel_name", "") or "Ultra Focus Zone"
    overlay_style  = request.form.get("overlay_style") or (profile or {}).get("overlay_style", "default")
    logo_filename  = (profile or {}).get("logo_filename", "")
    logo_path      = str(ch.logos_dir(cid) / logo_filename) if cid and logo_filename else None

    tasks.start_step3(pid, song_count, crossfade, channel_name, overlay_style, logo_path)
    return jsonify(ok=True)


@app.route("/project/<pid>/step3/approve", methods=["POST"])
@auth.login_required
def step3_approve(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    state.update_project(pid, step=4, status="idle")
    # Auto-generate SEO so Step 4 arrives pre-filled
    if not tasks.is_running(pid):
        tasks.start_step4_seo(pid)
    return jsonify(ok=True)


@app.route("/project/<pid>/step3/rerender", methods=["POST"])
@auth.login_required
def step3_rerender(pid):
    """Reset Step 3 to idle so the user can re-run the 1-hour render."""
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="A task is still running — wait for it to finish first.")
    state.update_project(pid, step=3, status="idle",
                         task={"running": False, "step_running": None, "error": None})
    return jsonify(ok=True)


# ── Step 4 — SEO & YouTube upload ─────────────────────────────────────────

@app.route("/project/<pid>/step4/generate-seo", methods=["POST"])
@auth.login_required
def step4_generate_seo(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    tasks.start_step4_seo(pid)
    return jsonify(ok=True)


@app.route("/project/<pid>/step4/save-seo", methods=["POST"])
@auth.login_required
def step4_save_seo(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    seo_title = request.form.get("seo_title", "").strip()
    seo_desc  = request.form.get("seo_description", "").strip()
    seo_tags  = request.form.get("seo_tags", "").strip()
    tags_list = [t.strip() for t in seo_tags.split(",") if t.strip()]
    state.update_project(
        pid,
        seo={
            "title":       seo_title,
            "description": seo_desc,
            "tags":        tags_list,
            "generated":   True,
        },
    )
    return jsonify(ok=True)


@app.route("/project/<pid>/veto", methods=["POST"])
@auth.login_required
def project_veto(pid):
    """
    Veto a scheduled video: force it back to private on YouTube and clear the
    scheduled publish time, so it will NOT go live. The video is kept (private),
    not deleted. This is the real mechanism behind "nothing publishes without
    your OK."
    """
    import youtube_upload as yu
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    yt = project.get("youtube", {})
    video_id = yt.get("video_id")
    if not video_id:
        return jsonify(ok=False, error="This video hasn't been uploaded yet — "
                       "nothing to veto.")
    cid = project.get("channel_id", "") or ""
    result = yu.cancel_scheduled_publish(video_id, cid)
    if not result.get("ok"):
        return jsonify(ok=False, error=result.get("error") or "Could not cancel on YouTube.")
    state.update_project(pid, youtube={"scheduled_publish_at": None, "vetoed": True,
                                       "privacy": "private"})
    return jsonify(ok=True)


@app.route("/project/<pid>/publish-now", methods=["POST"])
@auth.login_required
def project_publish_now(pid):
    """Make an already-uploaded video public immediately."""
    import youtube_upload as yu
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    video_id = project.get("youtube", {}).get("video_id")
    if not video_id:
        return jsonify(ok=False, error="This video hasn't been uploaded yet.")
    result = yu.publish_now(video_id, project.get("channel_id", "") or "")
    if not result.get("ok"):
        return jsonify(ok=False, error=result.get("error") or "Could not publish on YouTube.")
    state.update_project(pid, youtube={"scheduled_publish_at": None, "vetoed": False,
                                       "privacy": "public"})
    return jsonify(ok=True)


@app.route("/project/<pid>/reschedule", methods=["POST"])
@auth.login_required
def project_reschedule(pid):
    """Reschedule an already-uploaded video to a new future publish time."""
    import youtube_upload as yu
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    video_id = project.get("youtube", {}).get("video_id")
    if not video_id:
        return jsonify(ok=False, error="This video hasn't been uploaded yet.")
    publish_at = request.form.get("publish_at", "").strip()
    local_date = request.form.get("local_date", "").strip()
    if not publish_at:
        return jsonify(ok=False, error="Pick a date and time to schedule for.")
    result = yu.reschedule(video_id, publish_at, project.get("channel_id", "") or "")
    if not result.get("ok"):
        return jsonify(ok=False, error=result.get("error") or "Could not reschedule on YouTube.")
    state.update_project(pid, youtube={"scheduled_publish_at": publish_at, "vetoed": False,
                                       "privacy": "private"},
                         scheduled_date=(local_date or tasks.utc_to_local_date(publish_at)))
    return jsonify(ok=True)


@app.route("/project/<pid>/step4/set-publish-time", methods=["POST"])
@auth.login_required
def step4_set_publish_time(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    publish_at = request.form.get("publish_at", "").strip() or None
    local_date = request.form.get("local_date", "").strip()
    state.update_project(pid, youtube={"scheduled_publish_at": publish_at})
    # Keep calendar scheduled_date in sync with the YouTube publish date.
    # Prefer the client's local calendar day — truncating the UTC string puts
    # evening schedules on the wrong day.
    if publish_at:
        cal_date = local_date or tasks.utc_to_local_date(publish_at)
        state.update_project(pid, scheduled_date=cal_date)
    return jsonify(ok=True)


@app.route("/project/<pid>/sync-yt-date", methods=["POST"])
@auth.login_required
def sync_yt_date(pid):
    """Fetch the actual scheduled publish date from YouTube and update scheduled_date."""
    import youtube_upload as yu
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    video_id = project.get("youtube", {}).get("video_id")
    if not video_id:
        return jsonify(ok=False, error="No YouTube video ID for this project.")
    try:
        project_cid = project.get("channel_id", "") or session.get("channel_id", "")
        creds = yu._get_valid_credentials(project_cid)
        if creds is None:
            return jsonify(ok=False, error="YouTube not connected.")
        from googleapiclient.discovery import build as yt_build
        youtube = yt_build("youtube", "v3", credentials=creds)
        resp = youtube.videos().list(part="status", id=video_id).execute()
        items = resp.get("items", [])
        if not items:
            return jsonify(ok=False, error="Video not found on YouTube.")
        pub_at = items[0].get("status", {}).get("publishAt", "")
        if pub_at:
            cal_date = tasks.utc_to_local_date(pub_at)
            state.update_project(pid, scheduled_date=cal_date,
                                 youtube={"scheduled_publish_at": pub_at})
            return jsonify(ok=True, scheduled_date=cal_date, publish_at=pub_at)
        else:
            return jsonify(ok=False, error="No scheduled publish date on YouTube (may already be public).")
    except Exception as e:
        return jsonify(ok=False, error=str(e))


@app.route("/project/<pid>/step4/upload", methods=["POST"])
@auth.login_required
def step4_upload(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task already running")
    if not project["files"].get("final_video"):
        return jsonify(ok=False, error="Complete Step 3 first")
    if not tiers.can_publish(session.get("user", "")):
        return jsonify(ok=False, error="Your plan doesn't include publishing to "
                       "YouTube. Upgrade to publish, or keep building drafts.")
    tasks.start_step4_upload(pid)
    return jsonify(ok=True)


@app.route("/project/<pid>/go-back/<int:target_step>", methods=["POST"])
@auth.login_required
def go_back(pid, target_step):
    """Step a project back to any earlier step so work can be redone."""
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="A task is still running — wait for it to finish first.")
    if target_step < 1 or target_step >= project.get("step", 1):
        return jsonify(ok=False, error=f"Cannot go back to step {target_step}.")
    state.update_project(
        pid,
        step=target_step,
        status="idle",
        task={"running": False, "step_running": None, "error": None},
    )
    return jsonify(ok=True, step=target_step)


@app.route("/project/<pid>/reset-task", methods=["POST"])
@auth.login_required
def reset_task(pid):
    """Unstick a project that is showing as running but has no active thread."""
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if tasks.is_running(pid):
        return jsonify(ok=False, error="Task is still actively running — wait for it to finish")
    state.update_project(
        pid,
        status="idle",
        task={"running": False, "step_running": None, "error": None},
    )
    return jsonify(ok=True)


# ── OAuth routes ──────────────────────────────────────────────────────────

@app.route("/oauth/start")
@auth.login_required
def oauth_start():
    import youtube_upload as yu
    cid, _ = _require_channel()
    url = yu.get_auth_url(cid or "")
    if not url:
        return "YouTube OAuth not configured. Add youtube_oauth.client_id/secret to config.json.", 400
    return redirect(url)


@app.route("/oauth/callback")
@auth.login_required
def oauth_callback():
    import youtube_upload as yu
    cid   = session.get("channel_id", "")
    code  = request.args.get("code", "")
    error = request.args.get("error", "")
    if error or not code:
        return redirect(url_for("index") + "?oauth=error")
    ok = yu.exchange_code_for_token(code, cid)
    return redirect(url_for("index") + ("?oauth=ok" if ok else "?oauth=error"))


@app.route("/api/oauth/status")
@auth.login_required
def api_oauth_status():
    import youtube_upload as yu
    cid, _ = _require_channel()
    return jsonify(yu.get_auth_status(cid or ""))


@app.route("/oauth/revoke", methods=["POST"])
@auth.login_required
def oauth_revoke():
    import youtube_upload as yu
    cid, _ = _require_channel()
    yu.revoke_token(cid or "")
    return jsonify(ok=True)


# ── Suggest next slot ──────────────────────────────────────────────────────

@app.route("/project/<pid>/autopilot/run", methods=["POST"])
@auth.login_required
def autopilot_run(pid):
    """Run the full hands-free pipeline on one project."""
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if not autopilot.start_run_async(pid):
        return jsonify(ok=False, error="Autopilot is already running a project.")
    return jsonify(ok=True)


@app.route("/project/<pid>/manager/release", methods=["POST"])
@auth.login_required
def manager_release(pid):
    """The owner looked at a held video and says go: the run continues."""
    import channel_manager as cm
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Project not found"), 404
    if not ch.user_owns_channel(project.get("channel_id", ""), session.get("user", "")) and not _is_operator():
        return jsonify(ok=False, error="Not your project"), 403
    if not cm.release(pid):
        return jsonify(ok=False, error="This video is not on hold.")
    if not autopilot.start_run_async(pid):
        return jsonify(ok=False, error="Released. Autopilot is busy with another video; it will pick this one up next.")
    return jsonify(ok=True)


@app.route("/api/autopilot/status")
@auth.login_required
def autopilot_status():
    return jsonify(ok=True, **autopilot.current_run())


_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
THUMB_TEXT_MIN = 6        # approved phrases a "my list only" channel needs before it can run on a schedule
THUMB_TEXT_RELEARN_H = 24 # a customer may ask for new suggestions this often (each run is a paid call)


def _thumb_text_view(cid: str) -> dict:
    """This channel's thumbnail phrase list, shaped for the Channel Setup page."""
    import thumb_text
    user = session.get("user", "")
    data = thumb_text.bank(cid)
    recent = {t.lower() for t in thumb_text.recent(cid)}
    cfg = (ch.get_channel(cid) or {}).get("autopilot") or {}
    order = thumb_text.ordered(cid)
    by_text = {p["text"]: p for p in data["phrases"]}
    return {
        "mode":      thumb_text.mode(cid),
        "style":     data.get("style", ""),
        "learned":   bool(data.get("learned_at")),
        "learning":  thumb_text.is_learning(cid),
        "error":     branding.text_for(user, (data.get("learning") or {}).get("error")),
        "approved":  [{"text": t, "recent": t.lower() in recent, "source": by_text[t].get("source", "")} for t in order],
        "suggested": [{"text": p["text"], "why": p.get("why", "")} for p in data["phrases"] if p.get("status") == "suggested"],
        "per_week":  len(cfg.get("days") or []),
        "min_for_schedule": THUMB_TEXT_MIN,
    }


@app.route("/api/channel/<cid>/thumb-text")
@auth.login_required
def thumb_text_get(cid):
    if ch.get_channel(cid) is None:
        return jsonify(ok=False, error="Channel not found"), 404
    return jsonify(ok=True, **_thumb_text_view(cid))


@app.route("/api/channel/<cid>/thumb-text/phrase", methods=["POST"])
@auth.login_required
def thumb_text_phrase(cid):
    """Add a phrase, keep or reject a suggestion, or remove a phrase."""
    import thumb_text
    if ch.get_channel(cid) is None:
        return jsonify(ok=False, error="Channel not found"), 404
    status = {"add": "approved", "keep": "approved", "reject": "rejected",
              "remove": "rejected"}.get(request.form.get("action", ""))
    if status is None:
        return jsonify(ok=False, error="Unknown action."), 400
    try:
        thumb_text.set_phrase(cid, request.form.get("text", ""), status)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc))
    return jsonify(ok=True, **_thumb_text_view(cid))


@app.route("/api/channel/<cid>/thumb-text/mode", methods=["POST"])
@auth.login_required
def thumb_text_mode(cid):
    import thumb_text
    if ch.get_channel(cid) is None:
        return jsonify(ok=False, error="Channel not found"), 404
    try:
        thumb_text.set_mode(cid, request.form.get("mode", ""))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    return jsonify(ok=True, **_thumb_text_view(cid))


@app.route("/api/channel/<cid>/thumb-text/learn", methods=["POST"])
@auth.login_required
def thumb_text_learn(cid):
    """Study the channel's setup and its reference channels for new phrases."""
    import thumb_text
    from datetime import datetime as _dt
    if ch.get_channel(cid) is None:
        return jsonify(ok=False, error="Channel not found"), 404
    if not ch.is_complete(cid):
        return jsonify(ok=False, error="Save your channel setup first, so there is something to learn from.")
    learned_at = thumb_text.bank(cid).get("learned_at")
    if learned_at and not branding.sees_vendors(session.get("user", "")):
        try:
            hours = (_dt.now() - _dt.fromisoformat(learned_at)).total_seconds() / 3600
        except ValueError:
            hours = THUMB_TEXT_RELEARN_H
        if hours < THUMB_TEXT_RELEARN_H:
            return jsonify(ok=False, error="New suggestions were found less than a day ago. "
                                           "Try again tomorrow, or add your own phrases now.")
    if not thumb_text.start_learning(cid):
        return jsonify(ok=False, error="Already looking for new phrases.")
    return jsonify(ok=True, **_thumb_text_view(cid))


def notifications_ready() -> bool:
    """True when review and failure emails can actually be sent."""
    import notifications
    return notifications.is_configured()


@app.context_processor
def _loop_model_context():
    """Loop model choices and display names for the signed-in user: neutral
    names and aliases for customers, real names for the operator."""
    user = session.get("user", "")
    if not user:
        return {}
    return {"loop_model_options": branding.loop_options(user),
            "loop_model_names":   branding.loop_names(user)}


def _schedule_summary(channel: dict | None) -> dict:
    """The saved weekly schedule in words, for the Home page card."""
    cfg = _schedule_cfg(channel)
    names = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
    days = [d for d in _WEEKDAYS if d in (cfg.get("days") or [])]
    hm = autopilot.parse_time(cfg.get("publish_time", ""))
    time_label = f"{(hm[0] % 12) or 12}:{hm[1]:02d} {'AM' if hm[0] < 12 else 'PM'}" if hm else ""
    nxt = autopilot.upcoming(cfg, count=1) if (cfg.get("enabled") and cfg.get("publish_time")) else []
    return {
        "enabled": bool(cfg.get("enabled")),
        "count":   len(days),
        "days":    ", ".join(names[d] for d in days),
        "time":    time_label,
        "zone":    (cfg.get("timezone") or "UTC").replace("_", " "),
        "zone_id": cfg.get("timezone") or "UTC",
        "next":    nxt[0] if nxt else "",
    }


def _schedule_cfg(channel: dict | None) -> dict:
    """A channel's schedule settings with defaults filled in."""
    return dict(ch._channel_default()["autopilot"], **((channel or {}).get("autopilot") or {}))


def _schedule_queue(cid: str, cfg: dict) -> list:
    """Scheduled videos autopilot owns on this channel, soonest first."""
    rows = []
    for p in state.projects_for_channel(cid):
        st = p.get("autopilot_state")
        if not st or not p.get("scheduled_date"):
            continue
        yt   = p.get("youtube") or {}
        slot = yt.get("scheduled_publish_at")
        if not slot:
            when = autopilot.slot_utc(p["scheduled_date"], cfg)
            slot = when.isoformat().replace("+00:00", "Z") if when else ""
        planned = ((cfg.get("planned") or {}).get(p.get("scheduled_date") or "") or {})
        rows.append({
            "id":       p["id"],
            "title":    ((p.get("seo") or {}).get("title") or (p.get("plan") or {}).get("title")
                         or planned.get("title") or p.get("title") or ""),
            "planned":  bool(planned or p.get("plan")),
            "state":    "scheduled" if yt.get("upload_status") == "done" else st,
            "slot":     slot,
            "warnings": len((p.get("quality") or {}).get("warnings") or []),
            "error":    (p.get("task") or {}).get("error") or "",
        })
    rows.sort(key=lambda r: r["slot"] or "", reverse=True)
    return rows[:12]


@app.route("/schedule")
@auth.login_required
def schedule_page():
    """Autopilot schedule: which days, what time, and how each video is made."""
    cid, channel = _require_channel()
    if not cid:
        return redirect(url_for("onboarding"))
    import generate_assets as ga
    import youtube_upload as yu
    user    = session.get("user", "")
    cfg     = _schedule_cfg(channel)
    allowed = tiers.tier(user)["loop_models"]
    if cfg.get("loop_model") not in allowed:
        cfg["loop_model"] = (tasks.DEFAULT_LOOP_MODEL if tasks.DEFAULT_LOOP_MODEL in allowed
                             else (allowed[0] if allowed else tasks.DEFAULT_LOOP_MODEL))
    show_costs = branding.sees_vendors(user)
    models = [{"id": branding.loop_value(m, user), "label": branding.loop_label(m, user),
               "cost": autopilot.LOOP_MODEL_COST.get(m, 0.5) if show_costs else 0,
               "selected": m == cfg.get("loop_model")}
              for m in ga.AI_VIDEO_MODELS if m in allowed]
    return render_template(
        "schedule.html",
        cid=cid, cfg=cfg, models=models, weekdays=_WEEKDAYS,
        setup_done=ch.is_complete(cid),
        youtube_connected=yu.is_connected(cid),
        quota=tiers.quota_status(user),
        fresh_cap=tiers.tier(user)["fresh_tracks"],
        upcoming=autopilot.upcoming(cfg) if cfg.get("publish_time") else [],
        queue=_schedule_queue(cid, cfg),
        planned=[{"date": d, **(v or {})}
                 for d, v in sorted(((channel.get("autopilot") or {}).get("planned") or {}).items())],
        scheduler_on=autopilot.scheduler_running(),
        show_costs=show_costs,
        base_cost=round(autopilot.IMAGES_COST + autopilot.UPSCALE_COST, 2) if show_costs else 0,
        track_cost=autopilot.MUSIC_TRACK_COST if show_costs else 0,
        email_ready=notifications_ready(),
        is_local=request.host.split(":")[0] in ("localhost", "127.0.0.1"),
    )


# ── Live stream (operator only: it runs on this computer) ────────────────────

def _live_scenes(cid):
    """The channel's loops, newest first, with the video each came from."""
    import tiktok_cuts as tc
    by_id = {p["id"]: p for p in state.projects_for_channel(cid)}
    out = []
    for path in reversed(tc.loop_pool(cid)):
        p = by_id.get(Path(path).name.split("_")[0]) or {}
        out.append({"path": path, "file": Path(path).name,
                    "label": f"{p.get('title') or 'Scene'} · {(p.get('created_at') or '')[:10]}"})
    return out


def _live_view(cid):
    import live_stream as ls
    s, w = ls.read_status(cid), ls.read_want(cid)
    mine = s.get("run_id") == w.get("run_id")
    active = ls.is_active(cid)
    stale = active and ls.seconds_since(s.get("updated_at") if mine else w.get("asked_at")) > 90
    if stale and mine and s.get("state") == "preparing":
        stale = False                              # sharpening a scene takes a while
    keep = ("state", "title", "privacy", "viewers", "reconnects", "live_since", "ended_at", "reason",
            "playing", "last_problem", "last_problem_at", "broadcast_id", "youtube", "average")
    return {"active": active, "stopping": active and not w.get("run"), "stale": bool(stale),
            "waiting": active and not mine, "hours": w.get("hours") or 0,
            "average_7d": ls.average_viewers(cid, 7, w.get("run_id", "")),
            **({k: s.get(k) for k in keep} if mine else {"state": "waiting" if active else ""})}


@app.route("/live")
@auth.login_required
def live_page():
    if not g.is_operator:
        return redirect(url_for("index"))
    cid, _ = _require_channel()
    if not cid:
        return redirect(url_for("onboarding"))
    import live_stream as ls
    import youtube_upload as yu
    return render_template("live.html", cid=cid, scenes=_live_scenes(cid), view=_live_view(cid),
                           others=[{"key": f"{cid}__{n}", "name": n, "view": _live_view(f"{cid}__{n}")} for n in ls.slots(cid)],
                           title=ls.DEFAULT_TITLE, youtube_connected=yu.is_connected(cid),
                           own=len(ls.song_files(cid, "made_here")), every=len(ls.song_files(cid, "all")))


@app.route("/api/live/<cid>/<action>", methods=["GET", "POST"])
@auth.login_required
def live_action(cid, action):
    if not g.is_operator:
        return jsonify(ok=False, error="Not available"), 403
    import live_stream as ls
    owner, slot = ls.split_key(cid)
    if ch.get_channel(owner) is None or (slot and slot not in ls.slots(owner)):
        return jsonify(ok=False, error="Channel not found"), 404
    if slot and action == "start":
        return jsonify(ok=False, error="This stream is not started from here."), 400
    if action == "status":
        return jsonify(ok=True, **_live_view(cid))
    if request.method != "POST" or action not in ("start", "stop"):
        return jsonify(ok=False, error="Unknown action"), 404
    if action == "stop":
        return jsonify(ok=ls.request_stop(cid), error="Nothing is running.")
    scene = next((s for s in _live_scenes(cid) if s["file"] == request.form.get("scene", "")), None)
    if scene is None:
        return jsonify(ok=False, error="Choose a scene.")
    try:
        ls.request_start(cid, scene["path"], request.form.get("title", ""),
                         request.form.get("privacy", "private"), float(request.form.get("hours") or 0),
                         request.form.get("songs", "all"), request.form.get("description", ""))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc))
    return jsonify(ok=True)


@app.route("/api/channel/<cid>/plan", methods=["POST"])
@auth.login_required
def channel_plan(cid):
    """Plan a publish date ahead of time: its title, thumbnail text, scene
    and series. The video made for that date follows the plan; blank fields
    are chosen as usual. clear=1 removes the date's plan."""
    import datetime as _dt
    chan = ch.get_channel(cid)
    if chan is None:
        return jsonify(ok=False, error="Channel not found"), 404
    if not ch.user_owns_channel(cid, session.get("user", "")) and not _is_operator():
        return jsonify(ok=False, error="Not your channel"), 403
    f = request.form
    date = f.get("date", "").strip()
    try:
        _dt.date.fromisoformat(date)
    except ValueError:
        return jsonify(ok=False, error="Enter the date as YYYY-MM-DD.")
    cfg = dict(chan.get("autopilot") or {})
    planned = dict(cfg.get("planned") or {})
    if f.get("clear", "").lower() in ("1", "true", "yes", "on"):
        planned.pop(date, None)
    else:
        plan = {}
        for key, cap in (("title", 100), ("thumb_text", 40), ("scene", 80), ("series", 40)):
            val = " ".join(f.get(key, "").split())[:cap]
            if val:
                plan[key] = val
        if plan.get("thumb_text"):
            import thumb_text
            problem = thumb_text.why_not(plan["thumb_text"])
            if problem:
                return jsonify(ok=False, error=f"Thumbnail text: {problem}")
        if plan:
            planned[date] = plan
        else:
            planned.pop(date, None)
    cfg["planned"] = planned
    chan["autopilot"] = cfg
    ch.save_channel(cid, chan)
    return jsonify(ok=True, planned=[{"date": d, **v} for d, v in sorted(planned.items())])


@app.route("/api/channel/<cid>/autopilot", methods=["POST"])
@auth.login_required
def channel_autopilot_config(cid):
    """Save a channel's schedule (on/off, days, time, time zone, how each
    video is made). Turning it on is refused until it could actually run."""
    chan = ch.get_channel(cid)
    if chan is None:
        return jsonify(ok=False, error="Channel not found"), 404
    cfg = dict(chan.get("autopilot") or {})
    f = request.form
    if "enabled" in f:
        cfg["enabled"] = f.get("enabled", "").lower() in ("1", "true", "on", "yes")
    if "days" in f:
        picked = {d.strip().lower() for d in f.get("days", "").split(",")}
        cfg["days"] = [d for d in _WEEKDAYS if d in picked]
        cfg["videos_per_week"] = len(cfg["days"])
    if "publish_time" in f:
        hm = autopilot.parse_time(f.get("publish_time", ""))
        if hm is None:
            return jsonify(ok=False, error="Enter the publish time as hours and minutes.")
        cfg["publish_time"] = f"{hm[0]:02d}:{hm[1]:02d}"
    if "timezone" in f:
        zone = f.get("timezone", "").strip()
        if not autopilot.valid_timezone(zone):
            return jsonify(ok=False, error=f"Unknown time zone: {zone or '(none)'}.")
        cfg["timezone"] = zone
    for key, cast, lo, hi in (("publish_hour_utc", int, 0, 23), ("fresh_tracks", int, 0, 40),
                              ("song_count", int, 1, 40), ("lead_hours", float, 6, 96),
                              ("target_minutes", int, 0, 240), ("tiktok_count", int, 0, 18)):
        if key in f:
            try:
                cfg[key] = max(lo, min(hi, cast(f.get(key))))
            except (TypeError, ValueError):
                pass
    want = branding.resolve_loop(f.get("loop_model", ""))
    if "loop_model" in f and want in tasks.LOOP_MODELS:
        if not tiers.model_allowed(session.get("user", ""), want):
            t = tiers.tier(session.get("user", ""))
            return jsonify(ok=False, error=f"The {t['label']} plan doesn't include "
                           f"that loop model. Upgrade to use it.")
        cfg["loop_model"] = want

    if cfg.get("enabled"):
        import thumb_text
        import youtube_upload as yu
        if thumb_text.mode(cid) == "list_only" and len(thumb_text.approved(cid)) < THUMB_TEXT_MIN:
            return jsonify(ok=False, error=f"Approve at least {THUMB_TEXT_MIN} thumbnail phrases in Channel "
                                           f"Setup first, so scheduled videos only use words you chose.")
        if not cfg.get("days"):
            return jsonify(ok=False, error="Pick at least one day of the week.")
        if not (cfg.get("publish_time") and cfg.get("timezone")):
            return jsonify(ok=False, error="Set the publish time before turning the schedule on.")
        if not ch.is_complete(cid):
            return jsonify(ok=False, error="Finish Channel Setup before turning the schedule on.")
        if not yu.is_connected(cid):
            return jsonify(ok=False, error="Connect your YouTube channel before turning the "
                                           "schedule on. Nothing can be published without it.")
        if not tiers.can_publish(session.get("user", "")):
            return jsonify(ok=False, error="Your plan builds drafts but does not publish. "
                                           "Upgrade to schedule videos.")

    chan["autopilot"] = cfg
    ch.save_channel(cid, chan)
    if cfg.get("enabled"):
        autopilot.wake()
    shown = dict(cfg, loop_model=branding.loop_value(cfg.get("loop_model"), session.get("user", "")))
    return jsonify(ok=True, autopilot=shown,
                   upcoming=autopilot.upcoming(cfg) if cfg.get("publish_time") else [])


@app.route("/api/suggest-slot")
@auth.login_required
def api_suggest_slot():
    slot = tasks.suggest_next_slot()
    return jsonify(ok=True, slot=slot)


# ── Schedule update ───────────────────────────────────────────────────────

@app.route("/project/<pid>/schedule", methods=["POST"])
@auth.login_required
def project_schedule(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Not found"), 404
    d = request.form.get("scheduled_date", "").strip() or None
    state.update_project(pid, scheduled_date=d)
    return jsonify(ok=True)


# ── Status polling (legacy — project.html) ────────────────────────────────

@app.route("/project/<pid>/status")
@auth.login_required
def project_status(pid):
    project = state.get_project(pid)
    if project is None:
        return jsonify(ok=False, error="Not found"), 404
    task = branding.project_view(project, session.get("user", ""))["task"]
    return jsonify(
        ok=True,
        step=project["step"],
        status=project["status"],
        task=task,
        files={k: (v is not None) for k, v in project["files"].items()},
    )


# ── Full project data for the panel ──────────────────────────────────────

@app.route("/api/project/<pid>")
@auth.login_required
def api_project(pid):
    """Return full project JSON consumed by the calendar panel."""
    raw = state.get_project(pid)
    if raw is None:
        return jsonify(ok=False, error="Not found"), 404
    user = session.get("user", "")
    p = branding.project_view(raw, user)   # supplier names never leave for a customer

    # Convert absolute file paths to basenames (used as /files/<basename> URLs)
    files_out = {}
    for k, v in p["files"].items():
        files_out[k] = _fname(v)

    # Also return basenames for candidate images
    candidates_out = [_fname(c) for c in p.get("candidate_images", [])]

    return jsonify(
        ok=True,
        id=p["id"],
        title=p.get("title", ""),
        step=p["step"],
        status=p["status"],
        scheduled_date=p.get("scheduled_date"),
        prompt=p.get("prompt", ""),
        title_suggestions=p.get("title_suggestions", []),
        candidate_images=candidates_out,
        files=files_out,
        default_loop_model=branding.loop_value(_default_loop_model(raw), user),
        loop_model_options=branding.loop_options(user),
        loop_model_names=branding.loop_names(user),
        tiktok_cuts=[{**c, "file": _fname(c.get("file")), "loop": _fname(c.get("loop")),
                      "song": _fname(c.get("song")), "poster": _fname(c.get("poster"))}
                     for c in (p.get("tiktok_cuts") or [])],
        tiktok_captions=p.get("tiktok_captions") or {},
        task=p["task"],
        song_config=p.get("song_config", {}),
        thumbnail_config=p.get("thumbnail_config", {"text_position": "top"}),
        generation=p.get("generation", {"prompt": "", "use_channel_style": True, "quantity": 5}),
        seo=p.get("seo", {"title": "", "description": "", "tags": [], "generated": False}),
        youtube=p.get("youtube", {
            "scheduled_publish_at": None,
            "upload_status": "idle",
            "video_id": None,
            "video_url": None,
            "upload_error": None,
            "upload_progress_pct": 0,
        }),
    )


# ---------------------------------------------------------------------------
# File serving
# ---------------------------------------------------------------------------

@app.route("/files/<path:fp>")
@auth.login_required
def serve_file(fp):
    # Normalize backslashes too: a legacy library entry may carry a full
    # Windows path, and Path(...).name on POSIX would not split it.
    filename = os.path.basename(str(fp).replace("\\", "/"))
    user = session.get("user", "")
    # Project assets are named "<pid>_..." (pid = 8 hex chars). Verify the
    # requester owns the project that produced the file before serving it.
    prefix = filename[:8]
    if len(filename) > 8 and filename[8] == "_" \
            and all(c in "0123456789abcdef" for c in prefix):
        proj = state.get_project(prefix)
        if proj is not None and not ch.user_owns_channel(proj.get("channel_id", ""), user):
            abort(403)
    for asset_dir in ASSET_DIRS:
        candidate = asset_dir / filename
        if candidate.exists() and candidate.is_file():
            mime, _ = mimetypes.guess_type(str(candidate))
            return send_file(str(candidate), mimetype=mime)
    # Music: only from the active channel's own library (never cross-channel).
    cid = g.get("active_cid", "")
    if cid:
        cand = ch.music_dir(cid) / filename
        if cand.exists() and cand.is_file():
            return send_file(str(cand), mimetype="audio/mpeg", conditional=True)
    abort(404)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Image Library
# ---------------------------------------------------------------------------

def _library_has_image(cid: str, safe_name: str) -> bool:
    """True if this channel's library contains the image (blocks acting on
    another tenant's image by basename)."""
    import image_library as il
    data = il.load(cid)
    for b in data.get("batches", []):
        if any(_fname(p) == safe_name for p in b["images"]):
            return True
    return safe_name in data.get("used_images", [])


@app.route("/images")
@auth.login_required
def image_library_page():
    import image_library as il
    cid, _ = _require_channel()
    if not cid:
        return redirect(url_for("onboarding"))
    data = il.load(cid)
    used_set = set(data.get("used_images", []))
    aside = data.get("archived") or {}
    batches_out = []
    for b in data["batches"]:
        imgs = [_fname(p) for p in b["images"] if _fname(p) not in aside]
        if imgs:
            batches_out.append({
                "id":         b["id"],
                "prompt":     b["prompt"],
                "created_at": b["created_at"],
                "images":     imgs,
            })
    return render_template(
        "image_library.html",
        batches=batches_out,
        used_images=sorted(used_set),
        archived_images=[{"name": n, "why": (v or {}).get("why", ""), "at": (v or {}).get("at", "")}
                         for n, v in sorted(aside.items())],
        generating=data["generating"],
        generate_error=data.get("generate_error"),
    )


@app.route("/images/generate", methods=["POST"])
@auth.login_required
def images_generate():
    import image_library as il
    cid, _ = _require_channel()
    if not cid:
        return jsonify(ok=False, error="Complete channel setup first.")
    data = il.load(cid)
    if data["generating"]:
        return jsonify(ok=False, error="Already generating images.")
    prompt = request.form.get("prompt", "").strip()
    try:
        count = max(1, min(4, int(request.form.get("count", 4))))
    except ValueError:
        count = 4
    il.set_generating(cid, True)
    tasks.start_library_generate(cid, prompt, count)
    return jsonify(ok=True)


# The user's own pictures. Anything smaller than this is upscaled and cropped
# into a blurry 1080p background, so refuse it with a clear message instead.
UPLOAD_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
UPLOAD_MIN_W, UPLOAD_MIN_H = 1024, 576


@app.route("/images/upload", methods=["POST"])
@auth.login_required
def images_upload():
    """Add the user's own images to this channel's library. From there they
    take the same Start Project path as generated ones: Step 1b upscales and
    crops, Step 2 animates the loop.

    The browser sends one file per request (MAX_CONTENT_LENGTH is per
    request) and passes back batch_id so files dropped together land in one
    library batch."""
    import io
    from uuid import uuid4
    from PIL import Image, ImageOps, UnidentifiedImageError
    import image_library as il

    cid, _ = _require_channel()
    if not cid:
        return jsonify(ok=False, error="Complete channel setup first.")
    files = [f for f in request.files.getlist("images") if f and f.filename]
    if not files:
        return jsonify(ok=False, error="No files received.")
    batch_id = request.form.get("batch_id", "").strip() or None

    tasks.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    saved, errors = [], []
    for f in files:
        name = Path(f.filename).name
        if Path(name).suffix.lower() not in UPLOAD_IMAGE_EXTS:
            errors.append(f"{name}: only JPG, PNG or WebP files are accepted.")
            continue
        raw = f.read()
        try:
            im = Image.open(io.BytesIO(raw))
            im.load()
        except (UnidentifiedImageError, OSError):
            errors.append(f"{name}: not a readable image.")
            continue
        fmt = im.format
        # Phone photos carry their rotation in EXIF; bake it in or the crop
        # would run sideways.
        rotated = im.getexif().get(0x0112, 1) not in (None, 1)
        if rotated:
            im = ImageOps.exif_transpose(im)
        w, h = im.size
        if w < UPLOAD_MIN_W or h < UPLOAD_MIN_H:
            errors.append(f"{name}: {w}x{h} is too small "
                          f"(at least {UPLOAD_MIN_W}x{UPLOAD_MIN_H} needed).")
            continue
        # Name from actual content, not the upload's extension; unique so
        # two tenants' uploads can never collide in the shared folder.
        stem = f"upload_{uuid4().hex[:12]}"
        if fmt in ("JPEG", "PNG") and not rotated:
            dest = tasks.OUTPUT_DIR / f"{stem}{'.jpg' if fmt == 'JPEG' else '.png'}"
            dest.write_bytes(raw)          # untouched bytes: no quality loss
        elif im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            dest = tasks.OUTPUT_DIR / f"{stem}.png"
            im.save(dest, "PNG")
        else:
            dest = tasks.OUTPUT_DIR / f"{stem}.jpg"
            im.convert("RGB").save(dest, "JPEG", quality=95)
        saved.append(dest)

    if not saved:
        return jsonify(ok=False, error=" ".join(errors) or "Nothing uploaded.")
    batch = il.add_uploaded(cid, saved, batch_id)
    return jsonify(
        ok=True,
        batch={
            "id":         batch["id"],
            "prompt":     batch["prompt"],
            "created_at": batch["created_at"],
            "images":     [_fname(p) for p in batch["images"]],
        },
        added=[p.name for p in saved],
        errors=errors,
    )


@app.route("/api/images/status")
@auth.login_required
def api_images_status():
    import image_library as il
    cid, _ = _require_channel()
    data = il.load(cid) if cid else il._default()
    batches_out = []
    for b in data["batches"]:
        batches_out.append({
            "id":         b["id"],
            "prompt":     b["prompt"],
            "created_at": b["created_at"],
            "images":     [_fname(p) for p in b["images"]],
        })
    return jsonify(
        ok=True,
        generating=data["generating"],
        generate_error=data.get("generate_error"),
        batches=batches_out,
    )


@app.route("/images/start-project", methods=["POST"])
@auth.login_required
def images_start_project():
    import image_library as il
    filename = request.form.get("filename", "").strip()
    if not filename:
        return jsonify(ok=False, error="No image specified.")
    safe_name = Path(filename).name
    cid, channel = _require_channel()
    if not cid:
        return jsonify(ok=False, error="Complete channel setup first.")
    # Only act on an image that belongs to THIS channel's library.
    if not _library_has_image(cid, safe_name):
        return jsonify(ok=False, error="Image not found."), 404
    target = tasks.OUTPUT_DIR / safe_name
    if not target.exists() or not target.is_file():
        return jsonify(ok=False, error="Image not found."), 404
    project = state.create_project()
    channel_name = (channel or {}).get("channel_name", "Ultra Focus Zone")
    state.update_project(project["id"],
        channel_id=cid,
        song_config={"channel_name": channel_name},
    )
    tasks.start_step1_select(project["id"], str(target))
    il.mark_image_used(cid, safe_name)
    return jsonify(
        ok=True,
        pid=project["id"],
        redirect=url_for("project_detail", pid=project["id"]),
    )


@app.route("/images/delete", methods=["POST"])
@auth.login_required
def images_delete():
    import image_library as il
    cid, _ = _require_channel()
    filename = request.form.get("filename", "").strip()
    if not cid or not filename:
        return jsonify(ok=False, error="No filename.")
    # Only delete an image that belongs to THIS channel's library.
    if not _library_has_image(cid, Path(filename).name):
        return jsonify(ok=False, error="Image not found."), 404
    il.delete_image(cid, filename, tasks.OUTPUT_DIR)
    return jsonify(ok=True)


@app.route("/images/archive", methods=["POST"])
@auth.login_required
def images_archive():
    """Set an image aside: it stays on disk and can be restored, but no
    video will draw it from the pool."""
    import image_library as il
    cid, _ = _require_channel()
    filename = request.form.get("filename", "").strip()
    if not cid or not filename:
        return jsonify(ok=False, error="No filename.")
    if not _library_has_image(cid, Path(filename).name):
        return jsonify(ok=False, error="Image not found."), 404
    il.archive_image(cid, filename, request.form.get("why", ""))
    return jsonify(ok=True, archived=len(il.archived(cid)))


@app.route("/images/unarchive", methods=["POST"])
@auth.login_required
def images_unarchive():
    """Put an archived image back in the pool."""
    import image_library as il
    cid, _ = _require_channel()
    filename = request.form.get("filename", "").strip()
    if not cid or not filename:
        return jsonify(ok=False, error="No filename.")
    if not _library_has_image(cid, Path(filename).name):
        return jsonify(ok=False, error="Image not found."), 404
    il.unarchive_image(cid, filename)
    return jsonify(ok=True, archived=len(il.archived(cid)))


# ---------------------------------------------------------------------------
def _active_music_dir():
    """The active channel's private music library, or None if no channel."""
    cid = g.get("active_cid", "")
    return ch.music_dir(cid) if cid else None


@app.route("/api/songs")
@auth.login_required
def list_songs():
    mdir = _active_music_dir()
    files = sorted(p for p in mdir.glob("*.mp3") if not p.name.startswith("._")) if mdir else []
    kept_out = music_library.blocked(g.get("active_cid", ""))
    return jsonify(total=len(files), files=[f.name for f in files], blocked=kept_out,
                   usable=len(music_library.usable_files(g.get("active_cid", ""))))


# ---------------------------------------------------------------------------
# Songs page: the owner keeps or rejects each new song
# ---------------------------------------------------------------------------

def _song_review(cid: str) -> dict:
    import song_check
    tracks = music_library.load(cid)["tracks"]
    out = {"ok": True, "ready": [], "held": [], "in_use": [], "out": [], "checking": 0}
    for p in music_library.track_files(cid):
        rec = tracks.get(p.name) or {}
        row = {"name": p.name, "title": p.stem, "note": ""}
        if rec.get("blocked"):
            out["out"].append({**row, "note": rec.get("block_reason", "")})
        elif rec.get("review") == "held":
            out["held"].append({**row, "note": ". ".join(rec.get("review_note") or [])})
        elif rec.get("review") == "ready":
            out["ready"].append(row)
        elif rec.get("review") == "new" or (not rec and music_library.approval_on(cid)):
            out["checking"] += 1
        else:
            out["in_use"].append(row)
    if out["checking"] and not song_check.running(cid):
        song_check.start(cid)
    return out


@app.route("/songs")
@auth.login_required
def songs_page():
    cid, _ = _require_channel()
    if not cid:
        return redirect(url_for("onboarding"))
    return render_template("songs.html", view=_song_review(cid))


@app.route("/api/songs/review")
@auth.login_required
def songs_review():
    cid = g.get("active_cid", "")
    return jsonify(**_song_review(cid)) if cid else (jsonify(ok=False, error="No channel"), 404)


@app.route("/api/songs/upload", methods=["POST"])
@auth.login_required
def upload_song():
    """Add one MP3. It waits for the check and for the owner, like any new song."""
    cid, f = g.get("active_cid", ""), request.files.get("song")
    if not cid:
        return jsonify(ok=False, error="No channel"), 404
    stem = re.sub(r"[^\w \-'().,&]", "", Path((f.filename if f else "") or "").stem).strip(" .")[:80]
    if not stem or Path(f.filename).suffix.lower() != ".mp3":
        return jsonify(ok=False, error="Only MP3 files can be added"), 400
    folder = ch.music_dir(cid)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".upload-{uuid.uuid4().hex}.part"      # not an .mp3 until it is known to be audio
    try:
        f.save(tmp)
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name",
                                "-of", "csv=p=0", str(tmp)], capture_output=True, text=True, timeout=30)
        if "mp3" not in probe.stdout:
            return jsonify(ok=False, error="This is not a playable MP3"), 400
        with music_library._lock:
            path, i = folder / f"{stem}.mp3", 2
            while path.exists():
                path, i = folder / f"{stem} {i}.mp3", i + 1
            os.replace(tmp, path)
            music_library.add_uploaded(cid, path, triggered_by=session.get("user", ""))
            if music_library.load(cid)["tracks"][path.name].get("review") is None:
                music_library.set_fields(cid, path.name, review="new")
    except (OSError, subprocess.SubprocessError):
        return jsonify(ok=False, error="The file could not be saved"), 500
    finally:
        tmp.unlink(missing_ok=True)
    return jsonify(ok=True, name=path.name)


@app.route("/api/songs/<filename>/<any(keep,reject,restore):what>", methods=["POST"])
@auth.login_required
def decide_song(filename, what):
    cid, mdir = g.get("active_cid", ""), _active_music_dir()
    path = (mdir / Path(filename).name) if mdir else None
    if path is None or not path.exists() or path.suffix.lower() != ".mp3":
        return jsonify(ok=False, error="File not found"), 404
    if what == "keep":
        music_library.keep(cid, path.name)
    elif what == "reject":
        music_library.block(cid, path.name, "Set aside by you")
    else:                                   # back in line to be heard, never straight into a video
        music_library.set_fields(cid, path.name, blocked=False, review="new")
    return jsonify(ok=True)


@app.route("/api/songs/<filename>/block", methods=["POST"])
@auth.login_required
def block_song(filename):
    """Keep a track out of every future video on this channel, e.g. after a
    Content ID claim. The file and its record stay."""
    mdir = _active_music_dir()
    path = (mdir / Path(filename).name) if mdir else None
    if path is None or not path.exists() or path.suffix.lower() != ".mp3":
        return jsonify(ok=False, error="File not found"), 404
    music_library.block(g.get("active_cid", ""), path.name, request.form.get("reason", ""))
    return jsonify(ok=True, blocked=music_library.blocked(g.get("active_cid", "")))


@app.route("/api/songs/<filename>/unblock", methods=["POST"])
@auth.login_required
def unblock_song(filename):
    music_library.unblock(g.get("active_cid", ""), Path(filename).name)
    return jsonify(ok=True, blocked=music_library.blocked(g.get("active_cid", "")))


@app.route("/api/songs/count")
@auth.login_required
def songs_count():
    mdir = _active_music_dir()
    n = len([p for p in mdir.glob("*.mp3") if not p.name.startswith("._")]) if mdir else 0
    return jsonify(total=n)


@app.route("/api/songs/status")
@auth.login_required
def songs_status():
    """Library totals and starter-soundtrack progress for the active channel."""
    cid = g.get("active_cid", "")
    if not cid:
        return jsonify(ok=True, total=0, seeding=music_library._default()["seeding"])
    return jsonify(ok=True, **music_library.totals(cid))


@app.route("/api/songs/<filename>")
@auth.login_required
def serve_song(filename):
    """Stream an MP3 from the active channel's own music library."""
    mdir = _active_music_dir()
    path = (mdir / Path(filename).name) if mdir else None
    if path is None or not path.exists() or path.suffix.lower() != ".mp3":
        abort(404)
    return send_file(path, mimetype="audio/mpeg", conditional=True)


@app.route("/api/songs/<filename>/delete", methods=["POST"])
@auth.login_required
def delete_song(filename):
    """Delete an MP3 from the active channel's own music library."""
    mdir = _active_music_dir()
    path = (mdir / Path(filename).name) if mdir else None
    if path is None or not path.exists() or path.suffix.lower() != ".mp3":
        return jsonify(ok=False, error="File not found"), 404
    path.unlink()
    music_library.remove(g.get("active_cid", ""), path.name)
    return jsonify(ok=True)


# ---------------------------------------------------------------------------
# Billing (Stripe) — scaffolding; inert until config.json has keys + price IDs
# ---------------------------------------------------------------------------

@app.route("/billing")
@auth.login_required
def billing_page():
    user = session.get("user", "")
    qs = tiers.quota_status(user)
    return render_template(
        "billing.html",
        quota=qs,
        tiers=tiers.TIERS,
        configured=billing.is_configured(),
        plans=billing.SUBSCRIPTION_PLANS,
    )


@app.route("/billing/checkout", methods=["POST"])
@auth.login_required
def billing_checkout():
    plan = request.form.get("plan", "")
    result = billing.create_checkout_session(
        session.get("user", ""), plan, request.host_url)
    if result.get("ok"):
        return jsonify(ok=True, url=result["url"])
    return jsonify(ok=False, error=result.get("error"))


@app.route("/billing/portal", methods=["POST"])
@auth.login_required
def billing_portal():
    result = billing.create_billing_portal(session.get("user", ""), request.host_url)
    if result.get("ok"):
        return jsonify(ok=True, url=result["url"])
    return jsonify(ok=False, error=result.get("error"))


@app.route("/billing/webhook", methods=["POST"])
def billing_webhook():
    """Stripe posts here. No login/CSRF — authenticity is the signature."""
    result = billing.handle_webhook(
        request.get_data(), request.headers.get("Stripe-Signature", ""))
    if result.get("ok"):
        return "", 200
    return jsonify(error=result.get("error")), 400


@app.route("/api/youtube-style")
@auth.login_required
def youtube_style():
    chan = ch.get_channel(g.active_cid) or {}
    prefix = ch.build_prompt_prefix(g.active_cid)
    if not prefix:
        return jsonify(ok=False, error="Complete Channel Setup first.")
    return jsonify(ok=True, thumbnails=(chan.get("channel_thumbnails") or [])[:8],
                   prompt=prefix + ", warm ambient lighting, cinematic architectural photography, ultra realistic")


# ---------------------------------------------------------------------------
# Research
# ---------------------------------------------------------------------------

@app.route("/research")
@auth.login_required
def research_page():
    import research as rs
    cid, channel = _require_channel()
    if not cid:
        return redirect(url_for("onboarding"))
    data      = rs.get_research(cid)
    age_hours = rs.cache_age_hours(cid)
    unseen    = rs.get_unseen_outlier_count(cid)
    rs.mark_research_seen(cid)
    return render_template(
        "research.html",
        research=data,
        age_hours=age_hours,
        unseen_count=unseen,
        channel=channel,
    )


@app.route("/research/refresh", methods=["POST"])
@auth.login_required
def research_refresh():
    import research as rs
    cid, channel = _require_channel()
    if not cid or not channel:
        return jsonify(ok=False, error="No channel configured"), 400
    try:
        data = rs.refresh_research(cid, channel)
    except RuntimeError as e:
        return jsonify(ok=False, error=str(e))
    return jsonify(ok=True, fetched_at=data["fetched_at"])


@app.route("/research/add-channel", methods=["POST"])
@auth.login_required
def research_add_channel():
    """Fetch a channel for browsing without saving it to the profile."""
    import youtube_api as yt
    url = request.form.get("channel_url", "").strip()
    if not url:
        return jsonify(ok=False, error="No channel URL provided")
    try:
        channel_id = yt.resolve_channel_id(url)
        info       = yt.fetch_channel_info(channel_id)
        videos     = yt.fetch_channel_videos_with_stats(channel_id, n=20)
    except RuntimeError as e:
        return jsonify(ok=False, error=str(e))
    return jsonify(ok=True, channel_id=channel_id, name=info.get("name", ""), videos=videos)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _port = int(os.environ.get("PORT", 5000))
    _debug = os.environ.get("FLASK_ENV") != "production"
    on_server_start()
    if os.environ.get("AUTOPILOT_SCHEDULER", "1") != "0":
        autopilot.start_scheduler()
    app.run(debug=_debug, port=_port, host="0.0.0.0", use_reloader=False)
