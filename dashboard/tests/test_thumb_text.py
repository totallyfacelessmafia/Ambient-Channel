"""Run: .venv/bin/python dashboard/tests/test_thumb_text.py

Thumbnail text: a list learned per channel, a pick that suits the image, and
rules enforced by code. The writer is a fake here (nothing is sent, nothing
is spent), research and thumbnail downloads are stubbed, and every store is
a temp dir."""
import json, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repo root
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-thumbtext-"))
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
    "starter@x.test": {"plan": "starter"}, "other@x.test": {"plan": "starter"}, "owner@x.test": {"plan": "owner"}}}))

def mk_channel(owner, name, **fields):
    c = ch.create_channel(owner); c["channel_name"] = name; c["completed"] = True; c.update(fields)
    ch.save_channel(c["id"], c); return c["id"]

def mk_video(cid, text):
    p = state.create_project(); state.update_project(p["id"], channel_id=cid, title=text); return p["id"]

import generate_assets as ga
ga.load_fal_key = lambda: (_ for _ in ()).throw(AssertionError("fal key must never be loaded in tests"))
import research as rs
import thumb_text as tt
from PIL import Image, ImageDraw

passed = 0
def check(label, cond, info=""):
    global passed
    if not cond:
        print(f"FAIL  {label} {info}"); sys.exit(1)
    passed += 1; print(f"ok    {label}")

# The writer is scripted: each call pops the next answer and records what it was sent.
asked = []
answers = []
class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)
def fake_ask(system, content, schema, label, log=print):
    asked.append({"system": system, "content": content, "schema": schema.__name__})
    if not answers:
        raise AssertionError("the writer was asked more often than the test scripted")
    a = answers.pop(0)
    if isinstance(a, Exception):
        raise a
    return a, 0.03
tt._ask = fake_ask
tt._fetch_image = lambda url: {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}

def picked(*choices):       # (text, from_list)
    return Obj(choices=[Obj(text=t, from_list=f, why=f"because of the image ({t})") for t, f in choices])

dark = tmp / "dark.jpg"; Image.new("RGB", (1280, 720), (14, 20, 34)).save(dark)

# ── A. what fits ───────────────────────────────────────────────────────────
check("the phrases already in use fit", all(tt.fits(t) for t in ("Zero Distractions", "CEO MODE", "Deep Work")))
check("a long line does not fit", not tt.fits("Deep Concentration For Late Nights"))
check("too many words is refused", "words" in tt.why_not("one two three four five"))
check("too short is refused", tt.why_not("ab") != "")
check("a good phrase has no objection", tt.why_not("Night Shift") == "")

# ── B. each channel has its own list ───────────────────────────────────────
cid_old = mk_channel("owner@x.test", "Ultra Focus Zone")
for t in ("Focus Zone", "Deep Chill", "CEO MODE"):
    mk_video(cid_old, t)
check("a channel with videos is seeded from its own words", tt.seed_existing(cid_old) is True)
have = tt.approved(cid_old)
check("its used texts and the original list are approved", {"CEO MODE", "Deep Chill", "Focus Zone", "Locked In"} <= set(have), have)
check("seeding happens once", tt.seed_existing(cid_old) is False and tt.approved(cid_old) == have)

cid_sleep = mk_channel("starter@x.test", "Rain & Sleep", niche="Rain sounds for deep sleep",
                       vibe_tags=["cozy", "calm"], scene_notes="rainy cabin windows at night",
                       music_style="soft rain, distant thunder")
tt.seed_existing(cid_sleep)
check("a new channel in another niche gets none of the focus phrases", tt.approved(cid_sleep) == [])
check("manual suggestions for it are empty too, not the old shared list", ch.suggest_titles(cid_sleep, n=12) == [])
check("an owner's channel defaults to list plus new ideas", tt.mode(cid_old) == "list_plus")
check("a customer's channel defaults to their list only", tt.mode(cid_sleep) == "list_only")

# ── C. order and rest ──────────────────────────────────────────────────────
order = tt.ordered(cid_old)
check("never-used phrases come first, the most recently used last",
      order[-1] == "CEO MODE" and order[-3:] == ["Focus Zone", "Deep Chill", "CEO MODE"] and order[0] == "Locked In", order)
