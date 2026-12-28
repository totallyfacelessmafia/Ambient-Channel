"""
channel_manager.py: the channel manager. Nothing reaches YouTube until it
has looked at the video.

  image gate    after the scene image and thumbnail are chosen, before the
                animated loop is paid for: black edges, brightness, the
                thumbnail text, and the look against the brief and the
                channel's recent videos. It fixes what it can (crops black
                edges, lifts a dark image, picks other thumbnail text, takes
                the next image) and checks again.
  upload gate   after SEO, before upload: frames from the finished render,
                the title and description, and repetition against the
                channel's recent titles. It fixes the words itself and
                checks again.

Code checks the measurable things; Claude looks at the pictures and the
words. A video that still fails is held: it is not uploaded, the scheduler
leaves it alone, and the owner is emailed why. The owner can release it from
the project page. Every verdict is kept on the project as project["manager"].
If Claude cannot be reached the video is held, never waved through.
"""

import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

import channels as ch
import state
import tasks

MIN_BRIGHTNESS = 55     # mean of the thumbnail, 0 to 255; the early videos sat at 70 to 105
EDGE_LEVEL     = 4      # a row this close to pure black everywhere is a black edge (a dark wall is not)
EDGE_SHARE     = 0.015  # black on both opposite sides past this share is a letterbox or pillarbox
MAX_ROUNDS     = 5      # fix-and-check rounds per gate before the video is held (pool, fresh batch, text, edges)
RECENT_LOOKS   = 6      # recent thumbnails shown for "does this look like the others"
RECENT_TITLES  = 10
RETITLES       = 3      # new titles tried before a repeated title holds the video
POOL_TRIES     = 2      # other images tried from the Image Library before generating
DARK_MARGIN    = 15     # this far under the floor an image is replaced, not brightened: lifting a night scene makes it murky
DASH           = "—"


def settings(chan: dict) -> dict:
    m = chan.get("manager") or {}
    return {"enabled": m.get("enabled", True),
            "min_brightness": int(m.get("min_brightness") or MIN_BRIGHTNESS)}


# ---------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------

def _gray(path):
    from PIL import Image
    im = Image.open(path).convert("L")
    if im.width > 960:
        im = im.resize((960, round(im.height * 960 / im.width)))
    return im


def brightness(path) -> int:
    from PIL import ImageStat
    return round(ImageStat.Stat(_gray(path)).mean[0])


def edges(path) -> dict:
    """Black rows and columns along each side, as a share of the height or width."""
    im = _gray(path)
    w, h = im.size
    px = im.load()
    row = lambda y: max(px[x, y] for x in range(0, w, 4))
    col = lambda x: max(px[x, y] for y in range(0, h, 4))
    count = lambda n, f: next((i for i in range(n) if f(i) > EDGE_LEVEL), n)
    return {"top":    count(h, row) / h,           "bottom": count(h, lambda i: row(h - 1 - i)) / h,
            "left":   count(w, col) / w,           "right":  count(w, lambda i: col(w - 1 - i)) / w}


def letterboxed(path) -> bool:
    e = edges(path)
    return min(e["top"], e["bottom"]) > EDGE_SHARE or min(e["left"], e["right"]) > EDGE_SHARE


def crop_edges(path) -> bool:
    """Cut black edges off an image, keep 16:9 from the centre and the size it had."""
    from PIL import Image
    e = edges(path)
    im = Image.open(path).convert("RGB")
    w, h = im.size
    box = [round(e["left"] * w), round(e["top"] * h), w - round(e["right"] * w), h - round(e["bottom"] * h)]
    pad = round(0.004 * h)                                    # a little inside the edge, past any soft fade
    box = [box[0] + pad, box[1] + pad, box[2] - pad, box[3] - pad]
    cw, chh = box[2] - box[0], box[3] - box[1]
    if cw < w * 0.6 or chh < h * 0.6:
        return False                                          # mostly black: not an edge to crop
    if cw / chh > 16 / 9:
        cut = round((cw - chh * 16 / 9) / 2); box[0] += cut; box[2] -= cut
    else:
        cut = round((chh - cw * 9 / 16) / 2); box[1] += cut; box[3] -= cut
    im.crop(tuple(box)).resize((w, h), Image.LANCZOS).save(path, quality=95)
    return True


