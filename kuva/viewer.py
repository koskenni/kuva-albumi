#!/usr/bin/env python3
"""Browse a picture folder with descriptions, live — no build step.

Usage:  python3 viewer.py [DIR] [--port N] [--no-browser] [--edit]

DIR defaults to the picture folder of ~/.config/kuva/settings.conf (else ~/Pictures/export).

Starts a small web server on this computer (127.0.0.1 only) and opens the
browser. Descriptions are read from the files every time a folder is opened,
so edits to captions show up on reload. Subfolders can be browsed too.
By default the viewer is read-only. With --edit, descriptions and the time
taken and the place can be edited in the full-size view, and pictures added to albums (needs exiftool); every edit is
logged with the old text to ~/.local/share/kuva/edits.jsonl.
👤 People shows the people named in the pictures; with --edit, faces can be
found and named (needs OpenCV, see faces.py).
Thumbnails are cached in ~/.cache/kuva-thumbs.
"""
import argparse
import hashlib
import html
import io
import json
import re
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
import xml.etree.ElementTree as ET
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageOps

from . import faces
from .gallery import (album_dir, folder_file, picture_folder, album_files, album_set, write_album, chosen_cover, describe, has_edited_copy, folder_info,
                     natkey, new_album, people_of, place_of, read_album, write_folder_info)  # same caption lookup as the static gallery

IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
THUMB = 480
CACHE = Path.home() / ".cache" / "kuva-thumbs"
_LOGS = Path.home() / ".local" / "share" / "kuva"
EDIT_LOG = next((f for f in (_LOGS / "muokkaukset.jsonl",) if f.exists()), _LOGS / "edits.jsonl")  # the old name if in use
TOKEN = secrets.token_urlsafe(24)
READ_ONLY = True  # editing only with --edit

ROOT: Path
_meta_cache: dict = {}
_lock = threading.Lock()


def safe(rel: str) -> Path | None:
    """Resolve a path relative to ROOT; refuse anything outside it."""
    p = (ROOT / rel).resolve()
    return p if p == ROOT or ROOT in p.parents else None


def meta(p: Path) -> tuple[str, str, str, list]:
    """(description, time taken, place, people)"""
    key = (p, p.stat().st_mtime_ns, _sidecar_mtime(p))
    with _lock:
        if key in _meta_cache:
            return _meta_cache[key]
    try:
        with Image.open(p) as im:
            val = (*describe(p, im), place_of(p, im), people_of(im))
    except Exception:
        val = ("", "", "", [])
    with _lock:
        _meta_cache[key] = val
    return val


def _sidecar_mtime(p: Path) -> int:
    s = p.parent / ".comments" / (p.name + ".xml")
    return s.stat().st_mtime_ns if s.exists() else 0


def children(d: Path) -> tuple[list[Path], list[Path]]:
    """(subfolders, pictures) directly in d, hidden ones left out."""
    subs, pics = [], []
    try:
        entries = sorted(d.iterdir(), key=lambda x: natkey(x.name))
    except OSError:
        return [], []
    for c in entries:
        if c.name.startswith("."):
            continue
        if c.is_dir():
            subs.append(c)
        elif c.suffix.lower() in IMG_EXT and not has_edited_copy(c):
            pics.append(c)
    return subs, pics


def cover(d: Path, depth: int = 4) -> Path | None:
    """The cover chosen in folder.txt, else the first picture in d, else a
    subfolder's cover (a few levels down)."""
    c = chosen_cover(d)
    if c:
        return c
    subs, pics = children(d)
    if pics:
        return pics[0]
    if depth:
        for s in subs:
            c = cover(s, depth - 1)
            if c:
                return c
    return None


def album_base() -> Path:
    """The folder whose .albums holds the albums: the nearest one at or above
    ROOT; else the picture folder (settings.conf) when ROOT is inside it; else ROOT."""
    for d in (ROOT, *ROOT.parents):
        if album_dir(d).is_dir():
            return d
    exp = picture_folder()
    return exp if ROOT == exp or exp in ROOT.parents else ROOT


def album_rel(p: Path) -> str | None:
    base = album_base()
    return p.relative_to(base).as_posix() if base in p.parents else None


def albums_of(p: Path) -> dict:
    rel = album_rel(p)
    out = []
    for f in album_files(album_base()):
        try:
            a = read_album(f)
        except OSError:
            continue
        out.append({"file": f.name, "title": a["title"], "n": len(a["pics"]),
                    "has": rel in a["pics"], "viewers": a["viewers"]})
    return {"rel": rel, "base": str(album_base()), "albums": out}


def safe_album(r: str) -> Path | None:
    """Resolve a path relative to the album base; refuse anything outside it."""
    base = album_base()
    p = (base / r).resolve()
    return p if base in p.parents else None


def album_file(name: str) -> Path:
    f = album_dir(album_base()) / name
    if "/" in name or not name.endswith(".txt") or not f.is_file():
        raise ValueError(f"Album not found: {name}")
    return f


def albums_overview() -> dict:
    out = []
    for f in album_files(album_base()):
        try:
            a = read_album(f)
        except OSError:
            continue
        cover = a["cover"] if a["cover"] in a["pics"] else (a["pics"][0] if a["pics"] else "")
        out.append({"file": f.name, "title": a["title"], "n": len(a["pics"]), "viewers": a["viewers"],
                    "cover": cover if cover and safe_album(cover) and safe_album(cover).is_file() else ""})
    return {"root": ROOT.name, "base": str(album_base()), "albums": out}


def album_view(name: str) -> dict:
    """An album's pictures and texts in the album's order."""
    f = album_file(name)
    a = read_album(f)
    counts = album_counts()
    items = []
    for it in a["items"]:
        if "text" in it:
            items.append({"text": it["text"]})
            continue
        r = it["pic"]
        p = safe_album(r)
        x = {"rel": r, "name": Path(r).name, "folder": Path(r).parent.as_posix()}
        if p is None or not p.is_file():
            x["missing"] = True
        else:
            desc, taken, place, people = meta(p)
            x.update(desc=desc, taken=taken, place=place, people=people, date=taken[:10], albums=counts.get(r, 0))
            if p == ROOT or ROOT in p.parents:
                x["path"] = rel(p)
            else:
                x["ro"] = True  # outside the folder the viewer was started in: view only
        items.append(x)
    return {"file": f.name, "dir": f.parent.name, "title": a["title"], "viewers": a["viewers"],
            "root": ROOT.name, "base": str(album_base()), "items": items}


def set_album_items(name: str, items: list, known: list) -> dict:
    """Save the album's content: ITEMS in order, each {"rel": picture} or
    {"text": ...}. KNOWN = the pictures the page had loaded: those left out
    of ITEMS are removed; pictures added meanwhile (not in KNOWN) are kept
    at the end."""
    f = album_file(name)
    a = read_album(f)
    cur = a["pics"]
    out, seen = [], set()
    for it in items:
        if isinstance(it, dict) and "rel" in it:
            r = str(it["rel"])
            if r not in cur:
                raise ValueError("The album was changed meanwhile; reload the page.")
            if r not in seen:
                seen.add(r)
                out.append({"pic": r})
        elif isinstance(it, dict) and "text" in it:
            if str(it["text"]).strip():
                out.append({"text": str(it["text"])})
        else:
            raise ValueError("Invalid album content")
    known = {str(k) for k in known}
    out += [{"pic": r} for r in cur if r not in known and r not in seen]
    write_album(f, a, out)
    EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(EDIT_LOG, "a", encoding="utf-8") as log:
        log.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "album": f.name,
                              "old_items": a["items"], "new_items": out}, ensure_ascii=False) + "\n")
    return album_view(name)


def album_counts() -> dict:
    """{picture path relative to the album base: number of albums it is in}"""
    n = {}
    for f in album_files(album_base()):
        try:
            for r in read_album(f)["pics"]:
                n[r] = n.get(r, 0) + 1
        except OSError:
            pass
    return n


def change_album(p: Path, file: str | None, title: str | None, add: bool) -> dict:
    """Add picture P to an album (or remove it); a new album is made from
    TITLE when FILE is not given. Logged to EDIT_LOG."""
    rel = album_rel(p)
    if rel is None:
        raise ValueError(f"Only pictures from the folder {album_base()} can be added to albums")
    d = album_dir(album_base())
    if file:
        f = d / file
        if "/" in file or not file.endswith(".txt") or not f.is_file():
            raise ValueError(f"Album not found: {file}")
    else:
        f = new_album(album_base(), title or "")
    album_set(f, rel, add)
    EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(EDIT_LOG, "a", encoding="utf-8") as log:
        log.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "file": str(p),
                              "album": f.name, "added" if add else "removed": rel},
                             ensure_ascii=False) + "\n")
    return albums_of(p)


def listing(d: Path) -> dict:
    dirs, imgs = [], []
    counts = album_counts()
    for c in sorted(d.iterdir(), key=lambda x: natkey(x.name)):
        if c.name.startswith("."):
            continue
        if c.is_dir():
            subs, pics = children(c)
            first = cover(c)
            title = folder_info(c)[0]
            dirs.append({"name": c.name, "title": title, "path": rel(c),
                         "cover": rel(first) if first else None, "pics": len(pics), "subs": len(subs)})
        elif c.suffix.lower() in IMG_EXT and not has_edited_copy(c):
            imgs.append(item(c, counts))
    # by time of exposure; pictures without one last, in name order
    imgs.sort(key=lambda r: (not r["taken"], r["taken"], natkey(r["name"])))
    title, about, cov = folder_info(d)
    return {"path": rel(d), "root": ROOT.name, "title": title, "about": about, "cover": cov,
            "file": folder_file(d).name,
            "dirs": dirs, "images": imgs}


def item(c: Path, counts: dict) -> dict:
    """What the page needs to show picture c."""
    desc, taken, place, people = meta(c)
    return {"name": c.name, "path": rel(c), "desc": desc, "date": taken[:10], "taken": taken,
            "place": place, "people": people, "albums": counts.get(album_rel(c), 0)}


# ---- faces ----------------------------------------------------------------

_scan = {"done": 0, "total": 0, "running": False}


def start_scan() -> None:
    """Look for faces in all pictures under ROOT, in the background."""
    with _lock:
        if _scan["running"]:
            return
        _scan.update(done=0, total=0, running=True)

    def run():
        try:
            def progress(done, total):
                _scan.update(done=done, total=total)
            faces.scan_all(faces.pictures_under(ROOT), progress=progress)
        finally:
            _scan["running"] = False
    threading.Thread(target=run, daemon=True).start()


def _inside(path: str) -> Path | None:
    p = Path(path)
    return p if ROOT in p.parents and p.is_file() else None


def picture_faces(p: Path, hidden: bool = False) -> dict:
    if faces.missing():
        return {"faces": [], "error": faces.missing()}
    faces.scan(p)
    return {"faces": faces.faces_of(p, hidden), "people": meta(p)[3], "names": faces.all_names()}


def face_crop(fid: int) -> bytes:
    """A small square picture of one face (cached like thumbnails)."""
    row = faces.face_box(fid)
    if not row or not _inside(row[0]):
        raise FileNotFoundError
    p, x, y, w, h = Path(row[0]), *row[1:]
    st = p.stat()
    key = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{x:.4f},{y:.4f},{w:.4f},{h:.4f}".encode()).hexdigest()
    cf = CACHE / key[:2] / (key + "-f.jpg")
    if not cf.exists():
        with Image.open(p) as im:
            im.draft("RGB", (1600, 1600))
            im = ImageOps.exif_transpose(im).convert("RGB")
            W, H = im.size
            side = max(w * W, h * H) * 1.5  # some room around the face
            cx, cy = (x + w / 2) * W, (y + h / 2) * H
            box = (int(max(cx - side / 2, 0)), int(max(cy - side / 2, 0)),
                   int(min(cx + side / 2, W)), int(min(cy + side / 2, H)))
            t = im.crop(box)
            t.thumbnail((200, 200))
            cf.parent.mkdir(parents=True, exist_ok=True)
            t.save(cf, "JPEG", quality=85)
    return cf.read_bytes()


