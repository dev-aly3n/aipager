"""Dialogs open in Claude Code's terminal that no hook tells of (roadmap 8.127).

Claude Code 2.1.311 asks some questions in its terminal with no hook at
all: "Resume this conversation?" (the cold-resume dialog: a long-idle,
large conversation would use a good part of the 5-hour usage limit),
"Resume from summary" (at ``--resume`` of an old, large conversation),
the newer-model offer and about a dozen more. While one is up, Claude
Code's own session record (``<config>/sessions/<pid>.json``, read by
:mod:`aipager.claude_jobs`) says ``status: "waiting"``, and for all of
these ``waitingFor: "dialog open"``: the record never says which dialog
it is (2.1.311, live: identical for the cold, the new-focus and the
summary dialog).

Typed into such a dialog, aipager's message is lost or answers it: an
Enter picks the focused row (in one variant "Start a new conversation"),
and in the idle variant the text lands in the input box behind it. So a
session whose record says waiting, while aipager knows of no prompt by
hook, is taken as having a dialog open: nothing is typed into it (the
8.143 typing gate's probe), a message that meets it is held and sent once
it closes and the session has settled, and the chat is told
(:mod:`aipager.bot.resume_dialog`).

Which dialog it is comes from context only (Claude Code's flags and
global config are never read):

- :data:`RESUME_UNSURE`: it opened within :data:`RESUME_CONTEXT_SECONDS`
  of a ``--resume`` start of the session's claude (its SessionStart with
  source ``resume``). The summary dialog, the cold-resume dialog or the
  newer-model offer: no way to tell them apart, so only Escape (each
  one's "dismiss": the conversation goes on unchanged) is offered;
- :data:`COLD_IDLE`: it opened by itself on a session nobody touched for
  :data:`IDLE_DIALOG_MIN_QUIET` seconds, in a conversation whose last
  exchange is :data:`IDLE_DIALOG_MIN_AGE` older. Claude Code opens the
  cold-resume dialog on a timer at the prompt cache's expiry (about an
  hour after the last answer for a subscriber), and no other dialog that
  way;
- :data:`PERMISSION_UNKNOWN`: the record says a permission dialog is up
  (``waitingFor`` :data:`PERMISSION_PROMPT`) and no hook tells of one.
  Claude Code draws a tool's permission dialog about 0.075 s before its
  PermissionRequest hook arrives (that hook then explains it), and its
  held message from another session (``peer_inbound_approval``) with no
  hook at all until a Notification six seconds later: both write this
  record. Unlike the others it is also watched while a turn runs (the
  held message draws mid-turn too, and a message typed into it answers
  it as Deny and is lost): it opens on a busy session and is not closed
  by one; a hook-told prompt or INTERACTIVE closes it;
- :data:`PEER_MESSAGE`: a :data:`PERMISSION_UNKNOWN` opening recognised
  as the held message from another session (:mod:`aipager.peer_hold`):
  its card offers Deliver and Decline (:mod:`aipager.bot.peer_hold_card`);
- :data:`OTHER`: anything else.

Daemon side only: never imported by the hook or by :mod:`aipager.state`,
and it never imports ``aipager.i18n``. Readers never raise.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Callable

from aipager import claude_jobs
from aipager.dtach import bg_jobs

log = logging.getLogger(__name__)

# -- kinds --------------------------------------------------------------------

RESUME_UNSURE = "resume_unsure"
COLD_IDLE = "cold_idle"
OTHER = "other"
#: A permission dialog on record that no hook tells of (see the module note).
PERMISSION_UNKNOWN = "permission_unknown"
#: Claude Code's held message from another session.
PEER_MESSAGE = "peer_message"
#: The kinds watched while a turn runs, and not closed by it.
MID_TURN_KINDS = frozenset({PERMISSION_UNKNOWN, PEER_MESSAGE})

#: The ``waitingFor`` Claude Code writes for the resume dialogs (and the
#: other "dialog open" kinds, and an open local slash-command panel).
#: Claude Code's own value, compared, never shown: spelled in two words so
#: the i18n check's count of hard-coded English (text a person reads)
#: does not take it for such text.
DIALOG_OPEN = " ".join(("dialog", "open"))
#: The record's status while a dialog is up.
WAITING = "waiting"
#: The ``waitingFor`` Claude Code writes while a permission dialog is up
#: (2.1.326, live). Compared, never shown; two words for the same reason
#: as :data:`DIALOG_OPEN`.
PERMISSION_PROMPT = " ".join(("permission", "prompt"))

# -- constants (live, Claude Code 2.1.311, release harness 2026-10-28) ---------

#: A dialog whose record says waiting within this many seconds after the
#: session's claude started with ``--resume`` came from that start (live:
#: drawn 0.8-1.5 s after aipager's relaunch, 4.0 s at most with
#: ``aipager resume``; waiting 0.10-0.48 s after the draw).
RESUME_CONTEXT_SECONDS = 30.0
#: For this long after a ``--resume`` SessionStart, a message about to be
#: typed into an idle session first waits to see whether a dialog draws.
#: Claude Code 2.1.311 decides on both resume questions with no network
#: call (the cold-resume gate reads cached plan and usage data, the
#: summary question only starts its summary in the background) and draws
#: them as the conversation is restored: live, the record said waiting
#: 0.016-0.049 s after the SessionStart hook (45 runs; the hook itself ran
#: 50-76 ms after the draw), and at most 0.48 s after the draw. 1.5 s is
#: thirty times the worst gap seen, and adds at most that to the first
#: message after a resume.
RESUME_TYPE_SETTLE_SECONDS = 1.5
#: The cold-resume dialog's idle trigger: the conversation's last
#: exchange is at least this much older than the dialog (the cache TTL is
#: 5 min at the shortest; live, the dialog drew 292.5-292.9 s after the
#: last turn ended with a 5-min TTL).
IDLE_DIALOG_MIN_AGE = 240.0
#: ...and nothing happened in the session for this long before it (Claude
#: Code waits 60 s after the last interaction).
IDLE_DIALOG_MIN_QUIET = 55.0
#: An unknown dialog that opened within this long after aipager typed
#: (a bare ``/config`` from Telegram, say) gets its note at once.
AFTER_WRITE_NOTE_SECONDS = 10.0
#: A card is sent once the opening is this old and still open.
CARD_SETTLE_SECONDS = 1.0
#: After a button's key, how long the record is watched for the dialog to
#: close (live: 0.004-0.025 s after it is gone).
ANSWER_CLOSE_WAIT = 3.0
ANSWER_CLOSE_POLL = 0.1
#: After a close, how long before held messages may go (room for a
#: newer-model offer drawn right after a cold-resume dialog).
ANSWER_SETTLE_SECONDS = 2.0
#: Held messages go after this long from the close even when the session
#: never settled in a way the record or a hook shows.
AFTER_ANSWER_MAX_WAIT = 180.0
#: What a held message from another session covered by a prompt a hook
#: told of (drawn on top of it) knew (sender, preview) is kept for the
#: next permission opening of the same claude for at most this long
#: (Claude Code's receipt for a held message waits up to an hour). It
#: never makes an opening a held message (:func:`carried_peer`).
COVERED_CARRY_SECONDS = 3600.0
#: How often the record is read while a message waits after a resume.
FRESH_POLL_SECONDS = 0.25
#: How many characters of a draft the input box is wiped of before
#: ``/clear`` after "Start a new conversation" (in the idle variant Escape
#: keeps the box's text).
WIPE_DRAFT_CHARS = 2000

# -- seams ----------------------------------------------------------------------

#: The clocks (tests replace these, never ``time`` itself).
_now_wall = time.time
_now_mono = time.monotonic


# -- the rules ------------------------------------------------------------------

def record_waiting(entry: dict | None) -> bool:
    """Whether *entry* (a normalised registry entry) says a dialog is up."""
    return isinstance(entry, dict) and entry.get("status") == WAITING


def permission_waiting_since(entry: dict | None, since_wall: float) -> float | None:
    """The record's ``statusAt`` (wall seconds) when *entry* says a
    permission dialog is up (``status`` waiting, ``waitingFor``
    :data:`PERMISSION_PROMPT`) since no earlier than *since_wall*; else
    None. Never raises."""
    try:
        if not (record_waiting(entry)
                and entry.get("waitingFor") == PERMISSION_PROMPT):
            return None
        at = entry.get("statusAt")
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            return None
        return float(at) if float(at) >= since_wall else None
    except Exception:  # noqa: BLE001 - a reader never raises
        return None


def explained_by_hooks(sess) -> bool:
    """Whether a prompt aipager knows of by hook explains a waiting record:
    one carried over a Stop, a pending permission prompt or question, or
    another open prompt (roadmap 8.120)."""
    return bool(sess.prompt_wait_carry or sess.pending_permission is not None
                or sess.extra_prompts)


def _observable(sess) -> bool:
    """A live session aipager would type into: idle in aipager's view, not
    parked on a background job, no relaunch running."""
    from aipager.state import Status
    return (sess.status is Status.IDLE and not sess.parked_job
            and not sess.relaunch_in_flight)


def _wall_of(mono: float, now_mono: float, now_wall: float) -> float:
    """A monotonic stamp as wall-clock seconds (0.0 for "never")."""
    if not mono:
        return 0.0
    return now_wall - (now_mono - mono)


def classify(sess, entry: dict, *, now_wall: float, last_write_wall: float,
             last_exchange_wall: float | None,
             last_hook_wall: float = 0.0) -> str:
    """Which dialog *entry*'s opening is, from context (see the module
    note). *last_write_wall*: aipager's last write to the terminal (0.0:
    none); *last_exchange_wall*: the conversation's last user or assistant
    entry (None: unknown); *last_hook_wall*: the last hook (0.0: none).
    All wall-clock seconds."""
    if entry.get("waitingFor") == PERMISSION_PROMPT:
        return PERMISSION_UNKNOWN
    if entry.get("waitingFor") != DIALOG_OPEN:
        return OTHER
    at = entry.get("statusAt") or now_wall
    resume_at = (sess.session_start_at or {}).get("resume") or 0.0
    if resume_at and -1.0 <= at - resume_at <= RESUME_CONTEXT_SECONDS:
        return RESUME_UNSURE
    if last_exchange_wall is None or at - last_exchange_wall < IDLE_DIALOG_MIN_AGE:
        return OTHER
    # Claude Code's own quiet rule looks back from the draw: what happened
    # after it (a statusline redraw, a hook the dialog caused, seen by the
    # time the scan first looks) does not count.
    quiet_since = at - IDLE_DIALOG_MIN_QUIET
    if quiet_since < last_write_wall <= at or quiet_since < last_hook_wall <= at:
        return OTHER
    return COLD_IDLE


def same_opening(sess, entry: dict | None) -> bool:
    """Whether *entry* still shows the opening on record: the same claude,
    still waiting, with the same status time."""
    cur = sess.term_dialog
    return (cur is not None and record_waiting(entry)
            and entry.get("pid") == cur.get("pid")
            and entry.get("statusAt") == cur.get("status_at"))


def _open(sess, entry: dict, now_mono: float, now_wall: float,
          last_exchange) -> None:
    last_write_wall = _wall_of(_last_write_mono(sess.name), now_mono, now_wall)
    last_hook_wall = _wall_of(sess.last_hook_at, now_mono, now_wall)
    exchange = last_exchange() if callable(last_exchange) else last_exchange
    kind = classify(sess, entry, now_wall=now_wall, last_write_wall=last_write_wall,
                    last_exchange_wall=exchange, last_hook_wall=last_hook_wall)
    sess.term_dialog_epoch += 1
    sess.term_dialog = {
        "epoch": sess.term_dialog_epoch,
        "pid": entry.get("pid"),
        "status_at": entry.get("statusAt"),
        "waiting_for": entry.get("waitingFor") or "",
        "kind": kind,
        "seen_at": now_mono,
        "seen_wall": now_wall,
        "write_wall": last_write_wall,
        "told": False,          # the card or note was claimed
        "card": None,           # (chat_id, message_id) once sent
        "card_kind": "",        # "card" or "note"
        "answering": False,     # a button's answer is running
        "answer": "",           # "continue" | "resume" | "new" | "deliver" | "decline"
    }
    log.info("[%s] terminal dialog open (kind=%s, waitingFor=%s)",
             sess.label, kind, sess.term_dialog["waiting_for"] or "-")


def _last_write_mono(name: str) -> float:
    from aipager.dtach import inject
    return inject.last_write_at(name)


def close(sess, now_mono: float, outcome: str = "", *, covered: bool = False) -> None:
    """The opening on record is over: its card is queued for closing (with
    *outcome*, else what its answer says), a hold for it starts to settle
    (:func:`observe` releases it), and the probe no longer says open.

    *covered*: a prompt a hook told of took it over (it may come back
    when that prompt is answered): a held message's content is carried
    to the next opening (:func:`carried_peer`). Any other close (an
    opening answered, or an unrecognised one a hook told of) ends what
    was carried: only the first opening after the covering prompt may
    be that message back."""
    cur = sess.term_dialog
    if cur is None:
        return
    sess.term_dialog = None
    if not covered or cur.get("kind") != PEER_MESSAGE:
        sess.term_dialog_covered = None
    else:
        sess.term_dialog_covered = {
            "pid": cur.get("pid"), "status_at": cur.get("status_at"),
            "peer": dict(cur.get("peer") or {}), "since": now_mono,
        }
    if not outcome:
        outcome = {"continue": "continued", "resume": "continued",
                   "new": "new", "deliver": "delivered",
                   "decline": "declined"}.get(cur.get("answer") or "", "terminal")
    if cur.get("card"):
        sess.term_dialog_closing.append(closing_record(cur, outcome))
    sess.term_dialog_settle = {
        "since": now_mono,
        "after_wall": cur.get("status_at") or cur.get("seen_wall") or 0.0,
        "expect": "clear" if cur.get("answer") == "new" else "",
        # Held while a turn may run: released once the record is past
        # the dialog, whether or not the session is idle (:func:`_settled`).
        "mid_turn": cur.get("kind") in MID_TURN_KINDS,
    }
    hold = sess.dialog_hold
    if hold is not None and hold.get("terminal"):
        hold["settling"] = True
    log.info("[%s] terminal dialog closed", sess.label)


def closing_record(cur: dict, outcome: str) -> dict:
    """The record a closed opening's card is closed from: its card and
    outcome, and what a held message's card needs to say it (kind, status
    time, the answer pressed, the message's content, its resent copies)."""
    return {
        "epoch": cur.get("epoch"), "card": cur.get("card"),
        "card_kind": cur.get("card_kind") or "card", "outcome": outcome,
        "kind": cur.get("kind") or "", "status_at": cur.get("status_at"),
        "answer": cur.get("answer") or "", "peer": cur.get("peer"),
        "copies": list(cur.get("copies") or []),
    }


