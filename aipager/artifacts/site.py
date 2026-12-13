"""An artifact made of several files (a built site: index.html with its
stylesheets, scripts, pictures, fonts, data and other pages), read whole
so the frame can be served each file under the page's own ticket
(``/artifact-view/<ticket>/<path>``, :mod:`aipager.artifacts.page`).

Read with the connector's ``list_files`` (every file's path, size, type
and sha256) and ``read_file`` by ``paths`` (up to :data:`PATHS_PER_READ`
files and :data:`BYTES_PER_READ` bytes a call), each file's bytes checked
against its sha256; a text file the batch did not bring is read alone by
``path``. Kept in the daemon's memory only, like every page.

A path is served only when it is a plain relative path (letters, digits
and ``._@+-`` in each part, no part starting with a dot), so nothing can
step out of the artifact's own files; anything else is left out.
Daemon side only; never imports ``aipager.i18n``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from aipager.artifacts import deck as _deck
from aipager.artifacts.helper import ToolError

log = logging.getLogger(__name__)

PATHS_PER_READ = 32
BYTES_PER_READ = 4 * 1024 * 1024
FILES_MAX = 300
#: One part of a path: no empty part, none starting with a dot (".", "..",
#: hidden names), no slash, backslash, percent sign or anything a server or
#: a browser could read as something else.
_PART = r"[A-Za-z0-9_][A-Za-z0-9._@+-]{0,127}"
PATH_RE = re.compile(rf"{_PART}(?:/{_PART}){{0,15}}")
_MIME_RE = re.compile(r"[a-z]{1,20}/[a-z0-9][a-z0-9.+-]{0,60}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
#: By extension, when the connector names no usable type.
_BY_EXT = {
    "html": "text/html", "htm": "text/html", "css": "text/css",
    "js": "text/javascript", "mjs": "text/javascript", "json": "application/json",
    "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp", "avif": "image/avif", "ico": "image/x-icon",
    "woff": "font/woff", "woff2": "font/woff2", "ttf": "font/ttf", "otf": "font/otf",
    "txt": "text/plain", "md": "text/markdown", "xml": "application/xml",
    "mp4": "video/mp4", "webm": "video/webm", "mp3": "audio/mpeg", "wav": "audio/wav",
    "wasm": "application/wasm", "map": "application/json",
}
#: A script or a page must be served as one, whatever the connector says
#: (a module script with another type does not run; HTML is drawn with
#: the shims only when it is served as HTML).
_FORCED = {"js": "text/javascript", "mjs": "text/javascript", "css": "text/css",
           "html": "text/html", "htm": "text/html"}


class SiteError(Exception):
    """The site could not be read whole; ``reason`` for the log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TooBig(SiteError):
    def __init__(self) -> None:
        super().__init__("too_big")


@dataclass
class Site:
    version: str
    #: path -> (content type, bytes)
    files: dict[str, tuple[str, bytes]] = field(default_factory=dict)
    entry: str = ""
    #: Files the list named that are not served (a path that is not plain,
    #: no sha256, from the type): the site may miss something.
    skipped: int = 0


def ok_path(path: object) -> bool:
    return isinstance(path, str) and PATH_RE.fullmatch(path) is not None