def people_overview() -> dict:
    out = {"root": ROOT.name, "running": _scan["running"], "done": _scan["done"], "todo": _scan["total"],
           "error": faces.missing(), "persons": [], "groups": [], "suggested": {}}
    if out["error"]:
        return out
    pics = faces.pictures_under(ROOT)
    out["total"] = len(pics)
    out["unscanned"] = len(faces.needs_scan(pics)) if not _scan["running"] else None
    out.update(faces.counts(str(ROOT)))
    out["persons"] = faces.people(str(ROOT))
    inside = faces.face_ids_under(str(ROOT))
    sugg = faces.suggestions(sorted(inside))
    for n, _ in sugg.values():
        out["suggested"][n] = out["suggested"].get(n, 0) + 1
    out["groups"] = faces.groups(inside, limit=40)
    return out


def person_view(name: str) -> dict:
    counts = album_counts()
    items = []
    for path in faces.pictures_of(name, str(ROOT)):
        p = _inside(path)
        if p:
            x = item(p, counts)
            x["folder"] = rel(p.parent)
            items.append(x)
    items.sort(key=lambda r: (not r["taken"], r["taken"], natkey(r["name"])))
    if faces.missing():
        return {"root": ROOT.name, "name": name, "images": items, "suggest": []}
    inside = faces.face_ids_under(str(ROOT))
    sugg = sorted(((s, fid) for fid, (n, s) in faces.suggestions(sorted(inside)).items() if n == name),
                  reverse=True)
    return {"root": ROOT.name, "name": name, "images": items, "suggest": [fid for _, fid in sugg]}


def face_info(ids: list[int]) -> dict:
    """{face id: the picture it is in (as in a folder listing), the face's box,
    and its name if named, or 'ignored'} for faces under ROOT."""
    counts = album_counts()
    out = {}
    for fid, path, x, y, w, h, name, state in faces.face_rows(ids[:300]):
        p = _inside(path)
        if p:
            out[fid] = {**item(p, counts), "folder": rel(p.parent), "box": [x, y, w, h],
                        "face": name if state == "named" else ("ignored" if state == "ignored" else None)}
    return out


def log_names(changed: dict) -> list:
    """Log {path: (old persons, new persons)}; forget cached captions."""
    EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(EDIT_LOG, "a", encoding="utf-8") as log:
        for path, (old, new) in changed.items():
            if old != new:
                log.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "file": path,
                                      "old_people": old, "new_people": new}, ensure_ascii=False) + "\n")
    with _lock:
        for k in [k for k in _meta_cache if str(k[0]) in changed]:
            del _meta_cache[k]
    return [rel(Path(p)) for p in changed if _inside(p)]


def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix() if p != ROOT else ""


def thumbnail(p: Path) -> bytes:
    st = p.stat()
    h = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{THUMB}".encode()).hexdigest()
    cf = CACHE / h[:2] / (h + ".jpg")
    if cf.exists():
        return cf.read_bytes()
    with Image.open(p) as im:
        im.draft("RGB", (THUMB * 2, THUMB * 2))
        t = ImageOps.exif_transpose(im).convert("RGB")
        t.thumbnail((THUMB, THUMB))
        buf = io.BytesIO()
        t.save(buf, "JPEG", quality=82)
    data = buf.getvalue()
    cf.parent.mkdir(parents=True, exist_ok=True)
    cf.write_bytes(data)
    return data


def as_jpeg(p: Path, size: int = 3000) -> bytes:
    """Full-view JPEG of a TIFF (cached like thumbnails)."""
    st = p.stat()
    h = hashlib.sha1(f"{p}|{st.st_mtime_ns}|full{size}".encode()).hexdigest()
    cf = CACHE / h[:2] / (h + ".jpg")
    if not cf.exists():
        with Image.open(p) as im:
            t = ImageOps.exif_transpose(im)
            if t.mode not in ("RGB", "L"):
                t = t.convert("RGB")
            t.thumbnail((size, size))
            cf.parent.mkdir(parents=True, exist_ok=True)
            t.save(cf, "JPEG", quality=90)
    return cf.read_bytes()


def save_description(p: Path, text: str) -> None:
    """Write TEXT as the picture's description.

    The text goes into XMP dc:description, EXIF ImageDescription and EXIF
    XPComment (shown as "Comments" in Windows file properties). Older
    copies of the description that would otherwise still be shown (EXIF
    UserComment, IPTC caption, caption/note in .comments/<file>.xml) are
    cleared; the place is not touched. The file's modification
    time is updated, so syncing sees the change.
    """
    text = "\n".join(l.rstrip() for l in text.replace("\r", "").strip().split("\n"))
    v = html.escape(text, quote=False).replace("\n", "&#xa;")  # decoded by -E
    args = ["exiftool", "-charset", "utf8", "-charset", "filename=utf8", "-E", "-m", "-q",
            "-overwrite_original", f"-XMP-dc:Description={v}", f"-EXIF:ImageDescription={v}",
            f"-EXIF:XPComment={v}",
            "-EXIF:UserComment=", "-IPTC:Caption-Abstract=", str(p)]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "exiftool failed")

    clear_sidecar(p, ("caption", "note"))


def clear_sidecar(p: Path, tags: tuple) -> None:
    """Empty the given fields in digiKam's .comments/<file>.xml, if any."""
    side = p.parent / ".comments" / (p.name + ".xml")
    if side.exists():
        try:
            tree = ET.parse(side)
            changed = False
            for tag in tags:
                e = tree.getroot().find(tag)
                if e is not None and (e.text or "").strip():
                    e.text = ""
                    changed = True
            if changed:
                tree.write(side, encoding="UTF-8", xml_declaration=True)
        except ET.ParseError:
            pass


def save_place(p: Path, place: str) -> None:
    """Write (or with '' clear) the place where the picture was taken.

    The text goes into XMP Iptc4xmpCore:Location and IPTC Sub-location, the
    standard "sub-location" fields that digiKam, Lightroom and others read.
    The place in .comments/<file>.xml is cleared, so the file holds the only
    copy. The file's modification time is updated, so syncing sees the change.
    """
    place = " ".join(place.split())
    args = ["exiftool", "-charset", "utf8", "-charset", "filename=utf8", "-charset", "iptc=utf8",
            "-m", "-q", "-overwrite_original",
            f"-XMP-iptcCore:Location={place}", f"-IPTC:Sub-location={place}"]
    if place:
        args.append("-IPTC:CodedCharacterSet=UTF8")
    r = subprocess.run(args + [str(p)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "exiftool failed")
    clear_sidecar(p, ("place",))



DATE_RE = re.compile(r"\s*(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})\.(\d{1,2})\.(\d{4}))"
                     r"(?:\s*(?:[T ]|klo)\s*(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?)?\s*")


def parse_taken(s: str) -> str:
    """'2004-07-05 13:37[:10]', '5.7.2004 13.37' (also 'klo') or a bare date ->
    'YYYY-MM-DD[ HH:MM:SS]'; '' clears. ValueError if not understood."""
    if not s.strip():
        return ""
    m = DATE_RE.fullmatch(s)
    if not m:
        raise ValueError("Write the date as 2004-07-05 13:37 or 5.7.2004 13.37")
    g = m.groups()
    y, mo, d = (g[0], g[1], g[2]) if g[0] else (g[5], g[4], g[3])
    try:
        t = datetime(int(y), int(mo), int(d), int(g[6] or 0), int(g[7] or 0), int(g[8] or 0))
    except ValueError:
        raise ValueError(f"No such date: {s.strip()}") from None
    return t.strftime("%Y-%m-%d %H:%M:%S") if g[6] else t.strftime("%Y-%m-%d")


def save_taken(p: Path, value: str) -> None:
    """Set (or with '' clear) the time the picture was taken.

    A full time goes into EXIF DateTimeOriginal and the XMP date-taken
    fields. A bare date is written to XMP only (XMP allows a date without a
    time; EXIF does not), so no made-up time of day appears. Old sub-second
    values are removed. The file's modification time is updated.
    """
    if value and len(value) > 10:
        exif, xmp = value.replace("-", ":"), value.replace(" ", "T")
    else:
        exif, xmp = "", value
    args = ["exiftool", "-charset", "utf8", "-charset", "filename=utf8", "-m", "-q",
            "-overwrite_original", f"-EXIF:DateTimeOriginal={exif}", "-EXIF:SubSecTimeOriginal=",
            f"-XMP-exif:DateTimeOriginal={xmp}", f"-XMP-photoshop:DateCreated={xmp}", str(p)]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "exiftool failed")


def save_changes(p: Path, text: str | None, taken: str | None,
                 place: str | None = None) -> tuple[str, str, str]:
    """Apply a description, date and/or place change; log it; return
    (desc, taken, place)."""
    old = meta(p)
    if taken is not None:
        save_taken(p, parse_taken(taken))
    if text is not None:
        save_description(p, text)
    if place is not None:
        save_place(p, place)
    with _lock:  # drop cached metadata (also when a quick edit keeps the same mtime)
        for k in [k for k in _meta_cache if k[0] == p]:
            del _meta_cache[k]
    new = meta(p)
    EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(EDIT_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "file": str(p),
                            "old": old[0], "new": new[0], "old_taken": old[1], "new_taken": new[1],
                            "old_place": old[2], "new_place": new[2]},
                           ensure_ascii=False) + "\n")
    return new[:3]


