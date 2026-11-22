"""Run: .venv/bin/python dashboard/tests/test_branding.py

Customers never see a supplier's name or what a clip costs us; the operator
account sees everything. Checked at three levels: the text scrubber against
the real messages the pipeline writes, the customer-safe project copy, and
every page and JSON reply a customer can load (sandboxed stores, no spend)."""
import json, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repo root
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-branding-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tiers, tasks
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
tasks.OUTPUT_DIR = tmp / "generated"; tasks.OUTPUT_DIR.mkdir()
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {
    "starter@x.test": {"plan": "starter"}, "pro@x.test": {"plan": "pro"}, "owner@x.test": {"plan": "owner"}}}))

def mk_channel(owner, name):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True
    ch.save_channel(c["id"], c); return c["id"]
cid_st, cid_pro, cid_own = mk_channel("starter@x.test", "S"), mk_channel("pro@x.test", "P"), mk_channel("owner@x.test", "O")

import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
import youtube_upload as yu
yu.is_connected = lambda cid="": True
import branding

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

# Any of these in something a customer receives is a leak.
VENDOR = re.compile(r"seedance|kling|hailuo|minimax|bytedance|\bfal\b|fal\.ai|stable audio|beatoven|\bsuno\b|"
                    r"\bflux\b|aurasr|\bclaude\b|anthropic|camera_fixed|\$0\.\d\d|\$1\.24", re.I)
leaks = lambda text: sorted(set(m.group(0).lower() for m in VENDOR.finditer(text or "")))

# ── A. the scrubber, on messages the pipeline really writes ────────────────
REAL = [
    "[12:00:01] Slot A " + chr(0x2014) + " Seedance v1 Lite (~$0.36, camera_fixed)" + chr(0x2026),
    "  Uploading image to fal.ai for Seedance v1 Pro (~$1.24, camera_fixed, 1080p)...",
    "  Animating with Hailuo-02 Pro (~$0.48)...",
    "  Raw clip   : ab12cd34_loop_a_raw.mp4  (10s, seedance_lite)",
    "  Generating 4 images via fal.ai FLUX 1.1 Pro Ultra...",
    "  WARNING: FLUX Ultra failed (timeout) " + chr(0x2014) + " falling back to FLUX Pro.",
    "  Upscaling 2x via Clarity (AI detail enhancement)...",
    "  WARNING: Clarity upscaler failed (502) " + chr(0x2014) + " trying AuraSR...",
    "Upscale failed: fal.ai upscalers returned no image.",
    "fal.ai balance exhausted. Top up at: fal.ai/dashboard/billing",
    "Stable Audio: generating 5 tracks (190 s each)",
    "  Generating track via Stable Audio 2.5 (190s, seed=42)...",
    "No tracks were generated. Check fal.ai balance and logs.",
    "SEO writer: Claude rate limit hit. Try again in a minute.",
    "SEO writer: could not reach the Claude API (timeout).",
    "TikTok captions: Claude rejected the API key. Check ANTHROPIC_API_KEY.",
    "Kling v1.6 Standard (~$0.25) animation failed: 500 from https://fal.run/fal-ai/kling-video/v1.6",
    "AUTOPILOT: plan doesn't include the configured model " + chr(0x2014) + " using seedance_lite.",
]
for line in REAL:
    out = branding.client_text(line)
    check(f"scrubbed: {out[:74]}", not leaks(out) and out.strip(), (line, out, leaks(out)))

check("a balance problem reads as ours, not the customer's",
      branding.client_text("fal.ai balance exhausted. Top up at: fal.ai/dashboard/billing")
      == "Generation is paused on our side. Please try again shortly.")
check("model names become the plan's own names",
      branding.client_text("Animating with Seedance v1 Lite (~$0.36, camera_fixed)...") == "Animating with the Standard loop model...")
check("a sentence that now starts with the replacement is capitalised",
      branding.client_text("[12:00:01] Stable Audio done. 5/5 tracks saved").startswith("[12:00:01] The music generator done."))
for keep in ("Title set: Mental Clarity", "Loop check passed: camera still (zoom 0.04%), loop point clean",
             "Uploading to YouTube" + chr(0x2026), "Scheduled for: 2026-10-05T13:00:00Z", "Flux State is ready"):
    check(f"left alone: {keep[:50]}", branding.client_text(keep) == keep, branding.client_text(keep))
check("non-text passes through", branding.client_text(None) is None and branding.client_text("") == "")