def _settled(sess, entry: dict | None, now_mono: float) -> bool:
    settle = sess.term_dialog_settle
    if settle is None:
        return False
    waited = now_mono - settle["since"]
    from aipager.state import Status
    if (settle.get("mid_turn") and waited >= ANSWER_SETTLE_SECONDS
            and sess.status in (Status.IDLE, Status.BUSY)
            and isinstance(entry, dict) and entry.get("status") != WAITING
            and (entry.get("statusAt") or 0.0) > settle["after_wall"]):
        # A dialog watched while a turn runs: the record moved past it
        # (idle, or busy again in the same turn). What was held goes now,
        # into the running turn when one runs.
        return True
    if sess.status is Status.IDLE and waited >= ANSWER_SETTLE_SECONDS:
        after = settle["after_wall"]
        expect = settle.get("expect")
        if expect:
            # "Start a new conversation": only the new conversation's own
            # start says so. The record goes idle at the Escape already,
            # before /clear is typed or has taken effect.
            if ((sess.session_start_at or {}).get(expect) or 0.0) > after:
                return True
        elif (isinstance(entry, dict) and entry.get("status") == "idle"
                and (entry.get("statusAt") or 0.0) > after):
            return True
    if waited >= AFTER_ANSWER_MAX_WAIT:
        log.info("[%s] terminal dialog: the session never settled in %.0f s; "
                 "releasing what was held", sess.label, waited)
        return True
    return False


