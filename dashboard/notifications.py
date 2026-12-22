"""
notifications.py — Email notifications (SMTP), inert until configured.

The veto window is worthless to a remote client if nothing tells them a video
is scheduled. This sends that signal (and failure alerts) to the channel
owner's email. Like billing, it does nothing until config.json provides SMTP
settings — send() returns a clear 'not configured' instead of erroring.

Configure in UltraFocusZone_Automation/config.json:
    "email": {
        "smtp_host": "smtp.resend.com",     # or any SMTP provider
        "smtp_port": 587,
        "smtp_user": "resend",
        "smtp_pass": "re_...",
        "from":      "AmbiHub <notify@ambihub.ai>",
        "base_url":  "https://app.ambihub.ai"   # for links in the email
    }
"""

import json
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

import channels as ch
import state

_CONFIG_FILE = Path(__file__).parent.parent / "UltraFocusZone_Automation" / "config.json"


def _config() -> dict:
    """Email config, env vars first (SMTP_* / EMAIL_FROM), config.json email.* fallback."""
    import os
    try:
        j = json.loads(_CONFIG_FILE.read_text(encoding="utf-8")).get("email", {})
    except (OSError, json.JSONDecodeError):
        j = {}
    return {
        "smtp_host": os.environ.get("SMTP_HOST") or j.get("smtp_host", ""),
        "smtp_port": os.environ.get("SMTP_PORT") or j.get("smtp_port", 587),
        "smtp_user": os.environ.get("SMTP_USER") or j.get("smtp_user", ""),
        "smtp_pass": os.environ.get("SMTP_PASS") or j.get("smtp_pass", ""),
        "from":      os.environ.get("EMAIL_FROM") or j.get("from", ""),
        "base_url":  os.environ.get("APP_BASE_URL") or j.get("base_url", ""),
    }


def is_configured() -> bool:
    c = _config()
    return bool(c.get("smtp_host") and c.get("from"))


def _base_url() -> str:
    return (_config().get("base_url") or "http://localhost:5000").rstrip("/")