def lift(path, target: int) -> int:
    """Brighten a dark image with a gamma curve until its mean reaches target
    (never past gamma 0.6, which starts to wash out). Returns the new mean."""
    from PIL import Image
    im = Image.open(path).convert("RGB")
    best = im
    for g in (0.9, 0.8, 0.72, 0.66, 0.6):
        lut = [round(255 * (i / 255) ** g) for i in range(256)]
        best = im.point(lut * 3)
        tmp = Path(tempfile.mkstemp(suffix=".jpg")[1])
        best.save(tmp, quality=90)
        level = brightness(tmp)
        tmp.unlink(missing_ok=True)
        if level >= target:
            break
    best.save(path, quality=95)
    return brightness(path)


def video_motion(video, out_dir) -> float | None:
    """How much of the finished video's picture moves (loop_check.measure_motion
    on 12 seconds from the middle). None when it cannot be measured."""
    try:
        import build_video as bv
        import loop_check as lc
        total = bv.ffprobe_duration(str(video))
        clip = Path(out_dir) / "middle.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{total / 2:.1f}", "-i", str(video), "-t", "12",
                        "-an", "-vf", f"scale={lc.MOTION_WIDTH}:-2", str(clip)], check=True)
        return lc.measure_motion(clip, crossfade_sec=0)
    except Exception:
        return None


def take_pool_image(cid: str, floor: int, log=print):
    """The next unused Image Library image that is bright enough for the channel,
    marked used. Ones far under the floor are archived (not deleted) on the way,
    so a library filled before the brightness rule cannot hand a video a night
    scene to brighten. None when nothing usable is left."""
    import image_library as il
    for name in il.available(cid, tasks.OUTPUT_DIR):
        level = brightness(tasks.OUTPUT_DIR / name)
        if level < floor - DARK_MARGIN:
            il.archive_image(cid, name, f"too dark for the channel (brightness {level}, needs {floor})")
            log(f"MANAGER: set aside {name} from the Image Library: too dark (brightness {level}).")
            continue
        il.mark_image_used(cid, name)
        return tasks.OUTPUT_DIR / name
    return None


def video_frames(video, out_dir, shares=(0.1, 0.5, 0.9)) -> list:
    """Stills from the finished render at the given shares of its length."""
    try:
        import build_video as bv
        total = bv.ffprobe_duration(str(video))
    except Exception:
        return []
    frames = []
    for i, s in enumerate(shares):
        f = Path(out_dir) / f"frame_{i}.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{total * s:.1f}", "-i", str(video),
                        "-frames:v", "1", str(f)], check=False)
        if f.exists():
            frames.append(f)
    return frames


# ---------------------------------------------------------------------------
# What the channel has been doing
# ---------------------------------------------------------------------------

def _others(cid: str, pid: str) -> list:
    """This channel's videos that come out before this one, newest first. A video
    remade while later ones are already scheduled is judged by its own date."""
    mine = (state.get_project(pid) or {}).get("scheduled_date") or ""
    rows = [p for p in state.projects_for_channel(cid) if p.get("id") != pid
            and (not mine or (p.get("scheduled_date") or "") <= mine)]
    return sorted(rows, key=lambda p: (p.get("scheduled_date") or "", p.get("created_at") or ""), reverse=True)


def recent_thumbnails(cid: str, pid: str, n: int = RECENT_LOOKS) -> list:
    out = []
    for p in _others(cid, pid):
        f = (p.get("files") or {}).get("thumbnail")
        if f and Path(f).exists():
            out.append(Path(f))
        if len(out) >= n:
            break
    return out


def opening(title: str, leads: list) -> str:
    """How a title opens: its lead when it has one, else its first segment."""
    t = (title or "").strip()
    for lead in sorted(leads, key=len, reverse=True):
        if t.lower().startswith(lead.lower()):
            return lead.lower()
    return re.split(r"\s*[|~•·:—-]\s*", t, maxsplit=1)[0].lower()


