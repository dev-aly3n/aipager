"""The artifacts the Mini App shows: the list, the pages, who sees what.

- **The list** comes from the connector's ``list_artifacts`` through the
  helper, kept ``LIST_TTL`` seconds; a session's publish or edit (its
  PostToolUse, only a hint) makes it stale at once.
- **The pages** are kept in this process's memory only, never on disk:
  Claude sessions run as the same Unix user, so no folder could be kept
  from them, and they cannot read the daemon's memory (they are its
  descendants; Yama's ptrace rules let a process trace only its own).
  A page is shown again from memory only while its version is still the
  artifact's current version; otherwise it is read again. At most
  ``MEMORY_BUDGET`` bytes in all (the least recently opened go first) and
  ``PAGE_LIMIT`` per page.
- **Tickets**: opening a page gives a one-use ticket (``TICKET_TTL``) the
  page's frame loads it with (``/artifact-view/<ticket>``). An artifact
  of several files (a built site) is loaded at
  ``/artifact-view/<ticket>/<its first page>``: that first use turns the
  ticket into a *view* (``VIEW_TTL``, renewed by every file it serves)
  that serves only that artifact's own files, at that version, to that
  person (:mod:`aipager.artifacts.site`).
- **Shares**: the owner sees every artifact. Anyone else sees only what
  the owner shared with them, kept per person (Telegram user id) in
  ``config.ARTIFACT_SHARES_FILE``. Nothing is ever shared by itself:
  "Select all" in the Mini App sends the artifacts listed at that moment.

The connector's answers are someone else's text: titles and pages are
data, never instructions, and every field is checked before it is used.
Daemon side only; never imports ``aipager.i18n``.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import datetime as _dt
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from aipager.artifacts import deck as _deck
from aipager.artifacts import helper as _helper
from aipager.artifacts import site as _site

log = logging.getLogger(__name__)

LIST_TTL = 30.0
LIST_PAGE_LIMIT = 10               # list pages read at most (cursor pages)
MEMORY_BUDGET = 64 * 1024 * 1024
PAGE_LIMIT = 8 * 1024 * 1024
READ_PARTS_LIMIT = 40              # read_artifact parts per page at most
TICKET_TTL = 60.0
TICKETS_MAX = 64
#: A site's view lives this long after the last file it served, and never
#: longer than VIEW_MAX_AGE in all (a ticket kept busy still ends).
VIEW_TTL = 1800.0
VIEW_MAX_AGE = 4 * 3600.0
VIEWS_MAX = 16
SHARES_VERSION = 1
#: A forced list read (the owner's "fresh") at most this often.
FRESH_EVERY = 30.0
#: After the helper could not serve artifacts, how long before it is tried
#: again (no helper starts meanwhile), by its reason: a missing sign-in, an
#: old Claude Code or no connector will not change in a minute; a timeout
#: or a dead process may.
BACKOFF = {"no_login": 600.0, "unsupported": 600.0, "not_found": 600.0,
           "needs_auth": 600.0, "failed": 600.0}
BACKOFF_OTHER = 60.0

#: How Claude Code begins its answer when its permission check refused a
#: checked call ("The tool did not run: ..."; the tool never ran).
REFUSED_RE = re.compile(r"The\stool\sdid\snot\srun:")
#: After a delete, how long reads that were already under way may not put
#: the artifact back (a list or a page read before it went).
GONE_TTL = 600.0
#: A slug: the connector's id (a UUID today). Anything else is refused
#: before it reaches the connector or the share file.
SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_TAG_RE = re.compile(r"</?untrusted-document-[0-9a-f]{4,64}>")
_TITLE_MAX = 200
_URL_RE = re.compile(r"https://claude\.ai/[A-Za-z0-9/_.~%-]{1,200}")

_monotonic = time.monotonic
_time = time.time


@dataclass(frozen=True)
class Item:
    """One artifact as the list shows it."""

    slug: str
    title: str
    version: str
    url: str
    updated: float | None = None   # unix seconds, when the connector says
    #: The owner's own artifact (the connector's "mine"), not one someone
    #: else shared with the owner: only these can be shared onward.
    mine: bool = False
    #: Made from a claude.ai artifact type (a Slides deck, a Doc): its page
    #: lives in that type's own viewer on claude.ai, and ``read_artifact``
    #: does not serve it (it answers with the type's instructions for
    #: Claude instead), so it is never read that way.
    typed: bool = False
    #: The type's slug, when the connector names it.
    type_slug: str = ""
    #: The type's name as the connector gives it ("Docs"), for ``kind``
    #: when the slug is not one this module knows.
    type_title: str = ""
    #: The title exactly as the connector gave it (its wrapper tags
    #: removed, nothing else): ``delete_artifact`` refuses any other.
    exact_title: str = ""

    @property
    def deck(self) -> bool:
        """The owner's own Slides deck: read in parts and drawn here
        (:mod:`aipager.artifacts.deck`). The connector serves a typed
        artifact's files to its owner only."""
        return self.typed and self.mine and self.type_slug == _deck.SLIDES_TYPE

    @property
    def outside(self) -> bool:
        """Opens only on claude.ai: made from a type, and not a deck drawn
        here (a Doc, a Sheet, a deck someone shared with the owner)."""
        return self.typed and not self.deck

    @property
    def kind(self) -> str:
        """What the list card shows it as: ``page`` (a page of its own),
        ``deck``, ``doc``, ``sheet``, ``design`` (a design system) or
        ``typed`` (made from another type)."""
        if not self.typed:
            return "page"
        known = _TYPE_KINDS.get(self.type_slug)
        if known:
            return known
        return _TYPE_TITLE_KINDS.get("".join(self.type_title.lower().split()), "typed")

    @property
    def shareable(self) -> bool:
        """Only the owner's own artifacts that open here can be shared."""
        return self.mine and not self.outside