# ── B. who sees what ───────────────────────────────────────────────────────
check("only the Owner plan sees suppliers", branding.sees_vendors("owner@x.test")
      and not branding.sees_vendors("starter@x.test") and not branding.sees_vendors("pro@x.test") and not branding.sees_vendors(""))
check("Starter is offered one neutral choice", branding.loop_options("starter@x.test") == [("standard", "Standard")],
      branding.loop_options("starter@x.test"))
check("Pro is offered three neutral choices",
      [v for v, _ in branding.loop_options("pro@x.test")] == ["standard", "premium", "plus"]
      and not leaks(json.dumps(branding.loop_options("pro@x.test"))), branding.loop_options("pro@x.test"))
check("the operator is offered the real names with our prices",
      ("seedance_lite", ga.AI_VIDEO_MODELS["seedance_lite"]["label"]) in branding.loop_options("owner@x.test"))
check("aliases resolve to the real ids; real ids pass through",
      [branding.resolve_loop(v) for v in ("standard", "plus", "premium", "seedance_pro", "nonsense")]
      == ["seedance_lite", "hailuo_pro", "seedance_pro", "seedance_pro", "nonsense"])
check("no display name for a customer names a supplier", not leaks(json.dumps(branding.loop_names("starter@x.test"))))

# ── C. the customer-safe project copy ─────────────────────────────────────
def mk_project(cid, **kw):
    p = state.create_project(); state.update_project(p["id"], channel_id=cid, title="Deep Work", **kw); return p["id"]

dirty = dict(
    step=2,
    files={"background": str(tmp / "bg.jpg"), "loop_a": str(tasks.OUTPUT_DIR / "x_loop_a.mp4"), "loop_a_model": "seedance_lite"},
    task={"log": REAL, "error": "fal.ai balance exhausted. Top up at: fal.ai/dashboard/billing"},
    quality={"warnings": ["[flux_ultra] FLUX Ultra fallback, candidates at reduced resolution"]},
    youtube={"upload_error": "Claude API error 529"},
    loop_checks={"a": {"ok": False, "summary": "The picture zooms in 2.0% during the clip", "reasons": ["The picture zooms in 2.0% during the clip"]}},
    ledger=[{"stage": "loop", "detail": "seedance_lite (attempt 1)", "est_cost": 0.36}], ledger_total=0.36,
)
pid = mk_project(cid_st, **dirty)
stored = state.get_project(pid)
view = branding.project_view(stored, "starter@x.test")
check("customer copy carries no supplier name or price", not leaks(json.dumps(view)), leaks(json.dumps(view)))
check("customer copy has no cost ledger", "ledger" not in view and "ledger_total" not in view)
check("the loop model is its alias", view["files"]["loop_a_model"] == "standard")
check("the loop check reasons are kept", view["loop_checks"]["a"]["reasons"] == ["The picture zooms in 2.0% during the clip"])
check("the stored project is not modified", state.get_project(pid) == stored and "seedance_lite" in json.dumps(stored))
check("the operator gets the project untouched", branding.project_view(stored, "owner@x.test") is stored)

# ── D. everything a customer can load ─────────────────────────────────────
import app as appmod
app = appmod.app
app.config["TESTING"] = True
client = app.test_client()
def login(user, cid):
    with client.session_transaction() as s:
        s["user"] = user; s["channel_id"] = cid

def visible(html):
    """Page text a person reads: tags, scripts and styles removed."""
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)

login("starter@x.test", cid_st)
pid_run = mk_project(cid_st, step=2, status="running",
                     files={"background": str(tmp / "bg.jpg")},
                     task={"running": True, "step_running": 2, "log": REAL, "error": None})
pid_img = mk_project(cid_st, step=1, status="running", task={"running": True, "step_running": 1, "log": REAL[:6], "error": None})
pid_s3  = mk_project(cid_st, step=3, files={"background": str(tmp / "bg.jpg"), "loop": str(tasks.OUTPUT_DIR / "x_loop_a.mp4"),
                                           "loop_a": str(tasks.OUTPUT_DIR / "x_loop_a.mp4"), "loop_a_model": "kling_v16"})
anon = app.test_client()   # the public page, as a visitor who is not signed in
r = anon.get("/home")
check("public home page loads", r.status_code == 200, r.status_code)
check("public home page shows no supplier name", not leaks(visible(r.get_data(as_text=True))), leaks(visible(r.get_data(as_text=True))))

