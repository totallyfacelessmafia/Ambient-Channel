"""Run: .venv/bin/python dashboard/tests/test_telegram_alerts.py

fal balance alerts to the operator's Telegram: empty (a paid call refused)
and low (admin key reads the balance). No network: Telegram and fal are faked."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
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
n._telegram_post = lambda token, method, payload: posts.append((token, method, payload)) or {"ok": True}
n.telegram_config = lambda: {"bot_token": "T", "chat_id": "42", "low_balance_usd": 5.0}
import autopilot as ap

t0 = datetime(2026, 11, 22, 8, tzinfo=timezone.utc)
check("an empty account alerts", ap._alert_fal_empty("Deep Work", "abc", now=t0) and len(posts) == 1)
msg = posts[0][2]["text"]
check("it goes to the operator chat", posts[0][2]["chat_id"] == "42" and posts[0][1] == "sendMessage")
check("it says empty, names the video and the top-up page",
      "empty or negative" in msg and "Deep Work" in msg and "fal.ai/dashboard/billing" in msg, msg)
check("a second video pausing an hour later does not alert again",
      not ap._alert_fal_empty("Other", "def", now=t0 + timedelta(hours=1)) and len(posts) == 1)
check("still empty 6 hours later reminds once", ap._alert_fal_empty(now=t0 + timedelta(hours=6)) and len(posts) == 2)

ap._fal_alerts.update(empty=None, low=None); posts.clear()
bal = {"v": None}
ap.fal_balance = lambda: bal["v"]
check("no admin key: no balance, no alert", ap.check_fal_balance(now=t0) is None and posts == [])
bal["v"] = 12.0; ap.check_fal_balance(now=t0)
check("a healthy balance is quiet", posts == [])
bal["v"] = 3.4; ap.check_fal_balance(now=t0)
check("a low balance alerts with the amount", len(posts) == 1 and "$3.40" in posts[0][2]["text"], posts)
ap.check_fal_balance(now=t0 + timedelta(minutes=30))
check("not every 30 minutes while it stays low", len(posts) == 1)
ap.check_fal_balance(now=t0 + timedelta(hours=12))
check("reminds after 12 hours", len(posts) == 2)
bal["v"] = -0.8; ap.check_fal_balance(now=t0 + timedelta(hours=13))
check("a negative balance sends the empty alert", "empty or negative" in posts[-1][2]["text"])
bal["v"] = 40.0; ap.check_fal_balance(now=t0 + timedelta(hours=14))
bal["v"] = 4.0; ap.check_fal_balance(now=t0 + timedelta(hours=15))
check("after a top-up it re-arms and alerts on the next drop", len(posts) == 4 and "$4.00" in posts[-1][2]["text"])

n.telegram_config = lambda: {"bot_token": "", "chat_id": "", "low_balance_usd": 5.0}
posts.clear()
check("not set up: nothing sent, no crash", n.send_telegram("x")["ok"] is False and posts == [])
n._telegram_post = lambda *a: (_ for _ in ()).throw(OSError("offline"))
n.telegram_config = lambda: {"bot_token": "T", "chat_id": "42", "low_balance_usd": 5.0}
check("Telegram down never raises", n.send_telegram("x")["ok"] is False)
print(f"\nall {passed} checks passed")