check("manual suggestions follow that order", ch.suggest_titles(cid_old, n=4) == order[:4])
check("recent() is newest first", tt.recent(cid_old)[:3] == ["CEO MODE", "Deep Chill", "Focus Zone"])

# ── D. learning from competitors and the setup answers ─────────────────────
research = {"channels": [
    {"name": "Ultra Focus Zone", "is_own": True, "videos": []},
    {"name": "Sleepy Rain Co", "is_own": False, "videos":
        [{"title": f"Rain {i}", "view_count": v, "thumbnail_url": f"https://img/{i}.jpg"}
         for i, v in enumerate([900000, 40000, 30000, 30000, 28000, 26000, 25000])]},
    {"name": "Storm Cabin", "is_own": False, "videos":
        [{"title": f"Cabin {i}", "view_count": v, "thumbnail_url": f"https://img/c{i}.jpg"}
         for i, v in enumerate([5000, 900, 800, 700, 650])]},
]}
rs.get_research = lambda cid: research if cid == cid_sleep else None
tt.set_phrase(cid_sleep, "Sleep Fast", "rejected")
answers.append(Obj(
    thumbnails_read=[Obj(thumbnail=1, text="RAIN ALL NIGHT"), Obj(thumbnail=2, text="")],
    style="Two or three calm words, title case, promising rest.",
    phrases=[Obj(text=t, why=w) for t, w in [
        ("Rain All Night", "copies thumbnail 1"), ("Cabin Rain", "scene notes"), ("cabin rain", "duplicate"),
        ("Drift Off", "vibe: calm"), ("Sleep Fast", "was rejected"), ("Storm Cabin", "a competitor's name"),
        ("The Softest Rain You Will Ever Hear", "too long"), ("Thunder Hush", "music style"),
        ("Sleepy Rain Co Nights", "contains a competitor's name")]]))
out = tt.learn(cid_sleep, log=lambda m: None)
sent = asked[-1]
texts_sent = " ".join(b["text"] for b in sent["content"] if b["type"] == "text")
check("the writer is shown competitor thumbnails as images", sum(b["type"] == "image" for b in sent["content"]) >= 6)
check("the best performer leads, with how far it beats its channel", "Thumbnail 1: channel \"Sleepy Rain Co\"" in texts_sent and "30.0x" in texts_sent, texts_sent[:200])
check("both competitors are represented, not only the biggest", "Storm Cabin" in texts_sent)
check("the owner's setup answers are sent", "Rain sounds for deep sleep" in texts_sent and "rainy cabin windows" in texts_sent)
check("rejected phrases and competitor names are named as off limits", "Sleep Fast" in texts_sent and "COMPETITOR CHANNEL NAMES" in texts_sent)
suggested = [p["text"] for p in tt.bank(cid_sleep)["phrases"] if p["status"] == "suggested"]
check("usable phrases are stored as suggestions", suggested == ["Rain All Night", "Cabin Rain", "Drift Off", "Thunder Hush"], suggested)
check("a duplicate, a rejected phrase, a too-long one and competitor names are dropped",
      not {"cabin rain", "Sleep Fast", "Storm Cabin", "Sleepy Rain Co Nights"} & set(suggested))
check("nothing is approved without the owner", tt.approved(cid_sleep) == [])
b = tt.bank(cid_sleep)
check("the style, the reason for each phrase and the spend are kept",
      b["style"].startswith("Two or three calm words") and b["phrases"][-1]["why"] == "music style" and b["spend_usd"] == 0.03 and b["learned_at"])
check("learn() reports what it read on the thumbnails", out["thumbnails_read"][0]["text"] == "RAIN ALL NIGHT" and out["read"] >= 6)
check("the other channel's list is untouched", tt.approved(cid_old) == have)

# ── E. picking for one video ───────────────────────────────────────────────
answers.append(picked(("Deep Work", True), ("Flow State", True)))
r = tt.pick(cid_old, dark, log=lambda m: None)
check("the writer's choice from the list is used", r["text"] == "Deep Work" and r["source"] == "writer" and not r["new"], r)
check("the writer was shown the image and only phrases that are rested",
      asked[-1]["content"][0]["type"] == "image" and "CEO MODE" not in json.loads(
          asked[-1]["content"][1]["text"].split("APPROVED LIST (choose from these):\n")[1].split("\n\nUSED ON")[0]))