def save_folder(d: Path, title: str | None = None, about: str | None = None,
                cover: str | None = None) -> tuple[str, str, str]:
    """Change the folder's name, description and/or cover in folder.txt
    (None = keep as is). Logged to EDIT_LOG."""
    old = folder_info(d)
    t, a, c = old
    if title is not None:
        t = " ".join(title.split())
    if about is not None:
        a = "\n".join(l.rstrip() for l in about.replace("\r", "").strip().split("\n")).strip()
    if cover is not None:
        c = cover.strip()
        if c and not ((d / c).resolve().is_file() and d.resolve() in (d / c).resolve().parents):
            raise ValueError(f"No such picture in the folder: {c}")
    write_folder_info(d, t, a, c)
    new = folder_info(d)
    EDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(EDIT_LOG, "a", encoding="utf-8") as log:
        log.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "folder": str(d),
                              "old": list(old), "new": list(new)}, ensure_ascii=False) + "\n")
    return new


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the terminal quiet
        pass

    def do_POST(self):
        # Only our own page may save: right Host (no DNS rebinding) and the
        # per-run token (other websites can't read it or send the header).
        if (self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                or self.headers.get("X-Kuva-Token") != TOKEN or READ_ONLY):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        route = urlparse(self.path).path
        if route not in ("/api/save", "/api/folder", "/api/album", "/api/albumorder", "/api/albumnew",
                         "/api/facenames", "/api/facereject", "/api/facerename", "/api/facescan",
                         "/api/faceundo", "/api/faceadd", "/api/facebox"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1 << 20)))
            if route == "/api/albumorder":
                res = set_album_items(str(body["file"]), list(body["items"]), list(body.get("known", [])))
                self.send(json.dumps(res, ensure_ascii=False).encode(), "application/json")
                return
            if route.startswith("/api/face"):
                if faces.missing():
                    raise RuntimeError(faces.missing())
                res = {}
                if route == "/api/facescan":
                    start_scan()
                elif route == "/api/facereject":
                    ids = [int(i) for i in body["ids"]]
                    res["undo"] = faces.snapshot(ids)
                    faces.reject(ids, str(body["name"]))
                elif route == "/api/faceundo":
                    res["changed"] = log_names(faces.restore(list(body["undo"])))
                elif route == "/api/faceadd":
                    pic = safe(body["p"])
                    if pic is None or not pic.is_file():
                        raise FileNotFoundError(body["p"])
                    res["id"] = faces.add_face(pic, [float(v) for v in body["box"]][:4])
                    res["undo"] = [{"id": res["id"], "delete": True}]
                elif route == "/api/facebox":
                    fid = int(body["id"])
                    res["undo"] = faces.snapshot([fid])
                    res["changed"] = log_names(faces.set_box(fid, [float(v) for v in body["box"]][:4]))
                else:
                    if route == "/api/facerename":
                        new = " ".join(str(body["new"]).split())
                        if not new or new == "-":
                            raise ValueError("Give the new name")
                        changed = faces.rename(str(body["old"]), new)
                    else:
                        names = {int(k): (None if v is None else str(v)) for k, v in dict(body["names"]).items()}
                        res["undo"] = faces.snapshot(names)
                        changed = faces.set_names(names)
                    res["changed"] = log_names(changed)
                self.send(json.dumps(res, ensure_ascii=False).encode(), "application/json")
                return
            if route == "/api/albumnew":
                f = new_album(album_base(), str(body.get("title", "")))
                self.send(json.dumps({"file": f.name}, ensure_ascii=False).encode(), "application/json")
                return
            p = safe(body["p"])
            if route == "/api/folder":
                if p is None or not p.is_dir():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                opt = lambda k: None if body.get(k) is None else str(body[k])
                title, about, cov = save_folder(p, opt("title"), opt("about"), opt("cover"))
                self.send(json.dumps({"title": title, "about": about, "cover": cov},
                                     ensure_ascii=False).encode(),
                          "application/json")
                return
            if p is None or not p.is_file() or p.suffix.lower() not in IMG_EXT:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if route == "/api/album":
                res = change_album(p, body.get("file") and str(body["file"]),
                                   body.get("title") and str(body["title"]), bool(body.get("add", True)))
                self.send(json.dumps(res, ensure_ascii=False).encode(), "application/json")
                return
            text, taken, place = body.get("text"), body.get("taken"), body.get("place")
            if text is not None:
                text = str(text)
            if place is not None:
                place = str(place)
            if taken is not None:
                taken = str(taken)
                parse_taken(taken)  # validate before writing anything
            desc, taken, place = save_changes(p, text, taken, place)
            self.send(json.dumps({"desc": desc, "taken": taken, "place": place}, ensure_ascii=False).encode(),
                      "application/json")
        except (KeyError, TypeError, AttributeError):
            self.send_error(HTTPStatus.BAD_REQUEST)
        except (ValueError, RuntimeError, OSError) as e:
            self.send_response(HTTPStatus.BAD_REQUEST if isinstance(e, ValueError)
                               else HTTPStatus.INTERNAL_SERVER_ERROR)
            msg = json.dumps({"error": str(e)}, ensure_ascii=False).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    def send(self, body: bytes, ctype: str, cache: bool = False):
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = safe_album(q["a"][0]) if "a" in q else safe(q.get("p", [""])[0])
        try:
            if u.path == "/api/albumlist":
                self.send(json.dumps(albums_overview(), ensure_ascii=False).encode(), "application/json")
                return
            if u.path == "/api/albumview":
                try:
                    self.send(json.dumps(album_view(q.get("f", [""])[0]), ensure_ascii=False).encode(),
                              "application/json")
                except ValueError:
                    self.send_error(HTTPStatus.NOT_FOUND)
                return
            if u.path == "/api/people":
                self.send(json.dumps(people_overview(), ensure_ascii=False).encode(), "application/json")
                return
            if u.path == "/api/person":
                self.send(json.dumps(person_view(q.get("name", [""])[0]), ensure_ascii=False).encode(),
                          "application/json")
                return
            if u.path == "/api/faceinfo":
                ids = [int(i) for i in q.get("ids", [""])[0].split(",") if i.strip().isdigit()]
                self.send(json.dumps(face_info(ids), ensure_ascii=False).encode(), "application/json")
                return
            if u.path == "/face":
                try:
                    self.send(face_crop(int(q.get("id", ["0"])[0])), "image/jpeg", cache=True)
                except (FileNotFoundError, ValueError, OSError):
                    self.send_error(HTTPStatus.NOT_FOUND)
                return
            if u.path == "/":
                page = PAGE.replace("__TOKEN__", "" if READ_ONLY else TOKEN)
                self.send(page.encode(), "text/html; charset=utf-8")
            elif p is None or not p.exists():
                self.send_error(HTTPStatus.NOT_FOUND)
            elif u.path == "/api/faces" and p.is_file():
                self.send(json.dumps(picture_faces(p, q.get("hidden") == ["1"]), ensure_ascii=False).encode(),
                          "application/json")
            elif u.path == "/api/albums" and p.is_file():
                self.send(json.dumps(albums_of(p), ensure_ascii=False).encode(), "application/json")
            elif u.path == "/api/list" and p.is_dir():
                self.send(json.dumps(listing(p), ensure_ascii=False).encode(), "application/json")
            elif u.path == "/thumb" and p.is_file():
                self.send(thumbnail(p), "image/jpeg", cache=True)
            elif u.path == "/img" and p.is_file():
                if p.suffix.lower() in (".tif", ".tiff"):  # browsers can't show TIFF
                    self.send(as_jpeg(p), "image/jpeg", cache=True)
                else:
                    ctype = {".png": "image/png", ".webp": "image/webp"}.get(p.suffix.lower(), "image/jpeg")
                    self.send(p.read_bytes(), ctype, cache=True)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError):
            pass


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pictures</title>
<style>
:root{--bg:#f6f4f0;--fg:#1d1b18;--muted:#6b665e;--card:#fff;--line:#e2ddd4;--accent:#8a5a2b}
@media (prefers-color-scheme:dark){:root{--bg:#161513;--fg:#ece8e1;--muted:#9a948a;--card:#211f1c;--line:#34312c;--accent:#d9a066}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}
header{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);
  padding:12px 20px;display:flex;flex-wrap:wrap;gap:12px;align-items:center}
#crumbs{font-size:20px;font-weight:600;margin-right:auto}
#crumbs a{color:var(--accent);text-decoration:none}
header input[type=search]{padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg);min-width:200px}
header label{color:var(--muted);font-size:14px}
main{padding:20px;display:grid;gap:18px;grid-template-columns:repeat(auto-fill,minmax(230px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden;cursor:pointer;
  display:flex;flex-direction:column;text-decoration:none;color:inherit}
.card img{width:100%;aspect-ratio:4/3;object-fit:contain;background:#0001;display:block}
.card .ph{aspect-ratio:4/3;display:grid;place-items:center;font-size:48px;background:#0001}
.card .cap{padding:8px 10px 10px;white-space:pre-line}
.card .d:empty{display:none}
.card .m{font-size:12px;color:var(--muted);margin-top:3px}
.card.dir .d{font-weight:600}
#msg{padding:20px;color:var(--muted)}
#folder{padding:16px 20px 0;max-width:900px}
#folder:empty{display:none}
#folder h2{margin:0;font-size:22px}
#folder .about{white-space:pre-line;color:var(--muted);margin-top:4px}
#folder button{font:inherit;font-size:13px;margin-top:6px;padding:3px 10px;border-radius:6px;cursor:pointer;
  border:1px dashed var(--line);background:none;color:var(--accent)}
#folder input,#folder textarea{font:inherit;width:100%;padding:6px 10px;border:1px solid var(--line);
  border-radius:6px;background:var(--card);color:var(--fg);display:block;margin-top:6px}
#folder input{font-size:18px;font-weight:600}
#folder textarea{min-height:4em;resize:vertical}
#folder .tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
#folder .tools .fsave{background:var(--accent);color:var(--bg);border:1px solid var(--accent)}
#folder .err{color:#c33}
#folder small{color:var(--muted)}
#lb{position:fixed;inset:0;background:#000e;display:none;flex-direction:column;z-index:10}
#lb.on{display:flex}
#lb img{flex:1;min-height:0;object-fit:contain;width:100%;padding:16px 60px 0}
#lb .cap{color:#eee;padding:12px 20px 16px;font-size:18px}
#lb .row{display:grid;grid-template-columns:minmax(6em,1fr) minmax(0,4fr) minmax(6em,1fr);gap:16px;align-items:center}
#lb .dt,#lb .fn{color:#aaa;font-size:13px;overflow-wrap:anywhere}
#lb .dt{text-align:left}#lb .fn{text-align:right}
#lb .dt{color:#ddd;font-size:inherit;overflow-wrap:normal}
#lb .mid{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;justify-content:center;text-align:center;min-width:0}
#lb .mid .d{white-space:pre-line}
#lb .cap small{display:block;color:#aaa;font-size:13px;margin-top:6px;text-align:center}
#lb .cap button.edit{position:static;transform:none;font-size:14px;padding:4px 10px;border-radius:6px;
  border:1px solid #fff5;background:#ffffff14;color:#ddd;white-space:nowrap}
#lb .cap button.setcover{position:static;transform:none;font-size:14px;padding:4px 10px;border-radius:6px;
  border:1px solid #fff3;background:none;color:#bbb;white-space:nowrap}
#lb .cap button.setcover:hover{background:#ffffff2a;color:#fff}
#lb .iscover{color:#d9a066;font-size:14px;white-space:nowrap}
#lb .cap button.edit:hover{background:#ffffff2a;color:#fff}
@media (max-width:700px){#lb .row{grid-template-columns:1fr 1fr}#lb .mid{grid-column:1/-1;order:-1}}
#lb button{position:absolute;top:50%;transform:translateY(-50%);background:none;border:0;color:#fff;font-size:44px;cursor:pointer;padding:10px}
#lb .prev{left:4px}#lb .next{right:4px}
#lb .close{top:28px;right:8px;font-size:32px}
#lb .fs{top:28px;right:56px;font-size:26px;opacity:.7}
#lb .fs:hover{opacity:1}
#lb:fullscreen{background:#000}
#lb .cap .tools{margin-top:10px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
#lb .cap .tools button,#lb .cap .tools span{position:static;transform:none;font-size:15px;padding:6px 14px;
  border-radius:6px;border:1px solid #fff5;background:#ffffff14;color:#eee;white-space:normal}
#lb .cap .tools button:hover{background:#ffffff2a}
#lb .cap .tools .save{background:#d9a066;color:#1d1b18;border-color:#d9a066}
#lb .cap .tools span{border:0;background:none;color:#f99}
#lb textarea{width:min(760px,100%);min-height:5.5em;font:inherit;font-size:17px;line-height:1.4;padding:8px 10px;
  border-radius:6px;border:1px solid #fff6;background:#111;color:#eee;resize:vertical;display:block;margin:0 auto}
#lb .cap button.editdt{position:static;transform:none;font:inherit;color:#ddd;background:none;
  border:1px dashed #fff4;border-radius:6px;padding:3px 8px;cursor:pointer;text-align:left}
#lb .cap button.editdt:hover{color:#fff;border-color:#fffa;background:#ffffff14}
#lb .tk{display:flex;flex-direction:column;gap:4px;font-size:13px;color:#aaa}
#lb .tk input{font:inherit;font-size:15px;padding:6px 8px;border-radius:6px;border:1px solid #fff6;
  background:#111;color:#eee;width:100%;min-width:0;box-sizing:border-box}
#lb .cap button.albums{position:static;transform:none;font-size:14px;padding:4px 10px;border-radius:6px;
  border:1px solid #fff3;background:none;color:#bbb;white-space:nowrap}
#lb .cap button.albums:hover{background:#ffffff2a;color:#fff}
#lb .alist{display:flex;flex-direction:column;gap:6px;align-items:flex-start;width:min(760px,100%);margin:0 auto;
  max-height:40vh;overflow:auto;font-size:16px;text-align:left}
#lb .alist label{cursor:pointer}
#lb .alist small{color:#aaa}
#lb .newalb{font:inherit;font-size:15px;padding:6px 8px;border-radius:6px;border:1px solid #fff6;background:#111;color:#eee;min-width:14em}
#lb .dtcol{display:flex;flex-direction:column;align-items:flex-start;gap:4px}
#lb .pl{color:#aaa;font-size:13px}
#lb .plrow{display:flex;gap:8px;align-items:center;width:min(760px,100%);margin:8px auto 0;font-size:14px;color:#aaa}
#lb .plrow input{flex:1;min-width:0;font:inherit;font-size:16px;padding:6px 8px;border-radius:6px;border:1px solid #fff6;
  background:#111;color:#eee}
header a#alblink{color:var(--accent);text-decoration:none;font-size:14px}
body.albmode header input[type=search],body.albmode header label{display:none}
.card .ph{color:var(--muted)}
.acard{cursor:grab}
.card.dragging{opacity:.35}
.card.dropL{box-shadow:-5px 0 0 var(--accent)}
.card.dropR{box-shadow:5px 0 0 var(--accent)}
.atools{display:flex;gap:6px;align-items:center;margin-top:8px;white-space:normal}
.atools button{font:inherit;font-size:13px;padding:2px 9px;border-radius:6px;border:1px solid var(--line);
  background:var(--card);color:var(--fg);cursor:pointer}
.atools button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
.atools button:disabled{opacity:.3;cursor:default}
.atools button.rm{margin-left:auto}
.atools span{color:var(--muted);font-size:12px;min-width:1.6em;text-align:center}
#folder .tools input{display:inline-block;width:auto;flex:1;min-width:12em;max-width:28em;font-size:15px;font-weight:400;margin:0}
#folder .ok{color:#3a3}
.txt{line-height:1.55}
.txt h3{font-size:22px;margin:8px 0 2px}.txt h4{font-size:18px;margin:8px 0 2px}.txt h5{font-size:16px;margin:8px 0 2px}
.txt p{margin:6px 0}
.card.tcard{grid-column:1/-1;cursor:grab;padding:8px 14px 10px;max-width:900px}
.card.tcard .txt:empty::before{content:'(empty text)';color:var(--muted)}
.tcard textarea{width:100%;min-height:8em;font:inherit;line-height:1.5;padding:8px 10px;border:1px solid var(--line);
  border-radius:6px;background:var(--bg);color:var(--fg);resize:vertical}
.tcard .help{font-size:12px;color:var(--muted)}
header a#pplink{color:var(--accent);text-decoration:none;font-size:14px}
.card img.facepic{aspect-ratio:1;object-fit:cover}
h3.sect{grid-column:1/-1;margin:12px 0 0;font-size:18px}
.crops{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.crops img{width:84px;height:84px;object-fit:cover;border-radius:6px;cursor:pointer;border:2px solid transparent}
.crops img.off{opacity:.25;border-color:#c33}
.fc{position:relative;display:inline-flex;flex-direction:column;align-items:center;width:88px}
.fc .fd{font-size:11px;color:var(--muted);line-height:1.2;min-height:1.2em;white-space:nowrap}
.fc .open,#folder .fc .open{position:absolute;top:4px;right:4px;margin:0;font-size:14px;line-height:1;padding:3px 5px;
  border-radius:5px;border:0;background:#000b;color:#fff;cursor:pointer;opacity:0}
.fc:hover .open,#folder .fc:hover .open{opacity:1}
.fc.lastseen img{outline:3px solid var(--accent);outline-offset:1px}
.lastseen:not(.fc){outline:2px dashed var(--accent);outline-offset:4px}
#peek{position:fixed;z-index:20;background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px;
  padding:8px;box-shadow:0 6px 24px #0006;pointer-events:none;font-size:13px;max-width:500px;display:none}
#peek .pw{position:relative;display:block;width:fit-content}
#peek .pw img{display:block;max-width:480px;max-height:360px;border-radius:4px}
#peek .bx{position:absolute;border:3px solid #d9a066;border-radius:3px;box-shadow:0 0 0 1px #000a}
#peek .ln{margin-top:5px}#peek .mu{color:var(--muted)}#peek .hint{font-size:12px;font-style:italic}
#fo .face.hl{border-color:#fff;border-width:3px;box-shadow:0 0 0 3px #d9a066}
.gtools{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.gtools input{font:inherit;padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);min-width:14em}
.gtools button{font:inherit;font-size:13px;padding:3px 10px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
.gtools button:hover{border-color:var(--accent);color:var(--accent)}
.gtools .err{color:#c33}
#folder .sugg{margin-top:12px}
#folder .sugg h3{margin:0;font-size:18px}
#lb .ppl{color:#aaa;font-size:14px;margin-top:4px;width:100%}
#lb .cap button.faces{position:static;transform:none;font-size:14px;padding:4px 10px;border-radius:6px;
  border:1px solid #fff3;background:none;color:#bbb;white-space:nowrap}
#lb .cap button.faces:hover,#lb .cap button.faces.on{background:#ffffff2a;color:#fff}
#fo{position:absolute;pointer-events:none}
#fo .face{position:absolute;border:2px solid #fffb;border-radius:4px;box-shadow:0 0 0 1px #0009;pointer-events:auto;cursor:pointer}
#fo .face.named{border-color:#8fd88f}
#fo .face.sug{border-color:#d9a066;border-style:dashed}
#fo .face.hid{border-color:#fff6;border-style:dotted;box-shadow:none}
#fo.draw{pointer-events:auto;cursor:crosshair}#fo.draw .face{pointer-events:none}
#fo .face.newbox{border:2px dashed #fff;box-shadow:0 0 0 1px #000a}
#fo .face.sel{cursor:move;touch-action:none}
#fo .hd{position:absolute;width:12px;height:12px;background:#fff;border:1px solid #000;border-radius:2px;touch-action:none}
#fo .hd.nw{left:-7px;top:-7px;cursor:nwse-resize}#fo .hd.ne{right:-7px;top:-7px;cursor:nesw-resize}
#fo .hd.sw{left:-7px;bottom:-7px;cursor:nesw-resize}#fo .hd.se{right:-7px;bottom:-7px;cursor:nwse-resize}
#fo .face.hid .nm{color:#bbb;font-style:italic}
#undo{position:fixed;left:50%;top:14px;transform:translateX(-50%);z-index:30;display:none;gap:14px;align-items:center;
  background:#222;color:#eee;padding:10px 16px;border-radius:8px;box-shadow:0 6px 24px #0008;font-size:15px}
#undo button{background:none;border:0;color:#e8b77f;font:inherit;font-weight:600;cursor:pointer;padding:0;text-decoration:underline}
#fo .face .nm{position:absolute;top:100%;left:50%;transform:translateX(-50%);margin-top:3px;background:#000c;color:#fff;
  font-size:13px;padding:1px 6px;border-radius:4px;white-space:nowrap}
#fo .face.sug .nm{color:#e8b77f}
#fo .pop{position:absolute;top:100%;left:50%;transform:translateX(-50%);margin-top:3px;background:#222;border:1px solid #fff5;
  border-radius:6px;padding:6px;display:flex;gap:6px;z-index:3;cursor:default}
#fo .pop input{font:inherit;font-size:15px;padding:4px 8px;border-radius:6px;border:1px solid #fff6;background:#111;color:#eee;width:13em}
#fo .pop button{position:static;transform:none;font-size:14px;padding:4px 10px;border-radius:6px;border:1px solid #fff5;
  background:#ffffff14;color:#eee;white-space:nowrap}
#fo .pop button.ok{background:#d9a066;color:#1d1b18;border-color:#d9a066}
#fo .none{position:absolute;left:50%;top:8px;transform:translateX(-50%);background:#000c;color:#ddd;padding:3px 10px;border-radius:6px;font-size:14px}
</style></head><body>
<header><div id="crumbs"></div>
<a id="pplink" href="#@people">👤 People</a>
<a id="alblink" href="#@albums">📚 Albums</a>
<input id="q" type="search" placeholder="Search captions…">
<label><input id="only" type="checkbox"> only with captions</label></header>
<div id="folder"></div><div id="msg"></div><main id="grid"></main>
<div id="lb"><img alt=""><div class="cap"></div>
<button class="prev" aria-label="Previous">‹</button><button class="next" aria-label="Next">›</button>
<button class="fs" aria-label="Full screen" title="Full screen (F)">⛶</button>
<button class="close" aria-label="Close">✕</button><div id="fo"></div></div>
<datalist id="names"></datalist><div id="peek"></div><div id="undo" role="status"></div>
<script>
const $=s=>document.querySelector(s), grid=$('#grid'), lb=$('#lb');
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const enc=encodeURIComponent;
let data={dirs:[],images:[]}, shown=[], cur=0;

let albumMode=null;  // null = folder, 'list' = albums page, or the album shown
const isrc=(p,kind)=>p.path!=null?`/${kind}?p=${enc(p.path)}`:`/${kind}?a=${enc(p.rel)}`;
async function load(){
  const path=decodeURIComponent(location.hash.slice(1));
  albumMode=null; personMode=null; document.body.classList.remove('albmode'); clearTimeout(scanTimer);
  if(path==='@people'||path.startsWith('@person/')) return loadPeople(path);
  if(path.startsWith('@')) return loadAlbums(path);
  $('#msg').textContent='Reading pictures…'; grid.innerHTML='';
  const r=await fetch('/api/list?p='+enc(path));
  if(!r.ok){$('#msg').textContent='Folder not found.';return}
  data=await r.json();
  const parts=data.path?data.path.split('/'):[];
  $('#crumbs').innerHTML=`<a href="#">${esc(data.root)}</a>`+parts.map((p,i)=>
    ` / <a href="#${enc(parts.slice(0,i+1).join('/'))}">${esc(p)}</a>`).join('');
  document.title=data.title||parts.at(-1)||data.root;
  showFolder();
  const n=data.images.length, d=data.images.filter(x=>x.desc).length;
  $('#msg').textContent=n?`${n} pictures, ${d} with a caption`:(data.dirs.length?'':'No pictures.');
  render();
}
function dirInfo(x){const a=[];
  if(x.pics) a.push(`${x.pics} ${x.pics==1?'picture':'pictures'}`);
  if(x.subs) a.push(`${x.subs} ${x.subs==1?'folder':'folders'}`);
  return a.join(' · ')||'empty';}
async function loadAlbums(h){
  document.body.classList.add('albmode'); grid.innerHTML=''; fbox.innerHTML=''; shown=[];
  $('#msg').textContent='Reading albums…';
  if(h==='@albums'){
    const j=await (await fetch('/api/albumlist')).json();
    albumMode='list'; data={dirs:[],images:[],title:'',about:'',path:'',root:j.root,cover:''};
    $('#crumbs').innerHTML=`<a href="#">${esc(j.root)}</a> / Albums`; document.title='Albums';
    $('#msg').textContent=j.albums.length?`${j.albums.length} ${j.albums.length==1?'album':'albums'}`:'No albums yet.';
    grid.innerHTML=j.albums.map(a=>`<a class="card dir" href="#@album/${enc(a.file)}">${a.cover
        ?`<img loading="lazy" src="/thumb?a=${enc(a.cover)}" alt="">`:'<div class="ph">📚</div>'}
      <div class="cap"><div class="d">${esc(a.title)}</div><div class="m">${a.n} ${a.n==1?'picture':'pictures'}${a.viewers.length?' · 👥 '+esc(a.viewers.join(', ')):''}</div></div></a>`).join('');
    if(TOKEN){
      fbox.innerHTML=`<div class="tools"><input class="newa" placeholder="Name of a new album"><button class="fsave mka">Create album</button><span class="err"></span></div>`;
      const mk=async()=>{const t=fbox.querySelector('.newa').value.trim(); if(!t) return;
        try{const r=await fetch('/api/albumnew',{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},
            body:JSON.stringify({title:t})}); const k=await r.json().catch(()=>({}));
          if(!r.ok) throw new Error(k.error||('error '+r.status)); location.hash='@album/'+k.file;}
        catch(e){fbox.querySelector('.err').textContent='Failed: '+e.message}};
      fbox.querySelector('.mka').onclick=mk;
      fbox.querySelector('.newa').addEventListener('keydown',e=>{if(e.key==='Enter')mk()});}
    return;}
  const r=await fetch('/api/albumview?f='+enc(h.slice('@album/'.length)));
  if(!r.ok){$('#msg').textContent='Album not found.';return}
  showAlbum(await r.json());}
function md(s){let out='', para=[];
  const inl=t=>esc(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/\*(.+?)\*/g,'<i>$1</i>');
  const flush=()=>{if(para.length) out+=`<p>${para.map(inl).join('<br>')}</p>`; para=[];};
  for(const l of String(s||'').split('\n')){const m=l.match(/^(#{1,3})\s+(.*)$/);
    if(m){flush(); const h=m[1].length+2; out+=`<h${h}>${inl(m[2])}</h${h}>`;}
    else if(!l.trim()) flush(); else para.push(l.trim());}
  flush(); return out;}
function showAlbum(a){
  albumMode=a; a.known=a.items.filter(x=>x.rel).map(x=>x.rel);
  data={dirs:[],images:a.items.filter(x=>x.rel&&!x.missing),title:a.title,about:'',path:'',root:a.root,cover:''};
  $('#crumbs').innerHTML=`<a href="#">${esc(a.root)}</a> / <a href="#@albums">Albums</a> / ${esc(a.title)}`;
  document.title=a.title; render();}
const atools=(i,n,text,num)=>`<div class="atools"><button data-mv="-1"${i?'':' disabled'} title="Move earlier">◀</button>`
  +`<span>${text?'':num}</span><button data-mv="1"${i<n-1?'':' disabled'} title="Move later">▶</button>`
  +(text?'<button data-ed="1" title="Edit the text">✎</button>'
    :`<button data-add="1" title="Add a text after this picture">＋ Text</button>`)
  +`<button class="rm" data-rm="1" title="${text?'Delete the text':'Remove from the album (the picture itself stays)'}">✕</button></div>`;
let editingText=null;  // index of the text being edited
function renderAlbum(){const a=albumMode, n=a.items.length;
  shown=a.items.filter(x=>x.rel&&!x.missing); data.images=shown;
  const npics=a.items.filter(x=>x.rel).length;
  let num=0; const nums=a.items.map(x=>x.rel?++num:0);  // picture numbers (texts not counted)
  fbox.innerHTML=`<h2>${esc(a.title)}</h2>`
    +`<div class="about">${a.viewers.length?'👥 Also shown to: '+esc(a.viewers.join(', ')):'Shown only to the full-access logins.'}</div>`
    +(TOKEN?`<div class="tools"><button class="addfirst">＋ Text at the start</button>${npics>1?'<button class="bydate">Sort pictures by time taken</button>':''}
      <small>Drag or use ◀ ▶; changes are saved at once in ${esc(a.dir)}/${esc(a.file)}.</small>
      <span class="ok"></span><span class="err"></span></div>`:'');
  fbox.querySelector('.addfirst')?.addEventListener('click',()=>addText(0));
  fbox.querySelector('.bydate')?.addEventListener('click',()=>{  // pictures by date; texts keep their places
    const slots=[], pics=[]; a.items.forEach((x,i)=>{if(x.rel&&!x.missing){slots.push(i);pics.push(x)}});
    pics.sort(byTime); slots.forEach((s,k)=>a.items[s]=pics[k]); saveItems();});
  $('#msg').textContent=npics?`${npics} ${npics==1?'picture':'pictures'}`:'No pictures in the album yet. Add them from the folders: open a picture and choose 📚 Add to album.';
  grid.innerHTML=a.items.map((x,i)=>x.text!=null
    ?(i===editingText
      ?`<div class="card tcard" data-k="${i}"><textarea>${esc(x.text)}</textarea>
        <div class="atools"><button data-save="1">Save</button><button data-cancel="1">Cancel</button>
        <span class="help"># Heading · ## Subheading · blank line between paragraphs · **bold** · *italic* · Ctrl+Enter saves</span></div></div>`
      :`<div class="card tcard" data-k="${i}"${TOKEN?' draggable="true"':''}><div class="txt">${md(x.text)}</div>${TOKEN?atools(i,n,true):''}</div>`)
    :x.missing
    ?`<div class="card" data-k="${i}"><div class="ph">?</div><div class="cap"><div class="d">Picture not found</div><div class="m">${esc(x.rel)}</div>${TOKEN?atools(i,n,false,nums[i]):''}</div></div>`
    :`<div class="card${TOKEN?' acard':''}" data-i="${shown.indexOf(x)}" data-k="${i}"${TOKEN?' draggable="true"':''}><img loading="lazy" draggable="false" src="${isrc(x,'thumb')}" alt="${esc(x.desc)}">
      <div class="cap"><div class="d">${esc(x.desc)}</div><div class="m">${[when(x),plc(x),ppl(x),'📁 '+x.folder].filter(Boolean).map(esc).join(' · ')}</div>${TOKEN?atools(i,n,false,nums[i]):''}</div></div>`).join('');
  const ta=grid.querySelector('.tcard textarea');
  if(ta){ta.focus(); ta.setSelectionRange(ta.value.length,ta.value.length);
    ta.addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();endEdit(true)}
      else if(e.key==='Escape'){e.preventDefault();endEdit(false)}});}}
function addText(at){if(editingText!==null) return; const it=albumMode.items;
  // texts next to each other are one text in the file, so continue the neighbouring one
  if(it[at]?.text!=null){editingText=at; render(); return;}
  if(at>0&&it[at-1]?.text!=null){editingText=at-1; render(); return;}
  it.splice(at,0,{text:'',isNew:true}); editingText=at; render();}
function endEdit(save){const a=albumMode, k=editingText; if(k===null) return;
  const x=a.items[k], v=grid.querySelector('.tcard textarea')?.value??x.text; editingText=null;
  if(save){x.text=v.replace(/\s+$/,''); delete x.isNew;
    if(!x.text.trim()) a.items.splice(k,1);
    saveItems();}
  else{if(x.isNew) a.items.splice(k,1); render();}}
let saving=Promise.resolve();
function saveItems(){const a=albumMode; render();
  const items=a.items.filter(x=>!x.isNew).map(x=>x.text!=null?{text:x.text}:{rel:x.rel}), known=a.known;
  saving=saving.then(async()=>{
    try{const r=await fetch('/api/albumorder',{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},
        body:JSON.stringify({file:a.file,items,known})});
      const k=await r.json().catch(()=>({}));
      if(!r.ok) throw new Error(k.error||('error '+r.status));
      a.known=k.items.filter(x=>x.rel).map(x=>x.rel);
      if(albumMode===a&&editingText===null&&!lb.classList.contains('on')){a.items=k.items; render();}
      if(albumMode===a){const o=fbox.querySelector('.ok'); if(o){o.textContent='Saved ✓'; setTimeout(()=>{if(o.isConnected)o.textContent=''},1500);}}
    }catch(e){if(albumMode===a){alert('The change was not saved: '+e.message); editingText=null; load();}}});}
function albumTool(b){const a=albumMode, k=+b.closest('.card').dataset.k;
  if(b.dataset.save) return endEdit(true);
  if(b.dataset.cancel) return endEdit(false);
  if(editingText!==null) return;
  if(b.dataset.mv){const to=k+(+b.dataset.mv); if(to<0||to>=a.items.length) return;
    const it=a.items.splice(k,1)[0]; a.items.splice(to,0,it); saveItems();}
  else if(b.dataset.ed){editingText=k; render();}
  else if(b.dataset.add) addText(k+1);
  else if(b.dataset.rm){const t=a.items[k].text!=null;
    if(!confirm(t?'Delete the text?':'Remove the picture from the album? (The picture itself stays.)')) return;
    a.items.splice(k,1); saveItems();}}
let dragK=null;
grid.addEventListener('dragstart',e=>{const c=e.target.closest('.card[data-k]');
  if(!albumMode||albumMode==='list'||!c||!TOKEN||editingText!==null) return;
  dragK=+c.dataset.k; c.classList.add('dragging'); e.dataTransfer.effectAllowed='move'; e.dataTransfer.setData('text/plain',''+dragK);});
const clearDrop=()=>grid.querySelectorAll('.dropL,.dropR').forEach(x=>x.classList.remove('dropL','dropR'));
const leftHalf=(e,c)=>{const r=c.getBoundingClientRect(); return c.classList.contains('tcard')?e.clientY<r.top+r.height/2:e.clientX<r.left+r.width/2;};
grid.addEventListener('dragover',e=>{if(dragK===null) return; const c=e.target.closest('.card[data-k]'); if(!c) return;
  e.preventDefault(); clearDrop(); c.classList.add(leftHalf(e,c)?'dropL':'dropR');});
grid.addEventListener('drop',e=>{if(dragK===null) return; e.preventDefault(); const c=e.target.closest('.card[data-k]');
  if(c){const a=albumMode; let to=+c.dataset.k+(leftHalf(e,c)?0:1); if(to>dragK) to--;
    if(to!==dragK){const it=a.items.splice(dragK,1)[0]; a.items.splice(to,0,it); dragK=null; saveItems(); return;}}
  dragK=null; clearDrop();});
grid.addEventListener('dragend',()=>{dragK=null; grid.querySelectorAll('.dragging').forEach(x=>x.classList.remove('dragging')); clearDrop();});
function render(){if(albumMode==='list'||personMode==='list') return; if(albumMode) return renderAlbum(); renderFolder();}
function renderFolder(){
  const q=$('#q').value.toLowerCase(), only=$('#only').checked;
  shown=data.images.filter(p=>(!q||[p.desc,p.place,p.name,...(p.people||[])].join(' ').toLowerCase().includes(q))&&(!only||p.desc));
  const dirs=q?data.dirs.filter(x=>(x.name+' '+x.title).toLowerCase().includes(q)):data.dirs;
  grid.innerHTML=dirs.map(x=>`<a class="card dir" href="#${enc(x.path)}">${x.cover
      ?`<img loading="lazy" src="/thumb?p=${enc(x.cover)}" alt="">`:'<div class="ph">📁</div>'}
      <div class="cap"><div class="d">${x.title?esc(x.title):'📁 '+esc(x.name)}</div><div class="m">${x.title?'📁 '+esc(x.name)+' · ':''}${dirInfo(x)}</div></div></a>`).join('')
   +shown.map((p,i)=>`<div class="card" data-i="${i}"><img loading="lazy" src="/thumb?p=${enc(p.path)}" alt="${esc(p.desc)}">
      <div class="cap"><div class="d">${esc(p.desc)}</div><div class="m">${[when(p),plc(p),ppl(p),p.folder!=null?'📁 '+(p.folder||data.root):p.name].filter(Boolean).map(esc).join(' · ')}</div></div></div>`).join('');
}
const TOKEN="__TOKEN__";
// the place, unless the description already says it
const plc=p=>p.place&&!(p.desc||'').toLowerCase().includes(p.place.toLowerCase())?'📍 '+p.place:'';
const fbox=$('#folder');
function showFolder(){
  fbox.innerHTML=(data.title?`<h2>${esc(data.title)}</h2>`:'')+(data.about?`<div class="about">${esc(data.about)}</div>`:'')
    +(TOKEN?`<button class="fedit">${data.title||data.about?'✎ Edit the folder name':'+ Give the folder a name'}</button>`:'');
  fbox.querySelector('.fedit')?.addEventListener('click',editFolder);}
function editFolder(){
  fbox.innerHTML=`<input class="ftitle" placeholder="Folder name (e.g. Summer 1979 at the cottage)" value="${esc(data.title)}">
    <textarea class="fabout" placeholder="Description (optional)">${esc(data.about)}</textarea>
    <div class="tools"><button class="fsave">Save</button><button class="fcancel">Cancel</button>
    <small>Saved in ${esc(data.path||data.root)}/${esc(data.file)}</small><span class="err"></span></div>`;
  const t=fbox.querySelector('.ftitle'); t.focus();
  t.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();saveFolder()}else if(e.key==='Escape')showFolder()});
  fbox.querySelector('.fabout').addEventListener('keydown',e=>{
    if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();saveFolder()}else if(e.key==='Escape')showFolder()});
  fbox.querySelector('.fsave').onclick=saveFolder; fbox.querySelector('.fcancel').onclick=showFolder;}
