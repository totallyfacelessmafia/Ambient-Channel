"""Run: .venv/bin/python dashboard/tests/test_plans.py

Two things the strategy plan needs: images that can be set aside without
being deleted, and a plan per publish date (title, thumbnail text, scene,
series) that the unattended run follows. Sandboxed: temp stores, fake
stages, no Claude, no YouTube, no spend."""
import json, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-plans-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tasks, image_library as il
ch._CHANNELS_FILE = tmp / "channels.json"; ch._ROOT = tmp; ch._STYLE_REFS_BASE = tmp / "style_refs"
ch.music_library_file = lambda cid: tmp / f"music_library_{cid}.json"
ch.image_library_file = lambda cid: tmp / f"image_library_{cid}.json"
state._PROJECTS_FILE = tmp / "projects.json"
ml._SEEDS_FILE = tmp / "music_seeds.json"
auth._USERS_FILE = tmp / "users.json"
tasks.OUTPUT_DIR = tmp / "generated"; tasks.OUTPUT_DIR.mkdir()
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {"owner@x.test": {"plan": "owner"}}}))

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

def mk_channel(owner, name, **autopilot_cfg):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True
    if autopilot_cfg:
        c["autopilot"] = dict(ch._channel_default()["autopilot"], **autopilot_cfg)
    ch.save_channel(c["id"], c); return c["id"]

from PIL import Image
def png(name, color=(20, 30, 50)):
    f = tasks.OUTPUT_DIR / name; Image.new("RGB", (2752, 1548), color).save(f); return f

# ── A. archiving images ───────────────────────────────────────────────────
cid = mk_channel("owner@x.test", "Archive Ch")
imgs = [png("pool_candidate_1.jpg"), png("pool_candidate_2.jpg"), png("pool_candidate_3.jpg")]
il.add_batch(cid, "ocean batch", imgs)
check("three images waiting", il.available(cid, tasks.OUTPUT_DIR) == ["pool_candidate_1.jpg", "pool_candidate_2.jpg", "pool_candidate_3.jpg"])
il.archive_image(cid, "pool_candidate_1.jpg", "ocean scene; the plan moved to desk-first offices")
check("an archived image leaves the pool", il.available(cid, tasks.OUTPUT_DIR) == ["pool_candidate_2.jpg", "pool_candidate_3.jpg"])
check("and keeps its file", imgs[0].exists())
check("the reason is kept", il.archived(cid)["pool_candidate_1.jpg"]["why"].startswith("ocean scene"))
check("a video does not take an archived image", il.take_next(cid, tasks.OUTPUT_DIR).name == "pool_candidate_2.jpg")
il.unarchive_image(cid, "pool_candidate_1.jpg")
check("restoring puts it back in its place", il.available(cid, tasks.OUTPUT_DIR) == ["pool_candidate_1.jpg", "pool_candidate_3.jpg"] and not il.archived(cid))
il.archive_image(cid, "pool_candidate_3.jpg", "x")
il.delete_image(cid, "pool_candidate_3.jpg", tasks.OUTPUT_DIR)
check("deleting an archived image clears it everywhere", not il.archived(cid) and not imgs[2].exists())
check("an index written before archiving existed still loads", "archived" in il._default())

import app as appmod
app = appmod.app; app.config["TESTING"] = True
appmod._maybe_seed_music = lambda *a, **k: None
appmod._maybe_learn_thumb_text = lambda *a, **k: None
client = app.test_client()
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid
with app.test_request_context():
    from flask import url_for
    LIB = url_for("image_library_page")
j = client.post("/images/archive", data={"filename": "pool_candidate_1.jpg", "why": "set aside from the page"}).get_json()
check("the page can archive an image", j["ok"] and j["archived"] == 1 and il.available(cid, tasks.OUTPUT_DIR) == [])
html = client.get(LIB).get_data(as_text=True)
check("the Image Library shows the archived section with a Restore button",
      "Archived" in html and 'data-action="restore"' in html and "set aside from the page" in html)
check("the archived image is not offered as a waiting image", 'data-img="pool_candidate_1.jpg" data-action="archive"' not in html)
check("waiting images get an Archive button", 'data-action="archive"' in html)
j = client.post("/images/unarchive", data={"filename": "pool_candidate_1.jpg"}).get_json()
check("the page can restore it", j["ok"] and il.available(cid, tasks.OUTPUT_DIR) == ["pool_candidate_1.jpg"])
r = client.post("/images/archive", data={"filename": "not_here.jpg"})
check("an image from another library cannot be archived", r.status_code == 404)

