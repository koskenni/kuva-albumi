#!/usr/bin/env python3
"""Build a self-contained web gallery of a picture folder, with descriptions.

Usage:  python3 gallery.py [SOURCE_DIR] [OUTPUT_DIR] [--title TITLE]

OUTPUT_DIR gets one page per folder (OUTPUT_DIR/<folder>/index.html), web
sized copies of the pictures (≤2000 px, sRGB, no metadata such as GPS) and
thumbnails, plus a search page search.html. All links are relative, so the
folder can be copied as such to a web server. Re-running only redoes
pictures that changed and removes pages/pictures of deleted ones.

Folder names, descriptions and cover pictures come from each folder's
folder.txt (or kansio.txt; see folder_info). Picture descriptions are looked up from the
.comments sidecar, XMP dc:description, EXIF ImageDescription and EXIF
UserComment (see describe); the place from XMP/IPTC location or the
.comments sidecar (see place_of). This module is also the metadata library used by
viewer.py and the other scripts.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

SETTINGS_FILE = Path.home() / ".config" / "kuva" / "settings.conf"


def settings() -> dict[str, str]:
    """NAME=value lines of ~/.config/kuva/settings.conf (the same file
    publish.sh reads, so shell syntax: quotes, # comments, $HOME and ~)."""
    import shlex
    out = {}
    try:
        lines = SETTINGS_FILE.read_text("utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        for word in shlex.split(line, comments=True):
            name, eq, value = word.partition("=")
            if eq and name.isidentifier():
                out[name] = os.path.expanduser(os.path.expandvars(value))
    return out


def picture_folder() -> Path:
    """The folder the gallery is made of and the viewer shows by default:
    PICTURES/GALLERY from settings.conf, else ~/Pictures/export."""
    s = settings()
    return (Path(s.get("PICTURES") or "~/Pictures").expanduser() / (s.get("GALLERY") or "export")).resolve()


XMP_DESC_ATTR = re.compile(r'dc:description="([^"]*)"')
# usually <dc:description><rdf:Alt><rdf:li>…, but some programs write the text directly
XMP_DESC_ELEM = re.compile(r"<dc:description>\s*(?:<rdf:Alt>\s*<rdf:li[^>]*>(.*?)</rdf:li>|([^<]*)</dc:description>)", re.S)
XMP_LOCATION = re.compile(r'Iptc4xmpCore:Location(?:="([^"]*)"|>([^<]*)<)')


def fix_mojibake(s: str) -> str:
    """Repair UTF-8 text that was decoded as Latin-1 (e.g. 'HyvÃ¶nen')."""
    if "Ã" in s or "Â" in s:
        try:
            return s.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return s


def decode_user_comment(v) -> str:
    if isinstance(v, str):
        return fix_mojibake(v)
    head, body = v[:8], v[8:]
    if head.startswith(b"UNICODE"):
        for enc in ("utf-16-be", "utf-16-le"):
            try:
                return body.decode(enc)
            except UnicodeDecodeError:
                pass
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("latin-1")


def clean(s) -> str:
    if not s:
        return ""
    s = html.unescape(str(s)).replace("\x00", "").strip()
    return "" if s.lower() in ("charset=ascii", "default", "ascii", "user comments") else s


def embedded_description(im: Image.Image) -> str:
    """Description stored inside the picture file (XMP / EXIF)."""
    exif = im.getexif()
    sub = exif.get_ifd(0x8769)
    xmp = _xmp(im)
    m = XMP_DESC_ATTR.search(xmp) or XMP_DESC_ELEM.search(xmp)
    d = clean(next((g for g in m.groups() if g), "")) if m else ""
    if d:
        return d
    d = clean(fix_mojibake(str(exif.get(270, ""))))
    if d:
        return d
    if 37510 in sub:
        return clean(decode_user_comment(sub[37510]))
    return ""


def sidecar(path: Path) -> dict:
    """caption / note / place from digiKam's .comments/<file>.xml."""
    side = path.parent / ".comments" / (path.name + ".xml")
    if not side.exists():
        return {}
    try:
        root = ET.parse(side).getroot()
    except ET.ParseError:
        return {}
    return {k: clean(root.findtext(k)) for k in ("caption", "note", "place")}


XMP_DATE = re.compile(r'(?:exif:DateTimeOriginal|photoshop:DateCreated)'
                      r'(?:="|>)\s*(\d{4}[-:]\d\d[-:]\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?)?)')
_FI = str.maketrans({"å": "z\u0001", "ä": "z\u0002", "ö": "z\u0003", "æ": "z\u0002", "ø": "z\u0003",
                     "ü": "y", "é": "e", "è": "e", "á": "a", "à": "a"})


def natkey(name: str):
    """Natural, case-insensitive sort key with Finnish letter order:
    'kuva2' < 'kuva10', and å ä ö after z."""
    s = name.lower().translate(_FI)
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", s) if t]


def _xmp(im: Image.Image) -> str:
    """The picture's XMP packet as text (JPEG, PNG or TIFF), '' if none."""
    x = im.info.get("xmp") or im.info.get("XML:com.adobe.xmp") or b""
    if not x and hasattr(im, "tag_v2"):
        x = im.tag_v2.get(700) or b""
    if isinstance(x, (tuple, list)):
        x = bytes(x)
    return x.decode("utf-8", "replace") if isinstance(x, bytes) else str(x)


def taken_date(sub, im: Image.Image) -> str:
    """Time the picture was taken (exposed) as 'YYYY-MM-DD HH:MM:SS[.ff]',
    possibly only 'YYYY-MM-DD'; '' if unknown. File-change and
    create/digitized dates are deliberately not used: for scanned film they
    are the scanning or editing time, not the time of exposure."""
    v = str(sub.get(36867) or "").strip().replace("\x00", "")  # DateTimeOriginal
    if re.match(r"\d{4}[:-]\d\d[:-]\d\d", v) and not v.startswith("0000"):
        d = v[:10].replace(":", "-") + v[10:19]
        sub_s = str(sub.get(37521) or "").strip().replace("\x00", "")  # SubSecTimeOriginal
        if len(d) == 19 and sub_s.isdigit():
            d += "." + sub_s
        return d
    xmp = _xmp(im)
    m = XMP_DATE.search(xmp)
    if not m:
        return ""
    v = m.group(1)
    return v[:10].replace(":", "-") + v[10:].replace("T", " ")


def embedded_place(im: Image.Image) -> str:
    """Place stored inside the picture file: XMP Iptc4xmpCore:Location, else
    the older IPTC Sub-location."""
    m = XMP_LOCATION.search(_xmp(im))
    if m and clean(m.group(1) or m.group(2)):
        return clean(m.group(1) or m.group(2))
    try:
        from PIL import IptcImagePlugin
        v = (IptcImagePlugin.getiptcinfo(im) or {}).get((2, 92))
    except Exception:
        return ""
    if isinstance(v, list):
        v = v[0] if v else b""
    if isinstance(v, bytes):
        try:
            v = v.decode("utf-8")
        except UnicodeDecodeError:
            v = v.decode("latin-1")
    return clean(v)


XMP_PERSONS = re.compile(r"<Iptc4xmpExt:PersonInImage>\s*<rdf:Bag>(.*?)</rdf:Bag>", re.S)
XMP_LI = re.compile(r"<rdf:li[^>]*>(.*?)</rdf:li>", re.S)


def people_of(im: Image.Image) -> list[str]:
    """The people named in the picture (XMP Iptc4xmpExt:PersonInImage, which
    the viewer writes together with the face boxes)."""
    m = XMP_PERSONS.search(_xmp(im))
    return [n for n in (clean(x) for x in XMP_LI.findall(m.group(1))) if n] if m else []


def place_of(path: Path, im: Image.Image) -> str:
    """Where the picture was taken: the place in the file, else the one in
    digiKam's .comments sidecar; '' if none."""
    return embedded_place(im) or sidecar(path).get("place", "")


def describe(path: Path, im: Image.Image) -> tuple[str, str]:
    """Return (description, date). The description may have several lines:
    .comments caption, embedded description, .comments note — duplicates
    left out. The place is separate (place_of)."""
    exif = im.getexif()
    sub = exif.get_ifd(0x8769)
    date = taken_date(sub, im)

    sc = sidecar(path)
    lines, seen = [], set()
    for text in (sc.get("caption"), embedded_description(im), sc.get("note")):
        key = " ".join((text or "").lower().split())
        if key and key not in seen:
            seen.add(key)
            lines.append((key, text))
    # leave out a line whose text is contained in a longer one
    keep = [t for k, t in lines if not any(k != k2 and k in k2 for k2, _ in lines)]
    return "\n".join(keep), date


# Google Photos keeps an edited copy next to the original ("IMG_1-muokattu.JPG")
# and shows only the edited one; so do we.
EDITED_SUFFIXES = ("-muokattu", "-edited", "-redigerad", "-bearbeitet", "-modifié", "-editado", "-modificato")


def has_edited_copy(p: Path) -> bool:
    return any(p.with_name(p.stem + s + p.suffix).exists() for s in EDITED_SUFFIXES)


# folder.txt: line 1 = the folder's name to show, further lines = description,
# and an optional line "Cover: <picture file>" choosing the cover picture.
# The Finnish names kansio.txt and "Kansikuva:" are read too (and kept when
# such a file is rewritten).
FOLDER_FILES = ("folder.txt", "kansio.txt")
COVER_PREFIXES = ("cover:", "kansikuva:")
VIEWERS_PREFIXES = ("viewers:", "katsojat:")


def _keyword(line: str, prefixes: tuple) -> str | None:
    """The rest of LINE if it starts with one of PREFIXES (any case), else None."""
    t = line.strip()
    for p in prefixes:
        if t.lower().startswith(p):
            return t[len(p):].strip()
    return None


def folder_file(d: Path) -> Path:
    """The folder's description file: the existing one, else folder.txt."""
    for n in FOLDER_FILES:
        if (d / n).is_file():
            return d / n
    return d / FOLDER_FILES[0]


def folder_info(d: Path) -> tuple[str, str, str]:
    """(display name, description, cover file name) from folder.txt; '' for missing parts."""
    try:
        text = folder_file(d).read_text("utf-8", errors="replace").replace("\r", "")
    except OSError:
        return "", "", ""
    lines, cover = [], ""
    for l in text.rstrip().split("\n"):
        c = _keyword(l, COVER_PREFIXES)
        if c is not None:
            cover = c
        else:
            lines.append(l)
    if not lines:
        return "", "", cover
    return lines[0].strip(), "\n".join(lines[1:]).strip(), cover


def write_folder_info(d: Path, title: str, about: str, cover: str) -> None:
    """Write folder.txt (or the existing kansio.txt); remove it when everything is empty."""
    f = folder_file(d)
    word = "Kansikuva" if f.name == "kansio.txt" else "Cover"
    if title or about or cover:
        f.write_text(title + "\n" + (about + "\n" if about else "")
                     + (f"{word}: {cover}\n" if cover else ""), "utf-8")
    elif f.exists():
        f.unlink()


def chosen_cover(d: Path) -> Path | None:
    """The cover picture named in d/folder.txt, if it exists inside d."""
    name = folder_info(d)[2]
    if not name:
        return None
    p = (d / name).resolve()
    return p if p.is_file() and d.resolve() in p.parents else None


# ---------------------------------------------------------------------------
# Albums
# ---------------------------------------------------------------------------
# An album is a text file SRC/.albums/<name>.txt (SRC = the picture folder,
# see picture_folder). The pictures stay where they are; the album only
# lists them:
#
#   Summers at the cottage          line 1: the album's title
#   Viewers: anna, pekka            optional: logins that may see this album
#                                   (and nothing else); the full-access
#                                   logins always may
#   Cover: 1979c/1979c-001.jpg      optional: cover picture
#
#   # Summer 1979                   texts between the pictures, in a little
#   Memories of **the lake**.       Markdown: '# ' / '## ' headings, blank
#                                   line between paragraphs, **bold**, *italic*
#   1979c/1979c-001.jpg             one picture per line, relative to SRC
#
# The album shows its pictures and texts in the file's order.
# The album's web address is <gallery>/albums/<name>/, <name> made from the
# file name (lower case, a–z, 0–9 and '-').
# The Finnish names .albumit, "Katsojat:" and "Kansikuva:" work too; with
# .albumit the web folder is albumit/ (so addresses already shared stay).

ALBUM_DIRS = (".albums", ".albumit")


def album_dir(base: Path) -> Path:
    """BASE/.albums, or the existing .albumit."""
    for n in ALBUM_DIRS:
        if (base / n).is_dir():
            return base / n
    return base / ALBUM_DIRS[0]


def album_web(base: Path) -> str:
    """The albums' folder name in the web gallery: albums (or albumit)."""
    return album_dir(base).name.lstrip(".")


LOGIN_OK = re.compile(r"^[A-Za-z0-9._-]+$")


def album_slug(name: str) -> str:
    s = name.lower().translate(str.maketrans({"å": "a", "ä": "a", "ö": "o", "ü": "u", "é": "e"}))
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "album"


def _is_pic_line(l: str) -> bool:
    return Path(l).suffix.lower() in IMG_EXT


def read_album(f: Path) -> dict:
    """{title, viewers, cover, items, pics, about} from an album file.
    items is the album's content in order: {"pic": path relative to the
    picture folder} or {"text": Markdown text}; pics lists just the
    pictures; about is a text before the first picture, if any."""
    title, viewers, cover, items, text = "", [], "", [], []

    def end_text():
        while text and not text[-1].strip():
            text.pop()
        if text:
            items.append({"text": "\n".join(text)})
        text.clear()

    for l in f.read_text("utf-8", errors="replace").replace("\r", "").split("\n"):
        t = l.strip()
        vw, cv = _keyword(t, VIEWERS_PREFIXES), _keyword(t, COVER_PREFIXES)
        if vw is not None:
            viewers += [v for v in re.split(r"[,\s]+", vw) if v]
        elif cv is not None:
            cover = cv
        elif not title:
            if t:
                title = re.sub(r"^#+\s*", "", t)
        elif t and _is_pic_line(t) and (" " not in t or (f.parent.parent / t).is_file()):
            end_text()
            if not any(i.get("pic") == t for i in items):
                items.append({"pic": t})
        elif t or text:
            text.append(l.rstrip())
    end_text()
    pics = [i["pic"] for i in items if "pic" in i]
    about = items[0]["text"] if items and "text" in items[0] else ""
    return {"title": title or f.stem, "viewers": viewers, "cover": cover, "items": items,
            "pics": pics, "about": about}


def write_album(f: Path, a: dict, items: list) -> None:
    """Write album A (title, viewers, cover) with content ITEMS to file F."""
    fi = f.parent.name == ".albumit"  # keep the Finnish keywords in Finnish albums
    lines = [a["title"]]
    if a.get("viewers"):
        lines.append(("Katsojat: " if fi else "Viewers: ") + ", ".join(a["viewers"]))
    if a.get("cover"):
        lines.append(("Kansikuva: " if fi else "Cover: ") + a["cover"])
    lines.append("")
    for it in items:
        if "pic" in it:
            lines.append(it["pic"])
        else:
            t = "\n".join(l.rstrip() for l in str(it["text"]).replace("\r", "").strip("\n").split("\n")).strip()
            if t:
                lines += ["", t, ""]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines).strip("\n") + "\n")
    f.write_text(out, "utf-8")