async function saveFolder(){const err=fbox.querySelector('.err');
  try{
    const r=await fetch('/api/folder',{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},
      body:JSON.stringify({p:data.path,title:fbox.querySelector('.ftitle').value,about:fbox.querySelector('.fabout').value})});
    const j=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(j.error||('error '+r.status));
    data.title=j.title; data.about=j.about; document.title=data.title||data.path.split('/').at(-1)||data.root; showFolder();
  }catch(e){err.textContent='Saving failed: '+e.message}}
const cap=lb.querySelector('.cap');
let editing=false;

const when=p=>(p.taken||'').slice(0,19);  // drop fractions of a second
const row=(p,mid,dt)=>`<div class="row"><div class="dt">${dt??esc(when(p))}</div><div class="mid">${mid}</div><span class="fn">${esc(p.name)}</span></div>`;
function caption(){const p=shown[cur]; editing=false; const ed=TOKEN&&!p.ro;
  cap.innerHTML=row(p,`<span class="d">${esc(p.desc)}</span>`+(ppl(p)?`<div class="ppl">${esc(ppl(p))}</div>`:'')
    +(p.path!=null?`<button class="faces${faceOn?' on':''}" title="Show the faces and their names (P)">👤 ${faceOn?'Hide faces':'Faces'}</button>`:'')
    +(p.path!=null&&faceOn&&TOKEN?`<button class="faces hidf${showHidden?' on':''}" title="Also show the boxes marked 'not a face' (H)">${showHidden?'Hide the hidden':'Show hidden'}</button>`
      +`<button class="faces addf${drawMode?' on':''}" title="Draw a box around a face that was not found (A)">${drawMode?'Drag over the face…':'＋ Add face'}</button>`:'')
    +(ed?'<button class="edit" title="Edit the caption, time taken and place">✎ Edit</button>'
      +(albumMode||personMode?'':p.name===data.cover?'<span class="iscover">★ cover</span>'
        :'<button class="setcover" title="Show this picture as the cover of the folder in the folder list">☆ Make cover</button>')
      +`<button class="albums" title="Add the picture to an album or remove it">📚 ${p.albums?'In albums: '+p.albums:'Add to album'}</button>`:''),
    ed?`<div class="dtcol"><button class="editdt" title="Edit the time taken">${when(p)?esc(when(p))+' ✎':'+ add time'}</button>`
      +`<button class="editdt editpl" title="Edit the place">${p.place?'📍 '+esc(p.place)+' ✎':'+ add place'}</button></div>`
      :esc(when(p))+(plc(p)?`<div class="pl">${esc(plc(p))}</div>`:''));
  cap.querySelector('.edit')?.addEventListener('click',()=>edit());
  cap.querySelector('.editdt:not(.editpl)')?.addEventListener('click',()=>edit('taken'));
  cap.querySelector('.editpl')?.addEventListener('click',()=>edit('place'));
  cap.querySelector('.setcover')?.addEventListener('click',setCover);
  cap.querySelector('.albums')?.addEventListener('click',albumPanel);
  cap.querySelector('.faces:not(.hidf):not(.addf)')?.addEventListener('click',toggleFaces);
  cap.querySelector('.hidf')?.addEventListener('click',toggleHidden);
  cap.querySelector('.addf')?.addEventListener('click',toggleDraw);}