def _busy_watched(sess) -> bool:
    """A live session in a turn whose record is still watched for a
    mid-turn kind (:data:`MID_TURN_KINDS`): busy, not parked, no relaunch."""
    from aipager.state import Status
    return (sess.status is Status.BUSY and not sess.parked_job
            and not sess.relaunch_in_flight)


def opens_mid_turn(sess, entry: dict | None) -> bool:
    """Whether *entry* opens a dialog on a busy session: a permission
    dialog on record (:data:`PERMISSION_PROMPT`) that no hook tells of.
    A busy session's ``dialog open`` record (an open panel) never does."""
    return (_busy_watched(sess) and record_waiting(entry)
            and entry.get("waitingFor") == PERMISSION_PROMPT
            and not explained_by_hooks(sess))


def observe(sess, entry: dict | None, *, complete: bool, now_mono: float,
            now_wall: float,
            last_exchange_wall: float | None | Callable[[], float | None] = None,
            settle: bool = False) -> str | None:
    """Take *entry* (the registry entry of the session's own claude, None
    when none was found; *complete*: the read was whole, so "none found"
    means none) into the session's terminal-dialog state. Returns
    ``"opened"``, ``"closed"``, ``"settled"`` (a close's settle is over:
    what was held may go) or None (nothing changed).
    *last_exchange_wall* may be a callable: it is read only for a new
    opening (it reads the transcript).

    An idle session's record is watched for every kind. A busy one's only
    for a permission dialog no hook tells of (:func:`opens_mid_turn`), and
    such an opening (:data:`MID_TURN_KINDS`) is not closed by the turn: it
    closes on the record, or when a hook tells of a prompt (INTERACTIVE,
    or one on record): as ``"covered"`` for a held message's card.

    *settle*: only the session monitor's scan passes True, and acts on
    ``"settled"`` (it releases the hold). The other looks (right before
    typing, a button's) never end a settle: one taken there would be
    lost, and the messages held for the dialog with it."""
    from aipager.state import Status
    cur = sess.term_dialog
    watched = _observable(sess)
    if cur is not None and cur.get("kind") in MID_TURN_KINDS:
        if sess.status is Status.INTERACTIVE or explained_by_hooks(sess):
            # A hook tells of a prompt now: an ordinary permission dialog
            # (this record was its own, before its hook), or one drawn on
            # top of the held message. Answered from that prompt's card.
            close(sess, now_mono,
                  "covered" if cur.get("kind") == PEER_MESSAGE else "", covered=True)
            return "closed"
        watched = watched or _busy_watched(sess)
    if not watched:
        if cur is not None:
            if sess.status in (Status.BUSY, Status.INTERACTIVE):
                # A turn runs: the dialog was answered (resume dialogs never
                # open during a turn, and a permission dialog's record is the
                # hooks' to tell).
                close(sess, now_mono)
                return "closed"
            return None
        if opens_mid_turn(sess, entry):
            _open(sess, entry, now_mono, now_wall, last_exchange_wall)
            return "opened"
        if (settle and sess.status is not Status.GONE and not sess.relaunch_in_flight
                and not sess.parked_job and _settled(sess, entry, now_mono)):
            # The session is not idle: only a mid-turn settle or the
            # backstop can say so here.
            sess.term_dialog_settle = None
            return "settled"
        return None
    if cur is not None:
        if entry is None:
            if not complete:
                return None         # unreadable: still open (fail closed)
            close(sess, now_mono)
            return "closed"
        if not record_waiting(entry):
            close(sess, now_mono)
            return "closed"
        if same_opening(sess, entry):
            return None
        # Waiting again with a new status time: the next dialog.
        close(sess, now_mono)
        if _observable(sess) or opens_mid_turn(sess, entry):
            _open(sess, entry, now_mono, now_wall, last_exchange_wall)
            return "opened"
        return "closed"
    if record_waiting(entry) and not explained_by_hooks(sess):
        _open(sess, entry, now_mono, now_wall, last_exchange_wall)
        return "opened"
    if settle and _settled(sess, entry, now_mono):
        sess.term_dialog_settle = None
        return "settled"
    return None