def album_files(base: Path) -> list[Path]:
    d = album_dir(base)
    return sorted(d.glob("*.txt"), key=lambda x: natkey(x.stem)) if d.is_dir() else []


def album_set(f: Path, rel: str, add: bool) -> None:
    """Add picture REL to album file F, or remove it."""
    lines = f.read_text("utf-8", errors="replace").replace("\r", "").rstrip("\n").split("\n")
    has = any(l.strip() == rel for l in lines)
    if add and not has:
        lines.append(rel)
    elif not add and has:
        lines = [l for l in lines if l.strip() != rel]
    else:
        return
    f.write_text("\n".join(lines) + "\n", "utf-8")


def new_album(base: Path, title: str) -> Path:
    """Create an empty album file for TITLE; return its path."""
    title = " ".join(title.split())
    if not title:
        raise ValueError("Give the album a name")
    d = album_dir(base)
    d.mkdir(exist_ok=True)
    slug, n = album_slug(title), 1
    while (d / f"{slug}.txt").exists() or any(album_slug(x.stem) == slug for x in d.glob("*.txt")):
        n += 1
        slug = f"{album_slug(title)}-{n}"
    f = d / f"{slug}.txt"
    f.write_text(title + "\n", "utf-8")
    return f


def _hardlink(src: Path, dst: Path) -> None:
    """Make DST another name for the file SRC (no extra space); copy if the
    file system can't link."""
    try:
        if dst.exists() and os.path.samefile(src, dst):
            return
    except OSError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _htaccess_conf(f: Path) -> dict:
    conf = {}
    try:
        for l in f.read_text("utf-8").split("\n"):
            parts = l.strip().split(None, 1)
            if len(parts) == 2 and parts[0] in ("AuthUserFile", "AuthName"):
                conf[parts[0]] = parts[1].strip().strip('"')
            elif l.strip().lower().startswith("require "):
                conf["Require"] = l.strip()
    except OSError:
        pass
    return conf