def send(to: str, subject: str, html: str, text: str = "") -> dict:
    """Send one email. Returns {ok, error}. No-op (ok=False) if not configured."""
    if not to:
        return {"ok": False, "error": "No recipient."}
    if not is_configured():
        return {"ok": False, "error": "Email not configured."}
    c = _config()
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = c["from"]
    msg["To"] = to
    msg.set_content(text or "Open AmbiHub to see this update.")
    msg.add_alternative(html, subtype="html")
    try:
        port = int(c.get("smtp_port", 587))
        with smtplib.SMTP(c["smtp_host"], port, timeout=20) as s:
            s.starttls(context=ssl.create_default_context())
            if c.get("smtp_user"):
                s.login(c["smtp_user"], c.get("smtp_pass", ""))
            s.send_message(msg)
        return {"ok": True, "error": None}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _desktop_notify(subject: str, text: str) -> dict:
    """A macOS desktop notification: the stand-in for email when the dashboard
    runs on the owner's own Mac and no mail server is set up. Does nothing on
    other systems (a hosted server has no desktop to notify)."""
    import subprocess
    import sys
    if sys.platform != "darwin":
        return {"ok": False, "error": "Email not configured."}
    try:
        script = (f"display notification {json.dumps(text[:240])} "
                  f"with title \"AmbiHub\" subtitle {json.dumps(subject[:90])}")
        done = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
        if done.returncode != 0:
            return {"ok": False, "error": "Desktop notification failed."}
        return {"ok": True, "error": None, "via": "desktop"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _deliver(to: str, subject: str, html: str, text: str) -> dict:
    """Email when it is set up, otherwise a desktop notification. The operator
    also gets every alert on Telegram: a desktop banner alone is easy to miss
    (a held video went unnoticed for weeks in Nov 2026). Clients never get the
    operator's Telegram chat."""
    res = send(to, subject, html, text=text) if is_configured() else _desktop_notify(subject, text)
    try:
        import branding
        if branding.sees_vendors(to):
            res = dict(res, telegram=send_telegram(f"AmbiHub: {subject}\n{text}").get("ok", False))
    except Exception:  # noqa: BLE001  never let Telegram break the main alert
        pass
    return res


# ---------------------------------------------------------------------------
# Telegram: operator alerts to the owner's phone. These name suppliers and
# money, so they only ever go to the operator's own chat, never to clients.
#
#   "telegram": {"bot_token": "123:ABC...", "chat_id": "123456789",
#                "low_balance_usd": 5}
# (or TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID). Run dashboard/telegram_setup.py
# once to find the chat id and send a test message.
# ---------------------------------------------------------------------------

LOW_BALANCE_USD = 5.0


def telegram_config() -> dict:
    import os
    try:
        j = json.loads(_CONFIG_FILE.read_text(encoding="utf-8")).get("telegram", {}) or {}
    except (OSError, json.JSONDecodeError):
        j = {}
    try:
        low = float(j.get("low_balance_usd", LOW_BALANCE_USD))
    except (TypeError, ValueError):
        low = LOW_BALANCE_USD
    return {"bot_token": os.environ.get("TELEGRAM_BOT_TOKEN") or j.get("bot_token", ""),
            "chat_id":   str(os.environ.get("TELEGRAM_CHAT_ID") or j.get("chat_id", "")),
            "low_balance_usd": low}


def telegram_configured() -> bool:
    c = telegram_config()
    return bool(c["bot_token"] and c["chat_id"])


def _telegram_post(token: str, method: str, payload: dict) -> dict:
    import urllib.request
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def send_telegram(text: str) -> dict:
    """One message to the operator's Telegram chat. Never raises."""
    c = telegram_config()
    if not (c["bot_token"] and c["chat_id"]):
        return {"ok": False, "error": "Telegram not configured."}
    try:
        r = _telegram_post(c["bot_token"], "sendMessage",
                           {"chat_id": c["chat_id"], "text": text[:3900],
                            "disable_web_page_preview": True})
        return {"ok": bool(r.get("ok")), "error": None if r.get("ok") else str(r)[:200]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}


def telegram_fal_empty(title: str = "", pid: str = "") -> dict:
    """fal refused a paid call: the balance is used up (zero or below)."""
    what = f"\nPaused: {title}" if title else ""
    link = f"\n{_base_url()}/project/{pid}" if pid else ""
    return send_telegram("AmbiHub: fal balance is empty or negative. Generation is paused."
                         f"{what}\nTop up: https://fal.ai/dashboard/billing{link}")


def _pt(dt) -> str:
    """A UTC datetime as Pacific time, e.g. 'Wed Nov 25, 1:32 AM PT'."""
    from zoneinfo import ZoneInfo
    local = dt.astimezone(ZoneInfo("America/Los_Angeles"))
    hour = local.hour % 12 or 12
    return f"{local:%a %b} {local.day}, {hour}:{local:%M} {'AM' if local.hour < 12 else 'PM'} PT"


def telegram_started(down_since=None, missed: list | None = None, next_slot: str = "") -> dict:
    """AmbiHub came up. Says how long it was down and which uploads were
    missed meanwhile, so a reboot or crash never goes unnoticed."""
    lines = ["AmbiHub is running."]
    if down_since is not None:
        lines.append(f"It was down since {_pt(down_since)}.")
    if missed:
        lines.append(f"Missed {len(missed)} upload(s) while down: {', '.join(missed)}.")
    if next_slot:
        lines.append(f"Next upload: {next_slot}.")
    return send_telegram("\n".join(lines))


def telegram_disk_low(free_gb: float, need_gb: float, where: str) -> dict:
    return send_telegram(f"AmbiHub: the video drive is nearly full, {free_gb:.1f} GB free "
                         f"(a video needs about {need_gb:.0f} GB). Videos will fail until "
                         f"space is freed.\n{where}")


def telegram_scheduler_down() -> dict:
    return send_telegram("AmbiHub: the scheduler stopped running, so no videos will be made. "
                         "Restart AmbiHub.")


def telegram_fal_low(balance: float, threshold: float) -> dict:
    return send_telegram(f"AmbiHub: fal balance is low, ${balance:.2f} left "
                         f"(alert below ${threshold:.2f}; a 2-hour video uses about $1.70)."
                         "\nTop up: https://fal.ai/dashboard/billing")


# ---------------------------------------------------------------------------
# High-level triggers (called from autopilot / upload). Each resolves the
# channel owner from the project and never raises.
# ---------------------------------------------------------------------------

def _owner_and_title(pid: str):
    p = state.get_project(pid) or {}
    owner = (ch.get_channel(p.get("channel_id", "")) or {}).get("owner", "")
    title = (p.get("seo", {}) or {}).get("title") or p.get("title") or "your video"
    return owner, title, p


def _shell(title: str, body_html: str) -> str:
    return (f'<div style="font-family:-apple-system,Segoe UI,sans-serif;'
            f'background:#0b1226;color:#e6ecfa;padding:28px;border-radius:12px;'
            f'max-width:520px">'
            f'<div style="font-weight:800;font-size:18px;margin-bottom:14px">'
            f'&#9889; AmbiHub</div>{body_html}</div>')


def _local_time(utc_iso: str, schedule: dict) -> str:
    """A UTC publish instant written in the channel schedule's time zone,
    e.g. 'Fri Oct 3, 6:00 AM (America/Los_Angeles)'. Falls back to the raw
    string when the channel has no time zone saved."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    try:
        dt = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        zone = schedule.get("timezone") or ""
        local = dt.astimezone(ZoneInfo(zone))
        hour = local.hour % 12 or 12
        return (f"{local:%a %b} {local.day}, {hour}:{local:%M} "
                f"{'AM' if local.hour < 12 else 'PM'} ({zone})")
    except Exception:
        return utc_iso


def notify_scheduled(pid: str) -> dict:
    """A video was uploaded private and scheduled — tell the owner to review
    it before it goes live (the veto window)."""
    owner, title, p = _owner_and_title(pid)
    if not owner:
        return {"ok": False, "error": "No owner."}
    pub = _local_time((p.get("youtube") or {}).get("scheduled_publish_at", ""),
                      (ch.get_channel(p.get("channel_id", "")) or {}).get("autopilot") or {})
    link = f"{_base_url()}/project/{pid}"
    import branding
    notes = [branding.text_for(owner, w.split("] ", 1)[-1])
             for w in ((p.get("quality") or {}).get("warnings") or [])]
    notes_html = ""
    if notes:
        notes_html = ('<p style="color:#e8a85c;font-size:14px;margin-bottom:4px">'
                      'Worth a look before it goes live:</p>'
                      '<ul style="color:#e8a85c;font-size:14px;margin-top:0">'
                      + "".join(f"<li>{n}</li>" for n in notes) + "</ul>")
    body = _shell(title, (
        f'<p style="font-size:15px"><b>{title}</b> is ready and scheduled to go '
        f'live{(" on " + pub) if pub else ""}.</p>'
        f'<p style="color:#93a5ce;font-size:14px">It is uploaded as <b>private</b> '
        f'and will publish automatically at that time. Review it first, or keep it '
        f'private if you would rather not. This is also the moment to check YouTube '
        f'Studio for a copyright claim on the music; AmbiHub cannot see those.</p>'
        f'{notes_html}'
        f'<p style="margin-top:18px"><a href="{link}" style="background:#4d82ff;'
        f'color:#fff;text-decoration:none;padding:11px 22px;border-radius:8px;'
        f'font-weight:600">Review &amp; preview</a></p>'))
    return _deliver(owner, f"Review before it goes live: {title}", body,
                    text=f"{title} is scheduled to go live{(' on ' + pub) if pub else ''}. "
                         + (("Notes: " + "; ".join(notes) + ". ") if notes else "")
                         + f"Review it: {link}")


def notify_held(pid: str, gate: str, reasons: list) -> dict:
    """The channel manager stopped a video before upload: say why, and that
    nothing goes to YouTube until it is fixed or released."""
    owner, title, p = _owner_and_title(pid)
    if not owner:
        return {"ok": False, "error": "No owner."}
    import branding
    reasons = [branding.text_for(owner, r) for r in reasons]
    link = f"{_base_url()}/project/{pid}"
    stage = "before the video was made" if gate == "image" else "before upload"
    body = _shell(title, (
        f'<p style="font-size:15px"><b>{title}</b> is on hold. The channel manager '
        f'checked it {stage} and found problems it could not fix on its own:</p>'
        '<ul style="color:#e8a85c;font-size:14px">'
        + "".join(f"<li>{r}</li>" for r in reasons) + "</ul>"
        f'<p style="color:#93a5ce;font-size:14px">Nothing has been uploaded. Fix it on the '
        f'project page, or release it there if it is fine as it is.</p>'
        f'<p style="margin-top:18px"><a href="{link}" style="background:#4d82ff;'
        f'color:#fff;text-decoration:none;padding:11px 22px;border-radius:8px;'
        f'font-weight:600">Open the project</a></p>'))
    return _deliver(owner, f"On hold: {title}", body,
                    text=f"{title} is on hold ({stage}): " + "; ".join(reasons) + f". Open: {link}")


def notify_credit(pid: str) -> dict:
    """Generation credit ran out mid-run: the video is paused, not failed."""
    owner, title, p = _owner_and_title(pid)
    if not owner:
        return {"ok": False, "error": "No owner."}
    import branding
    link = f"{_base_url()}/project/{pid}"
    if branding.sees_vendors(owner):
        what = ("The fal account is out of credit. Top up at fal.ai/dashboard/billing, then press "
                "Continue on the video, or leave it: AmbiHub tries again every 30 minutes.")
    else:
        what = "Generation is paused on our side. It continues on its own; nothing you have made is lost."
    body = _shell(title, (
        f'<p style="font-size:15px"><b>{title}</b> is paused.</p>'
        f'<p style="color:#e8a85c;font-size:14px">{what}</p>'
        f'<p style="color:#93a5ce;font-size:14px">Everything finished so far is kept, so nothing is paid for twice.</p>'
        f'<p style="margin-top:18px"><a href="{link}" style="background:#4d82ff;'
        f'color:#fff;text-decoration:none;padding:11px 22px;border-radius:8px;'
        f'font-weight:600">Open the video</a></p>'))
    return _deliver(owner, f"Paused: {title}", body, text=f"{title} is paused: {what} Open: {link}")


def notify_failed(pid: str, reason: str) -> dict:
    """An autopilot run failed — alert the owner so a scheduled slot doesn't
    silently pass with no video."""
    owner, title, p = _owner_and_title(pid)
    if not owner:
        return {"ok": False, "error": "No owner."}
    import branding
    reason = branding.text_for(owner, reason)
    link = f"{_base_url()}/project/{pid}"
    body = _shell(title, (
        f'<p style="font-size:15px"><b>{title}</b> couldn\'t be completed.</p>'
        f'<p style="color:#e8a85c;font-size:14px">{reason}</p>'
        f'<p style="margin-top:18px"><a href="{link}" style="background:#4d82ff;'
        f'color:#fff;text-decoration:none;padding:11px 22px;border-radius:8px;'
        f'font-weight:600">Open the project</a></p>'))
    return _deliver(owner, f"AmbiHub couldn't finish: {title}", body,
                    text=f"{title} failed: {reason}. Open: {link}")
