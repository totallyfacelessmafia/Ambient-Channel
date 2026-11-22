"""Run: .venv/bin/python dashboard/tests/test_title_rules.py

A channel's standing title rules: a lead phrase every title opens with, no
calendar year, an optional title shape. The writer is told them in the
evidence pack and the assembler holds the finished title to them. Sandboxed:
temp stores, no Claude call, no YouTube."""
import json, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "UltraFocusZone_Automation"))
tmp = Path(tempfile.mkdtemp(prefix="ambihub-titles-"))
print("sandbox:", tmp)

import channels as ch, state, auth, music_library as ml, tasks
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

import seo_generator as sg, seo_research as sr

R = {"lead": "Deep Work Music", "no_year": True, "pattern": "{lead} | {scene} | {description} ({length})"}
fix = lambda t, rules=R, label="2 Hours": sg._apply_title_rules(t, rules, label)

check("a title in the old style gets the lead, loses the year and states the real length",
      fix("Music for Deep Work — Absolute Focus 2026 (1 Hour)") == "Deep Work Music | Music for Deep Work — Absolute Focus (2 Hours)",
      fix("Music for Deep Work — Absolute Focus 2026 (1 Hour)"))
check("a title already in the style is left alone", fix("Deep Work Music | CEO Mode | Night Penthouse Office (2 Hours)") == "Deep Work Music | CEO Mode | Night Penthouse Office (2 Hours)")
check("the lead keeps the channel's own casing", fix("deep work music | CEO Mode | Night Office (2 Hours)").startswith("Deep Work Music |"))
check("a wrong length is corrected", fix("Deep Work Music — Dark Mode | Night Ambient (1 Hour)") == "Deep Work Music — Dark Mode | Night Ambient (2 Hours)")
check("a year in the middle goes, and the separators heal", fix("Deep Work Music | 2026 | Night Office") == "Deep Work Music | Night Office (2 Hours)", fix("Deep Work Music | 2026 | Night Office"))
check("a year at the end goes", fix("Deep Work Music | Night Office 2026") == "Deep Work Music | Night Office (2 Hours)")
check("the pattern adds the length when the writer left it out", fix("Deep Work Music | Dark Mode | Rainy Executive Office").endswith("(2 Hours)"))
no_pat = {"lead": "Deep Work Music", "no_year": True, "pattern": ""}
check("without a pattern, a missing length is not forced in", fix("Deep Work Music | Dark Mode | Rainy Office", no_pat) == "Deep Work Music | Dark Mode | Rainy Office")
none = {"lead": "", "no_year": False, "pattern": ""}
check("a channel with no rules keeps its title, year and all", fix("Chill Beats 2026 for Study (1 Hour)", none, "1 Hour") == "Chill Beats 2026 for Study (1 Hour)")
check("but a stated length is always the real one", fix("Chill Beats for Study (1 Hour)", none, "2 Hours") == "Chill Beats for Study (2 Hours)")
check("1.5 hours reads as the label says", fix("Deep Work Music | Dark Mode | Night Office (1 Hour)", R, "1.5 Hours").endswith("(1.5 Hours)"))
check("an empty title stays empty", fix("") == "")

# ── the channel's rules reach the writer and the assembler ────────────────
c = ch.create_channel("owner@x.test"); cid = c["id"]
c.update(channel_name="Ultra Focus Zone", completed=True, title_lead="Deep Work Music", title_no_year=True,
         title_pattern="{lead} | {scene} | {description} ({length})")
ch.save_channel(cid, c); chan = ch.get_channel(cid)
check("rules read from the channel", sr.title_rules(chan) == R, sr.title_rules(chan))
check("a channel without them has empty rules", sr.title_rules({}) == {"lead": "", "no_year": False, "pattern": ""})
ev = sr.build_evidence(cid, chan, {"channel_id": cid, "title": "Dark Mode", "song_config": {"target_minutes": 120}}, {})
check("the evidence pack carries the rules next to the channel", ev["channel"]["title_rules"] == R)
check("the writer is told what the rules mean", "title_rules" in sg.SYSTEM_PROMPT and "{description}" in sg.SYSTEM_PROMPT)
check("the writer puts the subscribe ask in the second sentence", "second sentence asks the viewer to subscribe" in sg.SYSTEM_PROMPT)

draft = sg.SeoDraft(title="Dark Mode Ambient for Coding 2026 (1 Hour)",
                    alt_titles=["Deep Work Music | Dark Mode | Rainy Office (2 Hours)", "Night Coding Session 2026"],
                    description_body="Body text.", hashtags=["#deepwork", "#focusmusic", "#codingmusic"],
                    tags=["deep work music"], rationale="because")
out = sg.assemble(draft, {"channel_id": cid, "title": "Dark Mode", "song_config": {"target_minutes": 120}}, chan)
check("the assembled title obeys the rules", out["title"] == "Deep Work Music | Dark Mode Ambient for Coding (2 Hours)", out["title"])
check("so do both alternatives", all(t.startswith("Deep Work Music") and "2026" not in t and t.endswith("(2 Hours)") for t in out["alt_titles"]), out["alt_titles"])
check("nothing in the description is touched", out["description"].startswith("Body text."))