# ── B. the plan a date carries ────────────────────────────────────────────
import autopilot as ap
PLAN = {"title": "Deep Work Music | CEO Mode | Night Office (2 Hours)", "thumb_text": "CEO MODE",
        "scene": "Night Office", "series": "CEO Mode"}
cfg = {"planned": {"2026-10-14": PLAN}}
check("a dated plan is found by the project's publish date", ap._plan_for(cfg, {"scheduled_date": "2026-10-14"}) == PLAN)
check("another date has no plan", ap._plan_for(cfg, {"scheduled_date": "2026-10-16"}) == {})
check("a plan on the project itself wins field by field",
      ap._plan_for(cfg, {"scheduled_date": "2026-10-14", "plan": {"thumb_text": "LOCK IN", "scene": ""}})["thumb_text"] == "LOCK IN"
      and ap._plan_for(cfg, {"scheduled_date": "2026-10-14", "plan": {"thumb_text": "LOCK IN"}})["scene"] == "Night Office")
check("blank fields are dropped", ap._plan_for({"planned": {"d": {"title": "  ", "series": "A"}}}, {"scheduled_date": "d"}) == {"series": "A"})

import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
import youtube_upload as yu
yu.is_connected = lambda cid="": True
yu.upload_video = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no real upload in tests"))
import notifications
notifications.notify_failed    = lambda pid, reason: {"ok": True}
notifications.notify_scheduled = lambda pid: {"ok": True}
import thumb_text
thumb_text._ask = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no writer in tests"))
import channel_manager as cm    # the manager has its own suite; these runs test other things
cm.image_gate = cm.upload_gate = lambda pid, log=print: {"ok": True}

seen = {"titles": []}
def f_step1(pid):
    state.update_project(pid, candidate_images=[str(tmp / "c1.jpg")], title_suggestions=["Deep Focus"], status="idle")
def f_select(pid, chosen):
    bg = tmp / f"{pid}_bg.jpg"; bg.write_bytes(b"jpg")
    state.update_project(pid, files={"background": str(bg)}, status="idle")
def f_title(pid, title, pos):
    seen["titles"].append((title, pos)); state.update_project(pid, title=title, status="idle")
def f_slot(pid, slot, model):
    f = tasks.OUTPUT_DIR / f"{pid}_loop_a.mp4"; f.write_bytes(b"mp4")
    state.update_project(pid, status="idle", files={"loop_a": str(f), "loop": str(f), "loop_a_model": model},
                         loop_checks={"a": {"ok": True, "reasons": [], "summary": "ok"}})
def f_build(pid):
    state.update_project(pid, files={"final_video": str(tmp / f"{pid}_1hr.mp4")}, status="idle")
def f_seo(pid):
    state.update_project(pid, seo={"title": "T", "generated": True}, status="idle")
def f_upload(pid):
    state.update_project(pid, youtube={"upload_status": "done", "video_id": "FAKE"}, status="done")
tasks._run_step1, tasks._run_step1_select, tasks._run_step1_set_title = f_step1, f_select, f_title
tasks._run_step2_slot, tasks._run_step3 = f_slot, f_build
tasks._run_step4_seo, tasks._run_step4_upload = f_seo, f_upload

cid_p = mk_channel("owner@x.test", "Plan Ch", fresh_tracks=0, planned={"2026-10-14": PLAN})
c = ch.get_channel(cid_p); c["scene_notes"] = "dark office at night"; ch.save_channel(cid_p, c)
for t in ("Zero Distractions", "Focus Zone", "Deep Work", "Dark Mode", "Flow State", "Night Shift"):
    thumb_text.set_phrase(cid_p, t, "approved")
pr = state.create_project(); state.update_project(pr["id"], channel_id=cid_p, scheduled_date="2026-10-14", autopilot_state="queued")
ok = ap.run_project(pr["id"]); pr = state.get_project(pr["id"])
check("the run finishes", ok and pr["autopilot_state"] == "done")
check("the thumbnail text follows the plan", seen["titles"][-1][0] == "CEO MODE" and seen["titles"][-1][1] in ("top", "middle", "bottom"), seen)
check("the plan and series are kept on the video", pr["plan"] == PLAN and pr["series"] == "CEO Mode")
check("the planned scene does not override the channel style (2026-11-21 restore)", "Night Office" not in (pr.get("generation") or {}).get("prompt", ""), pr.get("generation"))
check("the planned phrase joins the channel's list", any(t.lower() == "ceo mode" for t in thumb_text.approved(cid_p)))
check("the log says the plan was followed", any("following the plan" in l for l in pr["task"]["log"]) and any("thumbnail text follows the plan" in l for l in pr["task"]["log"]))