def _htaccess(conf: dict, users: list[str]) -> str:
    return (f'AuthType Basic\nAuthName "{conf.get("AuthName") or "Photo albums"}"\n'
            f'AuthUserFile {conf["AuthUserFile"]}\nRequire user {" ".join(users)}\n')


def _write_if_changed(f: Path, text: str) -> None:
    if not f.exists() or f.read_text("utf-8", errors="replace") != text:
        f.write_text(text, "utf-8")


# ---------------------------------------------------------------------------
# Static gallery builder
# ---------------------------------------------------------------------------

IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
THUMB = 480    # longest side of grid thumbnails, px
WEB = 2000     # longest side of the big pictures, px
MARKER = ".kuvagalleria"  # marks an output folder this script owns
BIG, SMALL = "_k", "_p"   # per-folder subfolders for big pictures / thumbnails


def web_name(p: Path) -> str:
    return p.name if p.suffix == ".jpg" else p.name + ".jpg"


def scan(src: Path) -> dict:
    """{folder: (subfolders, pictures)} for every folder that has pictures
    somewhere below it; hidden entries and Google's unedited originals are
    left out."""
    tree = {}

    def walk(d: Path) -> bool:
        try:
            entries = sorted(d.iterdir(), key=lambda x: natkey(x.name))
        except OSError:
            return False
        subs, pics = [], []
        for c in entries:
            if c.name.startswith("."):
                continue
            if c.is_dir():
                if walk(c):
                    subs.append(c)
            elif c.suffix.lower() in IMG_EXT and not has_edited_copy(c):
                pics.append(c)
        if subs or pics:
            tree[d] = (subs, pics)
            return True
        return False

    walk(src)
    return tree


