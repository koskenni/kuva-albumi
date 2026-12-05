#!/usr/bin/env python3
"""Build a self-contained web gallery of a picture folder, with descriptions.

Usage:  python3 gallery.py [SOURCE_DIR] [OUTPUT_DIR] [--title TITLE]

OUTPUT_DIR gets one page per folder (OUTPUT_DIR/<folder>/index.html), web
sized copies of the pictures (≤2000 px, sRGB, no metadata such as GPS) and
thumbnails, plus a search page haku.html. All links are relative, so the
folder can be copied as such to a web server. Re-running only redoes
pictures that changed and removes pages/pictures of deleted ones.

Folder names, descriptions and cover pictures come from each folder's
kansio.txt (see folder_info). Picture descriptions are looked up from the
.comments sidecar, XMP dc:description, EXIF ImageDescription and EXIF
UserComment (see describe); the place from XMP/IPTC location or the
.comments sidecar (see place_of). This module is also the metadata library used by
viewer.py and the other scripts.
"""
from __future__ import annotations

import html
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

XMP_DESC_ATTR = re.compile(r'dc:description="([^"]*)"')
XMP_DESC_ELEM = re.compile(r"<dc:description>.*?<rdf:li[^>]*>(.*?)</rdf:li>", re.S)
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
    if m and clean(m.group(1)):
        return clean(m.group(1))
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


FOLDER_FILE = "kansio.txt"
# kansio.txt: line 1 = the folder's name to show, further lines = description,
# and an optional line "Kansikuva: <picture file>" choosing the cover picture.
COVER_PREFIX = "kansikuva:"


def folder_info(d: Path) -> tuple[str, str, str]:
    """(display name, description, cover file name) from kansio.txt; '' for missing parts."""
    try:
        text = (d / FOLDER_FILE).read_text("utf-8", errors="replace").replace("\r", "")
    except OSError:
        return "", "", ""
    lines, cover = [], ""
    for l in text.rstrip().split("\n"):
        if l.strip().lower().startswith(COVER_PREFIX):
            cover = l.strip()[len(COVER_PREFIX):].strip()
        else:
            lines.append(l)
    if not lines:
        return "", "", cover
    return lines[0].strip(), "\n".join(lines[1:]).strip(), cover


def write_folder_info(d: Path, title: str, about: str, cover: str) -> None:
    """Write kansio.txt; remove it when everything is empty."""
    f = d / FOLDER_FILE
    if title or about or cover:
        f.write_text(title + "\n" + (about + "\n" if about else "")
                     + (f"Kansikuva: {cover}\n" if cover else ""), "utf-8")
    elif f.exists():
        f.unlink()


def chosen_cover(d: Path) -> Path | None:
    """The cover picture named in d/kansio.txt, if it exists inside d."""
    name = folder_info(d)[2]
    if not name:
        return None
    p = (d / name).resolve()
    return p if p.is_file() and d.resolve() in p.parents else None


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


def render(job) -> tuple:
    """Read one picture's description, date and place; (re)make its web copies if
    they are missing or older than the picture. The copies carry no
    metadata at all (no GPS position etc.)."""
    src, big, small = job
    try:
        with Image.open(src) as im:
            desc, taken = describe(src, im)
            place = place_of(src, im)
            mtime = src.stat().st_mtime
            if not (big.exists() and small.exists() and big.stat().st_mtime >= mtime
                    and small.stat().st_mtime >= mtime):
                im.draft("RGB", (WEB, WEB))
                pic = _to_srgb(ImageOps.exif_transpose(im))
                pic.thumbnail((WEB, WEB), Image.LANCZOS)
                big.parent.mkdir(parents=True, exist_ok=True)
                small.parent.mkdir(parents=True, exist_ok=True)
                pic.save(big, "JPEG", quality=85, optimize=True, progressive=True)
                pic.thumbnail((THUMB, THUMB), Image.LANCZOS)
                pic.save(small, "JPEG", quality=80, optimize=True)
        return desc, taken, place, ""
    except Exception as e:
        return "", "", "", f"{src}: {e}"


def _url(*parts: str) -> str:
    return "/".join(urllib.parse.quote(p) for p in parts if p)