# ---------------------------------------------------------------------------
# Claude's look
# ---------------------------------------------------------------------------

class ImageVerdict(BaseModel):
    ok: bool
    desk_in_foreground: bool
    matches_brief: bool
    text_matches_image: bool
    too_similar_to_recent: bool
    problems: list[str]


class MotionPlan(BaseModel):
    scene: str
    motion: list[str]


class UploadVerdict(BaseModel):
    ok: bool
    problems: list[str]
    better_title: Optional[str] = None
    better_description: Optional[str] = None


IMAGE_SYSTEM = """You are the channel manager for a YouTube channel of long ambient focus-music videos. Before a video is made you check its thumbnail against the channel's brief and its recent videos.

You get: the brief (the scene and colour notes, and this video's planned scene if there is one), this video's thumbnail, and the thumbnails of the channel's most recent videos.

Judge:
- desk_in_foreground: if the brief asks for a desk or workspace, is one clearly in the foreground?
- matches_brief: does the scene, light and colour match the brief? A brief that asks for clear, readable light is not met by a near-black image.
- text_matches_image: is the thumbnail text true of the picture? Words about time of day, weather or place must match what the image shows: "LATE NIGHT" on a dusk, daylight or blue-hour picture is false, and so is "RAINY" on a dry one. This applies even when the text came from the plan.
- too_similar_to_recent: the setting and palette the brief describes are the channel's signature look and appear in every video on purpose, so the same kind of room, view or colours is never a repeat by itself. Flag only a near-duplicate: a viewer scrolling past would mistake it for one of the recent thumbnails, because the camera view and composition are nearly the same AND the conditions are the same too (time of day, weather such as rain or fog, the lights, the desk and what is on it). A different time of day, weather, angle, season or desk setup inside the same setting is the variety the channel wants, not a repeat.
- ok: true only when all of the above pass and nothing else would embarrass the channel (garbled text in the image, distorted furniture, people or faces when the brief has none).
- problems: one short plain sentence per problem, written for the channel owner. Empty when ok."""

UPLOAD_SYSTEM = """You are the channel manager for a YouTube channel of long ambient focus-music videos. The video is built; before it uploads you check what viewers will see.

You get: the channel's brief, this video's title rules and thumbnail text, its title, description, thumbnail and three frames from the finished video, and the channel's recent titles, newest first.

Judge:
- The title must be true of this video, read naturally, and not repeat the recent titles: a title that opens the same way as the latest one, or reuses another's words almost exactly, is a problem.
- The description must be clean: no em dashes, no supplier or AI-model names, no broken chapter list, no claims that are not true of the video.
- The frames must show the same scene as the thumbnail, with no black bars, glitches or text artefacts.
- ok: true only when nothing above is a problem.
- problems: one short plain sentence per problem, for the channel owner. Empty when ok.
- better_title: when the only problems are in the title, a corrected title; otherwise null. It must follow title_rules: open with title_rules.lead word for word, and where the pattern has {scene}, keep the thumbnail text there word for word, because the title must match the thumbnail. If the repeat is the thumbnail text itself, a new title cannot fix it: say so in problems and leave better_title null. Before you return it, check it against every one of recent_titles and titles_turned_down the way you judged this title: its scene words must not follow the wording or the sentence shape of any of them (after "Clifftop Desk Above the Ocean", "Glass Pavilion Above the Sea" is still a repeat). Name something else that is really in the frames.
- better_description: when a problem is a claim in the description that is not true of the video, the full description again with only those claims corrected to match the frames; otherwise null. Keep everything else word for word, including the chapter list.
- A title word that is not true of the frames (weather, time of day, place) is a title problem: give better_title with only that word or phrase corrected."""


