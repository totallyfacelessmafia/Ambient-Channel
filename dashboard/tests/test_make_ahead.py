"""Run: .venv/bin/python dashboard/tests/test_make_ahead.py

make_ahead_until: videos up to a chosen date are made now, later ones wait
for the normal lead time. Projects are faked; nothing real is touched."""
import sys
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

import autopilot as ap
now = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)      # 1:00 AM PT
cfg = {"enabled": True, "days": ["mon", "wed", "fri"], "publish_time": "06:00",
       "timezone": "America/Los_Angeles", "lead_hours": 72}
def proj(d, st="queued"): return {"id": d, "channel_id": "c", "scheduled_date": d, "autopilot_state": st}
projects = [proj(d) for d in ("2027-01-01", "2026-12-30", "2026-12-25", "2026-12-28")]
projects += [proj("2026-12-21", "held"), proj("2026-12-23", "done")]
ap.state.all_projects = lambda: projects
due = lambda **k: ap._due_projects("c", dict(cfg, **k), now=now)

check("normal lead time: nothing is due yet", due() == [], due())
check("through Dec 30: the three December videos, soonest first, never January",
      due(make_ahead_until="2026-12-30") == ["2026-12-25", "2026-12-28", "2026-12-30"], due(make_ahead_until="2026-12-30"))
check("a past date changes nothing", due(make_ahead_until="2026-12-01") == [])
for bad in ("", None, "soon", "2026-13-40"):
    check(f"an unusable date ({bad!r}) changes nothing", due(make_ahead_until=bad) == [])
check("a date absurdly far away is ignored, not obeyed", due(make_ahead_until="2036-12-30") == [])
projects[1]["autopilot_state"] = "held"
check("a held video still waits for the owner", "2026-12-30" not in due(make_ahead_until="2026-12-30"))
check("shells: 8 days normally", ap._shell_horizon(cfg, now) == 8)
check("shells: a near date never shortens that", ap._shell_horizon(dict(cfg, make_ahead_until="2026-12-23"), now) == 8)
jan = ap._upcoming_slots(cfg, ap._shell_horizon(dict(cfg, make_ahead_until="2027-01-29"), now), now)
check("shells: reach the whole of January when asked, and stop there",
      jan[-1] == "2027-01-29" and sum(d.startswith("2027-01") for d in jan) == 13, jan)
print(f"\nall {passed} checks passed")