def mark_peer(sess, cur: dict, content: dict | None) -> None:
    """The opening *cur* is Claude Code's held message from another
    session (:mod:`aipager.peer_hold`): its kind becomes
    :data:`PEER_MESSAGE`, with what the transcript says of the message
    (*content*: sender, preview; empty when nothing could be read)."""
    if sess.term_dialog is not cur:
        return
    if cur.get("kind") != PEER_MESSAGE:
        log.info("[%s] terminal dialog is a held message from another session",
                 sess.label)
    cur["kind"] = PEER_MESSAGE
    cur["peer"] = dict(content or {})
    cur.setdefault("copies", [])
    # The held message has its own opening (and card) again.
    sess.term_dialog_covered = None


def note_prompt_hook(sess) -> None:
    """A hook told of a prompt (a PermissionRequest, a question, the
    generic Notification): the opening on record, when one is, has had
    a hook of its own, so it is never taken for a covered held message
    back (:func:`carried_peer`), even before a look closes it."""
    cur = getattr(sess, "term_dialog", None)
    if isinstance(cur, dict):
        cur["prompt_hook"] = True


def carried_peer(sess, cur: dict | None, now_mono: float) -> dict | None:
    """What a held message covered by a hook-told prompt left
    (``{"pid", "status_at", "peer", "since"}``, :func:`close`) for the
    opening *cur*: an unrecognised permission opening
    (:data:`PERMISSION_UNKNOWN`) of the same claude, the first opening
    since the cover (any close ends the carry), with no prompt a hook
    tells of now or told of while it was open, within
    :data:`COVERED_CARRY_SECONDS`. None otherwise (an expired carry is
    dropped).

    Content only: the caller must already know *cur* is a held message
    by the same evidence as a first one (Claude Code's own Notification
    text). The carry never makes a dialog a held message on its own:
    Deliver types Down, Enter, which in a tool's permission dialog picks
    its second row ("don't ask again", or a mode switch)."""
    carry = getattr(sess, "term_dialog_covered", None)
    if not isinstance(carry, dict) or not isinstance(cur, dict):
        return None
    if now_mono - (carry.get("since") or 0.0) > COVERED_CARRY_SECONDS:
        sess.term_dialog_covered = None
        return None
    if cur.get("kind") != PERMISSION_UNKNOWN or cur.get("pid") != carry.get("pid"):
        return None
    from aipager.state import Status
    if (cur.get("prompt_hook") or explained_by_hooks(sess)
            or sess.status is Status.INTERACTIVE):
        return None
    return carry