MOTION_SYSTEM = """You direct the animation of a still image into a 10-second background loop for a long ambient focus-music video. A video model will animate the image with a locked camera; you tell it what in this picture should move.

Return:
- scene: one sentence naming what the picture shows (the setting, the view, the time of day as it looks in the image).
- motion: two to four short sentences, each naming one thing that is really in this picture and how it moves in real time, for example rain falling outside or running down the glass, small waves breaking and foam washing on the shore, ripples and shimmering reflections on a pool, leaves swaying slightly, twinkling distant lights, steam rising from a cup, a candle flame flickering. Only things you can see in the image or that its weather clearly implies. Pick things that move at their natural speed within 10 seconds of real footage, slow and calm, never sudden.

Never: clouds, sky or fog changing shape, drifting or dissolving (in 10 real seconds they barely move; asking for it makes a time-lapse), camera moves, people, changes of light or time of day, new objects, anything inside the room moving except small things like steam or a flame."""


def motion_plan(pid: str, image, log=print) -> dict:
    """What this image shows and what in it should move, for the loop prompt.
    Asked once per image and kept on the project as project["loop_motion"]."""
    import thumb_text as tt
    p = state.get_project(pid) or {}
    kept = p.get("loop_motion") or {}
    if kept.get("image") == Path(image).name and kept.get("motion"):
        return kept
    content = [{"type": "text", "text": "The image to animate:"},
               tt._image_block(Path(image).read_bytes(), width=960)]
    plan, cost = tt._ask(MOTION_SYSTEM, content, MotionPlan, "Channel manager (motion)", log=log)
    kept = {"image": Path(image).name, "scene": plan.scene.strip(),
            "motion": [m.strip() for m in plan.motion if m.strip()][:4]}
    state.update_project(pid, loop_motion=kept)
    if cost:
        state.add_ledger(pid, "manager", "channel manager (loop motion)", round(cost, 4))
    log(f"MANAGER: the loop will show: {'; '.join(kept['motion'])}")
    return kept


def _brief(chan: dict, project: dict) -> dict:
    plan = project.get("plan") or {}
    return {"scene_notes": chan.get("scene_notes", ""), "color_notes": chan.get("color_notes", ""),
            "planned_scene": plan.get("scene", ""), "thumbnail_text": project.get("title", "")}


def _look_image(chan, project, log) -> tuple:
    import json
    import thumb_text as tt
    thumb = (project.get("files") or {}).get("thumbnail")
    content = [{"type": "text", "text": "Brief: " + json.dumps(_brief(chan, project))},
               {"type": "text", "text": "This video's thumbnail:"}, tt._image_block(Path(thumb).read_bytes())]
    recent = recent_thumbnails(project.get("channel_id", ""), project.get("id", ""))
    if recent:
        content.append({"type": "text", "text": f"The channel's {len(recent)} most recent thumbnails, newest first:"})
        content += [b for b in (tt._image_block(f.read_bytes(), width=400) for f in recent) if b]
    return tt._ask(IMAGE_SYSTEM, content, ImageVerdict, "Channel manager (image)", log=log)


def _look_upload(chan, project, frames, log) -> tuple:
    import json
    import seo_research as sr
    import thumb_text as tt
    seo = project.get("seo") or {}
    titles = [((p.get("seo") or {}).get("title") or "") for p in _others(project.get("channel_id", ""), project.get("id", ""))]
    content = [{"type": "text", "text": json.dumps({
                   "brief": _brief(chan, project),
                   "title_rules": sr.title_rules(chan, project),
                   "title": seo.get("title", ""),
                   "description": seo.get("description", ""),
                   "recent_titles": [t for t in titles if t][:RECENT_TITLES],
                   "titles_turned_down": project.get("titles_turned_down") or []})},
               {"type": "text", "text": "Thumbnail:"},
               tt._image_block(Path(project["files"]["thumbnail"]).read_bytes())]
    if frames:
        content.append({"type": "text", "text": "Frames from the finished video (start, middle, end):"})
        content += [b for b in (tt._image_block(f.read_bytes(), width=480) for f in frames) if b]
    return tt._ask(UPLOAD_SYSTEM, content, UploadVerdict, "Channel manager (upload)", log=log)


# ---------------------------------------------------------------------------
# The image gate
# ---------------------------------------------------------------------------

