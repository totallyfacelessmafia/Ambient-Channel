"""Run: .venv/bin/python dashboard/tests/test_health_alerts.py

Operator alerts that make sure AmbiHub never goes quiet unnoticed: every
owner alert copied to Telegram, a start message with downtime and missed
uploads, drive-low and scheduler-down alerts. No network, no real data:
Telegram, the clock, channels, projects and the disk are faked."""
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

import notifications as n
posts = []
n._telegram_post = lambda token, method, payload: posts.append(payload["text"]) or {"ok": True}
n.telegram_config = lambda: {"bot_token": "T", "chat_id": "42", "low_balance_usd": 5.0}
n._desktop_notify = lambda subject, text: {"ok": True, "via": "desktop"}
n.is_configured = lambda: False
import branding
branding.sees_vendors = lambda email: email == "op@x"
import autopilot as ap

# ---- every owner alert reaches the operator's Telegram, never a client's
r = n._deliver("op@x", "On hold: Think Deeper", "<p>", "Think Deeper is on hold: loop barely moves.")
check("an operator alert still shows on the desktop", r["ok"] and r["via"] == "desktop")
check("and is copied to Telegram", r.get("telegram") is True and "On hold: Think Deeper" in posts[-1], posts)
posts.clear()
r = n._deliver("client@x", "On hold: X", "<p>", "text")
check("a client's alert never goes to the operator chat", posts == [] and "telegram" not in r)
n._telegram_post = lambda *a: (_ for _ in ()).throw(OSError("offline"))
r = n._deliver("op@x", "s", "<p>", "t")
check("Telegram down does not break the main alert", r["ok"] and r.get("telegram") is False)
n._telegram_post = lambda token, method, payload: posts.append(payload["text"]) or {"ok": True}

# ---- fake channel + projects for the start report
cfg = {"enabled": True, "days": ["mon", "wed", "fri"], "publish_time": "06:00",
       "timezone": "America/Los_Angeles"}
ap.ch.all_channels = lambda: [{"id": "c1", "autopilot": cfg}]
projects = [{"channel_id": "c1", "scheduled_date": "2026-11-25", "autopilot_state": "done"},
            {"channel_id": "c1", "scheduled_date": "2026-11-27", "autopilot_state": "held"}]
ap.state.all_projects = lambda: projects
tmp = Path(tempfile.mkdtemp())
ap.HEARTBEAT_FILE = tmp / "heartbeat.json"

down = datetime(2026, 11, 25, 9, 32, tzinfo=timezone.utc)      # Nov 25 1:32 AM PT
now = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)       # Dec 20 noon PT
missed = ap.missed_between(down, now)
check("slots in the gap with no finished video are listed",
      missed[:2] == ["Nov 27", "Nov 30"] and missed[-1] == "Dec 18", missed)
check("a finished video is not counted, the Nov 25 one already went out", "Nov 25" not in missed)
check("all ten Mon/Wed/Fri slots from Nov 27 to Dec 18", len(missed) == 10, missed)

posts.clear()
ap._write_heartbeat()
import json
ap.HEARTBEAT_FILE.write_text(json.dumps({"at": down.isoformat()}))
check("a start after downtime sends one message", ap.startup_report(now=now) and len(posts) == 1)
msg = posts[0]
check("it says it is running, since when it was down, and what was missed",
      "AmbiHub is running" in msg and "Wed Nov 25, 1:32 AM PT" in msg and "Missed 10 upload(s)" in msg, msg)
check("and names the next upload", "Next upload: Mon Dec 21, 6:00 AM PT" in msg, msg)
check("a crash loop does not spam: a second start 5 minutes later is quiet",
      not ap.startup_report(now=now + timedelta(minutes=5)) and len(posts) == 1)

posts.clear()
ap.HEARTBEAT_FILE.write_text(json.dumps({"at": (now - timedelta(minutes=6)).isoformat()}))
check("a quick restart still says it is running", ap.startup_report(now=now) and len(posts) == 1)
check("but reports no downtime or missed uploads", "down since" not in posts[0] and "Missed" not in posts[0], posts[0])

posts.clear()
ap.HEARTBEAT_FILE.unlink()
check("the very first start (no heartbeat yet) still announces itself",
      ap.startup_report(now=now) and "AmbiHub is running" in posts[0])

# ---- drive low
free = {"gb": 3.0}
ap.shutil = SimpleNamespace(disk_usage=lambda p: SimpleNamespace(free=free["gb"] * 1e9))
cfg["target_minutes"] = 120     # 2-hour video needs 7 GB, alert under 14
posts.clear(); ap._health["disk"] = None
ap.check_disk(now=now)
check("a nearly full drive alerts with the numbers", len(posts) == 1 and "3.0 GB free" in posts[0] and "7 GB" in posts[0], posts)
ap.check_disk(now=now + timedelta(hours=1))
check("not again every 5 minutes", len(posts) == 1)
ap.check_disk(now=now + timedelta(hours=12))
check("reminds after 12 hours", len(posts) == 2)
free["gb"] = 500; ap.check_disk(now=now + timedelta(hours=13))
free["gb"] = 10;  ap.check_disk(now=now + timedelta(hours=14))
check("re-arms once space is freed, alerts on the next fill-up", len(posts) == 3)
free["gb"] = 900; posts.clear(); ap._health["disk"] = None
ap.check_disk(now=now)
check("plenty of space is quiet", posts == [])

# ---- scheduler thread died
posts.clear()
ap.scheduler_running = lambda: False
check("a dead scheduler alerts", ap.check_scheduler() is False and len(posts) == 1 and "scheduler stopped" in posts[0])
ap.check_scheduler()
check("only once while it stays down", len(posts) == 1)
ap.scheduler_running = lambda: True; ap.check_scheduler()
ap.scheduler_running = lambda: False; ap.check_scheduler()
check("re-arms after it runs again", len(posts) == 2)

print(f"\nall {passed} checks passed")