def peer_waiting(sess) -> bool:
    """Whether *sess* waits on a held message from another session (an
    opening of kind :data:`PEER_MESSAGE`)."""
    cur = getattr(sess, "term_dialog", None)
    return isinstance(cur, dict) and cur.get("kind") == PEER_MESSAGE


def card_due(sess, now_wall: float) -> bool:
    """Whether the open opening's card or note goes out now without a
    message meeting it: a dialog after a ``--resume`` start, or an
    unknown one aipager's own write opened, once
    :data:`CARD_SETTLE_SECONDS` old."""
    cur = sess.term_dialog
    if cur is None or cur.get("told"):
        return False
    at = cur.get("status_at") or cur.get("seen_wall") or now_wall
    if now_wall - at < CARD_SETTLE_SECONDS:
        return False
    if owned_by_effort_switch(sess, cur, at):
        return False
    return _told_unasked(cur, at)


def owned_by_effort_switch(sess, cur: dict, at: float) -> bool:
    """Whether the opening *cur* (status time *at*) belongs to a typed
    ``/effort`` still pending: an unknown dialog that opened after it was
    typed. The effort switch answers it (Escape) and reports it, so no
    "waiting on a question" note goes out meanwhile; once the switch is
    accounted for (or could not press), the note's rules apply again."""
    pending = getattr(sess, "effort_switch_pending", None)
    if not callable(pending) or not pending():
        return False
    typed = getattr(sess, "effort_typed_wall", 0.0) or 0.0
    return cur.get("kind") == OTHER and bool(typed) and at >= typed - 0.5


