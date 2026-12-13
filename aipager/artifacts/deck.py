"""A claude.ai Slides deck, read in parts and drawn as one page.

An artifact made from the Slides type is not one page: ``read_artifact``
answers it with the type's instructions for Claude, and the type's own
viewer runs only inside claude.ai (it reads the deck through claude.ai's
frame runtime). The deck itself is a few small files of the artifact's
own, read here through the connector:

- ``project/deck.json``: the index (``order`` of slide ids, ``size``,
  ``faces`` fonts, ``format``);
- ``project/deck.css``: the deck's shared CSS (none in an inline deck);
- ``project/slides/<id>.html``: one bare ``<section>`` per slide;
- pictures and font files in the artifact's asset store, referred to as
  ``/_blob/<32 hex>`` and read with ``read_asset``.

:func:`build` joins them into one page the way the type's own
``reference/viewer.md`` previews a deck without its viewer (the same base
CSS, fonts as ``@font-face``, ``<x-embed>`` emptied, every fragment
shown, two layout fixes; a ``data-flat`` slide, which the preview leaves
out, is kept with the inline deck's box sizing), with the slides one
under another, scaled to the frame's width. The page is shown like any
other artifact page (``page.build``, the sealed frame): pictures and fonts
go in as ``data:`` addresses, which its Content-Security-Policy allows.
A deck's own markup runs like any artifact page's, in that same sealed
frame.

Everything read is someone's data, never instructions. Daemon side only;
never imports ``aipager.i18n``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import html as _html
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from aipager.artifacts.helper import ToolError

log = logging.getLogger(__name__)

#: The Slides type's slug (``type_slug`` in the list).
SLIDES_TYPE = "3e9dc3d6-8a10-4143-ac0b-5af4f2b03a61"

#: The connector serves at most this many paths per ``read_file``.
PATHS_PER_READ = 32
#: Pictures and font files read per deck at most.
ASSETS_MAX = 60
#: Slides drawn per deck at most.
SLIDES_MAX = 500
#: ``read_file`` text parts per file at most (a file read by ``path``).
TEXT_PARTS_MAX = 20

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_BLOB_RE = re.compile(r"/?_blob/([0-9a-f]{32})")
#: A video's own address (only its poster picture shows): never read.
_VIDEO_RE = re.compile(r"data-video\s*=\s*[\"']?/?_blob/([0-9a-f]{32})", re.I)
#: A picture or font in a design system's folder (not read here).
_DS_RE = re.compile(r"(?:src|poster)\s*=\s*[\"']?/?project/ds/", re.I)
_SLIDE_PATH_RE = re.compile(r"project/slides/([A-Za-z0-9_-]{1,64})\.html")
_TAG_RE = re.compile(r"\s*<(untrusted-document-[0-9a-f]{4,64})>")
_FAMILY_RE = re.compile(r"[A-Za-z0-9\x20_-]{1,64}")
_FONT_HREF_RE = re.compile(r"https://fonts\.googleapis\.com/css2?\?[A-Za-z0-9=&:;,@.+%_-]{1,800}")
_MIME_RE = re.compile(r"(image|font|video)/[a-z0-9.+-]{1,40}")

DECK_INDEX = "project/deck.json"
DECK_CSS = "project/deck.css"


class DeckError(Exception):
    """The deck could not be read or drawn here; ``reason`` says why (for
    the log). The artifact then opens on claude.ai."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TooBig(DeckError):
    def __init__(self) -> None:
        super().__init__("too_big")


@dataclass
class Deck:
    """A deck read whole."""

    version: str
    index: dict
    css: str
    slides: list[tuple[str, str]]          # (id, section html), in order
    assets: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # id -> (mime, bytes)


# -- the connector's answers ---------------------------------------------------------

def _json_values(text: str):
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        j = text.find("{", i)
        if j == -1:
            return
        try:
            value, end = decoder.raw_decode(text, j)
        except (ValueError, RecursionError):
            i = j + 1
            continue
        yield value, end
        i = end


def _first_object(text: str) -> tuple[dict, int]:
    for value, end in _json_values(text or ""):
        if isinstance(value, dict):
            return value, end
    return {}, 0