pages = ["/", "/schedule", "/videos", "/billing", "/images", "/onboarding", "/research",
         f"/project/{pid}", f"/project/{pid_run}", f"/project/{pid_img}", f"/project/{pid_s3}"]
for path in pages:
    r = client.get(path)
    body = r.get_data(as_text=True)
    check(f"customer page {path[:28]} loads", r.status_code == 200, r.status_code)
    check(f"customer page {path[:28]} shows no supplier name or price", not leaks(visible(body)), leaks(visible(body)))
    if path in ("/schedule",) or path.startswith("/project/"):
        options = re.findall(r'<option value="([^"]*)"', body)
        check(f"customer page {path[:28]} sends no supplier id in its choices", not leaks(" ".join(options)), options)

for path in (f"/api/project/{pid}", f"/api/project/{pid_run}", f"/project/{pid_run}/status", f"/project/{pid}/status"):
    body = client.get(path).get_data(as_text=True)
    check(f"customer JSON {path[:34]} carries no supplier name", not leaks(body), leaks(body))
api = client.get(f"/api/project/{pid}").get_json()
check("panel JSON gives the neutral choices", api["loop_model_options"] == [["standard", "Standard"]] and api["default_loop_model"] == "standard", api.get("loop_model_options"))

html = client.get("/schedule").get_data(as_text=True)
check("customer schedule page talks in plan videos, not our cost", "var SHOW_COSTS = false" in html and "var BASE_COST  = 0" in html)
check("customer home page hides our cost per video", "Avg cost per video" not in client.get("/").get_data(as_text=True)
      and "per video " + chr(183) not in visible(client.get("/").get_data(as_text=True)))

# a customer's browser sends the alias; the server runs the real model
started = {}
tasks.start_step2_slot = lambda pid, slot, model: started.update(model=model) or True
pid_go = mk_project(cid_st, step=2, files={"background": str(tmp / "bg.jpg")})
j = client.post(f"/project/{pid_go}/step2/start", data={"model": "standard"}).get_json()
check("the alias from a customer starts the real model", j["ok"] and started["model"] == "seedance_lite", (j, started))
j = client.post(f"/project/{pid_go}/step2/start", data={"model": "premium"}).get_json()
check("an alias outside the plan is refused without naming it", not j["ok"] and not leaks(j["error"]), j)
j = client.post(f"/api/channel/{cid_st}/autopilot", data={"loop_model": "standard", "fresh_tracks": "3"}).get_json()
check("the schedule accepts the alias and stores the real id",
      j["ok"] and ch.get_channel(cid_st)["autopilot"]["loop_model"] == "seedance_lite" and j["autopilot"]["loop_model"] == "standard", j)

# ── E. the operator still sees the real thing ─────────────────────────────
login("owner@x.test", cid_own)
pid_o = mk_project(cid_own, status="error", **dirty)   # the page shows task.error only in the error state
html = client.get(f"/project/{pid_o}").get_data(as_text=True)
check("operator project page shows the real model and price", "Seedance v1 Lite (~$0.36, camera_fixed)" in html)
check("operator sees the real error", "fal.ai balance exhausted" in html)
check("operator panel JSON has real ids", client.get(f"/api/project/{pid_o}").get_json()["files"]["loop_a_model"] == "seedance_lite")
html = client.get("/schedule").get_data(as_text=True)
check("operator schedule page shows costs", "var SHOW_COSTS = true" in html and 'data-cost="0.36"' in html)

# ── F. emails ─────────────────────────────────────────────────────────────
import notifications
sent = []
notifications.is_configured = lambda: True
notifications.send = lambda to, subject, html, text="": sent.append((to, subject, html, text)) or {"ok": True}
notifications.notify_failed(pid, "fal.ai balance exhausted. Top up at: fal.ai/dashboard/billing")
check("a customer's failure email names no supplier", sent and not leaks(sent[-1][2] + sent[-1][3]), leaks(sent[-1][2] + sent[-1][3]))
state.update_project(pid, youtube={"scheduled_publish_at": "2026-10-30T13:00:00Z"})
notifications.notify_scheduled(pid)
check("a customer's review email names no supplier", not leaks(sent[-1][2] + sent[-1][3]), leaks(sent[-1][2] + sent[-1][3]))
notifications.notify_failed(pid_o, "fal.ai balance exhausted. Top up at: fal.ai/dashboard/billing")
check("the operator's failure email keeps the real reason", "fal.ai balance exhausted" in sent[-1][3])

print(f"\n{passed} checks passed")