def _rebuild_from_raw(pid: str) -> None:
    """After the raw image changed: the background the loop is made from, and the thumbnail."""
    import generate_assets as ga
    p = state.get_project(pid)
    files = p.get("files") or {}
    ga.generate_background(Path(files["raw_image"]), Path(files["background"]))
    position = (p.get("thumbnail_config") or {}).get("text_position") or "top"
    tasks._run_step1_set_title(pid, p.get("title") or "", position)


def _keep_original(raw: Path) -> None:
    orig = raw.with_name(raw.stem + "_original" + raw.suffix)
    if not orig.exists():
        import shutil
        shutil.copy2(raw, orig)


def _measured_image_issues(pid: str, chan: dict) -> list:
    import thumb_text as tt
    p = state.get_project(pid)
    files = p.get("files") or {}
    raw, thumb = files.get("raw_image"), files.get("thumbnail")
    issues = []
    if raw and Path(raw).exists() and letterboxed(raw):
        issues.append({"kind": "edges", "text": "The scene image has black bars along its edges."})
    if thumb and Path(thumb).exists():
        level = brightness(thumb)
        if level < settings(chan)["min_brightness"] - DARK_MARGIN:
            issues.append({"kind": "too_dark", "text": f"The scene is far too dark (brightness {level}, "
                                                        f"the channel needs {settings(chan)['min_brightness']} "
                                                        f"or more); it needs a different image."})
        elif level < settings(chan)["min_brightness"]:
            issues.append({"kind": "dark", "text": f"The thumbnail is too dark (brightness {level}, "
                                                    f"the channel needs {settings(chan)['min_brightness']} or more)."})
    text = tt._norm(p.get("title") or "")
    cid = p.get("channel_id", "")
    rejected = {tt._key(x["text"]) for x in tt.bank(cid).get("phrases", []) if x.get("status") == "rejected"}
    if text and tt._key(text) in rejected:
        issues.append({"kind": "text", "text": f'The thumbnail text "{text}" is on the rejected list.'})
    elif (text and tt._key(text) != tt._key((p.get("plan") or {}).get("thumb_text") or "")
          and tt._key(text) in {tt._key(t) for t in tt.recent(cid, skip_pid=pid)}):    # a plan may repeat on purpose
        issues.append({"kind": "text", "text": f'The thumbnail text "{text}" was used on a recent video.'})
    return issues


def _next_image(pid: str, cid: str, tried: list, log) -> bool:
    """Swap in another scene: the next unused Image Library image, else one fresh batch."""
    import image_library as il
    if sum(1 for t in tried if t != "generated" and not t.startswith("words:")) < POOL_TRIES:
        chan = ch.get_channel(cid) or {}
        pooled = take_pool_image(cid, settings(chan)["min_brightness"], log)
        if pooled is not None:
            tried.append(str(pooled))
            log(f"MANAGER: trying the next Image Library image, {Path(str(pooled)).name}.")
            tasks._run_step1_select(pid, str(pooled))
            return True
    if "generated" not in tried:
        tried.append("generated")
        log("MANAGER: generating a fresh set of four images from the brief.")
        # With no prompt set, Step 1 builds the channel's own style prompt:
        # the original recipe (owner, 2026-11-21: restore the original look).
        state.update_project(pid, generation={"prompt": "", "use_channel_style": True})
        tasks._run_step1(pid)
        cands = (state.get_project(pid) or {}).get("candidate_images") or []
        clean = [c for c in cands if not letterboxed(c)] or cands
        if clean:
            tasks._run_step1_select(pid, clean[0])
            return True
    return False