async function albumPanel(){const p=shown[cur]; editing='album';
  const r=await fetch('/api/albums?p='+enc(p.path)); const j=await r.json().catch(()=>null);
  if(editing!=='album'||shown[cur]!==p) return;
  if(!r.ok||!j){caption();return}
  drawAlbums(p,j);}
function drawAlbums(p,j){
  p.albums=j.albums.filter(a=>a.has).length;
  const list=j.rel===null?`<span>Only pictures from the folder ${esc(j.base)} can be added to albums</span>`
    :(j.albums.length?j.albums.map(a=>`<label><input type="checkbox" data-f="${esc(a.file)}"${a.has?' checked':''}> ${esc(a.title)}
      <small>(${a.n} ${a.n==1?'picture':'pictures'}${a.viewers.length?' · 👥 '+esc(a.viewers.join(', ')):''})</small></label>`).join('')
      :'<small>No albums yet. Give a new album a name.</small>');
  cap.innerHTML=row(p,`<div style="width:100%"><div class="alist">${list}</div>`
    +`<div class="tools">${j.rel===null?'':'<input class="newalb" placeholder="New album…"><button class="mk">Create and add the picture</button>'}`
    +`<button class="done">Done</button><span class="err"></span></div><small>Esc closes</small></div>`);
  const err=cap.querySelector('.err');
  const post=async body=>{err.textContent='';
    const r=await fetch('/api/album',{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},
      body:JSON.stringify({p:p.path,...body})});
    const k=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(k.error||('error '+r.status));
    return k;};
  cap.querySelectorAll('.alist input').forEach(cb=>cb.addEventListener('change',async()=>{
    cb.disabled=true;
    try{drawAlbums(p,await post({file:cb.dataset.f,add:cb.checked}));}
    catch(e){cb.checked=!cb.checked; cb.disabled=false; err.textContent='Failed: '+e.message;}}));
  const mk=async()=>{const t=cap.querySelector('.newalb').value.trim(); if(!t) return;
    try{drawAlbums(p,await post({title:t,add:true}));}catch(e){err.textContent='Failed: '+e.message;}};
  cap.querySelector('.mk')?.addEventListener('click',mk);
  cap.querySelector('.newalb')?.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();mk();}});
  cap.querySelector('.done').onclick=caption;
  cap.querySelector('.newalb')?.focus();}
