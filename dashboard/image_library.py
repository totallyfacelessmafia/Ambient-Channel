"""
image_library.py — Per-channel image library state.

Tracks batches of AI-generated images not yet tied to a project. Each channel
has its own library file (image_library_<cid>.json) so one tenant's prompts and
images are never visible to another.
"""

import json
import os
import time
import threading
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import channels as _ch

_lock = threading.Lock()


def _file(cid: str) -> Path:
    return _ch.image_library_file(cid)


def _default() -> dict:
    return {"batches": [], "used_images": [], "archived": {}, "generating": False, "generate_error": None}


def _basename(p) -> str:
    """Cross-platform basename: handles Windows paths (backslashes) even on
    POSIX, so a library entry saved on the Windows box still resolves here."""
    return os.path.basename(str(p).replace("\\", "/"))


def _normalize_paths(data: dict) -> None:
    """Reduce every stored image reference to a bare basename, in place.
    Legacy batches saved full (often Windows) absolute paths, which don't
    resolve through /files/ on another machine — this self-heals them."""
    for batch in data.get("batches", []):
        batch["images"] = [_basename(p) for p in batch.get("images", [])]
    data["used_images"] = [_basename(p) for p in data.get("used_images", [])]


def load(cid: str) -> dict:
    f = _file(cid)
    if not f.exists():
        return _default()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return _default()
    _normalize_paths(data)   # legacy full-path entries; persisted on the next save
    return data


def _save(cid: str, data: dict) -> None:
    f = _file(cid)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(str(tmp), str(f))
            return
        except OSError:
            if attempt < 4:
                time.sleep(0.05)
            else:
                raise


def set_generating(cid: str, generating: bool, error: str = None) -> None:
    with _lock:
        data = load(cid)
        data["generating"] = generating
        data["generate_error"] = error
        _save(cid, data)