pr2 = state.create_project(); state.update_project(pr2["id"], channel_id=cid_p, scheduled_date="2026-10-16", autopilot_state="queued")
ap.run_project(pr2["id"]); pr2 = state.get_project(pr2["id"])
check("a date without a plan is made as usual", seen["titles"][-1][0] != "CEO MODE" and not pr2.get("plan") and not (pr2.get("generation") or {}).get("prompt"))

pr3 = state.create_project(); state.update_project(pr3["id"], channel_id=cid_p, scheduled_date="2026-10-16", autopilot_state="queued", plan={"thumb_text": "X"})
ap.run_project(pr3["id"]); pr3 = state.get_project(pr3["id"])
check("planned thumbnail text that cannot be drawn falls back to the list", seen["titles"][-1][0] != "X" and any("cannot be used" in l for l in pr3["task"]["log"]))

# the planned title decides the SEO title
import seo_generator as sg, seo_research as sr
c = ch.get_channel(cid_p); c.update(title_lead="Deep Work Music", title_no_year=True); ch.save_channel(cid_p, c); c = ch.get_channel(cid_p)
ev = sr.build_evidence(cid_p, c, pr, {})
check("the writer is told the fixed title and the series", ev["this_video"]["fixed_title"] == PLAN["title"] and ev["this_video"]["series"] == "CEO Mode")
check("and what to do with it", "fixed_title" in sg.SYSTEM_PROMPT and "unchanged" in sg.SYSTEM_PROMPT)
draft = sg.SeoDraft(title="Something Else 2026 (1 Hour)", alt_titles=["Alt One (1 Hour)", "Alt Two"], description_body="Body.",
                    hashtags=["#a", "#b", "#c"], tags=["t"], rationale="r")
out = sg.assemble(draft, dict(pr, song_config={"target_minutes": 120}), c)
check("the planned title is the title", out["title"] == PLAN["title"], out["title"])
check("the writer's own title becomes an alternative, held to the rules", out["alt_titles"][0] == "Deep Work Music | Something Else (2 Hours)", out["alt_titles"])

# ── C. the route and the Schedule page ────────────────────────────────────
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid_p
post = lambda **d: client.post(f"/api/channel/{cid_p}/plan", data=d).get_json()
j = post(date="2026-10-16", title="Deep Work Music | Late Night | Dark Mode (2 Hours)", thumb_text="DARK MODE", series="Late Night")
check("a plan is saved for a date", j["ok"] and ch.get_channel(cid_p)["autopilot"]["planned"]["2026-10-16"] == {"title": "Deep Work Music | Late Night | Dark Mode (2 Hours)", "thumb_text": "DARK MODE", "series": "Late Night"}, j)
check("the earlier plan is untouched", ch.get_channel(cid_p)["autopilot"]["planned"]["2026-10-14"] == PLAN)
check("a bad date is refused", not post(date="Oct 16", title="x")["ok"])
check("thumbnail text that cannot be drawn is refused", not post(date="2026-10-19", thumb_text="X")["ok"])
html = client.get("/schedule").get_data(as_text=True)
check("the Schedule page lists the plans", "Planned videos" in html and "Deep Work Music | Late Night | Dark Mode (2 Hours)" in html and "Thumbnail: DARK MODE" in html)
sh = state.create_project(); state.update_project(sh["id"], channel_id=cid_p, scheduled_date="2026-10-16", autopilot_state="queued")
html = client.get("/schedule").get_data(as_text=True)
check("a waiting video shows its planned title in the queue", sh["id"] in html and html.count("Deep Work Music | Late Night | Dark Mode (2 Hours)") >= 2, html.count("Deep Work Music | Late Night | Dark Mode (2 Hours)"))
j = post(date="2026-10-16", clear="1")
check("a plan can be removed", j["ok"] and "2026-10-16" not in ch.get_channel(cid_p)["autopilot"]["planned"])
r = client.post(f"/api/channel/{cid}/plan", data={"date": "2026-10-16", "title": "x"})
check("another channel of the same owner is fine, a stranger's is not", r.get_json()["ok"])
with client.session_transaction() as s:
    s["user"] = "stranger@x.test"
(tmp / "users.json").write_text(json.dumps({"secret_key": "test-secret", "users": {"owner@x.test": {"plan": "owner"}, "stranger@x.test": {"plan": "free"}}}))
r = client.post(f"/api/channel/{cid_p}/plan", data={"date": "2026-10-16", "title": "x"})
check("a stranger cannot plan someone else's channel", r.status_code in (403, 404, 302), r.status_code)

print(f"\nall {passed} checks passed")