def _fix_image(pid: str, chan: dict, issues: list, tried: list, log) -> bool:
    """Apply what can be fixed. True when something changed and a recheck is due."""
    import thumb_text as tt
    p = state.get_project(pid)
    raw = Path((p.get("files") or {}).get("raw_image") or "")
    cid = p.get("channel_id", "")
    kinds = {i["kind"] for i in issues}
    changed = False
    if "text_mismatch" in kinds or any(i.get("words_wrong") for i in issues):
        # Planned words stand, so the picture changes; otherwise the words do,
        # also when the picture is being changed for a reason of its own.
        kinds |= {"off_brief"} if (p.get("plan") or {}).get("thumb_text") else {"text"}
    if kinds & {"off_brief", "similar", "too_dark"}:
        if _next_image(pid, cid, tried, log):
            p = state.get_project(pid)
            raw = Path(p["files"]["raw_image"])
            kinds |= {"rebuild"}
            changed = True
        elif "text" not in kinds:
            return False
    if "edges" in kinds and raw.exists():
        _keep_original(raw)
        if crop_edges(raw):
            log("MANAGER: cropped the black edges off the scene image.")
            kinds |= {"rebuild"}
            changed = True
    if "dark" in kinds and raw.exists():
        _keep_original(raw)
        level = lift(raw, settings(chan)["min_brightness"] + 10)
        log(f"MANAGER: brightened the scene image (now {level}).")
        kinds |= {"rebuild"}
        changed = True
    if "text" in kinds:
        tried.append("words:" + (p.get("title") or ""))
        chosen = tt.pick(cid, p["files"]["raw_image"], skip_pid=pid, log=log,
                         avoid=[t[6:] for t in tried if t.startswith("words:")])
        state.update_project(pid, title=chosen["text"],
                             thumbnail_config={"text_position": chosen["position"]})
        log(f'MANAGER: changed the thumbnail text to "{chosen["text"]}".')
        kinds |= {"rebuild"}
        changed = True
    if "rebuild" in kinds:
        _rebuild_from_raw(pid)
    return changed


def image_gate(pid: str, log=print) -> dict:
    p = state.get_project(pid) or {}
    chan = ch.get_channel(p.get("channel_id", "")) or {}
    return _gate(pid, chan, "image", log, _image_round)


def swap_still_picture(pid: str, log=print) -> dict | None:
    """This picture's loops were all rejected: put another picture in, forget
    what was planned for the old one, and check the new one like any other.
    Returns the image check's verdict, or None when no other picture could be
    had. The manager being off means nobody asked for pictures to be changed."""
    p = state.get_project(pid) or {}
    cid = p.get("channel_id", "")
    chan = ch.get_channel(cid) or {}
    if not settings(chan)["enabled"]:
        return None
    log("MANAGER: this picture does not animate well, so another one is used.")
    try:
        tried = []
        if not _next_image(pid, cid, tried, log):
            return None
        if "generated" in tried:
            import autopilot
            state.add_ledger(pid, "images", "4x FLUX Ultra candidates", autopilot.IMAGES_COST)
        _rebuild_from_raw(pid)
    except Exception as exc:
        log(f"MANAGER: could not change the picture: {exc}")
        return None
    record = dict((state.get_project(pid) or {}).get("manager") or {})
    record["image"] = None      # a release given for the old picture does not cover the new one
    # Cleared by value because update_project merges dicts. loop_motion is kept
    # by file name, and the new picture has the old one's name.
    state.update_project(pid, step=2, manager=record, loop_motion={"image": "", "motion": []},
                         loop_checks={"a": None}, files={"loop_a": None}, loop_picture_rejected=False)
    return image_gate(pid, log=log)


def _image_round(pid, chan, log, tried):
    issues = _measured_image_issues(pid, chan)
    if issues:
        return issues, 0.0
    verdict, cost = _look_image(chan, state.get_project(pid), log)
    if verdict.ok:
        return [], cost
    if verdict.too_similar_to_recent:
        kind = "similar"
    elif verdict.matches_brief and not verdict.text_matches_image:   # a good picture stays; a missing desk is judged again after
        kind = "text_mismatch"
    else:
        kind = "off_brief"
    return [{"kind": kind, "text": t, "words_wrong": not verdict.text_matches_image} for t in (verdict.problems or ["The image does not fit the brief."])], cost


# ---------------------------------------------------------------------------
# The upload gate
# ---------------------------------------------------------------------------