async function setCover(){const p=shown[cur], b=cap.querySelector('.setcover'); b.disabled=true;
  try{
    const r=await fetch('/api/folder',{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},
      body:JSON.stringify({p:data.path,cover:p.name})});
    const j=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(j.error||('error '+r.status));
    data.cover=j.cover; caption();
  }catch(e){b.disabled=false; b.textContent='Failed: '+e.message}}
function show(i){cur=(i+shown.length)%shown.length;
  fo.innerHTML=''; faceData=null;
  lb.querySelector('img').src=isrc(shown[cur],'img');
  caption(); lb.classList.add('on'); loadFaces();}
function edit(focus){const p=shown[cur]; editing=true;
  cap.innerHTML=row(p,`<div style="width:100%"><textarea aria-label="Caption">${esc(p.desc)}</textarea>`
    +`<label class="plrow">📍 Place<input class="place" value="${esc(p.place||'')}" placeholder="e.g. Lake cottage, Lohja"></label>`
    +`<div class="tools"><button class="save">Save</button><button class="cancel">Cancel</button><span class="err"></span></div>`
    +`<small>Ctrl+Enter saves, Esc cancels</small></div>`,
    `<label class="tk">Taken<input class="taken" value="${esc(when(p))}" placeholder="yyyy-mm-dd hh:mm" spellcheck="false"
      title="E.g. 2004-07-05 13:37, 5.7.2004 13.37 or just a date. Empty removes the time."></label>`);
  const ta=cap.querySelector('textarea'), ti=cap.querySelector('.taken'), tp=cap.querySelector('.place');
  if(focus==='taken'){ti.focus(); ti.select();} else if(focus==='place'){tp.focus(); tp.select();}
  else {ta.focus(); ta.setSelectionRange(ta.value.length,ta.value.length);}
  cap.querySelector('.save').onclick=save; cap.querySelector('.cancel').onclick=caption;}
const byTime=(a,b)=>(!a.taken-!b.taken)||(a.taken<b.taken?-1:a.taken>b.taken?1:0)
  ||a.name.localeCompare(b.name,undefined,{numeric:true,sensitivity:'base'});
async function save(){const p=shown[cur], btn=cap.querySelector('.save'), err=cap.querySelector('.err');
  const text=cap.querySelector('textarea').value, taken=cap.querySelector('.taken').value.trim();
  const place=cap.querySelector('.place').value.replace(/\s+/g,' ').trim();
  const body={p:p.path};
  if(text.trim()!==p.desc.trim()) body.text=text;
  if(taken!==when(p)) body.taken=taken;
  if(place!==(p.place||'')) body.place=place;
  if(Object.keys(body).length===1){caption();return}
  btn.disabled=true; btn.textContent='Saving…'; err.textContent='';
  try{
    const r=await fetch('/api/save',{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},
      body:JSON.stringify(body)});
    const j=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(j.error||('error '+r.status));
    p.desc=j.desc; p.taken=j.taken; p.place=j.place; p.date=j.taken.slice(0,10);
    if(!albumMode) data.images.sort(byTime); render();
    const n=data.images.length, d=data.images.filter(x=>x.desc).length;
    $('#msg').textContent=`${n} pictures, ${d} with a caption`;
    const idx=shown.indexOf(p);
    if(idx>=0){cur=idx; caption();}
    else {editing=false; cap.innerHTML=row(p,`<span class="d">${esc(p.desc)}</span><small>Saved (not shown with the current search).</small>`);}
  }catch(e){btn.disabled=false; btn.textContent='Save'; err.textContent='Saving failed: '+e.message;}
}
// Full screen: automatic when viewing only (no --edit); the ⛶ button or F toggles it.
const AUTO_FS=!TOKEN;
const fsOn=()=>{if(!document.fullscreenElement) lb.requestFullscreen?.().catch(()=>{});};
const fsOff=()=>{if(document.fullscreenElement) document.exitFullscreen().catch(()=>{});};
const fsToggle=()=>document.fullscreenElement?fsOff():fsOn();
function closeLb(){lb.classList.remove('on'); fsOff(); if(faceReturn) backFromFace();}
document.addEventListener('fullscreenchange',()=>{
  // in viewing mode, leaving full screen (Esc) also closes the big picture
  if(!document.fullscreenElement && AUTO_FS && lb.classList.contains('on')) lb.classList.remove('on');});
lb.querySelector('.fs').onclick=fsToggle;
grid.addEventListener('click',e=>{const b=e.target.closest('.atools button'); if(b){albumTool(b); return;}
  if(e.target.closest('.tcard')) return;
  const c=e.target.closest('.card[data-i]');if(c){show(+c.dataset.i); if(AUTO_FS) fsOn();}});
lb.querySelector('.prev').onclick=()=>show(cur-1);
lb.querySelector('.next').onclick=()=>show(cur+1);
lb.querySelector('.close').onclick=closeLb;
document.addEventListener('keydown',e=>{if(!lb.classList.contains('on'))return;
  if(editing==='face'){if(e.key==='Escape'){e.preventDefault();closePop();} return;}
  if(drawMode&&e.key==='Escape'){e.preventDefault(); toggleDraw(); return;}
  if(editing==='album'){if(e.key==='Escape'){e.preventDefault();caption();} return;}
  if(editing){
    if(e.key==='Enter'&&(e.ctrlKey||e.metaKey||e.target.matches('.taken,.place'))){e.preventDefault();save();}
    else if(e.key==='Escape'){e.preventDefault();caption();}
    return;}
  if(e.key==='ArrowLeft')show(cur-1);else if(e.key==='ArrowRight')show(cur+1);else if(e.key==='Escape')closeLb();
  else if(e.key==='f'||e.key==='F')fsToggle();
  else if((e.key==='p'||e.key==='P')&&shown[cur].path!=null)toggleFaces();
  else if((e.key==='h'||e.key==='H')&&faceOn&&TOKEN)toggleHidden();
  else if((e.key==='a'||e.key==='A')&&faceOn&&TOKEN)toggleDraw();});
addEventListener('beforeunload',e=>{if(editing===true)e.preventDefault();});
$('#q').addEventListener('input',render); $('#only').addEventListener('change',render);
addEventListener('hashchange',()=>{$('#q').value='';editingText=null;closeLb();load();scrollTo(0,0)});

// ---- people: the People page, a person's page, and faces in the big picture ----
let personMode=null;  // null = not on people pages, 'list' = the People page, or the person shown
let scanTimer=null, names=[], faceOn=false, faceData=null, showHidden=false, drawMode=false;
const faceVer={};  // face crops changed in this visit: new address so the browser doesn't show the old one
const fo=$('#fo');
const post=async(url,body)=>{
  const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Kuva-Token':TOKEN},body:JSON.stringify(body)});
  const k=await r.json().catch(()=>({})); if(!r.ok) throw new Error(k.error||('error '+r.status)); return k;};
