#!/usr/bin/env python3
"""Find faces in the pictures and keep track of who they are.

Usage:  kuva-faces [DIR] [--redo]

Finds the faces in all pictures under DIR (default: the picture folder of
~/.config/kuva/settings.conf) so that the viewer can suggest names. Only new
and changed pictures are looked at again; --redo looks at all of them.

Faces are found with OpenCV's YuNet model and compared with its SFace model
(both Apache 2.0, downloaded once into ~/.cache/kuva/models). Everything
runs on this computer.

The names belong to the pictures: a named face is written into the file as
an XMP region (MWG "Face" region with a rectangle and the name) and the
names also into XMP Iptc4xmpExt:PersonInImage, which digiKam, Lightroom and
others read. The local database ~/.local/share/kuva/faces.sqlite only holds
what can be found again: where the faces are, the face prints used to
compare them, and faces marked "not a face" or "not this person".

Needs: pip install opencv-python-headless numpy (and exiftool for names).
"""
import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps

from .gallery import has_edited_copy, picture_folder

IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
MODELS = Path.home() / ".cache" / "kuva" / "models"
DB_FILE = Path.home() / ".local" / "share" / "kuva" / "faces.sqlite"
_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"
MODEL_FILES = {  # file: (url, sha256)
    "face_detection_yunet_2023mar.onnx": (
        _ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        _ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
WORK = 1600       # faces are looked for in a copy at most this big, px
SMALL = 640       # ... and in one this big, for large faces (see detect)
MIN_SCORE = 0.7   # how sure the detector must be that it is a face
MIN_PX = 28       # smaller faces (in the WORK copy) are too blurry to compare
SUGGEST = 0.5     # cosine similarity needed to suggest a name
GROUP = 0.72      # ... and to put unnamed faces in the same group (strict:
                  # small children look much alike to the model)
GROUP_SHOW = 30   # at most this many faces of a group at a time, closest first

_db_lock = threading.RLock()
_model_lock = threading.Lock()
_models = None
_con = None


def missing() -> str | None:
    """Why faces can't be found on this computer, or None if they can."""
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return "Face finding needs OpenCV: pip install opencv-python-headless numpy"
    return None


# ---- the database ---------------------------------------------------------

def db() -> sqlite3.Connection:
    global _con
    with _db_lock:
        if _con is None:
            DB_FILE.parent.mkdir(parents=True, exist_ok=True)
            _con = sqlite3.connect(DB_FILE, check_same_thread=False)
            _con.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS pictures(path TEXT PRIMARY KEY, mtime INTEGER, fp TEXT,
                                                    w INTEGER, h INTEGER);
                CREATE TABLE IF NOT EXISTS faces(id INTEGER PRIMARY KEY, path TEXT, x REAL, y REAL,
                    w REAL, h REAL, px REAL, score REAL, emb BLOB, name TEXT,
                    state TEXT NOT NULL DEFAULT 'new');   -- new | named | ignored
                CREATE INDEX IF NOT EXISTS faces_path ON faces(path);
                CREATE INDEX IF NOT EXISTS faces_name ON faces(name);
                CREATE TABLE IF NOT EXISTS rejected(face INTEGER, name TEXT, PRIMARY KEY(face, name));
            """)
            # manual=1: a box drawn or adjusted by hand; kept as it is when the picture is looked at again
            if "manual" not in [r[1] for r in _con.execute("PRAGMA table_info(faces)")]:
                _con.execute("ALTER TABLE faces ADD COLUMN manual INTEGER NOT NULL DEFAULT 0")
                _con.commit()
        return _con


# ---- finding faces --------------------------------------------------------

def _models_ready():
    """(detector, recognizer), loading (and the first time downloading) the models."""
    global _models
    if _models is None:
        import cv2
        MODELS.mkdir(parents=True, exist_ok=True)
        for name, (url, sha) in MODEL_FILES.items():
            f = MODELS / name
            if not f.exists():
                print(f"Downloading {name}…", file=sys.stderr, flush=True)
                data = urllib.request.urlopen(url, timeout=60).read()
                if hashlib.sha256(data).hexdigest() != sha:
                    raise RuntimeError(f"The downloaded {name} is not the expected file")
                f.write_bytes(data)
        try:  # errors only, not warnings
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        except AttributeError:
            pass
        det = cv2.FaceDetectorYN.create(str(MODELS / "face_detection_yunet_2023mar.onnx"), "",
                                        (320, 320), MIN_SCORE, 0.3, 5000)
        rec = cv2.FaceRecognizerSF.create(str(MODELS / "face_recognition_sface_2021dec.onnx"), "")
        _models = (det, rec)
    return _models


def fingerprint(p: Path) -> str:
    """A cheap hash of how the picture looks, so a caption edit (which
    changes the file) doesn't mean looking for faces again."""
    with Image.open(p) as im:
        im.draft("L", (128, 128))
        t = ImageOps.exif_transpose(im).convert("L").resize((16, 16))
        return hashlib.md5(t.tobytes() + repr(im.size).encode()).hexdigest()


def detect(p: Path) -> tuple[int, int, list[dict]]:
    """(width, height, faces) of the picture as shown (rotation applied).
    Face boxes are fractions of the width and height."""
    import cv2
    import numpy as np
    with Image.open(p) as im:
        W, H = im.size  # full size as shown (before draft shrinks it)
        if im.getexif().get(274) in (5, 6, 7, 8):  # turned a quarter
            W, H = H, W
        im.draft("RGB", (WORK, WORK))
        work = ImageOps.exif_transpose(im).convert("RGB")
    work.thumbnail((WORK, WORK))
    # The detector is unsure of faces much bigger than about 300 px: a face
    # filling half of a close-up gets a score of 0.1-0.5 in the WORK copy but
    # about 0.9 in a copy of SMALL px. Both copies are looked at; a face found
    # in both is kept once, from the copy where the detector is surer.
    copies = [work]
    if max(work.size) > SMALL:
        small = work.copy()
        small.thumbnail((SMALL, SMALL))
        copies.append(small)
    out: list[dict] = []
    with _model_lock:
        det, rec = _models_ready()
        for copy in copies:
            a = cv2.cvtColor(np.asarray(copy), cv2.COLOR_RGB2BGR)
            ww, wh = a.shape[1], a.shape[0]
            k = work.width / ww  # px are counted in the WORK copy
            det.setInputSize((ww, wh))
            _, found = det.detect(a)
            for r in ([] if found is None else found):
                x, y, w, h = (float(v) for v in r[:4])
                x0, y0 = max(x, 0), max(y, 0)
                x1, y1 = min(x + w, ww), min(y + h, wh)
                if x1 - x0 < 8 or y1 - y0 < 8:
                    continue
                f = {"x": x0 / ww, "y": y0 / wh, "w": (x1 - x0) / ww, "h": (y1 - y0) / wh,
                     "px": min(x1 - x0, y1 - y0) * k, "score": float(r[-1])}
                same = [o for o in out if _iou(o, f) > 0.4 or _inside(o, f) > 0.6]
                if same and max(o["score"] for o in same) >= f["score"]:
                    continue
                emb = rec.feature(rec.alignCrop(a, r)).astype("float32").ravel()
                emb /= np.linalg.norm(emb) or 1
                f["emb"] = emb.tobytes()
                out = [o for o in out if o not in same] + [f]
    return W, H, out


def _inside(a, b) -> float:
    """How much of the smaller of two boxes is inside the other: the
    detector may find a face also as a smaller box inside its right box."""
    ix = max(0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    return ix * iy / (min(a["w"] * a["h"], b["w"] * b["h"]) or 1)


def _iou(a, b) -> float:
    ix = max(0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    i = ix * iy
    u = a["w"] * a["h"] + b["w"] * b["h"] - i
    return i / u if u > 0 else 0.0


# ---- names in the files ---------------------------------------------------

def _exiftool_json(paths: list[Path]) -> dict[str, dict]:
    """{path: {'faces': [...], 'other': [...], 'persons': [...]}} from the files."""
    if not paths:
        return {}
    with tempfile.NamedTemporaryFile("w", suffix=".args", encoding="utf-8", delete=False) as f:
        f.write("\n".join(str(p) for p in paths) + "\n")
        argfile = f.name
    try:
        r = subprocess.run(["exiftool", "-charset", "filename=utf8", "-j", "-struct", "-q", "-q",
                            "-XMP-mwg-rs:RegionInfo", "-XMP-iptcExt:PersonInImage", "-@", argfile],
                           capture_output=True, text=True, encoding="utf-8")
    finally:
        Path(argfile).unlink(missing_ok=True)
    try:
        rows = json.loads(r.stdout or "[]")
    except json.JSONDecodeError:
        return {}
    out = {}
    for row in rows:
        faces, other = [], []
        info = row.get("RegionInfo") or {}
        for reg in info.get("RegionList") or []:
            area = reg.get("Area") or {}
            if reg.get("Type", "Face") == "Face" and reg.get("Name") and \
                    str(area.get("Unit", "normalized")) == "normalized":
                try:
                    w, h = float(area["W"]), float(area["H"])
                    faces.append({"name": str(reg["Name"]).strip(), "w": w, "h": h,
                                  "x": float(area["X"]) - w / 2, "y": float(area["Y"]) - h / 2})
                except (KeyError, ValueError, TypeError):
                    other.append(reg)
            else:
                other.append(reg)
        persons = row.get("PersonInImage") or []
        if isinstance(persons, str):
            persons = [persons]
        out[str(Path(row["SourceFile"]).resolve())] = {"faces": faces, "other": other,
                                                         "persons": [str(x).strip() for x in persons if str(x).strip()]}
    return out


def write_names(p: Path) -> list[str]:
    """Write the named faces of picture p from the database into the file;
    keep any regions that are not named faces, and any persons that have no
    face box. Returns the persons now in the file."""
    con = db()
    with _db_lock:
        W, H = con.execute("SELECT w, h FROM pictures WHERE path=?", (str(p),)).fetchone()
        named = con.execute("SELECT name, x, y, w, h FROM faces WHERE path=? AND state='named' "
                            "ORDER BY x", (str(p),)).fetchall()
    old = _exiftool_json([p]).get(str(p), {"faces": [], "other": [], "persons": []})
    old_box_names = {f["name"] for f in old["faces"]}
    regions = [{"Area": {"X": round(x + w / 2, 5), "Y": round(y + h / 2, 5), "W": round(w, 5),
                         "H": round(h, 5), "Unit": "normalized"}, "Name": n, "Type": "Face"}
               for n, x, y, w, h in named] + old["other"]
    persons = list(dict.fromkeys([n for n, *_ in named]
                                 + [n for n in old["persons"] if n not in old_box_names]))
    tags, clear = {"SourceFile": str(p)}, []  # an empty list is deleted, not written empty
    if regions:
        tags["XMP-mwg-rs:RegionInfo"] = {"AppliedToDimensions": {"W": W, "H": H, "Unit": "pixel"},
                                         "RegionList": regions}
    else:
        clear.append("-XMP-mwg-rs:RegionInfo=")
    if persons:
        tags["XMP-iptcExt:PersonInImage"] = persons
    else:
        clear.append("-XMP-iptcExt:PersonInImage=")
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as f:
        json.dump([tags], f, ensure_ascii=False)
        jf = f.name
    try:
        r = subprocess.run(["exiftool", "-charset", "filename=utf8", "-m", "-q", "-overwrite_original",
                            *([f"-j={jf}"] if len(tags) > 1 else []), *clear, str(p)],
                           capture_output=True, text=True)
    finally:
        Path(jf).unlink(missing_ok=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "exiftool failed")
    with _db_lock:  # our own change: no need to look at the picture again
        con.execute("UPDATE pictures SET mtime=? WHERE path=?", (p.stat().st_mtime_ns, str(p)))
        con.commit()
    return persons


# ---- scanning -------------------------------------------------------------

def scan(p: Path, redo: bool = False, in_file: dict | None = None) -> bool:
    """Bring the database up to date for picture p. Returns True if the
    picture was looked at (False: unchanged since last time).
    in_file: what _exiftool_json says of p (read here if not given)."""
    p = p.resolve()
    key = str(p)
    st = p.stat()
    con = db()
    with _db_lock:
        row = con.execute("SELECT mtime, fp, w, h FROM pictures WHERE path=?", (key,)).fetchone()
    if row and row[0] == st.st_mtime_ns and not redo:
        return False
    fp = fingerprint(p)
    if row and row[1] == fp and not redo:
        W, H = row[2], row[3]
        with _db_lock:
            old = [dict(zip(("id", "x", "y", "w", "h", "name", "state", "manual"), r)) for r in con.execute(
                "SELECT id, x, y, w, h, name, state, manual FROM faces WHERE path=?", (key,))]
        new = None
    else:
        W, H, new = detect(p)
        with _db_lock:
            old = [dict(zip(("id", "x", "y", "w", "h", "name", "state", "manual"), r)) for r in con.execute(
                "SELECT id, x, y, w, h, name, state, manual FROM faces WHERE path=?", (key,))]
    if in_file is None:
        in_file = _exiftool_json([p]).get(key)
    with _db_lock:
        if new is not None:  # found anew: carry names and "not a face" marks over
            con.execute("DELETE FROM faces WHERE path=? AND manual=0", (key,))
            hand = [o for o in old if o["manual"]]  # boxes drawn by hand stay as they are
            old = [o for o in old if not o["manual"]]
            for f in new:
                if any(_iou(m, f) > 0.3 for m in hand):
                    continue
                prev = max(old, key=lambda o: _iou(o, f), default=None)
                keep = prev if prev and _iou(prev, f) > 0.4 else None
                con.execute("INSERT INTO faces(path, x, y, w, h, px, score, emb, name, state) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (key, f["x"], f["y"], f["w"], f["h"], f["px"], f["score"], f["emb"],
                             keep and keep["name"], keep["state"] if keep else "new"))
        if in_file is not None:  # the names in the file are the right ones
            faces = [dict(zip(("id", "x", "y", "w", "h", "name", "state"), r)) for r in con.execute(
                "SELECT id, x, y, w, h, name, state FROM faces WHERE path=?", (key,))]
            matched = set()
            for reg in in_file["faces"]:
                best = max((f for f in faces if f["id"] not in matched),
                           key=lambda f: _iou(f, reg), default=None)
                if best and _iou(best, reg) > 0.3:
                    matched.add(best["id"])
                    con.execute("UPDATE faces SET name=?, state='named' WHERE id=?", (reg["name"], best["id"]))
                else:  # a box drawn in another program: keep it, without a face print
                    con.execute("INSERT INTO faces(path, x, y, w, h, name, state) VALUES (?,?,?,?,?,?,'named')",
                                (key, reg["x"], reg["y"], reg["w"], reg["h"], reg["name"]))
            for f in faces:
                if f["state"] == "named" and f["id"] not in matched:
                    con.execute("UPDATE faces SET name=NULL, state='new' WHERE id=?", (f["id"],))
            con.execute("DELETE FROM faces WHERE path=? AND emb IS NULL AND state!='named' AND manual=0", (key,))
        con.execute("INSERT OR REPLACE INTO pictures(path, mtime, fp, w, h) VALUES (?,?,?,?,?)",
                    (key, st.st_mtime_ns, fp, W, H))
        con.commit()
    return True


def pictures_under(d: Path) -> list[Path]:
    """The pictures the viewer shows under d (no hidden folders, no originals
    that have an edited copy)."""
    out = []
    for c in sorted(d.iterdir()):
        if c.name.startswith("."):
            continue
        if c.is_dir():
            out += pictures_under(c)
        elif c.suffix.lower() in IMG_EXT and not has_edited_copy(c):
            out.append(c.resolve())
    return out


def needs_scan(pics: list[Path]) -> list[Path]:
    with _db_lock:
        known = dict(db().execute("SELECT path, mtime FROM pictures").fetchall())
    return [p for p in pics if known.get(str(p)) != p.stat().st_mtime_ns]


def scan_all(pics: list[Path], redo: bool = False, progress=None) -> int:
    """Scan the pictures, folder by folder (names read with one exiftool run
    per folder). progress(done, total) is called along the way."""
    todo = pics if redo else needs_scan(pics)
    by_dir: dict[Path, list[Path]] = {}
    for p in todo:
        by_dir.setdefault(p.parent, []).append(p)
    done = 0
    for _, ps in sorted(by_dir.items()):
        names = _exiftool_json(ps)
        for p in ps:
            try:
                scan(p, redo, names.get(str(p), {"faces": [], "other": [], "persons": []}))
            except Exception as e:  # one bad file shouldn't stop the rest
                print(f"{p}: {e}", file=sys.stderr, flush=True)
            done += 1
            if progress:
                progress(done, len(todo))
    return len(todo)


# ---- naming ---------------------------------------------------------------

def faces_of(p: Path, hidden: bool = False) -> list[dict]:
    """The faces of a picture; with HIDDEN also those marked 'not a face'."""
    key = str(p.resolve())
    with _db_lock:
        rows = db().execute("SELECT id, x, y, w, h, px, name, state, emb IS NOT NULL, manual FROM faces "
                            "WHERE path=? AND (state!='ignored' OR ?) ORDER BY x", (key, hidden)).fetchall()
    sugg = suggestions([r[0] for r in rows if r[7] == "new" and r[8]])
    return [{"id": i, "x": x, "y": y, "w": w, "h": h, "name": n if s == "named" else None,
             "suggest": sugg.get(i, (None,))[0], **({"hidden": True} if s == "ignored" else {}),
             **({"manual": True} if m else {})}
            for i, x, y, w, h, px, n, s, _, m in rows]


def snapshot(face_ids) -> list[dict]:
    """How these faces are now, for undoing a change."""
    out = []
    with _db_lock:
        con = db()
        for fid in face_ids:
            row = con.execute("SELECT name, state, x, y, w, h, manual FROM faces WHERE id=?", (int(fid),)).fetchone()
            if row:
                rej = [n for (n,) in con.execute("SELECT name FROM rejected WHERE face=?", (int(fid),))]
                out.append({"id": int(fid), "name": row[0], "state": row[1], "box": list(row[2:6]),
                            "manual": row[6], "rejected": rej})
    return out


def restore(snap: list) -> dict[str, tuple[list, list]]:
    """Put faces back as SNAPSHOT recorded them and rewrite their pictures."""
    con = db()
    paths: dict[str, list] = {}
    with _db_lock:
        for f in snap:
            fid = int(f["id"])
            row = con.execute("SELECT path FROM faces WHERE id=?", (fid,)).fetchone()
            if not row:
                continue
            if row[0] not in paths:
                paths[row[0]] = [n for (n,) in con.execute(
                    "SELECT name FROM faces WHERE path=? AND state='named' ORDER BY x", (row[0],))]
            con.execute("DELETE FROM rejected WHERE face=?", (fid,))
            if f.get("delete"):  # a box that was added: take it away
                con.execute("DELETE FROM faces WHERE id=?", (fid,))
                continue
            state, name = f["state"], f["name"]
            if state not in ("new", "named", "ignored"):
                continue
            x, y, w, h = (float(v) for v in f["box"])
            con.execute("UPDATE faces SET name=?, state=?, x=?, y=?, w=?, h=?, manual=? WHERE id=?",
                        (str(name) if state == "named" and name else None, state, x, y, w, h,
                         int(bool(f.get("manual"))), fid))
            con.executemany("INSERT OR IGNORE INTO rejected VALUES (?,?)", [(fid, str(n)) for n in f["rejected"]])
        con.commit()
    return {path: (old, write_names(Path(path))) for path, old in paths.items()}


def _clip_box(box) -> tuple[float, float, float, float]:
    x, y, w, h = (float(v) for v in box)
    x, y = min(max(x, 0.0), 0.99), min(max(y, 0.0), 0.99)
    return x, y, max(min(w, 1 - x), 0.005), max(min(h, 1 - y), 0.005)


def embed_box(p: Path, box) -> tuple[bytes | None, float]:
    """(face print, size in work pixels) for a box drawn by hand: look for a
    face in and around it, more leniently than when scanning. No print if
    none is found; the box can still be named."""
    import cv2
    import numpy as np
    x, y, w, h = box
    with Image.open(p) as im:
        im.draft("RGB", (WORK, WORK))
        im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((WORK, WORK))
    W, H = im.size
    px = min(w * W, h * H)
    m = 0.5  # room around the box, so that the whole face is in view
    c = (int(max((x - w * m) * W, 0)), int(max((y - h * m) * H, 0)),
         int(min((x + w * (1 + m)) * W, W)), int(min((y + h * (1 + m)) * H, H)))
    if c[2] - c[0] < 8 or c[3] - c[1] < 8:
        return None, px
    crop = im.crop(c)
    k = 320 / max(crop.size)  # small faces are found better a bit enlarged
    if k > 1:
        crop = crop.resize((round(crop.width * k), round(crop.height * k)), Image.LANCZOS)
    else:
        k = 1
    a = cv2.cvtColor(np.asarray(crop), cv2.COLOR_RGB2BGR)
    want = {"x": (x * W - c[0]) * k, "y": (y * H - c[1]) * k, "w": w * W * k, "h": h * H * k}
    box_of = lambda r: {"x": float(r[0]), "y": float(r[1]), "w": float(r[2]), "h": float(r[3])}
    with _model_lock:
        det, rec = _models_ready()
        det.setInputSize((a.shape[1], a.shape[0]))
        det.setScoreThreshold(0.3)
        try:
            _, found = det.detect(a)
        finally:
            det.setScoreThreshold(MIN_SCORE)
        best = max(([] if found is None else found), key=lambda r: _iou(box_of(r), want), default=None)
        if best is None or _iou(box_of(best), want) < 0.2:
            return None, px
        emb = rec.feature(rec.alignCrop(a, best)).astype("float32").ravel()
    emb /= np.linalg.norm(emb) or 1
    return emb.tobytes(), px


def add_face(p: Path, box) -> int:
    """A face box drawn by hand; returns its id."""
    p = p.resolve()
    scan(p)
    box = _clip_box(box)
    emb, px = embed_box(p, box)
    with _db_lock:
        cur = db().execute("INSERT INTO faces(path, x, y, w, h, px, score, emb, state, manual) "
                           "VALUES (?,?,?,?,?,?,NULL,?,'new',1)", (str(p), *box, px, emb))
        db().commit()
        return cur.lastrowid


def set_box(fid: int, box) -> dict[str, tuple[list, list]]:
    """Move or resize a face box; a named face is rewritten in its file."""
    box = _clip_box(box)
    with _db_lock:
        row = db().execute("SELECT path, state, emb IS NULL FROM faces WHERE id=?", (int(fid),)).fetchone()
    if not row:
        return {}
    emb, px = embed_box(Path(row[0]), box) if row[2] else (None, 0)  # no print yet: try again
    with _db_lock:
        old = [n for (n,) in db().execute(
            "SELECT name FROM faces WHERE path=? AND state='named' ORDER BY x", (row[0],))]
        db().execute("UPDATE faces SET x=?, y=?, w=?, h=?, manual=1 WHERE id=?", (*box, int(fid)))
        if emb:
            db().execute("UPDATE faces SET emb=?, px=? WHERE id=?", (emb, px, int(fid)))
        db().commit()
    return {row[0]: (old, write_names(Path(row[0])))} if row[1] == "named" else {}


def set_names(changes: dict[int, str | None]) -> dict[str, tuple[list, list]]:
    """Apply {face id: name, '' or None = no name, '-' = not a face} and
    write the changed pictures. Returns {path: (old persons, new persons)}."""
    con = db()
    paths: dict[str, list] = {}
    with _db_lock:
        for fid, name in changes.items():
            row = con.execute("SELECT path, name, state FROM faces WHERE id=?", (int(fid),)).fetchone()
            if not row:
                continue
            if row[0] not in paths:
                paths[row[0]] = [n for (n,) in con.execute(
                    "SELECT name FROM faces WHERE path=? AND state='named' ORDER BY x", (row[0],))]
            name = " ".join((name or "").split())
            if name == "-":
                con.execute("UPDATE faces SET name=NULL, state='ignored' WHERE id=?", (int(fid),))
            elif name:
                con.execute("UPDATE faces SET name=?, state='named' WHERE id=?", (name, int(fid)))
            else:
                if row[2] == "named" and row[1]:  # don't suggest the removed name again
                    con.execute("INSERT OR IGNORE INTO rejected VALUES (?,?)", (int(fid), row[1]))
                con.execute("UPDATE faces SET name=NULL, state='new' WHERE id=?", (int(fid),))
            # a box read from the file but not recognisable: hide it rather than keep an empty box
            con.execute("UPDATE faces SET state='ignored' WHERE id=? AND emb IS NULL AND state='new' AND manual=0",
                        (int(fid),))
        con.commit()
    out = {}
    for path, old in paths.items():
        out[path] = (old, write_names(Path(path)))
    return out


def reject(face_ids: list[int], name: str) -> None:
    """These faces are not NAME: don't suggest it for them again."""
    with _db_lock:
        db().executemany("INSERT OR IGNORE INTO rejected VALUES (?,?)", [(int(i), name) for i in face_ids])
        db().commit()


def rename(old: str, new: str) -> dict[str, tuple[list, list]]:
    with _db_lock:
        ids = [i for (i,) in db().execute("SELECT id FROM faces WHERE name=? AND state='named'", (old,))]
    return set_names({i: new for i in ids})


def _matrix(where: str, args=()):
    import numpy as np
    with _db_lock:
        rows = db().execute(f"SELECT id, name, emb FROM faces WHERE emb IS NOT NULL AND px>=? AND {where}",
                            (MIN_PX, *args)).fetchall()
    if not rows:
        return [], [], np.zeros((0, 128), "float32")
    return ([r[0] for r in rows], [r[1] for r in rows],
            np.stack([np.frombuffer(r[2], "float32") for r in rows]))


def suggestions(face_ids: list[int] | None = None) -> dict[int, tuple[str, float]]:
    """{face id: (name, similarity)} for unnamed faces that look like a named person."""
    import numpy as np
    nids, names, N = _matrix("state='named'")
    if not nids:
        return {}
    if face_ids is None:
        uids, _, U = _matrix("state='new'")
    else:
        if not face_ids:
            return {}
        q = ",".join("?" * len(face_ids))
        uids, _, U = _matrix(f"state='new' AND id IN ({q})", face_ids)
    if not uids:
        return {}
    with _db_lock:
        rej = set(db().execute("SELECT face, name FROM rejected").fetchall())
    people = sorted(set(names))
    col = {n: [i for i, m in enumerate(names) if m == n] for n in people}
    S = U @ N.T
    best = np.stack([S[:, col[n]].max(axis=1) for n in people], axis=1)  # faces × people
    out = {}
    for r, fid in enumerate(uids):
        for k in np.argsort(-best[r]):
            if best[r, k] < SUGGEST:
                break
            if (fid, people[k]) not in rej:
                out[fid] = (people[k], float(best[r, k]))
                break
    return out


def groups(face_ids_inside, limit: int = 60) -> list[list[int]]:
    """Unnamed faces without a suggestion, in groups that look alike
    (biggest first; groups of one left out)."""
    import numpy as np
    uids, _, U = _matrix("state='new'")
    keep = [i for i, f in enumerate(uids) if f in face_ids_inside]
    sugg = suggestions([uids[i] for i in keep])
    keep = [i for i in keep if uids[i] not in sugg]
    C = np.zeros((len(keep), U.shape[1]), "float32")  # group centres
    sums, members = [], []
    for i in keep:
        v = U[i]
        if members:
            sims = C[:len(members)] @ v
            k = int(sims.argmax())
            if sims[k] >= GROUP:
                members[k].append(i)
                sums[k] += v
                C[k] = sums[k] / (np.linalg.norm(sums[k]) or 1)
                continue
        C[len(members)] = v
        sums.append(v.copy())
        members.append([i])
    gs = sorted(((k, m) for k, m in enumerate(members) if len(m) > 1), key=lambda km: len(km[1]),
                reverse=True)[:limit]
    return [[uids[i] for i in sorted(m, key=lambda i: -float(C[k] @ U[i]))[:GROUP_SHOW]] for k, m in gs]


def people(inside: str) -> list[dict]:
    """[{name, n (pictures), face (an id to show)}] for pictures under the folder `inside`."""
    with _db_lock:
        rows = db().execute(
            "SELECT name, COUNT(DISTINCT path), MAX(CASE WHEN emb IS NOT NULL THEN px END), "
            "(SELECT f2.id FROM faces f2 WHERE f2.name=f.name AND f2.state='named' "
            " ORDER BY f2.px DESC LIMIT 1) "
            "FROM faces f WHERE state='named' AND path LIKE ? ESCAPE '\\' GROUP BY name",
            (_like_prefix(inside),)).fetchall()
    return sorted(({"name": n, "n": c, "face": fid} for n, c, _, fid in rows),
                  key=lambda r: r["name"].lower())


def _like_prefix(d: str) -> str:
    return d.rstrip("/").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def pictures_of(name: str, inside: str) -> list[str]:
    with _db_lock:
        return [p for (p,) in db().execute(
            "SELECT DISTINCT path FROM faces WHERE name=? AND state='named' AND path LIKE ? ESCAPE '\\'",
            (name, _like_prefix(inside)))]


def face_ids_under(inside: str, state: str = "new") -> set[int]:
    with _db_lock:
        return {i for (i,) in db().execute("SELECT id FROM faces WHERE state=? AND path LIKE ? ESCAPE '\\'",
                                           (state, _like_prefix(inside)))}


def all_names() -> list[str]:
    with _db_lock:
        return sorted((n for (n,) in db().execute("SELECT DISTINCT name FROM faces WHERE state='named'")),
                      key=str.lower)


def face_rows(ids: list[int]) -> list[tuple]:
    """[(id, path, x, y, w, h, name, state)] of the given faces."""
    if not ids:
        return []
    with _db_lock:
        return db().execute(f"SELECT id, path, x, y, w, h, name, state FROM faces WHERE id IN "
                            f"({','.join('?' * len(ids))})", [int(i) for i in ids]).fetchall()


def face_box(fid: int):
    """(path, x, y, w, h) of a face, or None."""
    with _db_lock:
        return db().execute("SELECT path, x, y, w, h FROM faces WHERE id=?", (int(fid),)).fetchone()


def counts(inside: str) -> dict:
    pre = _like_prefix(inside)
    with _db_lock:
        c = db()
        return {"scanned": c.execute("SELECT COUNT(*) FROM pictures WHERE path LIKE ? ESCAPE '\\'", (pre,)).fetchone()[0],
                "faces": c.execute("SELECT COUNT(*) FROM faces WHERE state!='ignored' AND path LIKE ? ESCAPE '\\'", (pre,)).fetchone()[0],
                "named": c.execute("SELECT COUNT(*) FROM faces WHERE state='named' AND path LIKE ? ESCAPE '\\'", (pre,)).fetchone()[0]}


def main():
    ap = argparse.ArgumentParser(description="Find the faces in the pictures, for naming them in the viewer.")
    ap.add_argument("dir", nargs="?", default=str(picture_folder()),
                    help="picture folder (default from ~/.config/kuva/settings.conf)")
    ap.add_argument("--redo", action="store_true", help="look at all pictures again, not only new and changed ones")
    a = ap.parse_args()
    err = missing()
    if err:
        sys.exit(err)
    d = Path(a.dir).expanduser().resolve()
    if not d.is_dir():
        sys.exit(f"Not a folder: {d}")
    pics = pictures_under(d)
    print(f"{len(pics)} pictures in {d}", flush=True)

    def progress(done, total):
        if done % 25 == 0 or done == total:
            print(f"\r{done}/{total}", end="", flush=True)
    n = scan_all(pics, a.redo, progress)
    print(("\n" if n else "") + f"Looked at {n} pictures.", flush=True)
    c = counts(str(d))
    print(f"{c['faces']} faces, {c['named']} named. Name them in the viewer: kuva-viewer --edit, 👤 People.")


if __name__ == "__main__":
    main()