def _to_srgb(im: Image.Image) -> Image.Image:
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):  # 16-bit greyscale scans
        im = im.point(lambda v: v * (1 / 256)).convert("L")
    icc = im.info.get("icc_profile")
    if icc and im.mode in ("RGB", "CMYK", "L"):
        try:
            import io
            from PIL import ImageCms
            im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                           ImageCms.createProfile("sRGB"), outputMode="RGB")
        except Exception:
            pass
    return im.convert("RGB")


def _retry(fn, tries: int = 3, wait: float = 1.0):
    """FN(), tried again after a pause if it fails with an OSError: on a
    network file system (e.g. the web server's), errors such as 'Stale file
    handle' are usually gone a moment later."""
    for i in range(tries):
        try:
            return fn()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def _save_jpeg(pic: Image.Image, dest: Path, **options) -> None:
    """Save under a temporary name and rename, so that a half-written or
    stale copy is never in DEST's place. A .tmp left behind by a failure is
    removed at the end of build()."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    pic.save(tmp, "JPEG", **options)
    os.replace(tmp, dest)


def _make_copies(src: Path, big: Path, small: Path) -> None:
    """(Re)make the web copies if they are missing or older than the picture."""
    mtime = src.stat().st_mtime
    if (big.exists() and small.exists() and big.stat().st_mtime >= mtime
            and small.stat().st_mtime >= mtime):
        return
    with Image.open(src) as im:
        im.draft("RGB", (WEB, WEB))
        pic = _to_srgb(ImageOps.exif_transpose(im))
    pic.thumbnail((WEB, WEB), Image.LANCZOS)
    _save_jpeg(pic, big, quality=85, optimize=True, progressive=True)
    pic.thumbnail((THUMB, THUMB), Image.LANCZOS)
    _save_jpeg(pic, small, quality=80, optimize=True)


def render(job) -> tuple:
    """Read one picture's description, date and place; (re)make its web copies if
    they are missing or older than the picture. The copies carry no
    metadata at all (no GPS position etc.).

    The two are separate: if the copies can't be made, the picture keeps its
    caption, date, place and people in the gallery. Errors of the file
    system are tried again (see _retry)."""
    src, big, small = job

    def read_meta():
        with Image.open(src) as im:
            desc, taken = describe(src, im)
            return desc, taken, place_of(src, im), people_of(im)
    try:
        desc, taken, place, people = _retry(read_meta)
    except Exception as e:
        return "", "", "", [], f"{src}: {e}"
    try:
        _retry(lambda: _make_copies(src, big, small))
    except Exception as e:
        return desc, taken, place, people, f"{src}: web copies not made: {e}"
    return desc, taken, place, people, ""


def _url(*parts: str) -> str:
    return "/".join(urllib.parse.quote(p) for p in parts if p)


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>__TITLE__</title>
<style>
:root{--bg:#f6f4f0;--fg:#1d1b18;--muted:#6b665e;--card:#fff;--line:#e2ddd4;--accent:#8a5a2b}
@media (prefers-color-scheme:dark){:root{--bg:#161513;--fg:#ece8e1;--muted:#9a948a;--card:#211f1c;--line:#34312c;--accent:#d9a066}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}
header{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);
  padding:12px 20px;display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center}
#crumbs{font-size:19px;font-weight:600;margin-right:auto}
#crumbs a{color:var(--accent);text-decoration:none}
header input[type=search]{padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg);min-width:min(220px,100%)}
header label{color:var(--muted);font-size:14px}
header a.all{color:var(--accent);font-size:14px;text-decoration:none}
#intro{padding:16px 20px 0;max-width:900px}
#intro:empty{display:none}
#intro h1{margin:0;font-size:24px}
#intro p{margin:4px 0 0;white-space:pre-line;color:var(--muted)}
#msg{padding:12px 20px 0;color:var(--muted);font-size:14px}
main{padding:16px 20px 24px;display:grid;gap:18px;grid-template-columns:repeat(auto-fill,minmax(220px,1fr))}
@media (max-width:520px){main{grid-template-columns:repeat(2,1fr);gap:10px;padding:12px}header{padding:10px 12px}}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden;cursor:pointer;
  display:flex;flex-direction:column;text-decoration:none;color:inherit}
.card img{width:100%;aspect-ratio:4/3;object-fit:contain;background:#0001;display:block}
.card .cap{padding:8px 10px 10px;white-space:pre-line;overflow-wrap:anywhere}
.card .d:empty{display:none}
.card .m{font-size:12px;color:var(--muted);margin-top:3px}
.card.dir .d{font-weight:600}
.txt{grid-column:1/-1;max-width:760px;line-height:1.55}
.txt h3{font-size:22px;margin:14px 0 2px}.txt h4{font-size:18px;margin:12px 0 2px}.txt h5{font-size:16px;margin:10px 0 2px}
.txt p{margin:6px 0}
#lb{position:fixed;inset:0;background:#000e;display:none;flex-direction:column;z-index:10}
#lb.on{display:flex}
#lb:fullscreen{background:#000}
#lb img{flex:1;min-height:0;object-fit:contain;width:100%;padding:16px 56px 0}
@media (max-width:520px){#lb img{padding:8px 0 0}}
#lb .cap{color:#eee;padding:12px 20px 16px;font-size:18px}
#lb .row{display:grid;grid-template-columns:minmax(6em,1fr) minmax(0,4fr) minmax(6em,1fr);gap:16px;align-items:center}
#lb .dt,#lb .fn{color:#aaa;font-size:13px;overflow-wrap:anywhere}
#lb .dt{color:#ddd;font-size:inherit;overflow-wrap:normal}  /* the date matters to everyone: caption size */
#lb .dt .pl{color:#aaa;font-size:14px}
#lb .fn{text-align:right}
#lb .pl{display:block;margin-top:2px}
#lb .mid{text-align:center;white-space:pre-line;min-width:0}
#lb .ppl{color:#aaa;font-size:14px;margin-top:4px}
@media (max-width:700px){#lb .row{grid-template-columns:1fr 1fr}#lb .mid{grid-column:1/-1;order:-1}#lb .cap{font-size:16px}}
#lb button{position:absolute;top:50%;transform:translateY(-50%);background:none;border:0;color:#fff;font-size:44px;cursor:pointer;padding:10px;text-shadow:0 0 6px #000}
#lb .prev{left:4px}#lb .next{right:4px}
#lb .close{top:28px;right:8px;font-size:32px}
#lb .fs{top:28px;right:56px;font-size:26px;opacity:.7}
#lb .fs:hover{opacity:1}
</style></head><body>
<header><nav id="crumbs"></nav>
<input id="q" type="search" placeholder="Search captions…">
<label><input id="only" type="checkbox"> only with captions</label>
<a class="all" id="albumlink" href="#" hidden></a>
<a class="all" id="alllink" href="#">Search all folders →</a></header>
<div id="intro"></div><div id="msg"></div><main id="grid"></main>
<div id="lb"><img alt=""><div class="cap"></div>
<button class="prev" aria-label="Previous">‹</button><button class="next" aria-label="Next">›</button>
<button class="fs" aria-label="Full screen" title="Full screen (F)">⛶</button>
<button class="close" aria-label="Close">✕</button></div>
<script>
const D=__DATA__;
const $=s=>document.querySelector(s), grid=$('#grid'), lb=$('#lb'), cap=lb.querySelector('.cap');
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const when=p=>(p.taken||'').slice(0,19);
// the place, unless the description already says it
const plc=p=>p.place&&!(p.desc||'').toLowerCase().includes(p.place.toLowerCase())?'📍 '+p.place:'';
let shown=[], cur=0;
// a little Markdown for album texts: '# ' headings, paragraphs, **bold**, *italic*
function md(s){let out='', para=[];
  const inl=t=>esc(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/\*(.+?)\*/g,'<i>$1</i>');
  const flush=()=>{if(para.length) out+=`<p>${para.map(inl).join('<br>')}</p>`; para=[];};
  for(const l of String(s||'').split('\n')){const m=l.match(/^(#{1,3})\s+(.*)$/);
    if(m){flush(); const h=m[1].length+2; out+=`<h${h}>${inl(m[2])}</h${h}>`;}
    else if(!l.trim()) flush(); else para.push(l.trim());}
  flush(); return out;}

$('#crumbs').innerHTML=D.crumbs.map((c,i)=>i<D.crumbs.length-1
  ?`<a href="${esc(c.href)}">${esc(c.label)}</a>`:`<span>${esc(c.label)}</span>`).join(' / ');
document.title=D.crumbs.at(-1).label;
$('#alllink').href=D.search;
if(D.isSearch){$('#alllink').hidden=true; $('#only').parentNode.hidden=true;}
if(!D.search) $('#alllink').hidden=true;
if(D.albums){const a=$('#albumlink'); a.href=D.albums.href; a.textContent=`Albums (${D.albums.n}) →`; a.hidden=false;}
$('#intro').innerHTML=(D.title?`<h1>${esc(D.title)}</h1>`:'')+(D.about?`<p>${esc(D.about)}</p>`:'');

function dirInfo(x){const a=[];
  if(x.pics) a.push(`${x.pics} ${x.pics==1?'picture':'pictures'}`);
  if(x.subs) a.push(`${x.subs} ${x.subs==1?'folder':'folders'}`);
  return a.join(' · ');}
const ppl=p=>p.people&&p.people.length?'👤 '+p.people.join(', '):'';
const card=(p,i)=>`<div class="card" data-i="${i}"><img loading="lazy" src="${esc(p.t)}" alt="${esc(p.desc)}">
      <div class="cap"><div class="d">${esc(p.desc)}</div><div class="m">${[when(p),plc(p),ppl(p),p.folder?'📁 '+p.folder:(plc(p)?'':p.name)].filter(Boolean).map(esc).join(' · ')}</div></div></div>`;
function render(){
  const q=$('#q').value.trim().toLowerCase(), only=$('#only').checked;
  if(D.isSearch && !q){grid.innerHTML=''; shown=[];
    $('#msg').textContent=`Type a word to search. The search covers the captions, places and people of ${D.images.length} pictures.`; return;}
  shown=D.images.filter(p=>(!q||[p.desc,p.place,p.name,p.folder,...(p.people||[])].join(' ').toLowerCase().includes(q))&&(!only||p.desc));
  const dirs=q?D.dirs.filter(x=>(x.name+' '+x.title).toLowerCase().includes(q)):D.dirs;
  grid.innerHTML=dirs.map(x=>`<a class="card dir" href="${esc(x.href)}"><img loading="lazy" src="${esc(x.cover)}" alt="">
      <div class="cap"><div class="d">${esc(x.title||'📁 '+x.name)}</div><div class="m">${x.info!=null?esc(x.info):(x.title?'📁 '+esc(x.name)+' · ':'')+dirInfo(x)}</div></div></a>`).join('')
   +(D.items&&!q&&!only
     ? D.items.map(it=>it.text!=null?`<div class="txt">${md(it.text)}</div>`:card(D.images[it.img],it.img)).join('')
     : shown.map(card).join(''));
  const n=D.images.length, d=D.images.filter(x=>x.desc).length;
  $('#msg').textContent=D.isSearch?`${shown.length} found`:(q?`${shown.length} pictures found`:(n?`${n} pictures, ${d} with a caption`:''));
}
function show(i){cur=(i+shown.length)%shown.length; const p=shown[cur];
  lb.querySelector('img').src=p.k;
  cap.innerHTML=`<div class="row"><span class="dt">${esc(when(p))}${plc(p)?`<span class="pl">${esc(plc(p))}</span>`:''}</span><div class="mid">${esc(p.desc)}${ppl(p)?`<div class="ppl">${esc(ppl(p))}</div>`:''}</div>`
    +`<span class="fn">${esc(p.folder?p.folder+' / '+p.name:p.name)}</span></div>`;
  if(shown.length>1) new Image().src=shown[(cur+1)%shown.length].k;  // preload the next one
  lb.classList.add('on');}
// Full screen when a picture is opened; Esc closes. ⛶ / F toggles.
const fsOn=()=>{if(!document.fullscreenElement) lb.requestFullscreen?.().catch(()=>{});};
const fsOff=()=>{if(document.fullscreenElement) document.exitFullscreen().catch(()=>{});};
function closeLb(){lb.classList.remove('on'); fsOff();}
document.addEventListener('fullscreenchange',()=>{if(!document.fullscreenElement&&lb.classList.contains('on'))lb.classList.remove('on');});
grid.addEventListener('click',e=>{const c=e.target.closest('.card[data-i]');if(c){show(+c.dataset.i);fsOn();}});
lb.querySelector('.prev').onclick=()=>show(cur-1);
lb.querySelector('.next').onclick=()=>show(cur+1);
lb.querySelector('.close').onclick=closeLb;
lb.querySelector('.fs').onclick=()=>document.fullscreenElement?fsOff():fsOn();
document.addEventListener('keydown',e=>{if(!lb.classList.contains('on'))return;
  if(e.key==='ArrowLeft')show(cur-1);else if(e.key==='ArrowRight')show(cur+1);
  else if(e.key==='Escape')closeLb();else if(e.key==='f'||e.key==='F')lb.querySelector('.fs').click();});
let x0=null;  // swipe on phones and tablets
lb.addEventListener('touchstart',e=>{x0=e.touches[0].clientX},{passive:true});
lb.addEventListener('touchend',e=>{if(x0===null)return; const dx=e.changedTouches[0].clientX-x0; x0=null;
  if(Math.abs(dx)>50) show(cur+(dx<0?1:-1));});
$('#q').addEventListener('input',render); $('#only').addEventListener('change',render);
render();
</script></body></html>"""