function fillNames(list){if(list) names=list; $('#names').innerHTML=names.map(n=>`<option value="${esc(n)}">`).join('');}
const toggleOff=box=>box.querySelectorAll('.crops img').forEach(i=>i.onclick=()=>{i.classList.toggle('off'); box.dispatchEvent(new Event('change'));});
const picked=box=>[...box.querySelectorAll('.crops img')].map(i=>[i.dataset.id,!i.classList.contains('off')]);
async function loadPeople(h){
  document.body.classList.add('albmode'); grid.innerHTML=''; fbox.innerHTML=''; shown=[];
  if(h.startsWith('@person/')) return loadPerson(h.slice('@person/'.length));
  personMode='list'; $('#msg').textContent='Reading faces…';
  const j=await (await fetch('/api/people')).json();
  if(location.hash!=='#@people') return;
  $('#crumbs').innerHTML=`<a href="#">${esc(j.root)}</a> / People`; document.title='People';
  if(j.error){$('#msg').textContent=j.error; return;}
  fillNames(j.persons.map(x=>x.name));
  const st=j.running?`Looking for faces… ${j.done} of ${j.todo||'?'} pictures done.`
    :`Faces looked for in ${j.scanned} of ${j.total} pictures: ${j.faces} faces found, ${j.named} named.`;
  fbox.innerHTML=`<h2>People</h2><div class="about">${esc(st)}</div>`
    +(TOKEN&&!j.running&&j.unscanned?`<div class="tools"><button class="fsave scan">Find faces in ${j.unscanned} ${j.unscanned==1?'picture':'pictures'}</button>
      <small>Takes about ${Math.max(1,Math.round(j.unscanned*0.45/60))} min; you can keep using the viewer meanwhile.</small><span class="err"></span></div>`:'')
    +(TOKEN&&!j.persons.length&&j.faces?'<div class="about">Start by naming a few people: below, or in the big picture with 👤 Faces. Then the viewer suggests names for the other faces.</div>':'');
  fbox.querySelector('.scan')?.addEventListener('click',async e=>{e.target.disabled=true;
    try{await post('/api/facescan',{}); loadPeople('@people');}catch(err){fbox.querySelector('.err').textContent='Failed: '+err.message}});
  if(j.running) scanTimer=setTimeout(()=>{if(location.hash==='#@people') loadPeople('@people')},3000);
  $('#msg').textContent=j.persons.length?`${j.persons.length} ${j.persons.length==1?'person':'people'} named`:'No one named yet.';
  grid.innerHTML=j.persons.map(x=>`<a class="card dir" href="#@person/${enc(x.name)}"><img loading="lazy" class="facepic" src="/face?id=${x.face}" alt="">
      <div class="cap"><div class="d">${esc(x.name)}</div><div class="m">${x.n} ${x.n==1?'picture':'pictures'}${j.suggested[x.name]?` · ${j.suggested[x.name]} more suggested`:''}</div></div></a>`).join('')
    +(TOKEN&&j.groups.length?`<h3 class="sect">Faces that look alike, not named yet</h3>`+j.groups.map(g=>`<div class="card tcard grp">
      <div class="crops">${g.map(crop).join('')}</div>
      <div class="gtools"><input class="who" list="names" placeholder="Who is this?"><button class="nm">Name them</button>
      <button class="nf" title="Not faces, or faces to leave unnamed">Not faces</button><small>Click a face to leave it out.</small><span class="err"></span></div></div>`).join(''):'');
  faceDates(grid);
  grid.querySelectorAll('.grp').forEach(c=>{toggleOff(c);
    const go=async v=>{const o={}; picked(c).forEach(([id,on])=>{if(on) o[id]=v}); if(!Object.keys(o).length) return;
      const n=Object.keys(o).length;
      try{const r=await post('/api/facenames',{names:o}); loadPeople('@people');
        offerUndo(r.undo, v==='-'?`${n} marked as not faces`:`${n} named ${v}`);}
      catch(e){c.querySelector('.err').textContent='Failed: '+e.message}};
    const named=()=>{const v=c.querySelector('.who').value.trim(); if(v) go(v)};
    c.querySelector('.nm').onclick=named;
    c.querySelector('.who').addEventListener('keydown',e=>{if(e.key==='Enter')named()});
    c.querySelector('.nf').onclick=()=>go('-');});}
async function loadPerson(name){
  personMode={name}; $('#msg').textContent='Reading pictures…';
  const j=await (await fetch('/api/person?name='+enc(name))).json();
  if(personMode?.name!==name) return;
  personMode=j; data={dirs:[],images:j.images,title:j.name,about:'',path:'',root:j.root,cover:''};
  $('#crumbs').innerHTML=`<a href="#">${esc(j.root)}</a> / <a href="#@people">People</a> / ${esc(j.name)}`; document.title=j.name;
  document.body.classList.remove('albmode'); showPerson(); render();
  $('#msg').textContent=j.images.length?`${j.images.length} ${j.images.length==1?'picture':'pictures'}`:'No pictures.';}
function showPerson(){const j=personMode, ss=j.suggest.slice(0,60);
  fbox.innerHTML=`<h2>👤 ${esc(j.name)}</h2>`
    +(TOKEN?`<div class="tools"><button class="ren">✎ Rename</button><span class="err"></span></div>`:'')
    +(TOKEN&&ss.length?`<div class="sugg"><h3>Is this ${esc(j.name)}?</h3>
      <small>${j.suggest.length} unnamed ${j.suggest.length==1?'face looks':'faces look'} like ${esc(j.name)}, the closest first${j.suggest.length>ss.length?` (here the first ${ss.length})`:''}. Click the ones that are not ${esc(j.name)}, then confirm.</small>
      <div class="crops">${ss.map(crop).join('')}</div>
      <div class="tools"><button class="fsave yes"></button><span class="err"></span></div></div>`:'');
  fbox.querySelector('.ren')?.addEventListener('click',async()=>{
    const v=(prompt(`New name for ${j.name} (changes the name in all ${j.images.length} pictures):`,j.name)||'').trim();
    if(!v||v===j.name) return;
    try{await post('/api/facerename',{old:j.name,new:v}); location.hash='@person/'+v;}
    catch(e){fbox.querySelector('.err').textContent='Failed: '+e.message}});
  const sg=fbox.querySelector('.sugg'); if(!sg) return;
  const label=()=>{const n=picked(sg).filter(([,on])=>on).length, off=picked(sg).length-n;
    sg.querySelector('.yes').textContent=(n?`Yes, ${n} ${n==1?'is':'are'} ${j.name}`:'None of these')+(off?` · ${off} not`:'');};
  toggleOff(sg); sg.addEventListener('change',label); label(); faceDates(sg);
  sg.querySelector('.yes').onclick=async e=>{e.target.disabled=true; const o={}, no=[];
    picked(sg).forEach(([id,on])=>on?o[id]=j.name:no.push(id));
    try{const n=Object.keys(o).length, u=[];
      if(no.length) u.push(...(await post('/api/facereject',{ids:no,name:j.name})).undo||[]);
      if(n) u.push(...(await post('/api/facenames',{names:o})).undo||[]);
      loadPerson(j.name);
      offerUndo(u, [n?`${n} named ${j.name}`:'',no.length?`${no.length} marked as not ${j.name}`:''].filter(Boolean).join(', '));}
    catch(err){e.target.disabled=false; sg.querySelector('.err').textContent='Failed: '+err.message}};}
const ppl=p=>p.people&&p.people.length?'👤 '+p.people.join(', '):'';
// A face in a list: the date under it, the whole picture on hover, ⤢ opens the picture.
const faceInfo={};
let faceReturn=null, hlFace=null, popFace=false;  // the face opened from a list: marked, naming box open
const crop=id=>`<span class="fc" data-fid="${id}"><img loading="lazy" src="/face?id=${id}${faceVer[id]?'&v='+faceVer[id]:''}" data-id="${id}">`
  +`<button class="open">⤢</button><small class="fd"></small></span>`;
async function getInfo(ids){const need=ids.filter(id=>!faceInfo[id]);
  for(let k=0;k<need.length;k+=150){
    const j=await (await fetch('/api/faceinfo?ids='+need.slice(k,k+150).join(','))).json().catch(()=>({}));
    Object.assign(faceInfo,j);}}
async function faceDates(box){const els=[...box.querySelectorAll('.fc')], ids=els.map(e=>e.dataset.fid);
  for(let k=0;k<ids.length;k+=150){await getInfo(ids.slice(k,k+150));
    els.slice(k,k+150).forEach(e=>{const i=faceInfo[e.dataset.fid]; if(i) e.querySelector('.fd').textContent=(i.taken||'').slice(0,10)||'no date';});}}
const peek=$('#peek'); let peekT=null;
document.addEventListener('mouseover',e=>{const fc=e.target.closest('.fc'); if(!fc||fc.contains(e.relatedTarget)) return;
  clearTimeout(peekT); peekT=setTimeout(()=>showPeek(fc),250);});
document.addEventListener('mouseout',e=>{const fc=e.target.closest('.fc'); if(!fc||fc.contains(e.relatedTarget)) return;
  clearTimeout(peekT); peek.style.display='none';});
async function showPeek(fc){const id=fc.dataset.fid; await getInfo([id]); const i=faceInfo[id];
  if(!i||!fc.matches(':hover')) return; const [x,y,w,h]=i.box;
  peek.innerHTML=`<div class="pw"><img src="/thumb?p=${enc(i.path)}" alt=""><div class="bx" style="left:${x*100}%;top:${y*100}%;width:${w*100}%;height:${h*100}%"></div></div>`
    +`<div class="ln"><b>${esc(when(i)||'No date')}</b>${i.place?' · 📍 '+esc(i.place):''}</div>`
    +(i.people.length?`<div class="ln">👤 ${esc(i.people.join(', '))}</div>`:'')
    +(i.desc?`<div class="ln">${esc(i.desc.length>160?i.desc.slice(0,160)+'…':i.desc)}</div>`:'')
    +`<div class="ln mu">📁 ${esc(i.folder||'')} / ${esc(i.name)}</div>`
    +(TOKEN?`<div class="ln mu hint">Click the face to leave it out · ⤢ shows the whole picture for naming</div>`:'');
  peek.style.display='block';
  const place=()=>{const r=fc.getBoundingClientRect(), pw=peek.offsetWidth, ph=peek.offsetHeight;
    let left=r.right+10; if(left+pw>innerWidth-8) left=Math.max(8,r.left-pw-10);
    peek.style.left=left+'px'; peek.style.top=Math.max(8,Math.min(r.top-20,innerHeight-ph-8))+'px';};
  place(); peek.querySelector('img').onload=place;}
document.addEventListener('click',e=>{const b=e.target.closest('.fc .open'); if(!b) return;
  e.preventDefault(); e.stopPropagation(); openFace(b.closest('.fc'));},true);
async function openFace(fc){const id=fc.dataset.fid; await getInfo([id]); const i=faceInfo[id]; if(!i) return;
  peek.style.display='none'; clearTimeout(peekT);
  faceReturn={shown,cur,fc,id}; shown=[{...i}]; faceOn=true; hlFace=+id; popFace=true; show(0);}
async function backFromFace(){const r=faceReturn; faceReturn=null; shown=r.shown; cur=r.cur; hlFace=null; popFace=false;
  delete faceInfo[r.id]; await getInfo([r.id]); const i=faceInfo[r.id];
  let mark=r.fc;  // where you were: this face, or the next one if this one left the list
  if(i&&i.face){const box=r.fc.closest('.grp,.sugg');
    mark=r.fc.nextElementSibling?.closest('.fc')||r.fc.previousElementSibling?.closest('.fc')||box;
    r.fc.remove(); box?.dispatchEvent(new Event('change'));}
  document.querySelectorAll('.lastseen').forEach(e=>e.classList.remove('lastseen'));
  if(mark&&mark.isConnected){mark.classList.add('lastseen');
    const b=mark.getBoundingClientRect(); if(b.top<60||b.bottom>innerHeight) mark.scrollIntoView({block:'center'});}}