def _measured_upload_issues(pid: str, chan: dict, frames: list) -> list:
    import branding
    import seo_research as sr
    p = state.get_project(pid)
    seo = p.get("seo") or {}
    title, desc = seo.get("title", ""), seo.get("description", "")
    issues = []
    if DASH in title or DASH in desc:
        issues.append({"kind": "dash", "text": "The title or description has an em dash."})
    if branding.client_text(desc) != desc or branding.client_text(title) != title:
        issues.append({"kind": "supplier", "text": "The description names a supplier."})
    if any(letterboxed(f) for f in frames):
        issues.append({"kind": "frames", "text": "The finished video has black bars."})
    thumb = (p.get("files") or {}).get("thumbnail")
    if thumb and Path(thumb).exists() and brightness(thumb) < settings(chan)["min_brightness"]:
        issues.append({"kind": "frames", "text": f"The thumbnail is too dark (brightness {brightness(thumb)}); "
                                                  f"brightening it now would not match the video, so it needs a re-render."})
    leads = sr.title_leads(chan)
    lead_now = opening(title, leads) if title else ""
    if lead_now and sr.lead_repeats(lead_now, p.get("title") or ""):
        issues.append({"kind": "opening", "text": f'The title says "{p.get("title")}" twice.'})
    if len(leads) > 1:                        # one fixed lead is the owner's choice; with none, Claude judges
        prev = next((((q.get("seo") or {}).get("title") or "") for q in _others(p.get("channel_id", ""), pid)
                     if (q.get("seo") or {}).get("title")), "")
        if prev and title and opening(title, leads) == opening(prev, leads):
            issues.append({"kind": "opening", "text": f'The title opens the same way as the last video ("{opening(prev, leads)}").'})
    return issues


def _motion_floor() -> float:
    import loop_check as lc
    return lc.LIMITS["motion_min_pct"]


def _fix_upload(pid: str, chan: dict, issues: list, tried: list, log) -> bool:
    import branding
    import seo_generator as sg
    import seo_research as sr
    p = state.get_project(pid)
    seo = dict(p.get("seo") or {})
    kinds = {i["kind"] for i in issues}
    if kinds & {"frames"}:
        return False                           # a re-render is the owner's call
    before = dict(seo)
    rules = sr.title_rules(chan, p)
    label = sr._length_label(sr._video_minutes(p))
    title = seo.get("title", "")
    if "dash" in kinds:
        clean = lambda s: re.sub(r"\s*" + DASH + r"\s*", ", ", s)
        title, seo["description"] = clean(title), clean(seo.get("description", ""))
    if "supplier" in kinds:
        seo["description"] = branding.client_text(seo.get("description", ""))
        title = branding.client_text(title)
    if "opening" in kinds and rules["lead"]:
        old = opening(title, sr.title_leads(chan))
        rest = title[len(old):] if title.lower().startswith(old) else title
        title = f"{rules['lead']} | {rest.lstrip(' |~:-')}"
    better = next((i.get("better_title") for i in issues if i.get("better_title")), None)
    if better and sum(t.startswith("retitled:") for t in tried) < RETITLES:
        tried.append("retitled:" + before.get("title", ""))    # the next look is shown what was turned down
        title = better
        lead = rules["lead"]
        if (lead and rules["pattern"].startswith("{lead}") and " | " in title
                and not title.lower().startswith(lead.lower())):
            title = f"{lead} | {title.split(' | ', 1)[1]}"     # the lead slot holds this video's lead
    desc = next((i.get("better_description") for i in issues if i.get("better_description")), None)
    if desc and "redescribed" not in tried:
        tried.append("redescribed")
        seo["description"] = branding.client_text(re.sub(r"\s*" + DASH + r"\s*", ", ", desc))
        log("MANAGER: corrected the description to match the video.")
    seo["title"] = sg._fit_title(sg._apply_title_rules(title, rules, label))
    if seo == before:
        return False                           # nothing left that words can fix
    if seo["title"] != before.get("title"):
        log(f"MANAGER: retitled to: {seo['title']}")
    state.update_project(pid, seo=seo)
    return True


def upload_gate(pid: str, log=print) -> dict:
    p = state.get_project(pid) or {}
    chan = ch.get_channel(p.get("channel_id", "")) or {}
    return _gate(pid, chan, "upload", log, _upload_round)