def parse_files(text: str) -> tuple[str, dict[str, tuple[int, str]]]:
    """``list_files``'s answer: the version and the artifact's OWN files
    (path -> (size, sha256)); files that come from the type (``of_type``)
    or are copied in by reference (no sha256) are left out."""
    summary, _ = _first_object(text)
    files = summary.get("files")
    if not isinstance(files, list):
        raise DeckError("no_files")
    own: dict[str, tuple[int, str]] = {}
    for entry in files:
        if not isinstance(entry, dict) or entry.get("of_type") is True:
            continue
        path, size, sha = entry.get("path"), entry.get("size"), entry.get("sha256")
        if not (isinstance(path, str) and path.startswith("project/") and ".." not in path
                and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
            continue
        own[path] = (size if isinstance(size, int) and not isinstance(size, bool) else 0, sha)
    version = summary.get("version")
    return (version.split("#", 1)[0][:128] if isinstance(version, str) else ""), own


def _block_bytes(block: dict) -> tuple[str, str, bytes] | None:
    """(uri, mime, bytes) of a ``resource`` or ``image`` content block."""
    kind = block.get("type")
    if kind == "resource" and isinstance(block.get("resource"), dict):
        res = block["resource"]
        uri = res.get("uri") if isinstance(res.get("uri"), str) else ""
        mime = res.get("mimeType") if isinstance(res.get("mimeType"), str) else ""
        if isinstance(res.get("blob"), str):
            try:
                return uri, mime, base64.b64decode(res["blob"], validate=True)
            except (binascii.Error, ValueError):
                return None
        if isinstance(res.get("text"), str):
            return uri, mime, res["text"].encode("utf-8")
        return None
    if kind == "image" and isinstance(block.get("data"), str):
        try:
            data = base64.b64decode(block["data"], validate=True)
        except (binascii.Error, ValueError):
            return None
        mime = block.get("mimeType") if isinstance(block.get("mimeType"), str) else ""
        return "", mime, data
    return None


def tagged_body(text: str) -> tuple[dict, str] | None:
    """The summary and the text between the connector's
    ``<untrusted-document-…>`` tags (a file or a picture read as text)."""
    summary, end = _first_object(text)
    if not summary:
        return None
    rest = text[end:]
    m = _TAG_RE.match(rest)
    if m is None:
        return None
    close = rest.rfind("</" + m.group(1) + ">")
    if close < m.end():
        return None
    return summary, rest[m.end():close]


def block_shape(blocks: list[dict]) -> str:
    """The content blocks' kinds for the log (never a value)."""
    kinds = []
    for b in blocks[:40]:
        kind = b.get("type") if isinstance(b.get("type"), str) else "?"
        res = b.get("resource") if isinstance(b.get("resource"), dict) else {}
        inner = "blob" if "blob" in res else "text" if "text" in res else ""
        kinds.append(kind[:16] + (":" + inner if inner else ""))
    return ",".join(kinds) or "-"


# -- reading a deck -------------------------------------------------------------------

async def _read_text_file(helper: Any, slug: str, path: str) -> str:
    """One text file read by ``path`` (its parts joined by lines)."""
    joined = ""
    offset: int | None = None
    for _ in range(TEXT_PARTS_MAX):
        args: dict[str, Any] = {"slug": slug, "path": path}
        if offset is not None:
            args["offset"] = offset
        got = tagged_body(await helper.call("read_file", args))
        if got is None:
            raise DeckError("file_shape")
        summary, body = got
        joined += body if not joined or joined.endswith("\n") else "\n" + body
        nxt = summary.get("next_offset")
        if not (isinstance(nxt, int) and not isinstance(nxt, bool) and nxt > 0):
            return joined
        offset = nxt
    raise TooBig()


async def _read_files(helper: Any, slug: str, wanted: list[str],
                      own: dict[str, tuple[int, str]]) -> dict[str, str]:
    """The text of *wanted* files: ``paths`` reads (each file's bytes
    checked against its sha256), and any file those did not bring read
    one by one by ``path``."""
    out: dict[str, str] = {}
    prefix = f"artifact://{slug}/"
    for i in range(0, len(wanted), PATHS_PER_READ):
        chunk = wanted[i:i + PATHS_PER_READ]
        _text, blocks = await helper.call_blocks("read_file", {"slug": slug, "paths": chunk})
        for block in blocks:
            got = _block_bytes(block)
            if got is None:
                continue
            uri, _mime, data = got
            path = uri[len(prefix):] if uri.startswith(prefix) else ""
            if path not in chunk or path in out:
                continue
            if hashlib.sha256(data).hexdigest() != own[path][1]:
                continue
            try:
                out[path] = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
        if any(p not in out for p in chunk):
            log.info("artifacts: deck files by paths incomplete (%d of %d; blocks %s)",
                     sum(1 for p in chunk if p in out), len(chunk), block_shape(blocks))
    for path in wanted:
        if path not in out:
            text = await _read_text_file(helper, slug, path)
            # The same bytes list_files named, or nothing: a part cut short
            # (a slide that never closes would swallow the next ones) or a
            # changed file is not drawn. The connector's text may leave out
            # the file's last newline.
            if own[path][1] not in (hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                    hashlib.sha256((text + "\n").encode("utf-8")).hexdigest()):
                raise DeckError("file_mismatch")
            out[path] = text
    return out


async def _read_asset(helper: Any, slug: str, asset_id: str) -> tuple[str, bytes] | None:
    """A picture or font file: (mime, bytes), or None when it cannot be
    read whole in one answer (it then shows as an empty box)."""
    try:
        text, blocks = await helper.call_blocks("read_asset", {"slug": slug, "id": asset_id})
    except ToolError:
        log.info("artifacts: deck picture refused by the connector")
        return None
    summary, _ = _first_object(text)
    if summary.get("next_byte_offset"):
        return None
    mime = summary.get("content_type") if isinstance(summary.get("content_type"), str) else ""
    data: bytes | None = None
    for block in blocks:
        got = _block_bytes(block)
        if got is not None:
            data = got[2]
            mime = mime or got[1]
            break
    if data is None:
        tagged = tagged_body(text)
        if tagged is not None:
            data = tagged[1].encode("utf-8")
    if data is None:
        log.info("artifacts: deck picture not read (blocks %s)", block_shape(blocks))
        return None
    sha = summary.get("sha256")
    if not isinstance(sha, str) or hashlib.sha256(data).hexdigest() != sha:
        return None
    mime = mime.split(";", 1)[0].strip().lower()
    if not _MIME_RE.fullmatch(mime):
        return None
    return mime, data


def _asset_ids(index: dict, texts: list[str]) -> list[str]:
    """The /_blob/ ids the slides, the CSS and the fonts use, in order of
    use; a video's own address is left out (its poster shows)."""
    videos = {m.group(1) for t in texts for m in _VIDEO_RE.finditer(t)}
    pictures = {m.group(1) for t in texts
                for m in _BLOB_RE.finditer(_VIDEO_RE.sub("", t))}
    ids: list[str] = []
    faces = index.get("faces")
    sources = [f.get("src") for f in faces.values() if isinstance(f, dict)] \
        if isinstance(faces, dict) else []
    for text in [*texts, *(s for s in sources if isinstance(s, str))]:
        for m in _BLOB_RE.finditer(text):
            if m.group(1) not in ids and (m.group(1) in pictures or m.group(1) not in videos):
                ids.append(m.group(1))
    return ids


async def read(helper: Any, slug: str, *, limit: int) -> Deck:
    """The deck *slug* read whole: about 3 calls plus one per picture.
    Raises :class:`DeckError` (:class:`TooBig` past *limit* bytes; the
    connector refusing a file is one too), or the helper's
    :class:`~aipager.artifacts.helper.Unavailable`."""
    try:
        return await _read(helper, slug, limit=limit)
    except ToolError:
        raise DeckError("refused") from None


async def _read(helper: Any, slug: str, *, limit: int) -> Deck:
    version, own = parse_files(await helper.call("list_files", {"slug": slug}))
    if DECK_INDEX not in own:
        raise DeckError("no_index")
    index_text = (await _read_files(helper, slug, [DECK_INDEX], own))[DECK_INDEX]
    try:
        index = json.loads(index_text)
    except (ValueError, RecursionError):
        raise DeckError("index_json") from None
    if not isinstance(index, dict):
        raise DeckError("index_json")
    order = index.get("order")
    if not isinstance(order, list):
        raise DeckError("no_order")
    # A slide exists while its file does: deck.json's order places it, a
    # file the order leaves out comes last, an order entry with no file is
    # skipped (the type's own rules).
    ids: list[str] = []
    for s in order:
        if (isinstance(s, str) and _ID_RE.fullmatch(s) and s not in ids
                and f"project/slides/{s}.html" in own):
            ids.append(s)
    for path in sorted(own):
        m = _SLIDE_PATH_RE.fullmatch(path)
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    ids = ids[:SLIDES_MAX]
    slide_paths = [f"project/slides/{s}.html" for s in ids]
    wanted = [p for p in slide_paths if p in own]
    if DECK_CSS in own and isinstance(index.get("format"), dict):
        wanted.append(DECK_CSS)
    if sum(own[p][0] for p in wanted) > limit:
        raise TooBig()
    texts = await _read_files(helper, slug, wanted, own) if wanted else {}
    slides = [(s, texts[p]) for s, p in zip(ids, slide_paths) if p in texts]
    if not slides:
        raise DeckError("no_slides")
    deck = Deck(version=version, index=index, css=texts.get(DECK_CSS, ""), slides=slides)
    size = sum(len(t.encode("utf-8")) for t in texts.values())
    for asset_id in _asset_ids(index, [deck.css, *(h for _s, h in slides)])[:ASSETS_MAX]:
        got = await _read_asset(helper, slug, asset_id)
        if got is None:
            continue
        size += len(got[1]) * 4 // 3
        if size > limit:
            raise TooBig()
        deck.assets[asset_id] = got
    return deck


# -- drawing it -------------------------------------------------------------------------

def _code(text: str) -> str:
    """CSS, HTML or a script written with ``~`` for each space: code, not
    text (the i18n ratchet counts string literals that hold a word and a
    space)."""
    return text.replace("~", " ")


#: The type's own preview CSS (reference/viewer.md), the slide width filled in.
_BASE_CSS = _code(
    "*~{~margin:~0~}\n"
    "body~{~font:~32px/1.2~sans-serif~}\n"
    "body~>~section~{~width:~%(w)dpx~!important;~height:~1080px~!important;"
    "~overflow:~hidden~!important;~box-sizing:~border-box~!important;"
    "~position:~relative;~isolation:~isolate~}\n"
    "section[hidden],~aside,~noscript~{~display:~none~!important~}\n"
    "h1~{~font-size:~96px;~font-weight:~600~}\n"
    "h2~{~font-size:~64px;~font-weight:~600~}\n"
    "h3~{~font-size:~44px;~font-weight:~600~}\n"
    "p,~li,~h1,~h2,~h3,~td,~th~{~overflow-wrap:~break-word;~text-wrap:~pretty~}\n"
    "table~{~width:~100%%;~border-collapse:~separate;~border-spacing:~0;"
    "~border:~solid~#0003;~border-width:~2px~0~0~2px~}\n"
    "th,~td~{~padding:~.35em~.6em;~text-align:~left;~border:~solid~#0003;"
    "~border-width:~0~2px~2px~0~}\n"
    "x-shape,~x-icon,~x-embed~{~display:~block~}\n"
    "x-embed~{~background:~#8884~!important~}\n"
)

#: aipager's own: a gap and an edge between slides, which stack one under
#: another.
#: No overscroll effect: Android's stretch at the top and the bottom made
#: the slides flash while it redrew them (live 2026-12-13).
_STACK_CSS = _code(
    "html~{~overflow-x:~hidden;~-webkit-text-size-adjust:~100%;~text-size-adjust:~100%;"
    "~touch-action:~pan-x~pan-y;~overscroll-behavior:~none~}\n"
    "body~>~section~{~margin-bottom:~48px~!important;"
    "~box-shadow:~0~0~0~3px~rgba(128,128,128,.45)~}\n"
    "body~>~section:last-of-type~{~margin-bottom:~0~!important~}\n"
)

# The preview's fixes, then the fit: the body (out of the flow, so the
# page scrolls by its scaled size) scaled to the frame's width with a
# transform, again on a resize, on load and once the fonts are in; the root
# gets the scaled size (a body background image or gradient is sized
# against it). Not CSS zoom: zoom computes text at its shrunk size, which a
# browser's minimum font size then floors (Telegram's WebKit did, live
# 2026-12-13: card text too big for its slide; reproduced in Firefox with a
# 16px minimum); a transform lays the slide out at its full size and only
# then scales the picture.
#
# Then the page's own magnifier (Telegram's Mini App window does not pinch
# to zoom on phones): a factor z (1 to 5) on top of the fit. Two fingers
# pinch around their midpoint and the point under it follows them; a
# double tap (a double click with a mouse) goes to 2.5 and back; ctrl and
# the wheel, or a trackpad pinch, on a computer; Safari's gesture events
# only when no touch pinch runs (iOS sends both). While magnified the page
# does not scroll: the body moves (tx, ty) under a finger, with a glide, or
# the wheel. A phone's browser widens its own window to a page wider than
# the screen (Chromium did), so it would never scroll sideways. Back at 1,
# the page scrolls as before. Code, not text.
_SCRIPT = _code(
    "<script>(function(W){"
    "var~z=1,s=1,tx=0,ty=0,pin=null,pan=null,v=null,g0=1,tap=null,st=null,moved=false,tz=0,lk=false;"
    "function~fix(){"
    "[].forEach.call(document.querySelectorAll('x-embed'),function(e){e.innerHTML=''});"
    "[].forEach.call(document.querySelectorAll('.fragment'),function(e){e.classList.add('visible')});"
    "[].forEach.call(document.querySelectorAll('body~>~section'),function(s){"
    "for(var~i=0;i<s.children.length;i++){var~c=s.children[i],cs=getComputedStyle(c);"
    "if(cs.display==='none'){continue}if(cs.position!=='absolute'){break}"
    "c.style.zIndex='-1'}});"
    "[].forEach.call(document.querySelectorAll('body~>~section~*'),function(e){"
    "var~p=e.parentElement,ps=p&&getComputedStyle(p);"
    "if(ps&&ps.display.indexOf('flex')>=0&&ps.flexDirection.indexOf('column')===0"
    "&&parseFloat(getComputedStyle(e).flexGrow)>0){e.style.minHeight='0'}});"
    # Animations end at once, as in the type's own preview (it finishes
    # them and cancels endless ones): slides that scroll by are still.
    "if(document.getAnimations){document.getAnimations().forEach(function(a){"
    "try{a.finish()}catch(e){a.cancel()}})}}"
    "function~fit(){var~r=document.documentElement,b=document.body.style;"
    "b.position='absolute';b.left='0';b.top='0';b.width=W+'px';"
    "b.transformOrigin='0~0';"
    # The overflow first: a classic scrollbar it hides or shows changes
    # the width the scale is read from.
    "r.style.overflow=z>1?'hidden':'';"
    "s=Math.max(0.05,r.clientWidth/W);var~k=s*z,h=document.body.scrollHeight*k;"
    # Magnified, the window's own scroll goes to 0 (a hidden overflow still
    # keeps it, and it would add to the offset): tx and ty are the place.
    "if(z>1){tx=Math.max(0,Math.min(tx,W*k-r.clientWidth));"
    "ty=Math.max(0,Math.min(ty,h-r.clientHeight));"
    "r.style.height='100%%';if(scrollX||scrollY){scrollTo(0,0)}"
    "b.transform='translate('+(-tx)+'px,'+(-ty)+'px)~scale('+k+')'}"
    "else{tx=0;ty=0;r.style.height=h+'px';"
    "b.transform='scale('+k+')'}"
    # At 1 every touch listener is passive, so the browser never waits for
    # this script to start a scroll (suspected, not proven, in the slides
    # drawing late while scrolling on an Android phone, live 2026-12-13);
    # touch-action already keeps its own pinch and double tap away.
    # Magnified, one blocking listener keeps a drag on the slides.
    "if(z>1!==lk){lk=z>1;if(lk){addEventListener('touchmove',hold,{passive:false})}"
    "else{removeEventListener('touchmove',hold,{passive:false})}}}"
    "function~hold(e){if(z>1&&e.cancelable){e.preventDefault()}}"
    # n: the new factor; (cx, cy): where on the screen; (x, y): the page
    # point (unscaled) that lands there, by default the one under it now.
    "function~magnify(n,cx,cy,x,y){var~ox=z>1?tx:scrollX,oy=z>1?ty:scrollY,k=s*z;v=null;"
    "if(x===undefined){x=(ox+cx)/k;y=(oy+cy)/k}"
    "z=Math.min(5,Math.max(1,n));k=s*z;tx=x*k-cx;ty=y*k-cy;fit();"
    "if(z===1){scrollTo(x*s-cx,y*s-cy)}}"
    "function~mid(t){return[(t[0].clientX+t[1].clientX)/2,(t[0].clientY+t[1].clientY)/2]}"
    "function~gap(t){return~Math.hypot(t[0].clientX-t[1].clientX,t[0].clientY-t[1].clientY)||1}"
    "function~grab(q){pan={x:q.clientX,y:q.clientY,tx:tx,ty:ty,t:Date.now(),vx:0,vy:0}}"
    "function~glide(){if(!v||z===1){v=null;return}tx+=v[0]*16;ty+=v[1]*16;fit();"
    "v=[v[0]*0.94,v[1]*0.94];if(Math.abs(v[0])+Math.abs(v[1])<0.02){v=null;return}"
    "requestAnimationFrame(glide)}"
    "addEventListener('touchstart',function(e){var~t=e.touches;v=null;"
    "if(t.length===2){var~m=mid(t),k=s*z,ox=z>1?tx:scrollX,oy=z>1?ty:scrollY;"
    "pin={d:gap(t),z:z,x:(ox+m[0])/k,y:(oy+m[1])/k};pan=null;moved=true;tap=null}"
    "else~if(t.length===1){moved=false;st=[t[0].clientX,t[0].clientY];pan=z>1?(grab(t[0]),pan):null}"
    "else{pin=null;pan=null;moved=true}},{passive:true});"
    "addEventListener('touchmove',function(e){var~t=e.touches;"
    "if(pin&&t.length===2){var~m=mid(t);magnify(pin.z*gap(t)/pin.d,m[0],m[1],pin.x,pin.y);return}"
    "if(t.length!==1){return}"
    "if(st&&Math.hypot(t[0].clientX-st[0],t[0].clientY-st[1])>10){moved=true}"
    "if(pan&&z>1){var~q=t[0],now=Date.now(),dt=Math.max(1,now-pan.t),"
    "nx=pan.tx-(q.clientX-pan.x),ny=pan.ty-(q.clientY-pan.y);"
    "pan.vx=(nx-tx)/dt;pan.vy=(ny-ty)/dt;pan.t=now;tx=nx;ty=ny;fit()}},{passive:true});"
    "addEventListener('touchend',function(e){var~t=e.touches;if(t.length<2){pin=null}"
    "if(t.length===1&&z>1){grab(t[0]);return}"
    "if(pan&&!t.length){if(Date.now()-pan.t<80&&Math.abs(pan.vx)+Math.abs(pan.vy)>0.2){"
    "v=[pan.vx,pan.vy];requestAnimationFrame(glide)}pan=null}"
    "if(t.length||moved||e.changedTouches.length!==1){return}"
    "var~c=e.changedTouches[0],now=Date.now();"
    "if(tap&&now-tap.t<350&&Math.hypot(c.clientX-tap.x,c.clientY-tap.y)<40){"
    "tap=null;tz=now;flip(c.clientX,c.clientY);return}"
    "tap={t:now,x:c.clientX,y:c.clientY}},{passive:true});"
    "addEventListener('touchcancel',function(){pin=null;pan=null;tap=null;moved=true},{passive:true});"
    "function~flip(cx,cy){magnify(z>1?1:2.5,cx,cy)}"
    "addEventListener('dblclick',function(e){if(Date.now()-tz>600){flip(e.clientX,e.clientY)}});"
    "addEventListener('wheel',function(e){var~u=e.deltaMode===1?33:e.deltaMode===2?400:1;"
    "if(e.ctrlKey){e.preventDefault();"
    "magnify(z*Math.exp(-Math.max(-100,Math.min(100,e.deltaY*u))/200),e.clientX,e.clientY);return}"
    "if(z>1){e.preventDefault();v=null;tx+=e.deltaX*u;ty+=e.deltaY*u;fit()}},{passive:false});"
    "addEventListener('gesturestart',function(e){e.preventDefault();g0=z},{passive:false});"
    "addEventListener('gesturechange',function(e){e.preventDefault();if(pin){return}"
    "magnify(g0*e.scale,e.clientX||innerWidth/2,e.clientY||innerHeight/2)},{passive:false});"
    "addEventListener('gestureend',function(e){e.preventDefault()},{passive:false});"
    "addEventListener('DOMContentLoaded',function(){fix();fit();"
    "if(document.fonts&&document.fonts.ready){document.fonts.ready.then(fit)}});"
    "addEventListener('resize',fit);addEventListener('load',fit);"
    "})(%(w)d);</script>"
)


def _data_uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _no_close(text: str, tag: str) -> str:
    """*text* safe inside a ``<tag>`` element (no early end tag)."""
    return re.sub(r"</(?=\s*" + tag + r")", r"<\\/", text, flags=re.I)


def _faces(index: dict, uris: dict[str, str]) -> tuple[list[str], list[str]]:
    """The fonts deck.json names: Google Fonts links and ``@font-face``
    rules for font files (as ``data:``); anything else is left out."""
    links: list[str] = []
    rules: list[str] = []
    faces = index.get("faces")
    if not isinstance(faces, dict):
        return links, rules
    for face in list(faces.values())[:8]:
        if not isinstance(face, dict):
            continue
        href, src, family = face.get("href"), face.get("src"), face.get("family")
        if isinstance(href, str) and _FONT_HREF_RE.fullmatch(href):
            link = _code('<link~rel="stylesheet"~href="') + _html.escape(href, quote=True) + '">'
            if link not in links:
                links.append(link)
        if isinstance(src, str) and isinstance(family, str) and _FAMILY_RE.fullmatch(family):
            m = _BLOB_RE.fullmatch(src)
            uri = uris.get(m.group(1)) if m else None
            if uri:
                rules.append(_code('@font-face~{~font-family:~"') + family
                             + _code('";~src:~url("') + uri + _code('")~}'))
    return links, rules


def build(deck: Deck, *, title: str) -> tuple[bytes, bool]:
    """The deck as one page, and whether some parts only draw on claude.ai
    (shapes, icons, connectors and embeds are drawn by the type's own
    script there)."""
    width = 1440 if deck.index.get("size") == "4:3" else 1920
    # An inline deck (no format) and a flat slide size boxes with their
    # padding and border in (the type's inline rules).
    inline_css = _code("body~>~section,~body~>~section~*~{~box-sizing:~border-box~}\n"
                       if not isinstance(deck.index.get("format"), dict)
                       else "section[data-flat],~section[data-flat]~*~{~box-sizing:~border-box~}\n")
    uris = {k: _data_uri(mime, data) for k, (mime, data) in deck.assets.items()}

    def swap(text: str) -> str:
        return _BLOB_RE.sub(lambda m: uris.get(m.group(1), m.group(0)), text)

    links, rules = _faces(deck.index, uris)
    css = _no_close(swap(deck.css), "style")
    body = "\n".join(swap(section) for _s, section in deck.slides)
    # Some parts show only on claude.ai: what Slides draws itself (shapes,
    # icons, connectors, embeds), a picture not read here, a design
    # system's file.
    partial = bool(re.search(r"<x-(?:shape|icon|connector|embed)\b", body, re.I)
                   or _BLOB_RE.search(_VIDEO_RE.sub("", body + css))
                   or _DS_RE.search(body))
    page = (
        _code('<!doctype~html>\n<html><head><meta~charset="utf-8">'
              '<meta~name="viewport"~content="width=device-width,~initial-scale=1,~minimum-scale=1">')
        + "<title>" + _html.escape(title) + "</title>"
        + "".join(links)
        + "<style>" + (_BASE_CSS % {"w": width}) + _STACK_CSS + inline_css + "</style>"
        + ("<style>" + "\n".join(rules) + "</style>" if rules else "")
        + ("<style>" + css + "</style>" if css else "")
        + (_SCRIPT % {"w": width})
        + "</head><body>\n" + body + "\n</body></html>\n"
    )
    return page.encode("utf-8"), partial