def page(title: str, data: dict) -> str:
    return (PAGE.replace("__TITLE__", html.escape(title))
                .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))


def build(src: Path, out: Path, site_title: str = "", full_access: list[str] | None = None) -> None:
    """FULL_ACCESS: logins that may see everything. When given, the output
    folder's .htaccess is rewritten to allow only them, and each album with
    'Viewers:' gets its own .htaccess allowing them and the album's logins."""
    ALBUM_WEB = album_web(src)
    if (src / ALBUM_WEB).is_dir():
        sys.exit(f"The folder name {ALBUM_WEB} is reserved for albums: {src / ALBUM_WEB}")
    # Hidden files such as .htaccess (password protection) may be there already.
    if (out.exists() and any(not p.name.startswith(".") for p in out.iterdir())
            and not (out / MARKER).exists()):
        sys.exit(f"{out} is not empty and not a gallery made earlier; choose another folder.")
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text("This folder is made by gallery.py; its files may be replaced.\n")
    if not (out / "robots.txt").exists():
        (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n")

    tree = scan(src)
    if not tree:
        sys.exit(f"No pictures: {src}")
    jobs, where = [], {}
    for d, (_, pics) in tree.items():
        o = out / d.relative_to(src)
        for p in pics:
            jobs.append((p, o / BIG / web_name(p), o / SMALL / web_name(p)))
            where[p] = len(jobs) - 1
    print(f"{len(jobs)} pictures, {len(tree)} folders: {src}", flush=True)
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(render, jobs, chunksize=4))
    for *_, err in results:
        if err:
            print("  error:", err)

    root_title = site_title or folder_info(src)[0] or "Photo albums"

    def label(d: Path) -> str:
        return folder_info(d)[0] or (root_title if d == src else d.name)

    def folder_label(d: Path) -> str:
        rel = d.relative_to(src)
        return " / ".join(label(src / Path(*rel.parts[:i + 1])) for i in range(len(rel.parts))) or root_title

    albums = []
    for f in album_files(src):
        try:
            a = read_album(f)
        except OSError as e:
            print(f"  error in album {f.name}: {e}")
            continue
        a["slug"] = album_slug(f.stem)
        a["file"] = f.name
        if any(a["slug"] == b["slug"] for b in albums):
            print(f"  album {f.name} skipped: same web address as another album")
            continue
        albums.append(a)

    def cover_of(d: Path):
        c = chosen_cover(d)
        if c and c in where:
            return c
        subs, pics = tree[d]
        if pics:
            return pics[0]
        return cover_of(subs[0])

    produced = {out / MARKER, out / "robots.txt"}
    everything = []
    for d, (subs, pics) in tree.items():
        rel = d.relative_to(src)
        depth = len(rel.parts)
        up = "../" * depth
        crumbs, acc = [], src
        crumbs.append({"label": root_title, "href": up + "index.html"})
        for i, part in enumerate(rel.parts):
            acc = acc / part
            crumbs.append({"label": label(acc), "href": "../" * (depth - i - 1) + "index.html"})
        dirs = []
        for s in subs:
            c = cover_of(s)
            dirs.append({"name": s.name, "title": folder_info(s)[0], "href": _url(s.name, "index.html"),
                         "cover": _url(*c.parent.relative_to(d).parts, SMALL, web_name(c)),
                         "pics": len(tree[s][1]), "subs": len(tree[s][0])})
        imgs = []
        for p in pics:
            desc, taken, place, people, _ = results[where[p]]
            pp = {"people": people} if people else {}
            imgs.append({"name": p.name, "desc": desc, "taken": taken, "place": place, **pp,
                         "t": _url(SMALL, web_name(p)), "k": _url(BIG, web_name(p))})
            produced.update((out / rel / BIG / web_name(p), out / rel / SMALL / web_name(p)))
            if desc or place or people:
                everything.append({"name": p.name, "desc": desc, "taken": taken, "place": place, **pp,
                                   "folder": folder_label(d),
                                   "t": _url(*rel.parts, SMALL, web_name(p)),
                                   "k": _url(*rel.parts, BIG, web_name(p))})
        imgs.sort(key=lambda r: (not r["taken"], r["taken"], natkey(r["name"])))
        title, about, _ = folder_info(d)
        data = {"crumbs": crumbs, "title": title if d != src else "", "about": about,
                "dirs": dirs, "images": imgs, "search": up + "search.html"}
        if d == src and albums:
            data["albums"] = {"href": _url(ALBUM_WEB, "index.html"), "n": len(albums)}
        f = out / rel / "index.html"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(page(label(d), data), "utf-8")
        produced.add(f)

    everything.sort(key=lambda r: (not r["taken"], r["taken"]))
    (out / "search.html").write_text(page("Search", {
        "crumbs": [{"label": root_title, "href": "index.html"}, {"label": "Search", "href": ""}],
        "title": "", "about": "", "dirs": [], "images": everything, "search": "", "isSearch": True}), "utf-8")
    produced.add(out / "search.html")

    # --- albums: pages with their own (hard-linked) copies of the pictures
    top_conf = _htaccess_conf(out / ".htaccess")
    known = set()
    if full_access is not None:
        if not top_conf.get("AuthUserFile"):
            sys.exit(f"{out / '.htaccess'}: no password protection (AuthUserFile); access can't be set.")
        try:
            known = {l.split(":", 1)[0] for l in Path(top_conf["AuthUserFile"]).read_text().split("\n") if ":" in l}
        except OSError as e:
            sys.exit(f"Can't read the password file: {e}")
        full = [u for u in full_access if LOGIN_OK.match(u)]
        if not any(u in known for u in full):
            sys.exit(f"None of the full-access logins ({', '.join(full_access)}) is in the password file; "
                     "nothing was changed, so that nobody gets locked out.")
        for u in full:
            if u not in known:
                print(f"  note: login {u} is not in the password file")
        _write_if_changed(out / ".htaccess", _htaccess(top_conf, full))
    elif any(a["viewers"] for a in albums):
        if "valid-user" in top_conf.get("Require", ""):
            print("  WARNING: .htaccess allows every login (valid-user); album viewers would see\n"
                  "  the whole gallery. Run gallery.py with --full-access (publish.sh does).")
        else:
            print("  note: album viewers not set (no --full-access); shared albums show only to full-access logins")

    aw = out / ALBUM_WEB
    cards, missing = [], 0
    for a in albums:
        ad = aw / a["slug"]
        imgs, used = [], set()
        cover_file = ""
        items = []
        for it in a["items"]:
            if "text" in it:
                items.append({"text": it["text"]})
                continue
            relp = it["pic"]
            p = (src / relp)
            if p not in where:
                missing += 1
                print(f"  album {a['file']}: picture not found: {relp}")
                continue
            _, big, small = jobs[where[p]]
            desc, taken, place, people, err = results[where[p]]
            if err or not big.exists() or not small.exists():
                continue
            name = "_".join(Path(relp).parts[:-1] + (web_name(p),))
            while name in used:
                name = "_" + name
            used.add(name)
            _hardlink(big, ad / BIG / name)
            _hardlink(small, ad / SMALL / name)
            produced.update((ad / BIG / name, ad / SMALL / name))
            imgs.append({"name": p.name, "desc": desc, "taken": taken, "place": place,
                         **({"people": people} if people else {}), "folder": folder_label(p.parent),
                         "t": _url(SMALL, name), "k": _url(BIG, name)})
            items.append({"img": len(imgs) - 1})
            if relp == a["cover"]:
                cover_file = name
        # in the album file's order (the album's own order, not by date)
        if imgs and not cover_file:
            cover_file = imgs[0]["t"].split("/")[-1]
        shared = bool(a["viewers"]) and full_access is not None
        if shared:
            crumbs = [{"label": a["title"], "href": ""}]   # its viewers may not open anything else
        else:
            crumbs = [{"label": root_title, "href": "../../index.html"},
                      {"label": "Albums", "href": "../index.html"}, {"label": a["title"], "href": ""}]
        ad.mkdir(parents=True, exist_ok=True)
        f = ad / "index.html"
        f.write_text(page(a["title"], {"crumbs": crumbs, "title": a["title"], "about": "", "dirs": [],
                                       "images": imgs, "items": items,
                                       "search": "" if shared else "../../search.html"}), "utf-8")
        produced.add(f)
        if shared:
            viewers = [v for v in a["viewers"] if LOGIN_OK.match(v)]
            for v in a["viewers"]:
                if not LOGIN_OK.match(v):
                    print(f"  album {a['file']}: invalid login skipped: {v!r}")
                elif v not in known:
                    print(f"  album {a['file']}: login {v} has no password yet "
                          f"(htpasswd {top_conf['AuthUserFile']} {v})")
            users = list(dict.fromkeys(full + viewers))
            _write_if_changed(ad / ".htaccess", _htaccess(top_conf, users))
            produced.add(ad / ".htaccess")
        n = len(imgs)
        info = f"{n} {'picture' if n == 1 else 'pictures'}" + (f" · 👥 {', '.join(a['viewers'])}" if a["viewers"] else "")
        cards.append({"name": a["slug"], "title": a["title"], "href": _url(a["slug"], "index.html"),
                      "cover": _url(a["slug"], SMALL, cover_file) if cover_file else "", "info": info,
                      "pics": n, "subs": 0})
    if albums:
        aw.mkdir(parents=True, exist_ok=True)
        f = aw / "index.html"
        f.write_text(page("Albums", {
            "crumbs": [{"label": root_title, "href": "../index.html"}, {"label": "Albums", "href": ""}],
            "title": "", "about": "", "dirs": cards, "images": [], "search": "../search.html"}), "utf-8")
        produced.add(f)
        print(f"{len(albums)} album{'' if len(albums) == 1 else 's'}" + (f", {missing} missing pictures" if missing else "") + ".")

    # Remove pages and pictures of folders/pictures that no longer exist.
    removed = 0
    for f in sorted(out.rglob("*"), reverse=True):
        if f.is_file() and f not in produced and (
                f.name == "index.html" or f.parent.name in (BIG, SMALL) or f.name.endswith(".tmp")
                or f == out / "haku.html"  # the search page's old name
                or (f.name == ".htaccess" and aw in f.parents)):  # access of a removed/unshared album
            f.unlink()
            removed += 1
        elif f.is_dir() and not any(f.iterdir()):
            f.rmdir()
    n = sum(1 for r in results if r[0])
    print(f"{n}/{len(jobs)} pictures have a caption." + (f" Removed {removed} outdated files." if removed else "")
          + f"\nDone: {out / 'index.html'}")


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Make a web gallery of a picture folder.")
    ap.add_argument("src", nargs="?", default=str(picture_folder()),
                    help="picture folder (default from ~/.config/kuva/settings.conf, else ~/Pictures/export)")
    ap.add_argument("out", nargs="?", default="gallery",
                    help="output folder (default: gallery in the current folder); copy it to a web server")
    ap.add_argument("--title", default="", help="front page title (default: folder.txt or 'Photo albums')")
    ap.add_argument("--full-access", default=None, metavar="LOGINS",
                    help="comma-separated logins that see everything; writes the .htaccess files "
                         "(of the gallery and of shared albums)")
    a = ap.parse_args()
    full = None if a.full_access is None else [u for u in re.split(r"[,\s]+", a.full_access) if u]
    build(Path(a.src).expanduser().resolve(), Path(a.out).expanduser().resolve(), a.title, full)


if __name__ == "__main__":
    main()