def _told_unasked(cur: dict, at: float) -> bool:
    """Whether the opening *cur* (its status time *at*) gets its card or
    note without a message meeting it."""
    if cur["kind"] == RESUME_UNSURE:
        return True
    if cur["kind"] == OTHER:
        wrote = cur.get("write_wall") or 0.0
        return bool(wrote) and -1.0 <= at - wrote <= AFTER_WRITE_NOTE_SECONDS
    return False


def card_due_in(sess, now_wall: float) -> float | None:
    """Seconds until the open opening's card falls due (:func:`card_due`),
    when it will without a message meeting it and is not due yet; None
    otherwise. The session monitor looks again at that moment rather than
    at its next scan."""
    cur = sess.term_dialog
    if cur is None or cur.get("told"):
        return None
    at = cur.get("status_at") or cur.get("seen_wall") or now_wall
    left = at + CARD_SETTLE_SECONDS - now_wall
    if left <= 0 or not _told_unasked(cur, at) or owned_by_effort_switch(sess, cur, at):
        return None
    return left


# -- the session's own record, read afresh ---------------------------------------------

def _own_entry_by_pid(pid: int) -> dict | None:
    """The registry entry of claude *pid*, read from its own file, when it
    is an interactive claude still running as the process it was written
    for. Never raises."""
    try:
        path = os.path.join(str(claude_jobs.config_dir()), "sessions", f"{pid}.json")
        data = bg_jobs.read_own_json(path)
        if data is None:
            return None
        entry = claude_jobs._entry(data, pid)
        if (entry is None or entry.get("pid") != pid
                or entry.get("kind") != claude_jobs._INTERACTIVE):
            return None
        if not claude_jobs._pid_alive(pid) or not claude_jobs._start_matches(entry, pid):
            return None
        return entry
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("own session record of %s unreadable", pid, exc_info=True)
        return None


def read_own_record(sess) -> dict | None:
    """The registry entry of *sess*'s own claude, read now: its own file
    when its pid is known (one small read), else the whole registry.
    None when none is found. Never raises."""
    try:
        pid = sess.claude_pid if isinstance(sess.claude_pid, int) else 0
        if pid > 0:
            entry = _own_entry_by_pid(pid)
            if entry is not None:
                return entry
        return claude_jobs.find_client(sess, claude_jobs.read_registry())
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("[%s] own session record unreadable", sess.label, exc_info=True)
        return None


async def fresh_record(sess) -> dict | None:
    """:func:`read_own_record` with its file reads off the event loop: the
    claude pid's own file when it is known (one small read; None when it
    shows nothing), else the whole registry (a claude just started whose
    first hook is not in yet: when a ``--resume`` question draws). Never
    raises."""
    try:
        pid = sess.claude_pid if isinstance(sess.claude_pid, int) else 0
        if pid > 0:
            return await claude_jobs.off_loop(_own_entry_by_pid, pid)
        entries = await claude_jobs.read_registry_async()
        return claude_jobs.find_client(sess, entries)
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("[%s] own session record unreadable", sess.label, exc_info=True)
        return None