function toggleFaces(){faceOn=!faceOn; if(!faceOn){showHidden=false; drawMode=false; fo.classList.remove('draw');} if(editing!==true&&editing!=='album') caption(); loadFaces();}
function toggleHidden(){showHidden=!showHidden; if(editing!==true&&editing!=='album') caption(); loadFaces();}
function toggleDraw(){drawMode=!drawMode; closePop(); fo.classList.toggle('draw',drawMode);
  if(editing!==true&&editing!=='album') caption();}
const clamp=(v,a,b)=>Math.min(Math.max(v,a),b);
// Drawing a new box: drag over the face
fo.addEventListener('pointerdown',e=>{if(!drawMode||e.button!==0) return; e.preventDefault(); e.stopPropagation();
  const R=fo.getBoundingClientRect(), pt=ev=>[clamp((ev.clientX-R.left)/R.width,0,1),clamp((ev.clientY-R.top)/R.height,0,1)];
  const [x0,y0]=pt(e); let b=null; const nb=document.createElement('div'); nb.className='face newbox'; fo.appendChild(nb);
  const mv=ev=>{const [x1,y1]=pt(ev); b={x:Math.min(x0,x1),y:Math.min(y0,y1),w:Math.abs(x1-x0),h:Math.abs(y1-y0)};
    Object.assign(nb.style,{left:b.x*100+'%',top:b.y*100+'%',width:b.w*100+'%',height:b.h*100+'%'});};
  const up=async()=>{removeEventListener('pointermove',mv); removeEventListener('pointerup',up);
    if(!b||b.w*R.width<8||b.h*R.height<8){nb.remove(); return;}
    const p=shown[cur]; nb.classList.add('sel');
    try{const r=await post('/api/faceadd',{p:p.path,box:[b.x,b.y,b.w,b.h]});
      drawMode=false; fo.classList.remove('draw'); if(editing!==true&&editing!=='album') caption();
      hlFace=r.id; popFace=true; await loadFaces(); offerUndo(r.undo,'Face box added');}
    catch(err){nb.remove(); alert('Saving failed: '+err.message);}};
  addEventListener('pointermove',mv); addEventListener('pointerup',up);});
fo.addEventListener('click',e=>{if(drawMode) e.stopPropagation();});
// Moving and resizing the chosen box: drag its middle or a corner
let dragged=false;
fo.addEventListener('pointerdown',e=>{if(drawMode||!TOKEN||e.button!==0) return;
  const d=e.target.closest('.face.sel'); if(!d||e.target.closest('.pop')) return;
  const mode=e.target.closest('.hd')?.dataset.m||(e.target.closest('.nm')?null:'move'); if(!mode) return;
  e.preventDefault(); const f=faceData.faces[+d.dataset.i], R=fo.getBoundingClientRect();
  const b0={x:f.x,y:f.y,w:f.w,h:f.h}, sx=e.clientX, sy=e.clientY, mw=8/R.width, mh=8/R.height; let b=b0, moved=false;
  const mv=ev=>{const dx=(ev.clientX-sx)/R.width, dy=(ev.clientY-sy)/R.height;
    if(Math.abs(ev.clientX-sx)+Math.abs(ev.clientY-sy)>3) moved=true; if(!moved) return; b={...b0};
    if(mode==='move'){b.x=clamp(b0.x+dx,0,1-b0.w); b.y=clamp(b0.y+dy,0,1-b0.h);}
    else{if(mode.includes('w')){const x1=b0.x+b0.w; b.x=clamp(b0.x+dx,0,x1-mw); b.w=x1-b.x;}
      if(mode.includes('e')) b.w=clamp(b0.w+dx,mw,1-b0.x);
      if(mode.includes('n')){const y1=b0.y+b0.h; b.y=clamp(b0.y+dy,0,y1-mh); b.h=y1-b.y;}
      if(mode.includes('s')) b.h=clamp(b0.h+dy,mh,1-b0.y);}
    Object.assign(d.style,{left:b.x*100+'%',top:b.y*100+'%',width:b.w*100+'%',height:b.h*100+'%'});};
  const up=async()=>{removeEventListener('pointermove',mv); removeEventListener('pointerup',up);
    if(!moved) return; dragged=true; setTimeout(()=>dragged=false,50);
    try{const r=await post('/api/facebox',{id:f.id,box:[b.x,b.y,b.w,b.h]}); Object.assign(f,b,{manual:true});
      faceVer[f.id]=Date.now(); offerUndo(r.undo,'Box changed');}
    catch(err){alert('Saving failed: '+err.message); drawFaces();}};
  addEventListener('pointermove',mv); addEventListener('pointerup',up);});
// After each change to faces, an Undo link for a while
const undoBar=$('#undo'); let undoT=null;
function offerUndo(snap,text){if(!snap||!snap.length) return; clearTimeout(undoT);
  undoBar.innerHTML=`<span>${esc(text)}</span><button>Undo</button>`; undoBar.style.display='flex';
  undoBar.querySelector('button').onclick=async()=>{undoBar.style.display='none';
    try{await post('/api/faceundo',{undo:snap}); snap.forEach(f=>faceVer[f.id]=Date.now());
      if(lb.classList.contains('on')) loadFaces(); else load();}
    catch(e){alert('Undo failed: '+e.message)}};
  undoT=setTimeout(()=>undoBar.style.display='none',15000);}
async function loadFaces(){const p=shown[cur]; fo.innerHTML=''; faceData=null;
  if(!faceOn||!p||p.path==null) return;
  const j=await (await fetch('/api/faces?p='+enc(p.path)+(showHidden?'&hidden=1':''))).json().catch(()=>null);
  if(!j||shown[cur]!==p||!faceOn) return;
  faceData=j; if(j.names) fillNames(j.names);
  if(j.people&&JSON.stringify(p.people||[])!==JSON.stringify(j.people)){p.people=j.people; if(!editing) caption();}
  drawFaces();}
function drawFaces(){
  // redrawing (picture loaded, window resized) keeps an open naming box
  const openD=fo.querySelector('.pop')?.closest('.face'), openId=openD&&faceData?.faces[+openD.dataset.i]?.id,
    openV=fo.querySelector('.pop input')?.value;
  fo.innerHTML=''; const img=lb.querySelector('img');
  if(!faceOn||!faceData||!img.naturalWidth||!lb.classList.contains('on')) return;
  if(faceData.error){fo.style.cssText='left:0;top:0;width:100%;height:60px'; fo.innerHTML=`<div class="none">${esc(faceData.error)}</div>`; return;}
  const r=img.getBoundingClientRect(), cs=getComputedStyle(img), px=k=>parseFloat(cs[k])||0;
  const cw=r.width-px('paddingLeft')-px('paddingRight'), ch=r.height-px('paddingTop')-px('paddingBottom');
  const s=Math.min(cw/img.naturalWidth,ch/img.naturalHeight), w=img.naturalWidth*s, h=img.naturalHeight*s;
  fo.style.cssText=`left:${r.left+px('paddingLeft')+(cw-w)/2}px;top:${r.top+px('paddingTop')+(ch-h)/2}px;width:${w}px;height:${h}px`;
  fo.innerHTML=faceData.faces.map((f,i)=>`<div class="face ${f.hidden?'hid':f.name?'named':f.suggest?'sug':''}" data-i="${i}"
      style="left:${f.x*100}%;top:${f.y*100}%;width:${f.w*100}%;height:${f.h*100}%"
      title="${TOKEN?'Click to name':''}"><span class="nm">${f.hidden?'not a face':f.name?esc(f.name):f.suggest?esc(f.suggest)+'?':'?'}</span></div>`).join('')
    +(faceData.faces.length?'':'<div class="none">No faces found in this picture</div>');
  const k=hlFace==null?-1:faceData.faces.findIndex(f=>f.id===hlFace), d=k<0?null:fo.querySelector(`.face[data-i="${k}"]`);
  if(d){d.classList.add('hl'); if(popFace&&TOKEN&&openId==null){popFace=false; facePop(d);}}
  const oi=openId==null?-1:faceData.faces.findIndex(f=>f.id===openId), o=oi>=0&&fo.querySelector(`.face[data-i="${oi}"]`);
  if(o&&TOKEN){facePop(o); o.querySelector('.pop input').value=openV;}}
lb.querySelector('img').addEventListener('load',drawFaces);
addEventListener('resize',drawFaces);
fo.addEventListener('click',e=>{const d=e.target.closest('.face'); if(!d||e.target.closest('.pop')||!TOKEN) return;
  e.stopPropagation(); if(dragged||d.classList.contains('sel')) return; facePop(d);});
lb.addEventListener('click',e=>{if(editing==='face'&&!e.target.closest('.pop')) closePop();});
function closePop(){fo.querySelectorAll('.pop,.hd').forEach(x=>x.remove()); fo.querySelectorAll('.sel').forEach(x=>x.classList.remove('sel'));
  if(editing==='face') editing=false;}
function facePop(d){closePop(); const f=faceData.faces[+d.dataset.i]; editing='face';
  d.insertAdjacentHTML('beforeend',`<div class="pop"><input list="names" value="${esc(f.name||f.suggest||'')}" placeholder="Name" aria-label="Name">`
    +`<button class="ok">✓</button>${f.name?'<button class="rm" title="Remove the name from this face">Remove name</button>':''}`
    +(f.hidden?`<button class="rm" title="Show this box as an unnamed face again">It is a face</button>`
      :`<button class="nf" title="Not a face, or a face to leave unnamed">Not a face</button>`)+`</div>`
    +['nw','ne','sw','se'].map(m=>`<span class="hd ${m}" data-m="${m}" title="Drag to resize"></span>`).join(''));
  d.classList.add('sel'); d.title='Drag to move, corners to resize';
  const pop=d.querySelector('.pop'), inp=pop.querySelector('input'); inp.focus(); inp.select();
  const go=async v=>{pop.querySelectorAll('button').forEach(b=>b.disabled=true);
    try{const r=await post('/api/facenames',{names:{[f.id]:v}}); closePop(); await loadFaces();
      offerUndo(r.undo, v==='-'?'Marked as not a face':v?'Named '+v:f.hidden?'Shown as a face again':'Name removed');}
    catch(e){alert('Saving failed: '+e.message); closePop();}};
  const ok=()=>{const v=inp.value.trim(); if(v) go(v);};
  pop.querySelector('.ok').onclick=ok;
  pop.querySelector('.rm')?.addEventListener('click',()=>go(''));
  pop.querySelector('.nf')?.addEventListener('click',()=>go('-'));
  inp.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault(); ok();}});}
load();
</script></body></html>"""


def main():
    global ROOT, READ_ONLY
    ap = argparse.ArgumentParser(description="Show and edit the captions of the pictures in a folder.")
    ap.add_argument("dir", nargs="?", default=str(picture_folder()),
                    help="picture folder (default from ~/.config/kuva/settings.conf, else ~/Pictures/export)")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--edit", action="store_true",
                    help="allow editing captions, places, times and albums (default: view only)")
    a = ap.parse_args()
    ROOT = Path(a.dir).expanduser().resolve()
    if not ROOT.is_dir():
        sys.exit(f"Not a folder: {ROOT}")
    READ_ONLY = not a.edit
    if not READ_ONLY and not shutil.which("exiftool"):
        print("exiftool is missing, so editing is off "
              "(sudo apt install libimage-exiftool-perl).", flush=True)
        READ_ONLY = True
    for port in range(a.port, a.port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        sys.exit("No free port found.")
    url = f"http://127.0.0.1:{port}/"
    print(f"Showing {ROOT}\nOpen {url}  (stop: Ctrl+C)"
          + ("\nView only (editing: --edit)" if READ_ONLY
             else f"\nEditing on. Edits are logged in {EDIT_LOG}"), flush=True)
    if not a.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