def content_type(path: str, given: object) -> str:
    """The type a file is served as: scripts, stylesheets and pages by
    their extension; anything else the connector's type when it is a plain
    ``type/subtype``, else by extension, else octet-stream."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if ext in _FORCED:
        return _FORCED[ext]
    if isinstance(given, str):
        bare = given.split(";", 1)[0].strip().lower()
        if _MIME_RE.fullmatch(bare) and bare not in ("text/html", "text/javascript",
                                                     "application/javascript", "text/css"):
            return bare
    return _BY_EXT.get(ext, "application/octet-stream")


def parse_list(text: str) -> tuple[str, dict[str, tuple[int, str, str]], int]:
    """``list_files``'s answer: the version, the artifact's own files it
    may serve (path -> (size, sha256, content type)), and how many it
    named but leaves out (from the type, copied in by reference with no
    sha256, or a path that is not a plain relative path)."""
    summary, _ = _deck._first_object(text)
    files = summary.get("files")
    if not isinstance(files, list):
        raise SiteError("no_files")
    own: dict[str, tuple[int, str, str]] = {}
    skipped = 0
    for entry in files:
        if not isinstance(entry, dict) or entry.get("of_type") is True:
            skipped += 1
            continue
        path, size, sha = entry.get("path"), entry.get("size"), entry.get("sha256")
        if not (ok_path(path) and isinstance(sha, str) and _SHA_RE.fullmatch(sha)):
            skipped += 1
            continue
        size = size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else 0
        own[path] = (size, sha, content_type(path, entry.get("content_type")))
    version = summary.get("version")
    return (version.split("#", 1)[0][:128] if isinstance(version, str) else ""), own, skipped


def entry_of(paths) -> str:
    """The page the frame opens first: index.html, else the first HTML
    file at the top, else the first HTML file anywhere; "" when none."""
    paths = sorted(paths)
    if "index.html" in paths:
        return "index.html"
    pages = [p for p in paths if p.lower().endswith((".html", ".htm"))]
    top = [p for p in pages if "/" not in p]
    return (top or pages or [""])[0]


def _batches(paths: list[str], own: dict[str, tuple[int, str, str]]) -> list[list[str]]:
    out: list[list[str]] = []
    chunk: list[str] = []
    size = 0
    for path in paths:
        n = own[path][0]
        if chunk and (len(chunk) >= PATHS_PER_READ or size + n > BYTES_PER_READ):
            out.append(chunk)
            chunk, size = [], 0
        chunk.append(path)
        size += n
    if chunk:
        out.append(chunk)
    return out


async def read(helper: Any, slug: str, *, limit: int) -> Site:
    """The artifact *slug*'s files, read whole. Raises :class:`SiteError`
    (:class:`TooBig` past *limit* bytes or :data:`FILES_MAX` files; a file
    whose bytes do not match its sha256 is one too), or the helper's
    errors."""
    try:
        return await _read(helper, slug, limit=limit)
    except _deck.TooBig:                  # a text file read alone, too long
        raise TooBig() from None
    except _deck.DeckError as e:          # a text file read alone, cut short
        raise SiteError(e.reason) from None
    except ToolError:
        raise SiteError("refused") from None


async def _read(helper: Any, slug: str, *, limit: int) -> Site:
    version, own, skipped = parse_list(await helper.call("list_files", {"slug": slug}))
    if not own:
        raise SiteError("no_files")
    if len(own) > FILES_MAX or sum(size for size, _sha, _ct in own.values()) > limit:
        raise TooBig()
    entry = entry_of(own)
    if not entry:
        raise SiteError("no_page")
    site = Site(version=version, entry=entry, skipped=skipped)
    prefix = f"artifact://{slug}/"
    for chunk in _batches(sorted(own), own):
        _text, blocks = await helper.call_blocks("read_file", {"slug": slug, "paths": chunk})
        for block in blocks:
            got = _deck._block_bytes(block)
            if got is None:
                continue
            uri, _mime, data = got
            path = uri[len(prefix):] if uri.startswith(prefix) else ""
            if path not in chunk or path in site.files:
                continue
            if hashlib.sha256(data).hexdigest() != own[path][1]:
                continue
            site.files[path] = (own[path][2], data)
    for path in sorted(own):
        if path in site.files:
            continue
        # Not brought by the batch: a text file is read alone by path (its
        # parts joined by lines); anything else cannot be, and the site is
        # not drawn half.
        if not own[path][2].startswith("text/") and own[path][2] not in (
                "application/json", "image/svg+xml", "application/xml"):
            raise SiteError("file_missing")
        text = await _deck._read_text_file(helper, slug, path)
        data = text.encode("utf-8")
        if own[path][1] not in (hashlib.sha256(data).hexdigest(),
                                hashlib.sha256(data + b"\n").hexdigest()):
            raise SiteError("file_mismatch")
        site.files[path] = (own[path][2], data)
    if sum(len(data) for _ct, data in site.files.values()) > limit:
        raise TooBig()
    log.info("artifacts: site read (%d files, %d bytes)", len(site.files),
             sum(len(data) for _ct, data in site.files.values()))
    return site