PAGE = r"""<!doctype html>
<html lang="fi"><head><meta charset="utf-8">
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
#lb{position:fixed;inset:0;background:#000e;display:none;flex-direction:column;z-index:10}
#lb.on{display:flex}
#lb:fullscreen{background:#000}
#lb img{flex:1;min-height:0;object-fit:contain;width:100%;padding:16px 56px 0}
@media (max-width:520px){#lb img{padding:8px 0 0}}
#lb .cap{color:#eee;padding:12px 20px 16px;font-size:18px}
#lb .row{display:grid;grid-template-columns:minmax(6em,1fr) minmax(0,4fr) minmax(6em,1fr);gap:16px;align-items:center}
#lb .dt,#lb .fn{color:#aaa;font-size:13px;overflow-wrap:anywhere}
#lb .fn{text-align:right}
#lb .pl{display:block;margin-top:2px}
#lb .mid{text-align:center;white-space:pre-line;min-width:0}
@media (max-width:700px){#lb .row{grid-template-columns:1fr 1fr}#lb .mid{grid-column:1/-1;order:-1}#lb .cap{font-size:16px}}
#lb button{position:absolute;top:50%;transform:translateY(-50%);background:none;border:0;color:#fff;font-size:44px;cursor:pointer;padding:10px;text-shadow:0 0 6px #000}
#lb .prev{left:4px}#lb .next{right:4px}
#lb .close{top:28px;right:8px;font-size:32px}
#lb .fs{top:28px;right:56px;font-size:26px;opacity:.7}
#lb .fs:hover{opacity:1}
</style></head><body>
<header><nav id="crumbs"></nav>
<input id="q" type="search" placeholder="Hae kuvateksteistä…">
<label><input id="only" type="checkbox"> vain kuvatekstilliset</label>
<a class="all" id="alllink" href="#">Hae kaikista kansioista →</a></header>
<div id="intro"></div><div id="msg"></div><main id="grid"></main>
<div id="lb"><img alt=""><div class="cap"></div>
<button class="prev" aria-label="Edellinen">‹</button><button class="next" aria-label="Seuraava">›</button>
<button class="fs" aria-label="Koko näyttö" title="Koko näyttö (F)">⛶</button>
<button class="close" aria-label="Sulje">✕</button></div>
<script>
const D=__DATA__;
const $=s=>document.querySelector(s), grid=$('#grid'), lb=$('#lb'), cap=lb.querySelector('.cap');
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const when=p=>(p.taken||'').slice(0,19);
// the place, unless the description already says it
const plc=p=>p.place&&!(p.desc||'').toLowerCase().includes(p.place.toLowerCase())?'📍 '+p.place:'';
let shown=[], cur=0;

$('#crumbs').innerHTML=D.crumbs.map((c,i)=>i<D.crumbs.length-1
  ?`<a href="${esc(c.href)}">${esc(c.label)}</a>`:`<span>${esc(c.label)}</span>`).join(' / ');
document.title=D.crumbs.at(-1).label;
$('#alllink').href=D.search;
if(D.isSearch){$('#alllink').hidden=true; $('#only').parentNode.hidden=true;}
$('#intro').innerHTML=(D.title?`<h1>${esc(D.title)}</h1>`:'')+(D.about?`<p>${esc(D.about)}</p>`:'');

function dirInfo(x){const a=[];
  if(x.pics) a.push(`${x.pics} ${x.pics==1?'kuva':'kuvaa'}`);
  if(x.subs) a.push(`${x.subs} ${x.subs==1?'kansio':'kansiota'}`);
  return a.join(' · ');}
function render(){
  const q=$('#q').value.trim().toLowerCase(), only=$('#only').checked;
  if(D.isSearch && !q){grid.innerHTML=''; shown=[];
    $('#msg').textContent=`Kirjoita hakusana. Haku käy läpi ${D.images.length} kuvan tekstit ja paikat.`; return;}
  shown=D.images.filter(p=>(!q||[p.desc,p.place,p.name,p.folder].join(' ').toLowerCase().includes(q))&&(!only||p.desc));
  const dirs=q?D.dirs.filter(x=>(x.name+' '+x.title).toLowerCase().includes(q)):D.dirs;
  grid.innerHTML=dirs.map(x=>`<a class="card dir" href="${esc(x.href)}"><img loading="lazy" src="${esc(x.cover)}" alt="">
      <div class="cap"><div class="d">${esc(x.title||'📁 '+x.name)}</div><div class="m">${x.title?'📁 '+esc(x.name)+' · ':''}${dirInfo(x)}</div></div></a>`).join('')
   +shown.map((p,i)=>`<div class="card" data-i="${i}"><img loading="lazy" src="${esc(p.t)}" alt="${esc(p.desc)}">
      <div class="cap"><div class="d">${esc(p.desc)}</div><div class="m">${[when(p),plc(p),p.folder?'📁 '+p.folder:(plc(p)?'':p.name)].filter(Boolean).map(esc).join(' · ')}</div></div></div>`).join('');
  const n=D.images.length, d=D.images.filter(x=>x.desc).length;
  $('#msg').textContent=D.isSearch?`${shown.length} osumaa`:(q?`${shown.length} kuvaa löytyi`:(n?`${n} kuvaa, ${d} kuvatekstillä`:''));
}
function show(i){cur=(i+shown.length)%shown.length; const p=shown[cur];
  lb.querySelector('img').src=p.k;
  cap.innerHTML=`<div class="row"><span class="dt">${esc(when(p))}${plc(p)?`<span class="pl">${esc(plc(p))}</span>`:''}</span><div class="mid">${esc(p.desc)}</div>`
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


def build(src: Path, out: Path, site_title: str = "") -> None:
    # Hidden files such as .htaccess (password protection) may be there already.
    if (out.exists() and any(not p.name.startswith(".") for p in out.iterdir())
            and not (out / MARKER).exists()):
        sys.exit(f"{out} ei ole tyhjä eikä aiemmin tehty galleria; valitse toinen kansio.")
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text("Tämän kansion tekee gallery.py; sen tiedostot voidaan korvata.\n")
    if not (out / "robots.txt").exists():
        (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n")

    tree = scan(src)
    if not tree:
        sys.exit(f"Ei kuvia: {src}")
    jobs, where = [], {}
    for d, (_, pics) in tree.items():
        o = out / d.relative_to(src)
        for p in pics:
            jobs.append((p, o / BIG / web_name(p), o / SMALL / web_name(p)))
            where[p] = len(jobs) - 1
    print(f"{len(jobs)} kuvaa, {len(tree)} kansiota: {src}", flush=True)
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(render, jobs, chunksize=4))
    for *_, err in results:
        if err:
            print("  virhe:", err)

    root_title = site_title or folder_info(src)[0] or "Kuva-albumit"

    def label(d: Path) -> str:
        return folder_info(d)[0] or (root_title if d == src else d.name)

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
            desc, taken, place, _ = results[where[p]]
            imgs.append({"name": p.name, "desc": desc, "taken": taken, "place": place,
                         "t": _url(SMALL, web_name(p)), "k": _url(BIG, web_name(p))})
            produced.update((out / rel / BIG / web_name(p), out / rel / SMALL / web_name(p)))
            if desc or place:
                everything.append({"name": p.name, "desc": desc, "taken": taken, "place": place,
                                   "folder": " / ".join(label(src / Path(*rel.parts[:i + 1]))
                                                        for i in range(depth)) or root_title,
                                   "t": _url(*rel.parts, SMALL, web_name(p)),
                                   "k": _url(*rel.parts, BIG, web_name(p))})
        imgs.sort(key=lambda r: (not r["taken"], r["taken"], natkey(r["name"])))
        title, about, _ = folder_info(d)
        data = {"crumbs": crumbs, "title": title if d != src else "", "about": about,
                "dirs": dirs, "images": imgs, "search": up + "haku.html"}
        f = out / rel / "index.html"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(page(label(d), data), "utf-8")
        produced.add(f)

    everything.sort(key=lambda r: (not r["taken"], r["taken"]))
    (out / "haku.html").write_text(page("Haku", {
        "crumbs": [{"label": root_title, "href": "index.html"}, {"label": "Haku", "href": ""}],
        "title": "", "about": "", "dirs": [], "images": everything, "search": "", "isSearch": True}), "utf-8")
    produced.add(out / "haku.html")

    # Remove pages and pictures of folders/pictures that no longer exist.
    removed = 0
    for f in sorted(out.rglob("*"), reverse=True):
        if f.is_file() and f not in produced and (f.name == "index.html" or f.parent.name in (BIG, SMALL)):
            f.unlink()
            removed += 1
        elif f.is_dir() and not any(f.iterdir()):
            f.rmdir()
    n = sum(1 for r in results if r[0])
    print(f"{n}/{len(jobs)} kuvalla on kuvateksti." + (f" Poistettiin {removed} vanhentunutta tiedostoa." if removed else "")
          + f"\nValmis: {out / 'index.html'}")


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Tee kuvakansiosta verkkoon siirrettävä kuvagalleria.")
    ap.add_argument("src", nargs="?", default="~/Pictures/export", help="kuvakansio (oletus ~/Pictures/export)")
    ap.add_argument("out", nargs="?", default=str(Path(__file__).parent / "gallery"),
                    help="tulos (oletus ~/ai/kuva/gallery); kopioi tämä kansio verkkopalvelimelle")
    ap.add_argument("--title", default="", help="etusivun otsikko (oletus: kansio.txt tai 'Kuva-albumit')")
    a = ap.parse_args()
    build(Path(a.src).expanduser().resolve(), Path(a.out).expanduser().resolve(), a.title)


if __name__ == "__main__":
    main()