def _upload_round(pid, chan, log, tried):
    p = state.get_project(pid)
    video = (p.get("files") or {}).get("final_video")
    with tempfile.TemporaryDirectory() as d:
        frames = video_frames(video, d) if video and Path(video).exists() else []
        issues = _measured_upload_issues(pid, chan, frames)
        motion = video_motion(video, d) if video and Path(video).exists() else None
        if motion is not None and motion < _motion_floor():
            issues.append({"kind": "frames", "text": f"The video barely moves ({motion:.2f}% of the picture "
                                                      f"changes); it would play as a still image."})
        if issues:
            return issues, 0.0
        turned_down = [t.split(":", 1)[1] for t in tried if t.startswith("retitled:")]
        verdict, cost = _look_upload(chan, dict(p, titles_turned_down=turned_down), frames, log)
    if verdict.ok:
        return [], cost
    kind = "title" if verdict.better_title or verdict.better_description else "review"
    return [dict({"kind": kind, "text": t}, better_title=verdict.better_title,
                 better_description=verdict.better_description)
            for t in (verdict.problems or ["The manager found a problem."])], cost


# ---------------------------------------------------------------------------
# Rounds, verdicts and holds
# ---------------------------------------------------------------------------

def _gate(pid: str, chan: dict, gate: str, log, one_round) -> dict:
    record = dict((state.get_project(pid) or {}).get("manager") or {})
    if not settings(chan)["enabled"]:
        return {"ok": True, "skipped": "off"}
    if (record.get(gate) or {}).get("released"):
        log(f"MANAGER: the owner released this video at the {gate} check.")
        return {"ok": True, "released": True}
    fixer = _fix_image if gate == "image" else _fix_upload
    tried, fixed, spent = [], [], 0.0
    issues = []
    for n in range(1, MAX_ROUNDS + 1):
        try:
            issues, cost = one_round(pid, chan, log, tried)
        except Exception as exc:              # unreachable, or a file missing: held, never crashed or waved through
            issues, cost = [{"kind": "unreachable", "text": f"The manager could not review the video: {exc}"}], 0.0
        spent += cost
        if not issues:
            break
        log(f"MANAGER ({gate} check {n}): " + " ".join(i["text"] for i in issues))
        if any(i["kind"] == "unreachable" for i in issues) or n == MAX_ROUNDS:
            break
        try:
            if not fixer(pid, chan, issues, tried, log):
                break
        except Exception as exc:
            issues.append({"kind": "unreachable", "text": f"The manager could not fix it: {exc}"})
            break
        fixed += [i["text"] for i in issues]
    ok = not issues
    if spent:
        state.add_ledger(pid, "manager", f"channel manager ({gate} check)", round(spent, 4))
    verdict = {"ok": ok, "issues": [i["text"] for i in issues], "fixed": fixed,
               "at": datetime.now().isoformat(timespec="seconds")}
    record[gate] = verdict
    state.update_project(pid, manager=record)
    log(f"MANAGER: {gate} check passed" + (f" after fixing: {' '.join(fixed)}" if fixed else ".")
        if ok else f"MANAGER: {gate} check failed.")
    return verdict


def hold(pid: str, gate: str, verdict: dict) -> None:
    """Stop here: no upload, the scheduler leaves it alone, the owner hears why."""
    reasons = verdict.get("issues") or ["The manager found a problem."]
    tasks._log(pid, f"MANAGER HOLD at the {gate} check: " + " ".join(reasons))
    state.update_project(pid, status="idle", autopilot_state="held",
                         task={"running": False, "step_running": None, "error": None})
    try:
        import notifications
        notifications.notify_held(pid, gate, reasons)
    except Exception as exc:
        tasks._log(pid, f"(hold email skipped: {exc})")


def release(pid: str) -> bool:
    """The owner looked and says go: the held check is waved through and the run continues."""
    p = state.get_project(pid) or {}
    if p.get("autopilot_state") != "held":
        return False
    record = dict(p.get("manager") or {})
    for gate in ("image", "upload"):
        if record.get(gate) and not record[gate].get("ok"):
            record[gate] = dict(record[gate], released=True)
    state.update_project(pid, manager=record, autopilot_state="interrupted", autopilot_attempts=0)
    tasks._log(pid, "MANAGER: released by the owner; the run continues.")
    return True