check("the writer's cost is returned for the ledger", r["cost_usd"] == 0.03)

answers.append(picked(("CEO MODE", True), ("Flow State", True)))
r = tt.pick(cid_old, dark, log=lambda m: None)
check("a phrase used on a recent video is refused even if the writer picks it", r["text"] == "Flow State", r)

answers.append(picked(("Night Office", False), ("Pure Focus", True)))
r = tt.pick(cid_old, dark, log=lambda m: None)
check("list plus new ideas: a new phrase in the same style is accepted", r["text"] == "Night Office" and r["new"], r)
check("and joins the list, marked as picked", any(p["text"] == "Night Office" and p["source"] == "picked" and p["status"] == "approved"
                                                 for p in tt.bank(cid_old)["phrases"]))
tt.set_phrase(cid_old, "Night Office", "rejected")
answers.append(picked(("Night Office", False), ("Pure Focus", True)))
r = tt.pick(cid_old, dark, log=lambda m: None)
check("a phrase the owner removed is never used again", r["text"] == "Pure Focus", r)

tt.set_mode(cid_old, "list_only")
answers.append(picked(("Skyline Hours", False), ("An Idea That Is Far Too Long To Fit", False)))
r = tt.pick(cid_old, dark, log=lambda m: None)
check("list only: new phrases are refused and the next rested phrase is taken", r["source"] == "rotation" and r["text"] in tt.approved(cid_old)
      and r["text"] not in ("CEO MODE", "Deep Chill", "Focus Zone"), r)
check("list only: nothing was added to the list", not tt._find(tt.bank(cid_old), "Skyline Hours"))

answers.append(RuntimeError("Thumbnail text: Claude rate limit hit."))
logs = []
r = tt.pick(cid_old, dark, log=logs.append)
check("when the writer fails the video is not held up", r["source"] == "rotation" and r["text"] == tt.ordered(cid_old)[0], r)
check("and the log says why", any("not available" in l for l in logs), logs)

r = tt.pick(cid_old, tmp / "missing.jpg", log=lambda m: None)
check("a missing image never raises", r["source"] == "rotation" and r["text"])
check("the writer was not asked for a missing image", not answers)

# variety over a run of videos, with no writer at all
cid_run = mk_channel("owner@x.test", "Run")
for t in ("Alpha One", "Beta Two"):
    mk_video(cid_run, t)
tt.seed_existing(cid_run)                      # 2 used + 13 original = 15 approved
tt._ask = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))
seq = []
for _ in range(30):
    text = tt.pick(cid_run, dark, log=lambda m: None)["text"]
    seq.append(text); mk_video(cid_run, text)
gaps = [i - max(j for j in range(i) if seq[j] == seq[i]) for i in range(len(seq)) if seq[i] in seq[:i]]
check("30 videos in a row: no phrase comes back within 10 videos", min(gaps) >= 10, (min(gaps), seq))
check("and every approved phrase gets used", set(seq) == set(tt.approved(cid_run)), set(tt.approved(cid_run)) - set(seq))
tt._ask = fake_ask

# a customer who has not approved anything yet
answers.append(picked(("Cabin Rain", True)))
r = tt.pick(cid_sleep, dark, log=lambda m: None)
check("with nothing approved yet, a phrase learned for this channel is used, not a placeholder", r["text"] == "Cabin Rain", r)
cid_empty = mk_channel("starter@x.test", "Quiet Hours")
r = tt.pick(cid_empty, dark, log=lambda m: None)
check("with no list at all, the channel's own name is used", r["text"] == "Quiet Hours" and r["source"] == "rotation", r)

# ── F. where the text goes ─────────────────────────────────────────────────
busy_top = Image.new("RGB", (1280, 720), (12, 16, 28)); d = ImageDraw.Draw(busy_top)
for x in range(0, 1280, 14):
    d.rectangle([x, 60, x + 7, 300], fill=(245, 245, 245))
busy_top_path = tmp / "busy_top.jpg"; busy_top.save(busy_top_path)
check("on an even image the text stays at the top (house style)", tt.best_position(dark, "Deep Work") == "top")
check("a bright, busy top moves the text to a calm dark band", tt.best_position(busy_top_path, "Deep Work") in ("middle", "bottom"),
      tt.best_position(busy_top_path, "Deep Work"))
