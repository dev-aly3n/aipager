"""Files Claude sends to the session's chat (SendUserFile): copied, sorted
and captioned here, then delivered after the turn's answer.

The PreToolUse hook already checked every file (``aipager.send_check``,
``enforce``). The daemon trusts nothing it is told over the control
socket, which any local process can write, so here each file is:

1. **taken from the PreToolUse request** for that ``tool_use_id`` (the
   input that was checked), or from the PostToolUse ``tool_input`` when
   that request was missed; never from Claude Code's ``tool_response``;
   either only while a turn opened by a prompt (or its background job)
   runs, and never twice for one call id
   (``TrackedSession.files_turn_open``, ``files_call_used``);
2. **checked again**: the send floor and file checks, and the root of the
   session's current snapshot for a member, all on one resolution of the
   path, which is the one opened;
3. **copied** into ``<outbox>/<chat key>/`` (``config.OUTBOX_DIR``, folder
   ``0700``, file ``0600``, the per-chat helpers of ``aipager.uploads``),
   from a file opened without following a link and found to be the very
   file that was checked, so a later change to the original changes
   nothing that is sent;
4. **sorted** into Telegram sends (``plan_sends``): photos and videos in
   albums of 2-10, documents with documents, audio with audio, an
   animation on its own, each album at most 50 MiB;
5. **delivered** after the answer (``notify``, in a background task per
   session, one at a time, in order), only once the call is found in the
   transcript the daemon tracked for the session when the turn started,
   written during that turn, from the same folder (:func:`verify_batch`),
   and its copy deleted.

Copies and waiting deliveries live in memory, like held answers: a
restart loses them, and the day sweep deletes what is left on disk.

Daemon only.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import stat as _stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from telegram import (
    InputFile, InputMediaAudio, InputMediaDocument, InputMediaPhoto, InputMediaVideo,
)
from telegram.error import BadRequest, Forbidden

from aipager import audit as audit_mod
from aipager import bidi_guard, media_kind, safety, send_check, transcript_io, uploads
from aipager.bot.flood import FloodMuted
from aipager.bot.transport import utf16_len
from aipager.i18n import Msg

log = logging.getLogger(__name__)

#: How long a PreToolUse request waits for its PostToolUse.
REQUEST_TTL_SECONDS = 30 * 60
#: How many PreToolUse requests are kept per session (newest kept), and in
#: all: a socket writer can send any number of them (review 2026-10-18,
#: rev-iter4-001). Claude Code makes a call's PostToolUse right after its
#: PreToolUse, so a genuine call's request is always among the newest.
MAX_REQUESTS_PER_SESSION = 256
MAX_REQUESTS = 4096
#: How long a copy or a waiting delivery is kept before it is given up.
KEEP_SECONDS = 24 * 3600
#: Telegram's album and caption limits.
ALBUM_MAX_ITEMS = 10
#: How many turns' answers the outbox remembers (Outbox.note_answer).
ANSWERS_KEPT = 64
ALBUM_MAX_BYTES = send_check.FILE_MAX_BYTES
CAPTION_MAX = 1024
CAPTION_MARK = "💬"
ELLIPSIS = "…"

#: Album classes: photos and videos share an album; documents and audio
#: each only go with their own kind; an animation always goes alone.
_ALBUM_CLASS = {
    media_kind.METHOD_PHOTO: "visual",
    media_kind.METHOD_VIDEO: "visual",
    media_kind.METHOD_AUDIO: "audio",
    media_kind.METHOD_DOCUMENT: "document",
}
METHOD_MEDIA_GROUP = "media_group"

#: Why a file could not be sent, after the check (each has a line in the
#: chat, ``notify``).
CAUSE_TOO_BIG = "too_big"
CAUSE_GONE = "gone"
CAUSE_REFUSED = "refused"
CAUSE_NOT_ALLOWED = "not_allowed"
CAUSE_OTHER = "other"
CAUSE_EXPIRED = "expired"
#: The call could not be tied to a turn in the transcript (audit), and,
#: only when Claude's own transcript shows the call, its chat line.
CAUSE_UNVERIFIED = "unverified"

#: The upload's own timeouts: PTB's default write timeout (about 20 s) is
#: too short for a 50 MB file on a slow line.
FILE_SEND_WRITE_TIMEOUT = 300.0
FILE_SEND_READ_TIMEOUT = 60.0

#: The one line a file that could not be sent gets in the chat, by cause.
FAILED_LINES: dict[str, Msg] = {
    CAUSE_TOO_BIG: Msg(
        "outbox.failed.too_big", "⚠️ Couldn't send {name}: it is too big for Telegram.",
        note="A file Claude sent to this chat could not be delivered: Telegram's size "
             "limit. {name} is the file's name",
        eg={"name": "report.pdf"}),
    CAUSE_GONE: Msg(
        "outbox.failed.gone",
        "⚠️ Couldn't send {name}: the file was gone or changed before aipager could "
        "copy it.",
        note="A file Claude sent: it was deleted, moved or changed between Claude's "
             "request and aipager's copy of it",
        eg={"name": "report.pdf"}),
    CAUSE_REFUSED: Msg(
        "outbox.failed.refused", "⚠️ Couldn't send {name}: Telegram refused it.",
        note="A file Claude sent: Telegram answered with an error",
        eg={"name": "report.pdf"}),
    CAUSE_NOT_ALLOWED: Msg(
        "outbox.failed.not_allowed",
        "⚠️ Couldn't send {name}: it is no longer allowed to be sent.",
        note="A file Claude sent: aipager's second check, at the copy, refused it "
             "(it became a protected file, or is outside the person's folder)",
        eg={"name": "report.pdf"}),
    CAUSE_UNVERIFIED: Msg(
        "outbox.failed.unverified",
        "⚠️ Couldn't send {name}: aipager could not confirm that Claude sent it in "
        "this turn.",
        note="A file Claude really asked to send (its own record shows the request) "
             "was not sent, because aipager could not tie the request to the "
             "running turn. {name} is the file's name",
        eg={"name": "report.pdf"}),
    CAUSE_OTHER: Msg(
        "outbox.failed.other", "⚠️ Couldn't send {name}.",
        note="A file Claude sent could not be delivered, for another reason",
        eg={"name": "report.pdf"}),
}


def outbox_dir() -> Path:
    """Where the copies live (read late, so a test's redirect applies)."""
    from aipager import config
    return Path(config.OUTBOX_DIR)


class CopyFailed(Exception):
    """A file could not be copied: ``cause`` is one of the ``CAUSE_*``
    values, the message a short code for the log."""

    def __init__(self, cause: str, detail: str = "") -> None:
        super().__init__(f"{cause}: {detail}" if detail else cause)
        self.cause = cause


@dataclass
class Request:
    """A SendUserFile call as its PreToolUse showed it (what was checked)."""

    session: str
    tool_use_id: str
    files: list[str]
    caption: str | None
    display: str | None
    cwd: str | None
    agent_id: str
    created: float
    #: False when no PreToolUse was seen for it (taken from the PostToolUse).
    seen: bool = True


@dataclass
class Item:
    """One copied file, ready to send."""

    name: str
    path: Path
    size: int
    kind: str
    width: int | None
    height: int | None
    method: str


@dataclass
class Failure:
    """A file that could not be copied or sent."""

    name: str
    size: int | None
    cause: str


@dataclass
class Batch:
    """One SendUserFile call's copied files."""

    session: str
    caption: str | None
    display: str | None
    items: list[Item]
    agent_id: str
    created: float
    failures: list[Failure] = field(default_factory=list)
    #: The call it came from, as the daemon was told it: checked against
    #: the session's transcript before anything is sent (:func:`verify_batch`).
    tool_use_id: str = ""
    files: list[str] = field(default_factory=list)
    transcript_path: str = ""
    #: The prompt of the turn it was copied in (the reply target when the
    #: turn's own finish did not take it).
    prompt_id: int | None = None
    #: The folder the call named its files from, and the wall-clock start
    #: of the turn it was copied in: the transcript line must match both.
    cwd: str | None = None
    turn_wall: float = 0.0
    #: Nothing to send, only the chat lines of a call Claude's own
    #: transcript shows but that could not be tied to the turn (its
    #: ``failures`` name the files that transcript line lists): already
    #: looked for, never checked again.
    unconfirmed: bool = False
    #: Files of an album Telegram refused: each goes again on its own.
    alone: list[Item] = field(default_factory=list)


@dataclass
class Planned:
    """One Telegram send: a single method, or an album."""

    method: str
    items: list[Item]
    caption: str


@dataclass
class Pending:
    """A turn's files waiting to be delivered: for a mute to lift, or for
    the held answer they follow (``held_key``) to land."""

    session: str
    chat_id: int
    anchor: int | None
    held_key: str | None
    prompt_id: int | None
    batches: list[Batch]
    created: float
    audit: dict = field(default_factory=dict)


@dataclass
class _HooklessWait:
    """One session's running :meth:`Outbox.wait_hookless`. Joiners move
    *deadline* out, never past *start* plus HOOKLESS_MAX_STRETCH times
    their own wait; at most HOOKLESS_MAX_JOINERS join."""
    key: tuple[str, float]
    deadline: float
    task: asyncio.Task | None = None
    start: float = 0.0
    joiners: int = 0
    clock: Callable[[], float] = time.monotonic


# ---- the store -------------------------------------------------------------

class Outbox:
    """In-memory, like ``bot.held.HELD``."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self.requests: dict[tuple[str, str], Request] = {}
        #: Each session's running hookless-turn wait (:meth:`wait_hookless`).
        self.hookless_waits: dict[str, _HooklessWait] = {}
        self.in_flight: dict[str, set[asyncio.Task]] = {}
        self.batches: dict[str, list[Batch]] = {}
        self.pending: dict[int, list[Pending]] = {}
        #: Each session's newest delivery task (they run one at a time).
        self.deliveries: dict[str, asyncio.Task] = {}
        #: Copies a delivery waits for: their batch goes to that delivery
        #: (the task's result), never into the store for another to take.
        self.claimed: set[asyncio.Task] = set()
        #: (session, prompt id) -> the message the turn's files reply to
        #: (its answer), newest ANSWERS_KEPT: for a batch of that turn
        #: found only at a later finish.
        self.answers: dict[tuple[str, int], int] = {}

    def clear(self) -> None:
        self.requests.clear()
        self.hookless_waits.clear()
        self.in_flight.clear()
        self.batches.clear()
        self.pending.clear()
        self.deliveries.clear()
        self.answers.clear()
        self.claimed.clear()

    # delivery tasks ----------------------------------------------------------

    def run_delivery(self, session: str, work, keep: set | None = None) -> asyncio.Task:
        """Run ``await work()`` in a task, after the session's earlier
        delivery tasks are done: one at a time per session, in the order
        they were started. *keep* holds a strong reference until it ends."""
        prev = self.deliveries.get(session)

        async def _after_prev() -> None:
            if prev is not None and not prev.done():
                await asyncio.wait([prev])
            await work()

        task = asyncio.create_task(_after_prev())
        self.deliveries[session] = task
        if keep is not None:
            keep.add(task)
            task.add_done_callback(keep.discard)

        def _done(t: asyncio.Task) -> None:
            if self.deliveries.get(session) is t:
                del self.deliveries[session]
        task.add_done_callback(_done)
        return task

    def delivering(self, session: str) -> bool:
        task = self.deliveries.get(session)
        return task is not None and not task.done()

    async def settled(self, session: str) -> None:
        """Wait until the session's delivery tasks are all done."""
        while True:
            task = self.deliveries.get(session)
            if task is None or task.done():
                return
            await asyncio.wait([task])

    # requests -------------------------------------------------------------

    def record_request(self, session: str, tool_use_id: str, tool_input,
                       cwd: str | None, agent_id: str = "") -> Request | None:
        """Keep a PreToolUse request until its PostToolUse comes."""
        if not isinstance(tool_use_id, str) or not tool_use_id:
            return None
        files = safety.path_targets(send_check.SEND_TOOL, tool_input or {})
        if files is None:
            return None
        inp = tool_input if isinstance(tool_input, dict) else {}
        caption = inp.get("caption")
        display = inp.get("display")
        req = Request(session=session, tool_use_id=tool_use_id, files=list(files),
                      caption=caption if isinstance(caption, str) and caption else None,
                      display=display if isinstance(display, str) else None,
                      cwd=cwd if isinstance(cwd, str) and cwd else None,
                      agent_id=agent_id or "", created=self._clock())
        # Popped first, so the dict's order is the order of recording.
        self.requests.pop((session, tool_use_id), None)
        self.requests[(session, tool_use_id)] = req
        self._drop_old_requests()
        self._cap_requests(session)
        return req

    def take_request(self, session: str, tool_use_id) -> Request | None:
        if not isinstance(tool_use_id, str):
            return None
        return self.requests.pop((session, tool_use_id), None)

    def files_for_ran(self, session: str, tool_use_id, tool_input,
                      tool_response, cwd: str | None) -> Request | None:
        """What a PostToolUse for SendUserFile is to copy: its PreToolUse
        request (the input that was checked), else its own ``tool_input``
        (a restart or a lost datagram in between). ``tool_response`` is
        Claude Code's output, never the authority: its paths are not
        used. None when there is no readable file list."""
        del tool_response  # never trusted (see the docstring)
        req = self.take_request(session, tool_use_id)
        if req is not None:
            return req
        files = safety.path_targets(send_check.SEND_TOOL, tool_input or {})
        if files is None:
            return None
        inp = tool_input if isinstance(tool_input, dict) else {}
        caption = inp.get("caption")
        display = inp.get("display")
        return Request(session=session, tool_use_id=str(tool_use_id or ""),
                       files=list(files),
                       caption=caption if isinstance(caption, str) and caption else None,
                       display=display if isinstance(display, str) else None,
                       cwd=cwd if isinstance(cwd, str) and cwd else None,
                       agent_id="", created=self._clock(), seen=False)

    def _drop_old_requests(self) -> None:
        now = self._clock()
        for key in [k for k, r in self.requests.items()
                    if now - r.created > REQUEST_TTL_SECONDS]:
            del self.requests[key]

    def _cap_requests(self, session: str) -> None:
        """Keep the newest MAX_REQUESTS_PER_SESSION of *session*'s requests
        and the newest MAX_REQUESTS in all."""
        mine = [k for k in self.requests if k[0] == session]
        extra = len(mine) - MAX_REQUESTS_PER_SESSION
        if extra > 0:
            for key in mine[:extra]:
                del self.requests[key]
            log.warning("turn files: %d older requests of %s were dropped "
                        "(the newest %d are kept)", extra, session,
                        MAX_REQUESTS_PER_SESSION)
        extra = len(self.requests) - MAX_REQUESTS
        if extra > 0:
            for key in list(self.requests)[:extra]:
                del self.requests[key]
            log.warning("turn files: %d older requests were dropped (the "
                        "newest %d are kept)", extra, MAX_REQUESTS)

    # hookless turns --------------------------------------------------------

    async def wait_hookless(self, session: str, path: str, since: float,
                            wait: float | None = None) -> bool | None:
        """:func:`wait_hookless_turn`, at most one per session at a time
        (review 2026-10-18, rev-iter4-001): a call for the same transcript
        and turn end while one runs joins it (its deadline moves out to
        this call's own, so a joiner waits at least as long as alone,
        though never past the wait's start plus HOOKLESS_MAX_STRETCH
        times its own wait: 40 s with the default TRANSCRIPT_WAIT_SECONDS,
        so one joining within its own wait of the start is never cut
        short), and one for another waits until it is done, then starts
        its own. So any number of reports costs one re-read loop per
        session, and a stream of them cannot keep it (and the copies
        joined to it) running (rev-iter5-001).
        None, at once, for a call past HOOKLESS_MAX_JOINERS joiners: it
        is treated as a wait that found nothing, with nothing read."""
        wait = TRANSCRIPT_WAIT_SECONDS if wait is None else wait
        key = (path, since)
        while True:
            cur = self.hookless_waits.get(session)
            if cur is None or cur.task is None or cur.task.done():
                break
            if cur.key == key:
                if cur.joiners >= HOOKLESS_MAX_JOINERS:
                    log.warning("turn files: more than %d reports joined "
                                "the transcript wait of %s, one was dropped",
                                HOOKLESS_MAX_JOINERS, session)
                    return None
                cur.joiners += 1
                own = min(self._clock() + wait,
                          cur.start + HOOKLESS_MAX_STRETCH * wait)
                cur.deadline = max(cur.deadline, own)
                return await asyncio.shield(cur.task)
            await asyncio.wait([cur.task])
        start = self._clock()
        entry = _HooklessWait(key=key, deadline=start + wait, start=start,
                              clock=self._clock)
        entry.task = asyncio.create_task(_poll_hookless(path, since, entry))
        self.hookless_waits[session] = entry

        def _done(t: asyncio.Task) -> None:
            if not t.cancelled():
                t.exception()       # retrieved, even with no awaiter left
            if self.hookless_waits.get(session) is entry:
                del self.hookless_waits[session]
        entry.task.add_done_callback(_done)
        return await asyncio.shield(entry.task)

    # copies in flight ------------------------------------------------------

    def track(self, session: str, task: asyncio.Task) -> None:
        tasks = self.in_flight.setdefault(session, set())
        tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            tasks.discard(t)
            if not tasks and self.in_flight.get(session) is tasks:
                del self.in_flight[session]
        task.add_done_callback(_done)

    async def wait_in_flight(self, session: str, timeout: float = 30.0) -> None:
        """Wait (at most *timeout* seconds) for this session's copies."""
        await self.wait_tasks(list(self.in_flight.get(session, ())), timeout)

    async def wait_tasks(self, tasks: list[asyncio.Task],
                         timeout: float = 30.0) -> None:
        """Wait (at most *timeout* seconds) for these copies."""
        if not tasks:
            return
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            log.warning("turn files: %d copies still running after %.0fs",
                        len(pending), timeout)

    # batches ---------------------------------------------------------------

    def add_batch(self, batch: Batch) -> None:
        if batch.items or batch.failures:
            self.batches.setdefault(batch.session, []).append(batch)

    def take_batches(self, session: str) -> list[Batch]:
        return self.batches.pop(session, [])

    def claim_copies(self, session: str) -> list[asyncio.Task]:
        """The session's copies still running, claimed for one delivery:
        each one's batch is that delivery's alone (:meth:`finish_copy`)."""
        tasks = [t for t in self.in_flight.get(session, ())
                 if not t.done() and t not in self.claimed]
        self.claimed.update(tasks)
        return tasks

    def unclaim(self, tasks) -> None:
        """Copies a delivery gave up waiting for: their batch goes into the
        store when they end (an orphan, for the monitor's flush)."""
        for t in tasks:
            self.claimed.discard(t)

    def finish_copy(self, batch: Batch) -> None:
        """A copy ended: its batch goes into the store, unless a delivery
        claimed the copy and takes the batch from the task itself."""
        task = None
        try:
            task = asyncio.current_task()
        except RuntimeError:
            pass
        if task is not None and task in self.claimed:
            return
        self.add_batch(batch)

    def note_answer(self, session: str, prompt_id, anchor) -> None:
        """The files of the turn of *prompt_id* reply to *anchor*."""
        if type(prompt_id) is not int or type(anchor) is not int or anchor <= 0:
            return
        key = (session, prompt_id)
        self.answers.pop(key, None)
        self.answers[key] = anchor
        while len(self.answers) > ANSWERS_KEPT:
            del self.answers[next(iter(self.answers))]

    def answer_for(self, session: str, prompt_id) -> int | None:
        """The message the files of the turn of *prompt_id* reply to, when
        known (:meth:`note_answer`)."""
        if type(prompt_id) is not int:
            return None
        return self.answers.get((session, prompt_id))

    def has_batches(self, session: str) -> bool:
        return bool(self.batches.get(session)) or bool(self.in_flight.get(session))

    # waiting deliveries ----------------------------------------------------

    def queue(self, pending: Pending) -> None:
        self.pending.setdefault(pending.chat_id, []).append(pending)

    def answer_landed(self, held_key: str, message_id: int) -> None:
        """The held answer *held_key* was sent as *message_id*: the files
        that wait for it reply to it."""
        for items in self.pending.values():
            for p in items:
                if p.held_key == held_key:
                    p.held_key = None
                    p.anchor = message_id
                    self.note_answer(p.session, p.prompt_id, message_id)

    def answer_gone(self, held_key: str) -> None:
        """The held answer *held_key* will never be sent: its files reply
        to the prompt."""
        for items in self.pending.values():
            for p in items:
                if p.held_key == held_key:
                    p.held_key = None
                    p.anchor = p.prompt_id

    def due(self, chat_id: int, session: str | None = None) -> list[Pending]:
        """The deliveries of *chat_id* (of one session when given) whose
        anchor is known, oldest first, taken out of the store. A session's
        deliveries keep their order: one still waiting for its held answer
        keeps every later one of that session waiting too."""
        items = self.pending.get(chat_id) or []
        blocked: set[str] = set()
        out = []
        for p in items:
            if session is not None and p.session != session:
                continue
            if p.held_key is not None:
                blocked.add(p.session)
            elif p.session not in blocked:
                out.append(p)
        taken = {id(p) for p in out}
        rest = [p for p in items if id(p) not in taken]
        if rest:
            self.pending[chat_id] = rest
        else:
            self.pending.pop(chat_id, None)
        return out

    def has_pending(self, session: str) -> bool:
        return any(p.session == session for items in self.pending.values()
                   for p in items)

    def requeue_front(self, pending: Pending) -> None:
        self.pending.setdefault(pending.chat_id, []).insert(0, pending)

    def requeue_after(self, first: Pending, rest: list[Pending]) -> None:
        """Put *rest* back right after *first* (already back in the store),
        in their order; at the front when *first* is not there. All are
        deliveries of one chat (:meth:`due` takes them by chat)."""
        if not rest:
            return
        items = self.pending.setdefault(first.chat_id, [])
        at = next((i + 1 for i, p in enumerate(items) if p is first), 0)
        items[at:at] = rest

    # the day sweep ---------------------------------------------------------

    def sweep(self, now: float | None = None) -> list[Pending]:
        """Give up deliveries and batches older than a day (returned, so
        the caller audits them) and delete copies older than a day."""
        now = self._clock() if now is None else now
        expired: list[Pending] = []
        for chat_id in list(self.pending):
            keep = []
            for p in self.pending[chat_id]:
                (expired if now - p.created > KEEP_SECONDS else keep).append(p)
            if keep:
                self.pending[chat_id] = keep
            else:
                del self.pending[chat_id]
        for session in list(self.batches):
            keep_b = []
            for b in self.batches[session]:
                if now - b.created > KEEP_SECONDS:
                    expired.append(Pending(session=session, chat_id=0, anchor=None,
                                           held_key=None, prompt_id=None,
                                           batches=[b], created=b.created))
                else:
                    keep_b.append(b)
            if keep_b:
                self.batches[session] = keep_b
            else:
                del self.batches[session]
        self._drop_old_requests()
        for p in expired:
            for b in p.batches:
                for item in b.items:
                    delete_copy(item)
        sweep_disk()
        return expired


OUTBOX = Outbox()


def task_batch(task: asyncio.Task) -> Batch | None:
    """The batch a finished copy task made, or None (still running,
    cancelled, failed, or no batch). A copy that raised is logged with
    its exception."""
    if not task.done() or task.cancelled():
        return None
    exc = task.exception()
    if exc is not None:
        log.warning("turn files: a copy failed", exc_info=exc)
        return None
    result = task.result()
    return result if isinstance(result, Batch) else None


def sweep_disk(now: float | None = None) -> int:
    """Delete outbox files and empty chat folders older than a day (wall
    clock, from their mtime). Never follows a link. Returns how many files
    went."""
    base = outbox_dir()
    now = time.time() if now is None else now
    removed = 0
    try:
        folders = list(os.scandir(base))
    except OSError:
        return 0
    for folder in folders:
        try:
            if not folder.is_dir(follow_symlinks=False):
                continue
            entries = list(os.scandir(folder.path))
        except OSError:
            continue
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
                if now - st.st_mtime > KEEP_SECONDS:
                    os.unlink(entry.path)
                    removed += 1
            except OSError:
                continue
        try:
            if not os.listdir(folder.path) and \
                    now - folder.stat(follow_symlinks=False).st_mtime > KEEP_SECONDS:
                os.rmdir(folder.path)
        except OSError:
            pass
    return removed


def delete_copy(item: Item) -> None:
    try:
        os.unlink(item.path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("turn file copy not deleted: %s", e)


# ---- the copy ----------------------------------------------------------------

def shown_name(entry: str) -> str:
    """The name a file goes to the chat under: its base name as Claude
    gave it, any direction control shown as a visible marker."""
    name = os.path.basename(str(entry).rstrip("/")) or "file"
    return bidi_guard.reveal(name)[:200]


#: The copy's name on disk, in UTF-8 bytes: a file system's 255 less room
#: for the ``-2`` ... ``-99999`` a name clash adds (``uploads.reserve_file``).
DISK_NAME_MAX_BYTES = 255 - 8


def _cut_utf8(text: str, limit: int) -> str:
    """*text* cut to at most *limit* UTF-8 bytes, on a character boundary."""
    return text.encode("utf-8")[:max(limit, 0)].decode("utf-8", "ignore")


def disk_name(name: str, limit: int = DISK_NAME_MAX_BYTES) -> str:
    """The name a copy gets in the outbox folder: *name* within *limit*
    UTF-8 bytes (a 200-character name of 3-byte letters is 600 bytes, and
    the file system refuses it), cut on a character boundary, its suffix
    kept when it is short."""
    if len(name.encode("utf-8")) <= limit:
        return name
    stem, suffix = os.path.splitext(name)
    if not stem or len(suffix.encode("utf-8")) > 16:
        stem, suffix = name, ""
    cut = _cut_utf8(stem, limit - len(suffix.encode("utf-8"))) + suffix
    return cut if cut.strip(".") else "file"


def allowed_root_for(snapshot, cwd: str | None) -> tuple[bool, str | None]:
    """``(bound, root)``: whether the session's snapshot holds it to a
    members' root, and the one folder it may send from (None: nothing)."""
    root = snapshot.get("root") if isinstance(snapshot, dict) else None
    if root is None:
        return False, None
    from aipager.dtach import enforce
    return True, enforce._send_root(cwd, root, False, False)


def _same_file(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino, a.st_size) == (b.st_dev, b.st_ino, b.st_size)


def _opened_path(fd: int) -> str | None:
    """Where an open file really is (Linux's ``/proc/self/fd``, macOS's
    ``F_GETPATH``), or None when unknown."""
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        pass
    try:
        import fcntl
        getpath = getattr(fcntl, "F_GETPATH", None)
        if getpath is None:
            return None
        raw = fcntl.fcntl(fd, getpath, b"\0" * 1024)
        return os.fsdecode(raw.split(b"\0", 1)[0]) or None
    except (OSError, ImportError, ValueError):
        return None


def _copy_failed_for(code: str) -> CopyFailed:
    if code == send_check.CODE_TOO_BIG:
        return CopyFailed(CAUSE_TOO_BIG, code)
    if code in (send_check.CODE_MISSING, send_check.CODE_UNREADABLE):
        return CopyFailed(CAUSE_GONE, code)
    return CopyFailed(CAUSE_NOT_ALLOWED, code)


def copy_one(entry: str, cwd: str | None, chat_id: int, display: str | None,
             *, bound: bool = False, allowed_root: str | None = None) -> Item:
    """Check one file again and copy it into the chat's outbox folder.
    Raises :class:`CopyFailed`. Blocking: run it in a thread.

    The path is resolved ONCE. The floor, the file checks and the root are
    judged on that one resolution (``real``), ``real`` is what is opened
    (without following a link), and the open file must be the one found
    there (``fstat``: same file, regular, one link, size) and still be at
    ``real`` (``/proc/self/fd``), so a link or folder swapped at any point
    after the resolution sends nothing (review 2026-10-17, rev-iter1-001)."""
    entry = safety._js_trim(entry)
    if not isinstance(entry, str) or not entry or "\x00" in entry:
        raise CopyFailed(CAUSE_NOT_ALLOWED, "unreadable-path")
    spelled = safety._norm(entry, cwd)
    real = safety._realpath(spelled)
    try:
        before = os.lstat(real)
    except FileNotFoundError as exc:
        raise CopyFailed(CAUSE_GONE, "no-such-file") from exc
    except OSError as exc:
        raise CopyFailed(CAUSE_GONE, str(exc)) from exc
    code = send_check.check_resolved(spelled, real)
    if code is not None:
        raise _copy_failed_for(code)
    if bound and not send_check.inside_root_resolved(
            spelled, real, send_check.root_set(allowed_root)):
        raise CopyFailed(CAUSE_NOT_ALLOWED, "outside-root")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(real, flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            raise CopyFailed(CAUSE_NOT_ALLOWED, "became-a-link") from exc
        raise CopyFailed(CAUSE_GONE, str(exc)) from exc
    dest: Path | None = None
    try:
        st = os.fstat(fd)
        code = send_check.stat_code(st)
        if code is not None:
            raise _copy_failed_for(code)
        if not _same_file(st, before):
            raise CopyFailed(CAUSE_GONE, "changed-after-check")
        # Opened where it was checked: a folder on the way swapped for a
        # link after the resolution would lead elsewhere.
        opened = _opened_path(fd)
        if opened is not None and safety._fold(opened) != safety._fold(real):
            raise CopyFailed(CAUSE_GONE, "moved-after-check")
        folder = uploads.ensure_chat_folder(outbox_dir(), chat_id)
        name = shown_name(entry)
        dest = uploads.reserve_file(folder, disk_name(name))
        out = os.open(dest, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
                      | getattr(os, "O_CLOEXEC", 0))
        copied = 0
        try:
            with os.fdopen(fd, "rb", closefd=False) as src, \
                    os.fdopen(out, "wb", closefd=True) as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > st.st_size:
                        break
                    dst.write(chunk)
        except OSError as exc:
            raise CopyFailed(CAUSE_GONE, str(exc)) from exc
        if copied != st.st_size:
            raise CopyFailed(CAUSE_GONE, "changed-while-copied")
        uploads.seal_file(dest)
    except CopyFailed:
        if dest is not None:
            _unlink_quiet(dest)
        raise
    except uploads.UnsafeUploadFolder as exc:
        raise CopyFailed(CAUSE_OTHER, f"unsafe-outbox-folder:{exc.args}") from exc
    except OSError as exc:
        if dest is not None:
            _unlink_quiet(dest)
        raise CopyFailed(CAUSE_OTHER, str(exc)) from exc
    finally:
        os.close(fd)
    kind, w, h = media_kind.probe(str(dest))
    method = media_kind.choose_method(kind, w, h, st.st_size, display)
    return Item(name=name, path=dest, size=st.st_size, kind=kind, width=w,
                height=h, method=method)


def _unlink_quiet(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _entry_size(entry: str, cwd: str | None) -> int | None:
    try:
        return os.stat(safety._realpath(safety._norm(entry, cwd))).st_size
    except (OSError, ValueError, TypeError):
        return None


def copy_batch(session: str, chat_id: int, files: list[str], cwd: str | None,
               caption: str | None, display: str | None, agent_id: str = "",
               *, bound: bool = False, allowed_root: str | None = None,
               tool_use_id: str = "", transcript_path: str = "",
               prompt_id: int | None = None, turn_wall: float = 0.0,
               clock=time.monotonic) -> Batch:
    """Copy every file of one call, in order (blocking: run it in a
    thread). A file that fails is a :class:`Failure` of the batch."""
    batch = Batch(session=session, caption=caption, display=display, items=[],
                  agent_id=agent_id, created=clock(), tool_use_id=tool_use_id,
                  files=list(files), transcript_path=transcript_path,
                  prompt_id=prompt_id, cwd=cwd, turn_wall=turn_wall)
    for entry in files:
        try:
            batch.items.append(copy_one(entry, cwd, chat_id, display, bound=bound,
                                        allowed_root=allowed_root))
            log.info("turn file copied: %s", shown_name(entry))
        except CopyFailed as exc:
            log.warning("turn file failed: %s (%s)", shown_name(entry), exc)
            batch.failures.append(Failure(shown_name(entry), _entry_size(entry, cwd),
                                          exc.cause))
    return batch


# ---- the call in the transcript ----------------------------------------------
#
# The control socket can be written by any local process, so a datagram
# alone never sends a file: the call it names must be in the session's
# transcript, which only Claude Code writes, as a SendUserFile ``tool_use``
# with that id and that file list (review 2026-10-17, rev-iter1-002),
# written during the turn the batch was copied in (its ``timestamp``) from
# the batch's folder (its ``cwd``), so an old call replayed later, or one
# re-aimed at another folder, matches nothing (review 2026-10-18,
# rev-iter2-001). The transcript is the one the daemon tracked for the
# session when that turn started (``Batch.transcript_path``), never one a
# later datagram names.
# Claude Code writes its transcript lazily (after the tool-result round),
# so the check waits for it, at most TRANSCRIPT_WAIT_SECONDS; a call not
# found by then is not sent (fail closed) and each of its files gets a
# FileFailed audit record with cause "unverified".

#: How long a delivery waits for the call to appear in the transcript.
TRANSCRIPT_WAIT_SECONDS = 20.0
TRANSCRIPT_POLL_SECONDS = 0.25
#: How far reports joining a hookless-turn wait (Outbox.wait_hookless) can
#: move its end: its start plus this many of the joiner's own wait
#: (TRANSCRIPT_WAIT_SECONDS unless a test passes another). And how
#: many may join one wait; any more are treated as a wait that found
#: nothing (review 2026-10-18, rev-iter5-001).
HOOKLESS_MAX_STRETCH = 2
HOOKLESS_MAX_JOINERS = MAX_REQUESTS_PER_SESSION
#: How much of a transcript's end is read (the call is from this turn).
TRANSCRIPT_TAIL_BYTES = 64 * 1024 * 1024
#: How far before the turn's start a call's timestamp may read (clock
#: rounding: Claude Code and the daemon share the machine's clock).
TRANSCRIPT_CLOCK_SLACK_SECONDS = 2.0

_AGENT_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,128}\Z")


def _transcript_roots() -> list[str]:
    """The folders Claude Code keeps transcripts in, resolved: ``projects``
    under ``~/.claude``, under this process's ``$CLAUDE_CONFIG_DIR`` when it
    is absolute, and the one the daemon's sessions use (aipager's daemon.env
    or a settings ``env`` block can move it: :mod:`aipager.claude_paths`)
    when an absolute ``CLAUDE_CONFIG_DIR`` decides it. A relative value adds
    no folder."""
    from aipager import claude_paths

    roots = [os.path.expanduser("~/.claude/projects")]
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env and os.path.isabs(env):
        roots.append(os.path.join(env, "projects"))
    try:
        paths = claude_paths.for_sessions()
        if paths.from_env and not paths.relative:
            roots.append(str(paths.projects))
    except Exception:
        pass
    return list(dict.fromkeys(safety._realpath(r) for r in roots))


def transcript_allowed(path: str) -> bool:
    """True when *path* can be a transcript Claude Code wrote for this OS
    user: a ``.jsonl`` regular file under a transcript folder (symlinks
    resolved), owned by the daemon's own user. A datagram names the
    transcript too, so a path elsewhere (a file another user planted) is
    never read as one."""
    return _allowed_transcript(path) is not None


def _allowed_transcript(path: str) -> str | None:
    """:func:`transcript_allowed`'s resolved path (the one to read), or None."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    real = safety._realpath(os.path.abspath(path))
    if not real.endswith(".jsonl"):
        return None
    if not any(safety._under(real, root) and real != root
               for root in _transcript_roots()):
        return None
    try:
        st = os.stat(real)
    except OSError:
        return None
    if not _stat.S_ISREG(st.st_mode) or st.st_uid != _own_uid():
        return None
    return real


def _own_uid() -> int:
    """The daemon's own user id (a seam for the test of another owner)."""
    return os.geteuid()


def transcript_candidates(transcript_path: str, agent_id: str) -> list[str]:
    """The files a call can be written in: the session's transcript, and
    for a subagent's call its own transcript in ``subagents/``."""
    out = [transcript_path] if transcript_path else []
    if transcript_path and agent_id and _AGENT_ID_RE.match(agent_id):
        base = transcript_path[:-len(".jsonl")] if transcript_path.endswith(
            ".jsonl") else transcript_path
        name = f"agent-{agent_id}.jsonl"
        out.append(os.path.join(base, "subagents", name))
        out.append(os.path.join(os.path.dirname(transcript_path), "subagents", name))
    return out


_ISO_STAMP_RE = re.compile(
    r"\A(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d{1,32}))?"
    r"(Z|z|[+-]\d{2}:?\d{2})?\Z")


def line_wall(entry: dict) -> float | None:
    """A transcript line's ``timestamp`` (ISO 8601, as Claude Code writes
    it) as a Unix time, or None when it has none or it cannot be read.
    Any length of fraction and a ``Z`` or ``+HHMM`` suffix read the same
    on every supported Python (3.10's ``fromisoformat`` takes neither)."""
    from datetime import datetime, timezone
    raw = entry.get("timestamp")
    if not isinstance(raw, str) or not raw or len(raw) > 64:
        return None
    m = _ISO_STAMP_RE.match(raw)
    if m is None:
        return None
    base, frac, zone = m.groups()
    text = base + "." + (frac or "0")[:6].ljust(6, "0")
    if zone and zone not in ("Z", "z"):
        text += zone if ":" in zone else zone[:3] + ":" + zone[3:]
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    try:
        return stamp.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _same_folder(a, b) -> bool:
    return (isinstance(a, str) and isinstance(b, str) and bool(a) and bool(b)
            and os.path.normpath(a) == os.path.normpath(b))


def _line_in_turn(entry: dict, cwd: str | None, since: float) -> bool:
    """The line was written from *cwd*, at or after *since* (the turn's
    start, less the clock slack)."""
    if not _same_folder(entry.get("cwd"), cwd):
        return False
    wall = line_wall(entry)
    return (wall is not None and since > 0
            and wall >= since - TRANSCRIPT_CLOCK_SLACK_SECONDS)


def _block_matches(block, tool_use_id: str, files: list[str]) -> bool:
    if not isinstance(block, dict) or block.get("type") != "tool_use":
        return False
    if block.get("id") != tool_use_id or block.get("name") != send_check.SEND_TOOL:
        return False
    listed = safety.path_targets(send_check.SEND_TOOL, block.get("input") or {})
    return listed is not None and list(listed) == list(files)


def _tail_lines(fh):
    """The complete lines of the last TRANSCRIPT_TAIL_BYTES of *fh* (a cut
    first line left out), in bounded pieces: image data dropped, a line
    too long skipped (:mod:`aipager.transcript_io`, roadmap 8.175)."""
    size = os.fstat(fh.fileno()).st_size
    start = max(0, size - TRANSCRIPT_TAIL_BYTES)
    for _end, line in transcript_io.iter_forward(fh, start, budget=None, cut=start > 0):
        if line is not None:
            yield line


def call_in_transcript(path: str, tool_use_id: str, files: list[str],
                       cwd: str | None, since: float) -> bool:
    """True when the transcript at *path* holds a SendUserFile ``tool_use``
    with this id and exactly these files, on an assistant line written
    from *cwd* no earlier than *since* (the turn's start, wall clock).
    Reads at most the file's last TRANSCRIPT_TAIL_BYTES; never raises."""
    real = _allowed_transcript(path) if tool_use_id and files else None
    if real is None:
        return False
    needle = json_needle(tool_use_id)
    try:
        with open(real, "rb", opener=_open_no_follow) as fh:
            for line in _tail_lines(fh):
                if needle not in line:
                    continue
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                message = entry.get("message") if isinstance(entry, dict) else None
                if (not isinstance(entry, dict) or entry.get("type") != "assistant"
                        or not isinstance(message, dict)
                        or not _line_in_turn(entry, cwd, since)):
                    continue
                content = message.get("content")
                if isinstance(content, list) and any(
                        _block_matches(b, tool_use_id, files) for b in content):
                    return True
    except OSError:
        return False
    return False


#: How Claude Code begins the text of the message it adds when a Stop hook
#: blocks the stop (``Stop hook feedback:`` and the hook's words, an
#: ``isMeta`` user line): the turn goes on with no UserPromptSubmit.
#: (Claude Code's own text, matched, never shown: kept as bytes.)
_STOP_FEEDBACK = b"Stop hook feedback:"
STOP_FEEDBACK_PREFIX = _STOP_FEEDBACK.decode()
_HOOKLESS_NEEDLES = (b'"queue-operation"', _STOP_FEEDBACK)


def _tail_entries(path: str, needles: tuple[bytes, ...]):
    """The JSON objects of the lines in the last TRANSCRIPT_TAIL_BYTES of
    the transcript at *path* (only an allowed one, see
    :func:`transcript_allowed`, opened with no link followed) holding one
    of *needles*, in file order. Nothing when it cannot be read."""
    real = _allowed_transcript(path)
    if real is None:
        return
    try:
        with open(real, "rb", opener=_open_no_follow) as fh:
            for line in _tail_lines(fh):
                if not any(n in line for n in needles):
                    continue
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(entry, dict):
                    yield entry
    except OSError:
        return


def _starts_hookless_turn(entry: dict) -> bool:
    """A line Claude Code writes as it starts a turn that fires no
    UserPromptSubmit: the ``dequeue`` of a queued message it takes as its
    next prompt, or the feedback of a Stop hook that blocked the stop."""
    etype = entry.get("type")
    if etype == "queue-operation":
        return entry.get("operation") == "dequeue"
    if etype != "user" or entry.get("isMeta") is not True:
        return False
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list) and content and isinstance(content[0], dict):
        content = content[0].get("text")
    return isinstance(content, str) and content.startswith(STOP_FEEDBACK_PREFIX)


def hookless_turn_started(path: str, since: float) -> bool:
    """True when the transcript at *path* shows Claude Code starting a turn
    with no prompt hook (:func:`_starts_hookless_turn`) at or after
    *since* (when the last turn ended, less the clock slack). Only Claude
    Code writes that file: a datagram cannot make this true. Never
    raises."""
    if not path or not since > 0:
        return False
    for entry in _tail_entries(path, _HOOKLESS_NEEDLES):
        if not _starts_hookless_turn(entry):
            continue
        wall = line_wall(entry)
        if wall is not None and wall >= since - TRANSCRIPT_CLOCK_SLACK_SECONDS:
            return True
    return False


async def wait_hookless_turn(path: str, since: float,
                             wait: float | None = None) -> bool:
    """:func:`hookless_turn_started`, waiting for it at most
    TRANSCRIPT_WAIT_SECONDS (read on each call)."""
    wait = TRANSCRIPT_WAIT_SECONDS if wait is None else wait
    entry = _HooklessWait(key=(path, since), deadline=time.monotonic() + wait)
    return await _poll_hookless(path, since, entry)


async def _poll_hookless(path: str, since: float, entry: _HooklessWait) -> bool:
    """Re-read until the start shows or ``entry.deadline`` (which a joiner
    may move later) has passed."""
    while True:
        if await asyncio.to_thread(hookless_turn_started, path, since):
            return True
        if entry.clock() >= entry.deadline:
            return False
        await asyncio.sleep(TRANSCRIPT_POLL_SECONDS)


def transcript_call_files(transcript_path: str, agent_id: str,
                          tool_use_id: str, since: float) -> list[str] | None:
    """The files Claude's own SendUserFile call *tool_use_id* lists, from
    an assistant line written at or after *since* (less the clock slack)
    in the session's transcript or the agent's own beside it; None when
    there is no such line. The names a chat line may show for a call that
    could not be tied to its turn: they come from Claude Code's record,
    never from a datagram. Never raises."""
    if not isinstance(tool_use_id, str) or not tool_use_id or not since > 0:
        return None
    needle = json_needle(tool_use_id)
    for path in transcript_candidates(transcript_path, agent_id):
        for entry in _tail_entries(path, (needle,)):
            message = entry.get("message")
            if entry.get("type") != "assistant" or not isinstance(message, dict):
                continue
            wall = line_wall(entry)
            if wall is None or wall < since - TRANSCRIPT_CLOCK_SLACK_SECONDS:
                continue
            content = message.get("content")
            for block in content if isinstance(content, list) else ():
                if (isinstance(block, dict) and block.get("type") == "tool_use"
                        and block.get("id") == tool_use_id
                        and block.get("name") == send_check.SEND_TOOL):
                    listed = safety.path_targets(send_check.SEND_TOOL,
                                                 block.get("input") or {})
                    if listed:
                        return list(listed)
    return None


def unconfirmed_batch(session: str, names: list[str], *, prompt_id=None,
                      tool_use_id: str = "") -> Batch:
    """A batch with nothing to send: one chat line per file a call Claude
    really made lists (:func:`transcript_call_files`), saying it was not
    sent (at most 100)."""
    return Batch(session=session, caption=None, display=None, items=[],
                 agent_id="", created=time.monotonic(),
                 failures=[Failure(shown_name(n), None, CAUSE_UNVERIFIED)
                           for n in names[:100]],
                 tool_use_id=tool_use_id, prompt_id=prompt_id,
                 unconfirmed=True)


def _open_no_follow(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0))


def json_needle(text: str) -> bytes:
    """*text* as it appears inside a JSON string (quotes included)."""
    return json.dumps(text).encode("utf-8")


def batch_in_transcript(batch: Batch) -> bool:
    """One look: is *batch*'s call in the transcript the daemon tracked
    for its session when the turn started (or, for a subagent's call, in
    that agent's own transcript beside it), from this turn and folder?"""
    paths = transcript_candidates(batch.transcript_path, batch.agent_id)
    return any(call_in_transcript(p, batch.tool_use_id, batch.files, batch.cwd,
                                  batch.turn_wall) for p in paths)


async def verify_batch(batch: Batch, wait: float | None = None) -> bool:
    """Wait (at most TRANSCRIPT_WAIT_SECONDS, read on each call so a test
    can lower it through the module) for *batch*'s call to show in the
    transcript."""
    wait = TRANSCRIPT_WAIT_SECONDS if wait is None else wait
    deadline = time.monotonic() + wait
    while True:
        if await asyncio.to_thread(batch_in_transcript, batch):
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(TRANSCRIPT_POLL_SECONDS)


# ---- sorting and captions --------------------------------------------------

def caption_for(label: str, caption: str | None, first: bool) -> str:
    """``💬 <label>``, then Claude's caption on the next line for the
    batch's first send; at most 1,024 UTF-16 units, cut at the last
    whitespace with "…". Plain text."""
    text = f"{CAPTION_MARK} {label}"
    if first and caption:
        text += "\n" + caption
    if utf16_len(text) <= CAPTION_MAX:
        return text
    budget = CAPTION_MAX - utf16_len(ELLIPSIS)
    cut = ""
    used = 0
    for ch in text:
        size = utf16_len(ch)
        if used + size > budget:
            break
        cut += ch
        used += size
    space = max(cut.rfind(" "), cut.rfind("\n"), cut.rfind("\t"))
    if space > len(CAPTION_MARK):
        cut = cut[:space]
    return cut.rstrip() + ELLIPSIS


def _chunks(items: list[Item]) -> list[list[Item]]:
    """*items* (one album class) in chunks of at most 10 items and 50 MiB,
    as even as they can be: 11 items are 6 + 5, never 10 + 1."""
    n = len(items)
    k = -(-n // ALBUM_MAX_ITEMS)
    while True:
        base, extra = divmod(n, k)
        out, i = [], 0
        for c in range(k):
            size = base + (1 if c < extra else 0)
            out.append(items[i:i + size])
            i += size
        if k >= n or all(sum(it.size for it in chunk) <= ALBUM_MAX_BYTES
                         for chunk in out):
            return out
        k += 1


def plan_sends(items: list[Item], label: str, caption: str | None,
               alone: list[Item] | None = None) -> list[Planned]:
    """The Telegram sends for one batch's files, in the order Claude gave
    them: albums by class (photo + video, audio, document), classes in the
    order of their first file, an animation, and any file in *alone*,
    always on its own. Each send's first item carries the caption;
    Claude's caption only the first send's."""
    groups: list[list[Item]] = []
    by_class: dict[str, list[Item]] = {}
    for item in items:
        cls = _ALBUM_CLASS.get(item.method)
        if cls is None or item in (alone or ()):    # alone, where it is
            groups.append([item])
            continue
        if cls not in by_class:
            by_class[cls] = []
            groups.append(by_class[cls])
        by_class[cls].append(item)
    planned: list[Planned] = []
    for group in groups:
        for chunk in _chunks(group):
            method = chunk[0].method if len(chunk) == 1 else METHOD_MEDIA_GROUP
            planned.append(Planned(method=method, items=chunk,
                                   caption=caption_for(label, caption, not planned)))
    return planned


# ---- the audit ----------------------------------------------------------------

ACTION_SENT = "FileSent"
ACTION_REFUSED = "FileRefused"
ACTION_FAILED = "FileFailed"


def audit_file(ctx: dict, action: str, name: str, size: int | None = None,
               reason: str = "") -> None:
    """One audit record for one file. *ctx*: ``session``, ``label``,
    ``user_id``, ``username``, ``scope_label``, ``scope_chat_id``."""
    try:
        audit_mod.append(
            session=ctx.get("session", ""), label=ctx.get("label", ""),
            action=action, tool=send_check.SEND_TOOL, summary=name,
            user_id=ctx.get("user_id"), username=ctx.get("username", ""),
            scope_label=ctx.get("scope_label", ""),
            scope_chat_id=ctx.get("scope_chat_id"),
            denied=action == ACTION_REFUSED, reason=reason,
            file_name=name or "?", file_size=size)
    except Exception:
        log.exception("turn file audit failed")


# ---- the delivery -----------------------------------------------------------

#: Telegram's words for a file over its limit ("Request Entity Too Large",
#: PTB's "File too large").
_TOO_BIG_RE = re.compile(r"too\s+(?:large|big)", re.IGNORECASE)


def failed_line(tr, failure: Failure) -> str:
    """The chat's line for one file that could not be sent."""
    msg = FAILED_LINES.get(failure.cause, FAILED_LINES[CAUSE_OTHER])
    return tr.text(msg, name=failure.name)


def send_cause(exc: BaseException) -> str:
    """The failure cause of a Telegram error on a file send."""
    if _TOO_BIG_RE.search(str(exc)):
        return CAUSE_TOO_BIG
    if isinstance(exc, (BadRequest, Forbidden)):
        return CAUSE_REFUSED
    return CAUSE_OTHER


def _input_file(item: Item, *, attach: bool = False) -> InputFile:
    return InputFile(item.path.read_bytes(), filename=item.name, attach=attach)


def _input_media(item: Item, caption: str | None):
    kind = {media_kind.METHOD_PHOTO: InputMediaPhoto,
            media_kind.METHOD_VIDEO: InputMediaVideo,
            media_kind.METHOD_AUDIO: InputMediaAudio}.get(item.method, InputMediaDocument)
    # An album item's file is uploaded as its own part and named in the
    # item's JSON ("media": "attach://<part>"): PTB does that only for an
    # attached InputFile. Without it the JSON has no "media" and Telegram
    # refuses the whole album ("Can't parse inputmedia: media not found").
    return kind(media=_input_file(item, attach=True), caption=caption or None)


def send_kwargs(anchor: int | None) -> dict:
    """What every file send carries: silent, a reply to *anchor* that
    still goes when that message is gone, and the upload's timeouts."""
    return {"disable_notification": True, "reply_to_message_id": anchor or None,
            "allow_sending_without_reply": True,
            "write_timeout": FILE_SEND_WRITE_TIMEOUT,
            "read_timeout": FILE_SEND_READ_TIMEOUT}


def _message_ids(result) -> list[int]:
    """The message ids in what a send returned: one ``Message``, or an
    album's sequence of them. Anything else (a test double) gives none."""
    found = result if isinstance(result, (list, tuple)) else [result]
    return [mid for mid in (getattr(m, "message_id", None) for m in found)
            if isinstance(mid, int)]


async def send_planned(bot, chat_id: int, planned: Planned,
                       anchor: int | None) -> list[int] | None:
    """One Telegram send. The ids of the messages it made (an album makes
    one per file), so a reply to any of them can find the session; None
    when the chat is flood-muted (nothing was sent: the caller keeps the
    files). Any other error is raised."""
    kw = send_kwargs(anchor)
    item = planned.items[0]
    cap = planned.caption or None
    try:
        if planned.method == METHOD_MEDIA_GROUP:
            media = [_input_media(it, cap if i == 0 else None)
                     for i, it in enumerate(planned.items)]
            result = await bot.send_media_group(chat_id, media=media, **kw)
        elif planned.method == media_kind.METHOD_PHOTO:
            result = await bot.send_photo(chat_id, photo=_input_file(item),
                                          caption=cap, **kw)
        elif planned.method == media_kind.METHOD_VIDEO:
            result = await bot.send_video(chat_id, video=_input_file(item),
                                          caption=cap, **kw)
        elif planned.method == media_kind.METHOD_ANIMATION:
            result = await bot.send_animation(chat_id, animation=_input_file(item),
                                              caption=cap, **kw)
        elif planned.method == media_kind.METHOD_AUDIO:
            result = await bot.send_audio(chat_id, audio=_input_file(item),
                                          caption=cap, **kw)
        else:
            result = await bot.send_document(chat_id, document=_input_file(item),
                                             caption=cap, **kw)
    except FloodMuted:
        return None
    return _message_ids(result)


_upload_lock: asyncio.Lock | None = None


def _lock() -> asyncio.Lock:
    """One upload at a time, daemon-wide: PTB holds each upload in memory
    and keeps a pool connection for as long as it takes."""
    global _upload_lock
    if _upload_lock is None:
        _upload_lock = asyncio.Lock()
    return _upload_lock


def _report_sent(on_sent: Callable[[list[int]], None] | None, ids: list[int]) -> None:
    """Hand *ids* to *on_sent*. Never raises: the send already happened, and
    an error here would leave the file unsettled, so sent a second time."""
    if on_sent is None or not ids:
        return
    try:
        on_sent(ids)
    except Exception:
        log.warning("turn file ids not recorded", exc_info=True)


async def deliver(bot, pending: Pending, label: str, tr, *,
                  on_sent: Callable[[list[int]], None] | None = None) -> bool:
    """Send a turn's files (*pending*), then one line per file that could
    not be sent. True when everything is done; False when a flood mute
    stopped it, with what is left still in *pending* (the caller queues
    it again). Each file is audited and its copy deleted once settled.
    *on_sent* gets the message ids of each send that went out."""
    async with _lock():
        while pending.batches:
            batch = pending.batches[0]
            while batch.items:
                planned = plan_sends(batch.items, label, batch.caption, batch.alone)[0]
                try:
                    sent = await send_planned(bot, pending.chat_id, planned,
                                              pending.anchor)
                except Exception as exc:
                    cause = send_cause(exc)
                    if (planned.method == METHOD_MEDIA_GROUP
                            and isinstance(exc, BadRequest) and cause == CAUSE_REFUSED):
                        # Telegram refuses a whole album for one file it
                        # will not take, and nothing of it was sent: each
                        # goes again on its own, so the others still arrive.
                        # Only a refusal: after a timeout the album may
                        # have arrived, and sending it again would double it.
                        log.warning("turn files sent one by one: %s (album refused: %s)",
                                    ", ".join(i.name for i in planned.items), exc)
                        batch.alone.extend(planned.items)
                        continue
                    log.warning("turn file failed: %s (%s: %s)",
                                ", ".join(i.name for i in planned.items), cause, exc)
                    for it in planned.items:
                        batch.failures.append(Failure(it.name, it.size, cause))
                        audit_file(pending.audit, ACTION_FAILED, it.name, it.size, cause)
                else:
                    if sent is None:
                        log.info("turn files held: chat %s is flood-muted",
                                 pending.chat_id)
                        return False
                    _report_sent(on_sent, sent)
                    for it in planned.items:
                        log.info("turn file sent: %s (%s, %d bytes)", it.name,
                                 planned.method, it.size)
                        audit_file(pending.audit, ACTION_SENT, it.name, it.size)
                # Claude's caption goes with the batch's first send only.
                batch.caption = None
                for it in planned.items:
                    batch.items.remove(it)
                    delete_copy(it)
            while batch.failures:
                failure = batch.failures[0]
                try:
                    line = await bot.send_message(
                        pending.chat_id, failed_line(tr, failure),
                        disable_notification=True,
                        reply_to_message_id=pending.anchor or None,
                        allow_sending_without_reply=True)
                    _report_sent(on_sent, _message_ids(line))
                except FloodMuted:
                    return False
                except Exception:
                    log.warning("turn file failure line not sent", exc_info=True)
                batch.failures.pop(0)
            pending.batches.pop(0)
    return True