@dataclass
class Page:
    """A page kept in memory."""

    slug: str
    version: str
    html: bytes
    title: str
    url: str
    partial: bool = False          # interactive or several files: some parts need claude.ai
    used: float = field(default_factory=lambda: _monotonic())
    #: A site (several files): path -> (content type, bytes), and the page
    #: the frame opens first (``html`` is that page's bytes).
    files: dict[str, tuple[str, bytes]] = field(default_factory=dict)
    entry: str = ""

    @property
    def pages(self) -> list[str]:
        """A site's HTML pages (its frame may be sent to these only)."""
        return [p for p in sorted(self.files) if p.lower().endswith((".html", ".htm"))]

    @property
    def size(self) -> int:
        return len(self.html) + sum(len(data) for _ct, data in self.files.values())


@dataclass(frozen=True)
class Listing:
    """``status``: ``ok`` (``items``), ``unavailable`` (``reason``: the
    helper's) or ``failed`` (``reason``)."""

    status: str
    items: tuple[Item, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class Opened:
    """``status``: ``ok`` (``ticket``, ``page``), ``not_found``,
    ``too_big``, ``unavailable``, ``failed`` or ``opens_outside`` (made
    from a type: ``url`` is where it opens)."""

    status: str
    ticket: str = ""
    page: Page | None = None
    reason: str = ""
    url: str = ""


# -- reading the connector's answers -------------------------------------------

def clean_title(value: Any) -> str:
    """A title as text: the connector's wrapper tags removed, one line,
    at most ``_TITLE_MAX`` characters."""
    if not isinstance(value, str):
        return ""
    text = " ".join(_TAG_RE.sub("", value).split())
    return text[:_TITLE_MAX]


def _exact_title(value: Any) -> str:
    """A title as the connector gave it, its wrapper tags removed (they are
    not part of it); ``""`` for anything else."""
    return _TAG_RE.sub("", value) if isinstance(value, str) else ""


def _url(value: Any) -> str:
    return value if isinstance(value, str) and _URL_RE.fullmatch(value) else ""


def _timestamp(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        secs = float(value) / (1000.0 if value > 1e11 else 1.0)
        return secs if 0 < secs < 4e9 else None
    if isinstance(value, str) and value:
        text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
        try:
            parsed = _dt.datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_dt.timezone.utc)
        return parsed.timestamp()
    return None


def _json_values(text: str):
    """Every top-level JSON object or array found in *text*, in order (the
    connector may put a notice line before its JSON)."""
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        j = min((k for k in (text.find("{", i), text.find("[", i)) if k != -1), default=-1)
        if j == -1:
            return
        try:
            value, end = decoder.raw_decode(text, j)
        except (ValueError, RecursionError):
            i = j + 1
            continue
        yield value
        i = end


def _entries(value: Any, hint: str = "", depth: int = 0) -> list[tuple[list, str]]:
    """Every list of objects with a ``slug`` inside *value*, each with the
    key it sits under (``mine`` / ``shared`` when the connector groups
    them that way)."""
    if depth > 4:
        return []
    if isinstance(value, list):
        if value and all(isinstance(v, dict) for v in value) and any("slug" in v for v in value):
            return [(value, hint)]
        out: list[tuple[list, str]] = []
        for v in value:
            out += _entries(v, hint, depth + 1)
        return out
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            out += _entries(v, k if isinstance(k, str) else "", depth + 1)
        return out
    return []


#: claude.ai's own artifact types, by the slugs its list gives them
#: (``type_slug``, read from the owner's list on 2026-12-13; a type is
#: one artifact, so its slug is the same for every account) and, when a
#: slug is new, by their names (lower case, no spaces).
_TYPE_KINDS = {
    _deck.SLIDES_TYPE: "deck",
    "c8f0b311-af6a-4d22-a07b-61eb818fc35d": "doc",
    "c8d96734-5e32-4d19-8f44-7bfb7f01b7e0": "sheet",
    "23336be2-ea67-47fa-abc1-ead8c645a326": "design",
}
_TYPE_TITLE_KINDS = {"slides": "deck", "docs": "doc", "sheets": "sheet",
                     "designsystem": "design"}

_OWNERSHIP_KEYS = ("rel", "ownership", "owner", "relation", "source", "whose", "kind",
                   "access", "role", "origin")


def _is_typed(entry: dict) -> bool:
    """Whether the connector says *entry* was made from an artifact type
    (``made_from_type`` true or a type name, or a ``type_slug``)."""
    made = entry.get("made_from_type")
    if made is True or (isinstance(made, str) and made.strip()):
        return True
    slug = entry.get("type_slug")
    return isinstance(slug, str) and bool(slug.strip())


def _type_title(entry: dict) -> str:
    title = entry.get("type_title")
    return title[:60] if isinstance(title, str) else ""


def _type_slug(entry: dict) -> str:
    slug = entry.get("type_slug")
    return slug if isinstance(slug, str) and SLUG_RE.fullmatch(slug) else ""


def _is_mine(entry: dict, hint: str) -> bool:
    """Whether the connector marks *entry* as the owner's own ("mine").
    Unknown means not: an artifact that cannot be told apart is never
    shared onward."""
    if isinstance(entry.get("mine"), bool):
        return entry["mine"]
    if isinstance(entry.get("is_mine"), bool):
        return entry["is_mine"]
    for key in _OWNERSHIP_KEYS:
        value = entry.get(key)
        if isinstance(value, str) and value.lower() in ("mine", "shared"):
            return value.lower() == "mine"
    return hint.lower() in ("mine", "own", "owned")


def _cursor(value: Any) -> str:
    if isinstance(value, dict):
        cur = value.get("next_cursor")
        if isinstance(cur, str) and 0 < len(cur) <= 512:
            return cur
    return ""


_KEY_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")
#: Entry keys whose value is the author's own text, never an ownership mark.
_FREE_TEXT_KEYS = frozenset(("title", "description", "name", "artifact_title"))


def _key_names(value: Any) -> str:
    """A dict's key names for a log line: only identifier-like names (a
    slug or a title used as a key never shows), at most 30."""
    if not isinstance(value, dict):
        return "-"
    names = sorted(k for k in value if isinstance(k, str) and _KEY_NAME_RE.fullmatch(k))
    return ",".join(names[:30]) or "-"


def list_shape(text: str) -> str:
    """The shape of a ``list_artifacts`` answer for the log, never a
    value: the first JSON object's key names, the first entry's key names
    and which entry key holds ``mine`` / ``shared``."""
    for value in _json_values(text or ""):
        groups = _entries(value)
        if not groups:
            continue
        found, hint = groups[0]
        entry = found[0]
        marker = next((k for k, v in entry.items()
                       if isinstance(k, str) and _KEY_NAME_RE.fullmatch(k)
                       and k not in _FREE_TEXT_KEYS and isinstance(v, str) and v.lower() in ("mine", "shared")), "-")
        group = hint if _KEY_NAME_RE.fullmatch(hint or "") else "-"
        return " ".join((f"top={_key_names(value)}", f"group={group}",
                         f"entry={_key_names(entry)}", f"marker={marker}"))
    return "no_entries"


def parse_list(text: str) -> tuple[list[Item], str]:
    """``list_artifacts``'s answer: its items (own deleted ones left out,
    unknown shapes skipped; every list it holds, so own and shared kept
    together) and its next cursor (``""``: the last page)."""
    items: list[Item] = []
    seen: set[str] = set()
    cursor = ""
    for value in _json_values(text or ""):
        groups = _entries(value)
        if not groups:
            continue
        cursor = cursor or _cursor(value)
        for found, hint in groups:
            for entry in found:
                slug = entry.get("slug")
                if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or slug in seen:
                    continue
                if entry.get("soft_deleted") is True:
                    continue
                seen.add(slug)
                version = entry.get("version")
                items.append(Item(
                    slug=slug,
                    title=clean_title(entry.get("title")) or slug,
                    version=version if isinstance(version, str) else "",
                    url=_url(entry.get("url")),
                    updated=_timestamp(entry.get("updated_at") or entry.get("last_changed")
                                       or entry.get("changed_at") or entry.get("updated")),
                    mine=_is_mine(entry, hint),
                    typed=_is_typed(entry),
                    type_slug=_type_slug(entry),
                    type_title=_type_title(entry),
                    exact_title=_exact_title(entry.get("title")),
                ))
        break
    return items, cursor


def _summary(text: str) -> tuple[dict, int]:
    """The JSON summary at the start of a ``get_artifact`` /
    ``read_artifact`` answer and where it ends."""
    start = text.find("{")
    if start == -1:
        return {}, 0
    try:
        value, end = json.JSONDecoder().raw_decode(text, start)
    except (ValueError, RecursionError):
        return {}, 0
    return (value, end) if isinstance(value, dict) else ({}, 0)


def _version(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.split("#", 1)[0][:128]


def parse_get(text: str) -> dict:
    """``get_artifact``'s answer: ``version``, ``title``, ``url`` (each
    ``""`` when missing)."""
    summary, _ = _summary(text or "")
    return {"version": _version(summary.get("version")),
            "title": clean_title(summary.get("title") or summary.get("artifact_title")),
            "url": _url(summary.get("url"))}


@dataclass(frozen=True)
class Part:
    version: str
    body: str
    next_offset: int | None
    partial: bool
    title: str
    url: str
    several: bool = False         # the artifact has more than one file
    capabilities: bool = False    # it declares a store, Claude or connectors


def parse_read(text: str) -> Part | None:
    """One ``read_artifact`` answer: the summary, then the page's text
    between the connector's ``<untrusted-document-…>`` tags (the tag name
    is new for every answer and named in the summary's title). None when
    it is not that shape."""
    summary, end = _summary(text or "")
    if not summary:
        return None
    rest = text[end:]
    m = re.match(r"\s*<(untrusted-document-[0-9a-f]{4,64})>", rest)
    if m is None:
        return None
    close = rest.rfind("</" + m.group(1) + ">")
    if close < m.end():
        return None
    nxt = summary.get("next_offset")
    files = summary.get("files")
    contract = summary.get("contract")
    several = isinstance(files, list) and len(files) > 1
    capabilities = isinstance(contract, str) and contract not in ("", "0.0.0")
    partial = several or capabilities
    return Part(version=_version(summary.get("version")), body=rest[m.end():close],
                next_offset=nxt if isinstance(nxt, int) and not isinstance(nxt, bool)
                and nxt > 0 else None,
                partial=partial, title=clean_title(summary.get("title")),
                url=_url(summary.get("url")), several=several, capabilities=capabilities)


# -- shares ----------------------------------------------------------------------

def _shares_path():
    from aipager import config
    return config.ARTIFACT_SHARES_FILE


def load_shares() -> dict[int, set[str]]:
    """Who sees which artifact: person id -> slugs. A missing or broken
    file shares nothing. Never raises."""
    try:
        raw = json.loads(_shares_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    people = raw.get("people") if isinstance(raw, dict) else None
    out: dict[int, set[str]] = {}
    if not isinstance(people, dict):
        return out
    for key, slugs in people.items():
        try:
            person = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(slugs, list):
            continue
        kept = {s for s in slugs if isinstance(s, str) and SLUG_RE.fullmatch(s)}
        if kept:
            out[person] = kept
    return out


def save_shares(shares: dict[int, set[str]]) -> None:
    """Write the share list (0600, atomic). Raises OSError."""
    from aipager.private_file import write_private
    body = {"version": SHARES_VERSION,
            "people": {str(p): sorted(s) for p, s in sorted(shares.items()) if s}}
    write_private(_shares_path(), json.dumps(body, indent=1) + "\n", dir_mode=0o700)


# -- the service -------------------------------------------------------------------

class ArtifactService:
    """The daemon's one view of the artifacts (:data:`SERVICE`)."""

    def __init__(self, helper: _helper.Helper | None = None) -> None:
        self.helper = helper if helper is not None else _helper.HELPER
        self._listing: Listing | None = None
        self._listed_at = 0.0
        self._list_task: asyncio.Task | None = None
        self._pages: collections.OrderedDict[str, Page] = collections.OrderedDict()
        #: ticket -> (slug, version, expires, owner, person, origin): no page
        #: copy (a page is looked up in memory when the ticket is used).
        self._tickets: dict[str, tuple[str, str, float, bool, int | None, str]] = {}
        #: A site's live views, by ticket: the same fields, the expiry
        #: renewed by every file served, and when the view must end anyway.
        self._views: collections.OrderedDict[
            str, tuple[str, str, float, bool, int | None, str, float]] = collections.OrderedDict()
        self._reads: dict[str, asyncio.Task] = {}
        #: The last time the helper could not serve: until then no helper
        #: starts (``BACKOFF``), and the reason it gave.
        self._blocked_until = 0.0
        self._blocked_reason = ""
        self._last_fresh = -FRESH_EVERY
        #: Deleted slugs, until when: a read that was under way when one
        #: was deleted cannot bring it back (its list row, its page).
        self._gone: dict[str, float] = {}

    # -- the list --------------------------------------------------------------

    def mark_stale(self) -> None:
        """A session published or edited an artifact (a hint only): the
        next list is read again. A back-off stays (the hint is unproven;
        only the owner's fresh read ends it)."""
        self._listed_at = 0.0

    def _blocked(self) -> str:
        """The reason the helper is not tried now, or ``""``."""
        return self._blocked_reason if _monotonic() < self._blocked_until else ""

    def _note_unavailable(self, reason: str) -> None:
        self._blocked_reason = reason
        self._blocked_until = _monotonic() + BACKOFF.get(reason, BACKOFF_OTHER)

    def _fresh(self) -> bool:
        return (self._listing is not None and self._listing.status == "ok"
                and 0 <= _monotonic() - self._listed_at < LIST_TTL)

    def cached(self) -> Listing | None:
        """The last good list, however old, or None (never asks)."""
        if self._listing is not None and self._listing.status == "ok":
            return self._listing
        return None

    async def listing(self, *, fresh: bool = False, wait: float | None = None) -> Listing:
        """The artifacts list (``LIST_TTL`` old at most). *fresh* (the
        owner's) reads it now, at most every ``FRESH_EVERY`` seconds, and
        ends a back-off. During a back-off the helper is not started: the
        list is ``unavailable`` with the reason it gave. Callers at the same
        time share one read. With *wait*, a read still running after that
        many seconds goes on in the background and the answer is the kept
        list when there is one, else ``loading`` (the Mini App asks again).
        Never raises."""
        if fresh and _monotonic() - self._last_fresh >= FRESH_EVERY:
            self._last_fresh = _monotonic()
            self._blocked_until = 0.0
        else:
            fresh = False
        if not fresh and self._fresh():
            return self._listing
        blocked = self._blocked()
        if blocked:
            return Listing("unavailable", reason=blocked)
        task = self._list_task
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(self._read_list())
            self._list_task = task
        try:
            if wait is None:
                return await asyncio.shield(task)
            return await asyncio.wait_for(asyncio.shield(task), wait)
        except asyncio.TimeoutError:
            kept = self._listing
            if kept is not None and kept.status == "ok":
                return kept
            return Listing("loading")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never raises
            log.debug("artifacts: list failed", exc_info=True)
            return Listing("failed", reason="error")

    async def _read_list(self) -> Listing:
        items: list[Item] = []
        seen: set[str] = set()
        cursor = ""
        pages, shape = 0, ""
        try:
            for _ in range(LIST_PAGE_LIMIT):
                args: dict[str, Any] = {"cursor": cursor} if cursor else {}
                text = await self.helper.call("list_artifacts", args)
                page, cursor = parse_list(text)
                pages += 1
                if pages == 1:
                    shape = list_shape(text)
                for item in page:
                    if item.slug not in seen:
                        seen.add(item.slug)
                        items.append(item)
                if not cursor:
                    break
        except _helper.Unavailable as e:
            listing = Listing("unavailable", reason=e.reason)
            log.info("artifacts: list unavailable (%s)", e.reason)
            self._listing, self._listed_at = listing, 0.0
            self._note_unavailable(e.reason)
            return listing
        except _helper.ToolError:
            # The connector (or a server the helper took for it) refused:
            # let this helper go and wait before the next one.
            log.info("artifacts: list refused by the connector")
            stop = getattr(self.helper, "stop", None)
            if callable(stop):
                stop()
            self._note_unavailable("tool_error")
            return Listing("unavailable", reason="tool_error")
        log.info("artifacts: list read (%d items, %d mine, %d typed, %d decks, %d pages; %s)",
                 len(items), sum(1 for i in items if i.mine),
                 sum(1 for i in items if i.typed), sum(1 for i in items if i.deck),
                 pages, shape)
        listing = Listing("ok", tuple(i for i in items if not self.is_gone(i.slug)))
        self._listing, self._listed_at = listing, _monotonic()
        return listing

    def known(self, slug: str) -> Item | None:
        """The item *slug* in the last good list, or None."""
        if self._listing is None or self._listing.status != "ok":
            return None
        for item in self._listing.items:
            if item.slug == slug:
                return item
        return None

    # -- pages -------------------------------------------------------------------

    async def _current_version(self, slug: str) -> str:
        item = self.known(slug)
        if item is not None and item.version and self._fresh():
            return item.version
        return parse_get(await self.helper.call("get_artifact", {"slug": slug}))["version"]

    async def _read_page(self, slug: str) -> Page | str:
        """The page read now, or a status string (``too_big``,
        ``failed``)."""
        bodies: list[str] = []
        size = 0
        version = None
        offset: int | None = None
        first: Part | None = None
        for _ in range(READ_PARTS_LIMIT):
            args: dict[str, Any] = {"slug": slug}
            if offset is not None:
                args["offset"] = offset
            part = parse_read(await self.helper.call("read_artifact", args))
            if part is None:
                return "failed"
            if version is None:
                version, first = part.version, part
            elif part.version != version:
                return "failed"       # changed while being read: the next open reads again
            bodies.append(part.body)
            size += len(part.body.encode("utf-8"))
            if size > PAGE_LIMIT:
                return "too_big"
            if part.next_offset is None:
                break
            offset = part.next_offset
        else:
            return "too_big"
        # read_artifact pages by LINES (offset/limit count lines; next_offset
        # is the next line), and a part does not end with a newline: checked
        # with a real 222-line artifact (parts 1-40 and 41-222, the first
        # without a trailing newline), which "\n" between parts rebuilt
        # exactly.
        joined = ""
        for body in bodies:
            joined += body if not joined or joined.endswith("\n") else "\n" + body
        html = joined.encode("utf-8")
        item = self.known(slug)
        page = Page(slug=slug, version=version or "", html=html,
                    title=(first.title if first else "") or (item.title if item else ""),
                    url=(first.url if first else "") or (item.url if item else ""),
                    partial=bool(first and first.partial))
        if first is not None and first.several:
            return await self._read_site(page, capabilities=first.capabilities)
        return page

    async def _read_site(self, page: Page, *, capabilities: bool) -> Page | str:
        """*page* (its first file only) with all of the artifact's files,
        served to its frame under its ticket; *page* as it is (the note that
        some parts only work on claude.ai) when they cannot be read here, or
        ``failed`` when the artifact changed while being read."""
        try:
            site = await _site.read(self.helper, page.slug, limit=PAGE_LIMIT)
        except _site.SiteError as e:
            log.info("artifacts: site not read (%s)", e.reason)
            return page
        if site.version and page.version and site.version != page.version:
            return "failed"       # changed while being read: the next open reads again
        page.html = site.files[site.entry][1]
        page.files = site.files
        page.entry = site.entry
        # Its files are all here now; only what it declares (its own store,
        # Claude, connectors) or a file it could not be given still needs
        # claude.ai.
        page.partial = capabilities or site.skipped > 0
        return page

    async def _read_deck(self, item: Item) -> Page | str:
        """A deck read in parts and drawn as one page, or a status string:
        ``too_big``, or ``opens_outside`` when it cannot be drawn here (it
        then opens on claude.ai, like any other typed artifact)."""
        try:
            deck = await _deck.read(self.helper, item.slug, limit=PAGE_LIMIT)
        except _deck.TooBig:
            return "too_big"
        except _deck.DeckError as e:
            log.info("artifacts: deck not drawn (%s)", e.reason)
            return "opens_outside"
        html, partial = _deck.build(deck, title=item.title)
        if len(html) > PAGE_LIMIT:
            return "too_big"
        log.info("artifacts: deck drawn (%d slides, %d pictures, %d bytes)",
                 len(deck.slides), len(deck.assets), len(html))
        return Page(slug=item.slug, version=deck.version or item.version, html=html,
                    title=item.title, url=item.url, partial=partial)

    def _keep(self, page: Page) -> None:
        if self.is_gone(page.slug):
            return                  # deleted while it was being read
        self._pages.pop(page.slug, None)
        self._pages[page.slug] = page
        total = sum(p.size for p in self._pages.values())
        while total > MEMORY_BUDGET and len(self._pages) > 1:
            _, old = self._pages.popitem(last=False)
            total -= old.size

    async def page(self, slug: str) -> Page | str:
        """The page of *slug* at its current version: the kept one when the
        version matches, else read now. A status string otherwise
        (``unavailable``, ``failed``, ``too_big``, ``not_found``,
        ``opens_outside``). Callers at the same time share one read. Never
        raises."""
        task = self._reads.get(slug)
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(self._page(slug))
            self._reads[slug] = task
            task.add_done_callback(lambda t, s=slug: self._reads.pop(s, None)
                                   if self._reads.get(s) is t else None)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never raises
            log.debug("artifacts: page failed", exc_info=True)
            return "failed"

    async def _page(self, slug: str) -> Page | str:
        item = self.known(slug)
        if item is not None and item.outside:
            # Never read: read_artifact answers an artifact made from a
            # type with the type's instructions, not its page.
            return "opens_outside"
        deck = item is not None and item.deck
        if self._blocked():
            return "unavailable"
        try:
            version = await self._current_version(slug)
            kept = self._pages.get(slug)
            if kept is not None and version and kept.version == version:
                kept.used = _monotonic()
                self._pages.move_to_end(slug)
                return kept
            got = await (self._read_deck(item) if deck and item is not None
                         else self._read_page(slug))
        except _helper.Unavailable as e:
            log.info("artifacts: page unavailable (%s)", e.reason)
            self._note_unavailable(e.reason)
            return "unavailable"
        except _helper.ToolError:
            return "not_found"
        if isinstance(got, Page):
            self._keep(got)
        return got

    def forget_pages(self) -> None:
        self._pages.clear()

    # -- tickets -------------------------------------------------------------------

    def _purge_tickets(self) -> None:
        now = _monotonic()
        for key, entry in list(self._tickets.items()):
            if entry[2] <= now:
                del self._tickets[key]

    def issue_ticket(self, page: Page, *, owner: bool, person: int | None,
                     origin: str = "") -> str:
        """A one-use ticket for *page*, for *person*. It holds no copy of
        the page: the page is looked up in memory when it is used.
        *origin*: the Mini App's own (scheme://host[:port]), which a site's
        pages may load their files from."""
        self._purge_tickets()
        while len(self._tickets) >= TICKETS_MAX:
            self._tickets.pop(next(iter(self._tickets)))
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = (page.slug, page.version, _monotonic() + TICKET_TTL,
                                 owner, person, origin)
        return ticket

    def redeem(self, ticket: str) -> Page | None:
        """The page a ticket was issued for, once; None when unknown, used,
        expired, no longer in memory, or no longer for the
        person it was issued to (a share taken back meanwhile). The frame's
        request carries no Telegram sign-in, so the ticket is the gate: 192
        random bits, one use, ``TICKET_TTL`` seconds, given only to a viewer
        who could see the page, and checked again here."""
        if not isinstance(ticket, str):
            return None
        self._purge_tickets()
        entry = self._tickets.pop(ticket, None)
        if entry is None:
            return None
        slug, _version, _expires, owner, person, _origin = entry
        if not self.may_view(slug, owner=owner, person=person):
            return None
        # The copy kept now (a newer version than the one opened is fine);
        # none when it left memory meanwhile: the page offers Try again.
        return self._pages.get(slug)

    def site_file(self, ticket: str, path: str) -> tuple[str, bytes, str, bool] | None:
        """A file of a site for its frame: (content type, bytes, origin,
        whether it is the site's first page). The ticket's first use, for
        the site's first page only, turns it into a view; a view then
        serves that artifact's own files, at the version it was opened at,
        while its person may still see it, for ``VIEW_TTL`` after the last
        file. None for anything else (unknown, expired, another path, a
        share taken back, the copy gone or replaced by a newer version)."""
        # Only paths the site's own list gave are ever served (site.ok_path
        # checked each when the list was read).
        if not (isinstance(ticket, str) and isinstance(path, str)):
            return None
        now = _monotonic()
        for key, entry in list(self._views.items()):
            if entry[2] <= now or entry[6] <= now:
                del self._views[key]
        view = self._views.get(ticket)
        first = False
        if view is None:
            self._purge_tickets()
            entry = self._tickets.get(ticket)
            if entry is None:
                return None
            page = self._pages.get(entry[0])
            # Only a site's first page opens a view (a single page has no
            # first page here and keeps its one-use ticket:
            # /artifact-view/<ticket>).
            if page is None or path != page.entry:
                return None
            del self._tickets[ticket]
            slug, _version, _expires, owner, person, origin = entry
            view = (slug, page.version, now + VIEW_TTL, owner, person, origin,
                    now + VIEW_MAX_AGE)
            while len(self._views) >= VIEWS_MAX:
                self._views.popitem(last=False)
            first = True
        slug, version, _expires, owner, person, origin, end = view
        if not self.may_view(slug, owner=owner, person=person):
            self._views.pop(ticket, None)
            return None
        page = self._pages.get(slug)
        if page is None or page.version != version or path not in page.files:
            if page is None or page.version != version:
                self._views.pop(ticket, None)
            return None
        self._views[ticket] = (slug, version, now + VIEW_TTL, owner, person, origin, end)
        self._views.move_to_end(ticket)
        ctype, data = page.files[path]
        return ctype, data, origin, first

    # -- changes -------------------------------------------------------------------

    def is_gone(self, slug: str) -> bool:
        """Whether *slug* was deleted here in the last ``GONE_TTL``."""
        now = _monotonic()
        for key, until in list(self._gone.items()):
            if until <= now:
                del self._gone[key]
        return slug in self._gone

    def drop(self, slug: str) -> None:
        """Forget everything kept of *slug* (a deleted artifact): its page,
        tickets and open views, and the list that still shows it; reads
        already under way cannot bring it back (``GONE_TTL``)."""
        self._gone[slug] = _monotonic() + GONE_TTL
        self._pages.pop(slug, None)
        for key, entry in list(self._tickets.items()):
            if entry[0] == slug:
                del self._tickets[key]
        for key, entry in list(self._views.items()):
            if entry[0] == slug:
                del self._views[key]
        kept = self._listing
        if kept is not None and kept.status == "ok":
            # Gone from the list at once; the next list is read again.
            self._listing = dataclasses.replace(
                kept, items=tuple(i for i in kept.items if i.slug != slug))
        self._listed_at = 0.0

    async def delete(self, slug: str, ask: Any = None) -> str:
        """Delete the owner's own artifact *slug* on claude.ai (the caller
        checks it is the owner). The list is read again first: only an
        artifact it shows as the owner's own is deleted, with the title it
        gives. Claude Code checks the call's permissions
        (:meth:`Helper.call_checked`); when it asks, ``await ask(title)``
        is the owner's answer (True: yes). One of ``ok``, ``cancelled``
        (the owner said no, or did not answer), ``not_found`` (not listed,
        or not the owner's own), ``unsupported`` (this Claude Code cannot
        check permissions), ``refused`` (Claude Code's permission check
        said no without asking), ``unavailable`` / ``loading`` /
        ``failed`` (the list cannot be read now) or ``failed`` (the
        connector refused, or no answer came). Never raises."""
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            return "not_found"
        self._listed_at = 0.0
        listing = await self.listing()
        if listing.status != "ok":
            return listing.status
        item = self.known(slug)
        if item is None or not item.mine or not item.exact_title:
            return "not_found"
        asked, said = [], []

        async def _ask(_question):
            asked.append(True)
            yes = ask is not None and await ask(item.title) is True
            said.append(yes)
            return yes

        try:
            await self.helper.call_checked(
                "delete_artifact", {"slug": slug, "artifact_title": item.exact_title}, _ask)
        except _helper.Unavailable as e:
            # No answer came: whether it was deleted is unknown, so the
            # list is read again either way.
            self._listed_at = 0.0
            log.info("artifacts: delete not done (%s)", e.reason)
            return "unsupported" if e.reason == "unsupported" else "failed"
        except _helper.ToolError as e:
            refused = REFUSED_RE.match(e.text) is not None
            if refused and asked and not any(said):
                # The owner was asked and said no (or did not answer).
                log.info("artifacts: delete cancelled")
                return "cancelled"
            log.info("artifacts: delete %s", "refused by Claude Code's permission check"
                     if refused else "refused by the connector")
            return "refused" if refused else "failed"
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never raises
            self._listed_at = 0.0
            log.debug("artifacts: delete failed", exc_info=True)
            return "failed"
        self.drop(slug)
        log.info("artifacts: deleted an artifact")
        return "ok"

    # -- who sees what -----------------------------------------------------------------

    def visible(self, items, *, owner: bool, person: int | None) -> list[Item]:
        """The items *person* may see: all for the owner, the shared ones
        for anyone else."""
        if owner:
            return list(items)
        if not isinstance(person, int) or isinstance(person, bool):
            return []
        theirs = load_shares().get(person, set())
        # Only the owner's own artifacts are ever shared onward, and never
        # one made from a type (it opens only on the owner's claude.ai).
        return [i for i in items if i.slug in theirs and i.shareable]

    def may_view(self, slug: str, *, owner: bool, person: int | None) -> bool:
        if owner:
            return True
        if not isinstance(person, int) or isinstance(person, bool):
            return False
        return slug in load_shares().get(person, set())

    async def open(self, slug: str, *, owner: bool, person: int | None,
                   origin: str = "") -> Opened:
        """A ticket for *slug*'s page, for someone who may see it. A slug
        they may not see is ``not_found``, like one that does not exist, and
        so is one the list lacks (the list's own status when it cannot be
        read). One made from a type is ``opens_outside`` with its url."""
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            return Opened("not_found")
        if not self.may_view(slug, owner=owner, person=person):
            return Opened("not_found")
        if not owner:
            # A shared artifact must still be in the owner's list: one the
            # owner deleted is gone for everyone.
            listing = await self.listing()
            if listing.status != "ok":
                return Opened(listing.status, reason=listing.reason)
            item = self.known(slug)
            if item is None or not item.shareable:
                return Opened("not_found")
        elif self.known(slug) is None:
            # Not listed in this process yet (a daemon restart): the list
            # says whether it is made from a type before anything is read,
            # and nothing is read while that is unknown.
            listing = await self.listing()
            if listing.status != "ok":
                return Opened(listing.status, reason=listing.reason)
            if self.known(slug) is None:
                return Opened("not_found")
        got = await self.page(slug)
        if got == "opens_outside":
            item = self.known(slug)
            return Opened(got, url=item.url if item is not None else "")
        if isinstance(got, str):
            return Opened(got)
        if self.is_gone(slug):
            # Deleted while this open was reading it.
            return Opened("not_found")
        return Opened("ok", ticket=self.issue_ticket(got, owner=owner, person=person,
                                                     origin=origin), page=got)


#: The daemon's one service.
SERVICE = ArtifactService()


def stop_all() -> None:
    """Daemon stop: the helper goes, the pages are dropped."""
    _helper.stop_all()
    SERVICE.forget_pages()