check("an unreadable image falls back to the top", tt.best_position(tmp / "missing.jpg", "Deep Work") == "top")

# ── G. autopilot uses it ───────────────────────────────────────────────────
import autopilot as ap, youtube_upload as yu, notifications
import channel_manager as cm    # the manager has its own suite; these runs test other things
cm.image_gate = cm.upload_gate = lambda pid, log=print: {"ok": True}
yu.is_connected = lambda cid="": True
notifications.notify_scheduled = lambda pid: {"ok": True}
notifications.notify_failed = lambda pid, r: {"ok": True}
titles = []
def f_step1(pid): state.update_project(pid, candidate_images=[str(busy_top_path)], status="idle")
def f_select(pid, chosen): state.update_project(pid, files={"background": str(dark), "raw_image": str(busy_top_path)}, status="idle")
def f_title(pid, title, pos): titles.append((title, pos)); state.update_project(pid, title=title, status="idle")
def f_slot(pid, slot, model):
    f = tasks.OUTPUT_DIR / f"{pid}_loop_a.mp4"; f.write_bytes(b"x")
    state.update_project(pid, status="idle", files={"loop_a": str(f), "loop": str(f)}, loop_checks={"a": {"ok": True, "summary": "ok", "reasons": []}})
tasks._run_step1, tasks._run_step1_select, tasks._run_step1_set_title, tasks._run_step2_slot = f_step1, f_select, f_title, f_slot
tasks._run_step3 = lambda pid: state.update_project(pid, files={"final_video": "x"}, status="idle")
tasks._run_step4_seo = lambda pid: state.update_project(pid, status="idle")
tasks._run_step4_upload = lambda pid: state.update_project(pid, youtube={"upload_status": "done"}, status="done")
cid_ap = mk_channel("owner@x.test", "Autopilot Ch")
c = ch.get_channel(cid_ap); c["autopilot"] = dict(c["autopilot"], fresh_tracks=0); ch.save_channel(cid_ap, c)
for t in ("Deep Work", "Flow State", "Locked In"):
    tt.set_phrase(cid_ap, t, "approved")
answers.append(picked(("Flow State", True)))
p = state.create_project(); state.update_project(p["id"], channel_id=cid_ap)
ok = ap.run_project(p["id"]); p = state.get_project(p["id"])
check("autopilot puts the picked phrase on the thumbnail", ok and titles[-1][0] == "Flow State" and p["title"] == "Flow State", titles)
check("and places it where it reads on that image", titles[-1][1] in ("middle", "bottom"), titles[-1])
check("the writer's cost is in the video's ledger", any(e["stage"] == "thumb_text" and e["est_cost"] == 0.03 for e in p["ledger"]), p.get("ledger"))
check("the reason is kept with the video", p["thumb_text"]["source"] == "writer" and "because of the image" in p["thumb_text"]["why"])
check("the reason is in the project log", any("Thumbnail text: \"Flow State\"" in l for l in p["task"]["log"]))

# ── H. Channel Setup routes ────────────────────────────────────────────────
import app as appmod
app = appmod.app
app.config["TESTING"] = True
client = app.test_client()
def login(user, cid):
    with client.session_transaction() as s:
        s["user"] = user; s["channel_id"] = cid
login("starter@x.test", cid_sleep)
base = f"/api/channel/{cid_sleep}/thumb-text"
j = client.get(base).get_json()
check("the list loads: suggestions with reasons, nothing approved", j["ok"] and [s["text"] for s in j["suggested"]]
      == ["Rain All Night", "Cabin Rain", "Drift Off", "Thunder Hush"] and j["suggested"][3]["why"] == "music style" and j["approved"] == [], j)