# ── Channel Setup saves them ──────────────────────────────────────────────
import app as appmod
app = appmod.app; app.config["TESTING"] = True
appmod._maybe_seed_music = lambda *a, **k: None
appmod._maybe_learn_thumb_text = lambda *a, **k: None
client = app.test_client()
with client.session_transaction() as s:
    s["user"] = "owner@x.test"; s["channel_id"] = cid
page = client.get("/onboarding").get_data(as_text=True)
check("Channel Setup shows the title style", 'name="title_lead"' in page and 'name="title_no_year"' in page and 'name="title_pattern"' in page)
check("with the channel's values filled in", 'value="Deep Work Music"' in page and 'name="title_no_year" value="1" checked' in page)
form = {"channel_name": "Ultra Focus Zone", "niche": "focus", "music_style": "ambient", "title_lead": "  Focus  Music ",
        "title_pattern": "{lead} | {scene} ({length})", "overlay_style": "default"}
client.post("/onboarding/save", data=form)
saved = ch.get_channel(cid)
check("the lead is saved tidy", saved["title_lead"] == "Focus Music")
check("an unticked box turns the year rule off", saved["title_no_year"] is False)
check("the pattern is saved", saved["title_pattern"] == "{lead} | {scene} ({length})")
client.post("/onboarding/save", data=dict(form, title_no_year="1", title_lead=""))
saved = ch.get_channel(cid)
check("ticking the box turns it on, and an empty lead means no lead", saved["title_no_year"] is True and saved["title_lead"] == "")
LEADS = "Deep Work Music; Music to Concentrate; Focus Music for Deep Work; Deep Focus Music"
client.post("/onboarding/save", data=dict(form, title_lead=LEADS))
check("several leads fit in the setting", ch.get_channel(cid)["title_lead"] == LEADS)

# ── several leads rotate, so back-to-back titles never open the same way ──
L = sr.title_leads({"title_lead": LEADS})
check("leads are split on semicolons and tidied", L == ["Deep Work Music", "Music to Concentrate", "Focus Music for Deep Work", "Deep Focus Music"])
check("a lead no recent title used comes first, in the listed order",
      sr.pick_lead(L, ["Deep Work Music | A", "Deep Work Music | B"]) == "Music to Concentrate")
check("with every lead used, the one used longest ago wins",
      sr.pick_lead(L, ["Music to Concentrate | A", "Deep Focus Music | B", "Focus Music for Deep Work | C", "Deep Work Music | D"]) == "Deep Work Music")
check("a lead that starts another lead is matched by the longer one",
      sr.pick_lead(["Focus Music", "Focus Music for Deep Work"], ["Focus Music for Deep Work | A"]) == "Focus Music")
check("a single lead is always that lead", sr.pick_lead(["Deep Work Music"], ["Deep Work Music | A"]) == "Deep Work Music")
check("no leads means no lead", sr.pick_lead([], ["x"]) == "")
recent = ["Music to Concentrate | A", "Focus Music for Deep Work | B", "Deep Work Music | C"]
check("a lead holding the thumbnail words is skipped (no \"Deep Focus Music | Deep Focus\")",
      sr.pick_lead(L, recent) == "Deep Focus Music" and sr.pick_lead(L, recent, "Deep Focus") == "Deep Work Music")
check("Deep Work on the thumbnail skips both leads that hold it",
      sr.pick_lead(L, ["Deep Focus Music | A", "Music to Concentrate | B"], "Deep Work") == "Music to Concentrate")
check("words must match whole: Deep Worker does not clash with Deep Work Music",
      not sr.lead_repeats("Deep Work Music", "Deep Worker") and sr.lead_repeats("Deep Work Music", "DEEP WORK"))
check("when every lead clashes, rotation still picks one", sr.pick_lead(["Deep Work Music"], [], "Deep Work") == "Deep Work Music")

c2 = ch.create_channel("owner@x.test"); cid2 = c2["id"]
c2.update(channel_name="Rotation", completed=True, title_lead=LEADS, title_no_year=True); ch.save_channel(cid2, c2)
for pid_, day, t in (("r1", "2026-10-26", "Deep Work Music | Late Night | X (2 Hours)"),
                     ("r2", "2026-10-21", "Deep Work Music | CEO Mode | Y (2 Hours)")):
    data = json.loads(state._PROJECTS_FILE.read_text()) if state._PROJECTS_FILE.exists() else {"projects": {}}
    data.setdefault("projects", {})[pid_] = {"id": pid_, "channel_id": cid2, "scheduled_date": day, "created_at": day + "T00:00:00", "seo": {"title": t}}
    state._PROJECTS_FILE.write_text(json.dumps(data))
chan2 = ch.get_channel(cid2)
check("the channel's next title opens with a lead its recent titles did not use",
      sr.title_rules(chan2, {"id": "r3", "channel_id": cid2})["lead"] == "Music to Concentrate",
      sr.title_rules(chan2, {"id": "r3", "channel_id": cid2}))
check("a video's own earlier title does not count against it",
      sr.title_rules(chan2, {"id": "r1", "channel_id": cid2})["lead"] == "Music to Concentrate")
out2 = sg.assemble(draft, {"id": "r3", "channel_id": cid2, "title": "Late Night", "song_config": {"target_minutes": 120}}, chan2)
check("the assembled title carries the rotated lead", out2["title"].startswith("Music to Concentrate |"), out2["title"])

print(f"\nall {passed} checks passed")