def add_batch(cid: str, prompt: str, image_paths: list) -> dict:
    """Add a completed batch of images and clear the generating flag."""
    entry = {
        "id": uuid4().hex[:8],
        "prompt": prompt,
        "images": [_basename(p) for p in image_paths],
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _lock:
        data = load(cid)
        data["batches"].insert(0, entry)  # newest first
        data["generating"] = False
        data["generate_error"] = None
        _save(cid, data)
    return entry


UPLOAD_PROMPT = "Uploaded"


def add_uploaded(cid: str, image_paths: list, batch_id: str = None) -> dict:
    """Add user-uploaded images to the library.

    Unlike add_batch this never touches the generating flag: an upload that
    lands while a FLUX batch is still running must not make the page stop
    polling for it. With a batch_id that names an existing upload batch the
    images join it (the browser sends one file per request but the user
    dropped them together), otherwise a new batch is created.
    Returns the batch as stored.
    """
    names = [_basename(p) for p in image_paths]
    with _lock:
        data = load(cid)
        if batch_id:
            for batch in data["batches"]:
                if batch["id"] == batch_id and batch.get("prompt") == UPLOAD_PROMPT:
                    batch["images"] = names + batch["images"]
                    _save(cid, data)
                    return batch
        entry = {
            "id": uuid4().hex[:8],
            "prompt": UPLOAD_PROMPT,
            "images": names,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        data["batches"].insert(0, entry)  # newest first
        _save(cid, data)
    return entry


def available(cid: str, output_dir: Path | None = None) -> list:
    """Images in this channel's library that no video has used, newest batch
    first. With output_dir, only ones whose file still exists (a deleted
    file is not available, whatever the index says)."""
    data = load(cid)
    used = set(data.get("used_images", []))
    aside = data.get("archived") or {}
    out = []
    for batch in data.get("batches", []):
        for name in batch.get("images", []):
            if name in used or name in aside or name in out:
                continue
            if output_dir is not None and not (output_dir / name).is_file():
                continue
            out.append(name)
    return out


def take_next(cid: str, output_dir: Path):
    """The next available image for a new video (newest first), marked used.
    None when the pool is empty."""
    pool = available(cid, output_dir)
    if not pool:
        return None
    mark_image_used(cid, pool[0])
    return output_dir / pool[0]


def mark_image_used(cid: str, filename: str) -> None:
    """Move an image from the available pool into the used list."""
    safe_name = _basename(filename)
    with _lock:
        data = load(cid)
        if "used_images" not in data:
            data["used_images"] = []
        if safe_name not in data["used_images"]:
            data["used_images"].append(safe_name)
        for batch in data["batches"]:
            batch["images"] = [p for p in batch["images"] if _basename(p) != safe_name]
        data["batches"] = [b for b in data["batches"] if b["images"]]
        _save(cid, data)


def archived(cid: str) -> dict:
    """Images set aside: {filename: {"why", "at"}}. They stay on disk and in
    their batch, are never drawn for a video, and can be restored."""
    return dict(load(cid).get("archived") or {})


def archive_image(cid: str, filename: str, why: str = "") -> None:
    """Set an image aside without deleting it. Unlike delete, this can be
    undone, and the picture can still serve a different series later."""
    safe_name = _basename(filename)
    with _lock:
        data = load(cid)
        data.setdefault("archived", {})[safe_name] = {
            "why": " ".join(str(why or "").split())[:200],
            "at":  time.strftime("%Y-%m-%dT%H:%M:%S")}
        _save(cid, data)


def unarchive_image(cid: str, filename: str) -> None:
    """Put an archived image back in the pool."""
    safe_name = _basename(filename)
    with _lock:
        data = load(cid)
        if safe_name in (data.get("archived") or {}):
            del data["archived"][safe_name]
            _save(cid, data)


def same_picture(a: Path, b: Path, threshold: float = 10.0) -> bool:
    """True when two files show the same picture, at any resolution: a
    video's raw image is its chosen candidate after the 4K upscale, so bytes
    never match but the picture does. Compared as 64x36 grayscale; different
    scenes measure 40 or more, the same scene under 5."""
    from PIL import Image, ImageChops, ImageStat
    try:
        with Image.open(a) as ia, Image.open(b) as ib:
            sa = ia.convert("L").resize((64, 36)); sb = ib.convert("L").resize((64, 36))
        return ImageStat.Stat(ImageChops.difference(sa, sb)).mean[0] < threshold
    except Exception:
        return False


def import_leftovers(cid: str, projects: list, output_dir: Path, min_width: int = 2000) -> dict:
    """One-time catch-up: candidate images that past videos generated before
    the library existed (or before chosen ones were marked used). Each
    project's unchosen candidates join the pool; the one it used (the same
    picture as its raw image, see same_picture) is marked used.
    Reduced-resolution candidates from the image model's fallback are left
    out of the pool, since the pipeline already counts them as a quality
    loss. Idempotent: known files are skipped. Returns {"added": n,
    "marked_used": n}."""
    from PIL import Image

    data = load(cid)
    known = set(data.get("used_images", []))
    for batch in data.get("batches", []):
        known.update(batch.get("images", []))

    added, marked = 0, 0
    for p in projects:
        if p.get("channel_id") != cid:
            continue
        names = [_basename(c) for c in p.get("candidate_images") or []]
        raw = p.get("files", {}).get("raw_image")
        raw_path = Path(raw) if raw and Path(raw).is_file() else None
        fresh = []
        for n in names:
            f = output_dir / n
            if not f.is_file():
                continue
            chosen = raw_path is not None and same_picture(raw_path, f)
            if chosen:
                if n not in load(cid).get("used_images", []):
                    mark_image_used(cid, n); marked += 1
                continue
            if n in known:
                continue
            try:
                with Image.open(f) as im:
                    if im.width < min_width:
                        continue
            except Exception:
                continue
            fresh.append(f)
        if fresh:
            add_batch(cid, p.get("prompt") or "Earlier video", fresh)
            known.update(x.name for x in fresh)
            added += len(fresh)
        # After selection a project no longer lists its candidates, but the
        # library batch does: any of this video's candidates still in the
        # pool that shows the same picture as its raw image is spent.
        if raw_path is not None:
            prefix = f"{p.get('slug') or p.get('id')}_candidate_"
            for n in available(cid, output_dir):
                if n.startswith(prefix) and same_picture(raw_path, output_dir / n):
                    mark_image_used(cid, n); marked += 1
    return {"added": added, "marked_used": marked}


def delete_image(cid: str, filename: str, output_dir: Path) -> None:
    """Remove an image from all batches (and used list) and delete the file."""
    safe_name = _basename(filename)  # strip any path/traversal
    with _lock:
        data = load(cid)
        for batch in data["batches"]:
            batch["images"] = [p for p in batch["images"] if _basename(p) != safe_name]
        data["batches"] = [b for b in data["batches"] if b["images"]]
        if "used_images" in data:
            data["used_images"] = [p for p in data["used_images"] if _basename(p) != safe_name]
        (data.get("archived") or {}).pop(safe_name, None)
        _save(cid, data)
    target = output_dir / safe_name
    if target.exists() and target.is_file():
        target.unlink()