check("it carries what works in the niche", j["style"].startswith("Two or three calm words") and j["mode"] == "list_only")
j = client.post(base + "/phrase", data={"action": "keep", "text": "Cabin Rain"}).get_json()
check("keeping a suggestion approves it", [a["text"] for a in j["approved"]] == ["Cabin Rain"] and len(j["suggested"]) == 3)
j = client.post(base + "/phrase", data={"action": "reject", "text": "Rain All Night"}).get_json()
check("removing a suggestion takes it off the page", "Rain All Night" not in [s["text"] for s in j["suggested"]])
j = client.post(base + "/phrase", data={"action": "add", "text": "  Storm  Watch "}).get_json()
check("the owner's own phrase is added, tidied", "Storm Watch" in [a["text"] for a in j["approved"]], j["approved"])
j = client.post(base + "/phrase", data={"action": "add", "text": "A Phrase That Is Much Too Long For A Thumbnail"}).get_json()
check("a phrase that cannot fit is refused with the reason", not j["ok"] and "words" in j["error"], j)
j = client.post(base + "/mode", data={"mode": "list_plus"}).get_json()
check("the mode can be changed", j["ok"] and j["mode"] == "list_plus" and tt.mode(cid_sleep) == "list_plus")
check("an unknown mode is refused", client.post(base + "/mode", data={"mode": "anything"}).status_code == 400)
client.post(base + "/mode", data={"mode": "list_only"})

j = client.post(base + "/learn").get_json()
check("a customer cannot rerun paid learning within a day", not j["ok"] and "less than a day ago" in j["error"], j)
started = []
tt.start_learning = lambda cid: started.append(cid) or True
tt._update(cid_sleep, lambda d: d.update(learned_at="2026-01-01T00:00:00"))
j = client.post(base + "/learn").get_json()
check("after a day it can be run again", j["ok"] and started == [cid_sleep])
check("saving Channel Setup under test never starts a paid learning run", appmod._maybe_learn_thumb_text(cid_empty) is False)

yu.is_connected = lambda cid="": True
j = client.post(f"/api/channel/{cid_sleep}/autopilot",
                data={"enabled": "1", "days": "mon,wed", "publish_time": "06:00", "timezone": "UTC"}).get_json()
check("a schedule cannot start on a list-only channel with too few approved phrases",
      not j["ok"] and "Approve at least 6 thumbnail phrases" in j["error"], j)

tt._update(cid_sleep, lambda d: d.update(learning={"running": False, "error": "Thumbnail text: Claude API error 529: overloaded"}))
j = client.get(base).get_json()
check("a customer sees the failure without the supplier's name", j["error"] and "claude" not in j["error"].lower(), j["error"])
html = client.get("/onboarding").get_data(as_text=True)
check("Channel Setup shows the Thumbnail Text section", "Thumbnail Text" in html and 'id="tt-approved"' in html)

login("other@x.test", mk_channel("other@x.test", "Other"))
check("another account cannot read this channel's list", client.get(base).status_code == 403)
check("or change it", client.post(base + "/phrase", data={"action": "add", "text": "Intruder"}).status_code == 403)

# A phrase that already appears in a recent YouTube title would get the finished video held (Dec 25, 2026).
cid_t = mk_channel("titles@x.test", "Titles")
for t in ("Dark Mode", "Night Shift", "Stay Sharp"):
    tt.set_phrase(cid_t, t, "approved")
old_vid = mk_video(cid_t, "Deep Work")
state.update_project(old_vid, scheduled_date="2026-11-23",
                     seo={"title": "Music to Concentrate | Deep Work | Minimal Dark Mode Workspace (2 Hours)"})
tt._ask = fake_ask
answers.append(picked(("Dark Mode", True), ("Night Shift", True)))
check("a phrase already inside a recent title is not picked",
      tt.pick(cid_t, busy_top_path, log=lambda m: None)["text"] == "Night Shift")
tits = tt._in_recent_titles(cid_t)
check("titles are matched on whole words, in any casing",
      tt._titled_already("DARK MODE", tits) and not tt._titled_already("Dark Mod", tits)
      and not tt._titled_already("Workspace Music", tits))
check("a video's own title does not block its phrase",
      not tt._titled_already("Dark Mode", tt._in_recent_titles(cid_t, old_vid)))
for t in tt.approved(cid_t):
    if t != "Dark Mode":
        tt.set_phrase(cid_t, t, "removed")
answers.append(picked(("Dark Mode", True)))
check("a list with nothing else left still gives a phrase",
      tt.pick(cid_t, busy_top_path, log=lambda m: None)["text"] == "Dark Mode")

print(f"\n{passed} checks passed")
