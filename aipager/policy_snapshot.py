"""Per-session policy snapshot (Phase E).

The daemon resolves a session driver's *effective* safety rules and
writes them to ``/tmp/claude-policy-<session>.json`` on each Telegram
prompt. The PreToolUse hook (which can't see daemon memory) reads this
snapshot to decide whether to block a tool call. Origin is determined
separately by the hook (from the transcript marker); the snapshot just
carries the resolved rule sets + the owner bypass flag.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
from collections.abc import Iterable
from pathlib import Path

from aipager import instance, invisible, own_files, safety

log = logging.getLogger(__name__)


def snapshot_path(session_name: str) -> Path:
    return Path(instance.runtime_tmp_dir()) / f"claude-policy-{session_name}.json"


# ---------------------------------------------------------------------------
# Queue-handoff (design.md "Hand Telegram's message queue over to Claude").
#
# One JSON note per Telegram-originated message, written at send time
# (``write_note``, called from ``session_ops._inject_prompt``) and consumed
# at pick-up by the ``UserPromptSubmit`` hook's matcher
# (``notify_hook._match_and_promote``). ``merge_snapshots`` is the single,
# pure implementation of "most restrictive of N notes" — the only thing the
# safety-invariant test needs to reason about, regardless of how the
# (heuristic, occasionally-wrong) matcher grouped them.
# ---------------------------------------------------------------------------


def note_driver_id(note: dict) -> int | None:
    """The Telegram user id that actually wrote a note's prompt, or
    ``None`` when unknown.

    Read ONLY from ``author_user_id`` (review rev-iter4-002, 2026-09-27):
    ``sender_key`` falls back to whoever last drove the session when a
    prompt is sent with no explicit sender (a Retry of someone else's
    prompt, ``/compact``). Recorded as the prompt's author, that fallback
    made an owner's SECOND Retry of a member's prompt run it with the
    owner's rights. A note without the field (written before this fix)
    has no known author, which sends a Retry of it to the floor."""
    if not isinstance(note, dict) or "author_user_id" not in note:
        return None
    uid = note.get("author_user_id")
    if isinstance(uid, int) and not isinstance(uid, bool) and uid:
        return uid
    return None


def notes_dir(session_name: str) -> Path:
    """Directory holding a session's not-yet-confirmed-picked-up notes.

    A plain function, like :func:`snapshot_path` — tests monkeypatch this
    name to redirect writes to ``tmp_path`` rather than real ``/tmp``.
    """
    return Path(instance.runtime_tmp_dir()) / f"claude-notes-{session_name}"


# ---------------------------------------------------------------------------
# Hook-side turn state (roadmap 8.77, design F3).
#
# Claude Code fires ``UserPromptSubmit`` when it QUEUES a message sent while
# a turn runs, not when that message runs. The hook therefore cannot tell
# "a new turn starts" from "a message joins the running turn" by the event
# alone. This file says a turn is open: written at every UserPromptSubmit
# (``<task-notification>`` wake-ups included), removed at Stop, at
# SessionStart, and by the daemon when it stops, kills, restarts or launches
# the session (an interrupt may fire no Stop). While it is present a pick-up
# can only narrow the running turn (``snapshot_for_prompt``).
#
# Fail closed: a clear that never happens only makes the NEXT fresh turn
# merge with the previous turn's rules, i.e. stricter for one turn (its own
# Stop clears it), never wider. It lives in the notes dir, under the
# protected ``/tmp/claude-notes-*`` floor path, so a restricted turn cannot
# remove it itself.
# ---------------------------------------------------------------------------

#: The turn-open file's name inside :func:`notes_dir`. Not a note: every
#: note reader only looks at ``.json`` files.
TURN_OPEN_FILE = "turn-open"


def turn_open_path(session_name: str) -> Path:
    return notes_dir(session_name) / TURN_OPEN_FILE


def mark_turn_open(session_name: str) -> None:
    """Record that a turn is running in *session_name* (best-effort)."""
    path = turn_open_path(session_name)
    try:
        if _notes_folder(session_name, create=True):
            own_files.write(path, repr(time.time()))
    except OSError:
        log.debug("could not mark turn open %s", path, exc_info=True)


def _notes_folder(session_name: str, *, create: bool = False) -> bool:
    """The session's notes folder is there and this user's own: only then
    is anything in it read or written. Another user's (made first, under a
    name they can know) could hold a message with rights or words of their
    own; it is said in the log."""
    d = notes_dir(session_name)
    state = own_files.folder(d, create=create)
    if state == "foreign":
        own_files.warn_foreign(d)
    return state == "ours"


def foreign_file(session_name: str) -> Path | None:
    """What of the session's rules and notes another user of the machine
    made first, or has a second name (:func:`aipager.own_files.foreign`), or
    None. A message sent now would be
    held to the strictest rules, whoever wrote it: the daemon says so
    instead of sending it."""
    rules = snapshot_path(session_name)
    for path in (notes_dir(session_name), floor_path(),
                 *(rules.with_suffix(suffix) for suffix in own_files.RULES_SUFFIXES)):
        if own_files.foreign(path):
            return path
    return None


def hold_linked_rules(session_name: str) -> None:
    """Rights are being taken from *session_name*, and a file that keeps
    them is not to be trusted, so what it says cannot be narrowed. It would
    count again, as wide as before, once its second name is gone: the
    strictest rules take its place now. (Never what the file holds: it may
    be another session's.) Nothing happens to another user's file: it
    cannot be replaced."""
    if own_files.foreign(snapshot_path(session_name)):
        write_merged_snapshot(session_name, {**peer_floor_snapshot(), "verify_origin": True})
    if own_files.foreign(own_rights_path(session_name)):
        write_own_rights(session_name, {"rules": safety_rules(peer_floor_snapshot()),
                                        "authors": []})
    from aipager.idle_notice import hold_linked_mark
    hold_linked_mark(session_name)


def clear_turn_open(session_name: str) -> None:
    """Record that no turn is running in *session_name* (best-effort).
    When a turn was open, also when it ended (:func:`turn_ended_lately`)."""
    if not _notes_folder(session_name):
        return
    try:
        turn_open_path(session_name).unlink()
    except OSError:
        return  # none was open (or it cannot be told): no turn end to record
    try:
        own_files.write(notes_dir(session_name) / TURN_ENDED_FILE, repr(time.time()))
    except OSError:
        log.debug("could not record the turn end of %s", session_name,
                  exc_info=True)


#: When the last open turn was cleared (:func:`clear_turn_open`). Not a note.
TURN_ENDED_FILE = "turn-ended"

#: A ``<task-notification>`` prompt this soon after a turn end may still be
#: its job's: the daemon marks a job's turn open again at its interim Stop
#: (``notify._handle_job_interim``) only once that Stop's datagram is
#: handled, after this hook cleared the mark. Inside the window the wake-up
#: is taken as the job's, as before (its snapshot); after it, a missing
#: mark means no job runs.
SELF_WAKE_SETTLE_SECONDS = 10.0


def turn_ended_lately(session_name: str) -> bool:
    """True when the last turn end was less than
    :data:`SELF_WAKE_SETTLE_SECONDS` ago, or when it cannot be read or is
    not ours (the stricter answer: the job's snapshot)."""
    if own_files.foreign(notes_dir(session_name)):
        return True
    try:
        raw = own_files.read(notes_dir(session_name) / TURN_ENDED_FILE, 64)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    try:
        ended = float(raw)
    except ValueError:
        return True
    return time.time() - ended < SELF_WAKE_SETTLE_SECONDS


# ---------------------------------------------------------------------------
# The session's own rights (a self-woken turn's).
#
# A turn Claude Code starts by itself when no job of the session is running
# (a /goal check-in, the goal's retry after a failed turn, a background task
# of an ended job finishing) runs with the rights of the session's last own
# prompt: a Telegram message's (their merge, with who sent it) or the
# terminal's. Never the rights of a message from another session, a
# scheduled prompt or an earlier self-woken turn: those never write it. A
# Telegram message joining a running turn narrows it. Live reload narrows
# it as it narrows scheduled prompts (:func:`narrow_own_rights`). Kept
# beside the snapshot (under the protected ``/tmp/claude-policy-*`` floor
# path) so no snapshot writer has to carry it; gone with the session.
# ---------------------------------------------------------------------------

def own_rights_path(session_name: str) -> Path:
    return snapshot_path(session_name).with_suffix(".own")


def read_own_rights(session_name: str) -> dict | None:
    """``{"terminal": True}``, ``{"rules": ..., "authors": [...]}`` or None
    (none recorded, unreadable or malformed)."""
    try:
        data = json.loads(own_files.read(own_rights_path(session_name)))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data == {"terminal": True}:
        return data
    rules = data.get("rules")
    authors = data.get("authors")
    if not isinstance(rules, dict) or not isinstance(authors, list):
        return None
    for f in _LIST_FIELDS:
        v = rules.get(f)
        if v is not None and not (isinstance(v, list)
                                  and all(isinstance(x, str) for x in v)):
            return None
    return {"rules": safety_rules(rules),
            "authors": [a for a in authors if _is_author(a)][:8]}


def _is_author(a) -> bool:
    return isinstance(a, int) and not isinstance(a, bool)


def write_own_rights(session_name: str, value: dict) -> None:
    """Best-effort atomic write (0600)."""
    try:
        own_files.write(own_rights_path(session_name), json.dumps(value))
    except OSError:
        log.debug("could not write the own rights of %s", session_name,
                  exc_info=True)


def record_own_prompt(session_name: str, consumed: list[dict], *,
                      joining: bool, turn: dict | None = None,
                      unclaimed: bool = False) -> None:
    """A Telegram message the session runs (*consumed*: its notes). A fresh
    turn replaces the own rights with its messages' merge; a message
    joining a running turn narrows them (never wider than either).

    *turn*: the snapshot written for the prompt; when the prompt held text
    beside its messages (:func:`_rules_beside`), its rules narrow them.
    *unclaimed*: the prompt is a Telegram message and no note says whose, so
    *turn*'s rules are the message's: without this, the rights of the turn
    before would stay for a turn the session wakes itself for later, with
    this text in the conversation."""
    notes = [n for n in consumed if isinstance(n, dict)]
    if not notes and not (unclaimed and isinstance(turn, dict)):
        return
    rules = safety_rules(merge_snapshots(notes) if notes else turn)
    if isinstance(turn, dict) and turn.get("beside") is True:
        rules = _strictest_rules([rules, safety_rules(turn)])
    authors = [a for a in (note_driver_id(n) for n in notes) if _is_author(a)]
    if joining:
        cur = read_own_rights(session_name)
        if cur is None:
            hold_linked_rules(session_name)
            return  # nothing recorded: a self-woken turn gets the floor
        if "rules" in cur:
            rules = _strictest_rules([cur["rules"], rules])
            authors = [*cur["authors"], *(a for a in authors if a not in cur["authors"])]
        # a terminal's turn a message joined: the message's rights
    write_own_rights(session_name, {"rules": rules, "authors": authors[:8]})


def record_own_terminal(session_name: str) -> None:
    """A turn typed in the terminal (``enforce`` read its origin and that
    a person typed it). Under the snapshot lock, and only while the
    snapshot is still that turn's alone: a Telegram message or a message
    from another session that joined it meanwhile already narrowed the own
    rights (:func:`record_own_prompt`), which this must not undo."""
    with snapshot_lock(session_name, timeout=1.0) as held:
        if not held:
            return
        snap = read_snapshot(session_name)
        if not (isinstance(snap, dict) and snap.get("turn_origin") == "terminal"
                and snap.get("joined_from_telegram") is not True
                and not marked_for_peer(snap)):
            return
        if read_own_rights(session_name) != {"terminal": True}:
            write_own_rights(session_name, {"terminal": True})


def marked_for_peer(snap) -> bool:
    """Something from another session is part of the turn *snap* is for."""
    return isinstance(snap, dict) and bool(
        snap.get("turn_origin") == "peer" or snap.get("peer")
        or snap.get("joined_from_peer") or snap.get("joined_peers")
        or snap.get("pending_joins"))


def narrow_task_pins(session_name: str, rules_for) -> int:
    """Live reload: hold every background task's launch rights (its pin,
    :func:`task_pin_key`), and what is kept for a cross-session notice
    (:mod:`aipager.idle_notice`), to what the authors of the turn that launched it
    may still do (*rules_for* as in :func:`narrow_triggers`). Returns how
    many were narrowed. Never raises."""
    def narrowed(rules, authors):
        """*rules* held to what *authors* may still do; None: no change."""
        authors = [a for a in authors or () if _is_author(a)]
        if not authors or not _well_formed_rules(rules):
            return None
        extra: list[dict] = []
        for uid in authors:
            extra += list(rules_for(uid) or ())
        merged = _strictest_rules([safety_rules(rules), *extra]) if extra else None
        return merged if merged != safety_rules(rules) else None

    from aipager.idle_notice import narrow
    n = 0
    try:
        n += narrow(session_name, narrowed)
    except Exception:
        log.debug("could not narrow the notice rights of %s", session_name,
                  exc_info=True)
    d = pins_dir(session_name)
    if _pins_dir_state(d) != "ours":
        return n
    try:
        # A task's, a request's, the messages into an agent, and an agent's
        # own settled pin (the only others with authors).
        names = [f.name for f in d.iterdir()
                 if f.name.endswith(".json") and not f.name.startswith(
                     (_LAUNCH_PREFIX, NAME_PREFIX, SPAWN_PREFIX))]
    except OSError:
        return n
    for name in names:
        try:
            key = name[:-len(".json")]
            pin = read_pin(session_name, key)
            if not isinstance(pin, dict):
                continue
            merged = narrowed(pin.get("rules"), pin.get("authors"))
            if merged is not None:
                write_pin(session_name, key, {**pin, "rules": merged})
                n += 1
        except Exception:
            log.debug("could not narrow a task pin of %s", session_name,
                      exc_info=True)
    return n


def narrow_own_rights(session_name: str, rules_for) -> bool:
    """Live reload: hold the own rights to what their authors may still do
    (*rules_for* as in :func:`narrow_triggers`). Never raises."""
    try:
        cur = read_own_rights(session_name)
        if cur is None or "rules" not in cur:
            return False
        extra: list[dict] = []
        for uid in cur["authors"]:
            r = rules_for(uid)
            if r:
                extra += list(r)
        if not extra:
            return False
        merged = _strictest_rules([cur["rules"], *extra])
        if merged == cur["rules"]:
            return False
        write_own_rights(session_name, {"rules": merged, "authors": cur["authors"]})
        return True
    except Exception:
        log.debug("could not narrow the own rights of %s", session_name,
                  exc_info=True)
        return False


def clear_own_rights(session_name: str) -> None:
    try:
        own_rights_path(session_name).unlink(missing_ok=True)
    except OSError:
        pass


def _strictest_rules(rules: list[dict]) -> dict:
    return safety_rules(merge_snapshots(
        [{**r, "queued_at": float("-inf")} for r in rules]))


#: A task notification's header (2.1.334/2.1.336, shells and agents alike):
#: ``<task-notification>``, its ``<task-id>``, then the ``<tool-use-id>`` of the
#: call that launched it.
_HEADER_TOOL_USE_ID_RE = re.compile(
    r"\A\s*<task-notification>\s*<task-id>[^<]{0,128}</task-id>\s*"
    r"<tool-use-id>\s*([A-Za-z0-9_-]{1,59})\s*</tool-use-id>")


def _header_tool_use_id(prompt) -> str | None:
    """The ``<tool-use-id>`` in a task notification's header (right after
    its ``<task-id>``): the call that launched the task it reports on.
    Never one quoted further on (its summary or result carry the task's
    own output)."""
    if not isinstance(prompt, str):
        return None
    m = _HEADER_TOOL_USE_ID_RE.match(prompt)
    return m.group(1) if m else None


#: The ``<task-id>`` right after a notification's opening tag. A resumed
#: agent's notifications name only it (the agent id), never the call that
#: launched it: that is read through the launch link (:func:`launch_pin_for_agent`).
_HEADER_TASK_ID_RE = re.compile(
    r"\A\s*<task-notification>\s*<task-id>\s*([A-Za-z0-9_-]{1,64})\s*</task-id>")


def _header_task_id(prompt) -> str | None:
    """The ``<task-id>`` in a task notification's header (right after its
    opening tag). Never one quoted further on."""
    if not isinstance(prompt, str):
        return None
    m = _HEADER_TASK_ID_RE.match(prompt)
    return m.group(1) if m else None


def _task_blocks(prompt: str) -> list[str]:
    """Each ``<task-notification>`` block of a wake-up prompt, from its
    opening tag on, quoted ones included: for rights every block counts
    and the strictest wins (see :func:`self_woken_snapshot`)."""
    out = []
    start = prompt.find("<task-notification>")
    while start != -1:
        nxt = prompt.find("<task-notification>", start + 1)
        out.append(prompt[start:nxt if nxt != -1 else len(prompt)])
        start = nxt
    return out


def wake_sha(prompt) -> str | None:
    """The fingerprint of a wake-up's text: ``enforce`` anchors its turn on
    the transcript row with exactly this text."""
    if not isinstance(prompt, str) or not prompt:
        return None
    return hashlib.sha256(prompt.encode("utf-8", "surrogatepass")).hexdigest()


def _block_pins(session_name: str, block: str) -> list[dict | None]:
    """The launch rights that count for one task notification *block*, each
    a pin, ``{}`` (cannot be trusted: the peer floor) or None (not known).

    - The call its header names (``<tool-use-id>``): that call's pin.
    - The agent or task it names, when it names no call.
    - Both, for an agent a follow-up message started again: its next report
      names that SendMessage call (since 2.1.293), whose turn may have had
      more rights than the one that launched the agent. An agent whose
      launch was never recorded is then not known at all."""
    tid, task = _header_tool_use_id(block), _header_task_id(block)
    launch = launch_pin_for_agent(session_name, task) if task else None
    # An agent's report: every message sent into it counts as well.
    msgs = agent_message_pins(session_name, [
        k for k in (message_key(tid), message_key(task)) if k is not None])
    if not tid:
        return [launch, *msgs]
    pin = read_pin(session_name, task_pin_key(tid))
    if isinstance(pin, dict) and pin.get("tool") == "SendMessage":
        return [pin, launch, *msgs]
    return [pin, *msgs]


def _names_a_task(prompt) -> bool:
    """A notification about a background task (``<task-id>`` or
    ``<tool-use-id>``), not Claude Code's own goal check-in or retry, which
    names none."""
    return isinstance(prompt, str) and ("<task-id>" in prompt or "<tool-use-id>" in prompt)


#: A background agent's message to its own session's main thread, as
#: Claude Code queues it (SendMessage ``to: "main"``, measured with
#: 2.1.352): the prompt opens with ``<agent-message from="<agent id>">``.
#: The transcript's copy has this one preface line before it.
_AGENT_MESSAGE_RE = re.compile(r'<agent-message\x20from="([^"\n]{1,64})">')
#: That preface line, exactly (a pattern, so the code holds no English).
_AGENT_MESSAGE_PREFACE_RE = re.compile(r"Another\x20Claude\x20session\x20sent\x20a\x20message:\n")


def agent_message_sender(prompt) -> str | None:
    """The agent id a prompt that is a background agent's message to its
    session names, or None. The tag must open the prompt, or follow Claude
    Code's own preface sentence and nothing else: any other first line (a
    slash command an admin sends raw, with the tag in its arguments) is
    not one. Only a claim: the turn is held to that agent's rights
    (:func:`self_woken_snapshot`), and ``enforce`` honours it only when
    the row that starts the turn carries the same id as ``senderTaskId``,
    which Claude Code stamps from the sending loop."""
    if not isinstance(prompt, str):
        return None
    preface = _AGENT_MESSAGE_PREFACE_RE.match(prompt)
    m = _AGENT_MESSAGE_RE.match(prompt, preface.end() if preface else 0)
    if m is None:
        return None
    agent = m.group(1)
    return agent if agent_launch_key(agent) is not None else None


def task_pin_key(tool_use_id) -> str | None:
    """The pin name a background task's launch rights are kept under
    (:func:`write_pin`), or None for an id that cannot be one."""
    if not isinstance(tool_use_id, str) or not 0 < len(tool_use_id) <= 59:
        return None
    return f"task-{tool_use_id}"


def launch_pin_key(tool_use_id) -> str | None:
    """The pin name an Agent call's rights (the launch of its agent) are
    kept under: :func:`task_pin_key`, and for an id with letters a pin name
    cannot hold, a name made from its hash (a call through a gateway may
    have one): such a launch is still refused only when it cannot be
    saved."""
    if task_pin_key(tool_use_id) is not None and set(tool_use_id) <= _AGENT_ID_OK:
        return task_pin_key(tool_use_id)
    part = _id_part(tool_use_id)
    return f"task-{part}" if part else None


def _own_rights_rules(own) -> dict | None:
    if own == {"terminal": True}:
        from aipager.peer_auth import UNRESTRICTED_RULES
        return dict(UNRESTRICTED_RULES)
    if own is not None:
        return dict(own["rules"])
    return None


def self_woken_snapshot(session_name: str, current, turn_start_size,
                        prompt: str = "", transcript_path=None) -> dict:
    """The snapshot of a turn Claude Code started by itself with no job of
    the session running (``turn_origin: "self"``).

    - A goal check-in or retry (names no background task): the session's
      own rights (:func:`read_own_rights`; the floor when none are
      recorded).
    - A message one of its background agents sent the main thread
      (:func:`agent_message_sender`): that agent's launch rights (through
      its launch link, else the pin it got when it started) and the own
      rights, strictest wins; an agent with neither gets what a task with
      no pin gets. Marked ``wake_agent``.
    - A cross-session notice (:mod:`aipager.idle_notice`): the own rights;
      ``enforce`` narrows them to the notice's.
    - Background tasks' notifications (``<task-id>``/``<tool-use-id>``,
      one or several blocks): never more than any turn that launched one.
      Each block's launch rights pinned (:func:`task_pin_key`, by the id in
      its header) count, with the own rights (when recorded), strictest
      wins; a block whose header names no tool-use-id is resolved through
      its agent's (or Monitor's) launch link when one was recorded
      (:func:`launch_pin_for_agent`; a link that cannot be trusted counts
      the peer floor). A block with none (launched before they were
      recorded, the pin expired, a producer never pinned) adds the own
      rights (else the floor) and the snapshot it found (*current*).

    The effective floor lists are added unless the result bypasses it.
    Nothing of the turn before is carried but its style text: no peer
    check, no joins, no note bodies, no reply context. ``enforce`` decides
    it from its own bytes since *turn_start_size*, narrowed by anything
    from outside the session in them."""
    from aipager.idle_notice import is_notice, marked_with
    own = read_own_rights(session_name)
    own_rules = _own_rights_rules(own)
    agent = agent_message_sender(prompt)
    if is_notice(prompt):
        # Like a goal check-in; the notice's own rights, which the session
        # is marked with, narrow it at every tool call (``enforce``). Before
        # anything its quoted text says. No mark, no own rights.
        snap = (own_rules if own_rules is not None and marked_with(session_name, prompt)
                else floor_snapshot())
    elif agent is not None:
        # One of the session's background agents sent its main thread a
        # message (SendMessage): never more than the turn that launched
        # that agent, as its report would be, nor than the own rights.
        pin = agent_sender_pin(session_name, agent, transcript_path)
        # Every message sent into that agent counts too (batch s2a).
        parts = [m["rules"] for m in agent_message_pins(
            session_name, agent_message_keys(session_name, agent, transcript_path))]
        if pin is None:
            parts.append(safety_rules(current) if isinstance(current, dict)
                         else safety_rules(floor_snapshot()))
            if isinstance(current, dict) and isinstance(current.get("earlier_turns"), dict):
                parts.append(safety_rules(current["earlier_turns"]))
            if own_rules is None:
                parts.append(safety_rules(floor_snapshot()))
        else:
            rules = pin.get("rules") if isinstance(pin, dict) else None
            parts.append(safety_rules(rules) if _well_formed_rules(rules)
                         else safety_rules(peer_floor_snapshot()))
        if own_rules is not None:
            parts.append(own_rules)
        snap = _strictest_rules(parts) if len(parts) > 1 else dict(parts[0])
    elif _names_a_task(prompt):
        # One wake-up can carry several notifications (agent_tree): every
        # one counts, the strictest wins. A block that names no pinned task
        # brings the fallback in. Text quoted in a result that looks like a
        # block only adds terms, so it can only narrow.
        #
        # On purpose, every block counts here, quoted ones included (unlike
        # agent_tree.still_running_notes, which reads only top-level blocks
        # for job bookkeeping). Rights must fail closed: a result is the
        # task's own output and can hold a literal </result> or a whole
        # crafted block, so a "top-level only" reading could be steered
        # into dropping a stricter real block. Counting all of them can
        # only narrow: an owner agent's report quoting a member agent's
        # block gets the member's rules.
        parts: list[dict] = []
        unpinned = False
        earlier = False
        blocks = _task_blocks(prompt)
        # A resumed agent's report, and a Monitor's event or expiry notice,
        # can name only the agent or the task: the call that launched it is
        # read from the link its PostToolUse left (never from text quoted
        # further on).
        for block in blocks:
            for pin in _block_pins(session_name, block):
                if pin is None:
                    unpinned = True
                    # A task launched after the turns before *current*'s own
                    # ended is none of theirs (batch s2a).
                    earlier = earlier or not (isinstance(current, dict) and launched_since(
                        transcript_path, _header_tool_use_id(block),
                        current.get("reports_from")))
                    continue
                rules = pin.get("rules") if isinstance(pin, dict) else None
                parts.append(safety_rules(rules) if _well_formed_rules(rules)
                             else safety_rules(peer_floor_snapshot()))
        if unpinned or not blocks:
            parts.append(safety_rules(current) if isinstance(current, dict)
                         else safety_rules(floor_snapshot()))
            if (isinstance(current, dict) and isinstance(current.get("earlier_turns"), dict)
                    and (earlier or not blocks)):
                # The turn found is a queued message's own; the task may be
                # one of the turns before it.
                parts.append(safety_rules(current["earlier_turns"]))
            if own_rules is None:
                parts.append(safety_rules(floor_snapshot()))
        if own_rules is not None:
            parts.append(own_rules)
        snap = _strictest_rules(parts) if len(parts) > 1 else dict(parts[0])
    elif own_rules is not None:
        snap = own_rules
    else:
        snap = floor_snapshot()
    if snap.get("bypass_safety") is not True:
        lists = safety_floor_lists()
        for f in ("deny_paths_no_access", "deny_paths_no_write",
                  "deny_bash_patterns"):
            snap[f] = sorted(set(snap.get(f) or []) | set(lists[f]))
    if own is not None and "authors" in own:
        snap["drivers"] = [{"user_id": a, "label": "", "role": ""}
                           for a in own["authors"]]
    # A wake-up that comes while this turn's job runs starts from the own
    # rights, as one would with no job running (:func:`wake_in_job_snapshot`),
    # not from what this wake-up's reports took away.
    base = _with_floor_lists(safety_rules(own_rules) if own_rules is not None
                             else safety_rules(floor_snapshot()))
    snap[JOB_RULES_FIELD] = base
    snap["turn_origin"] = "self"
    snap["verify_origin"] = True
    sha = wake_sha(prompt)
    if sha is not None:
        snap["wake_sha"] = sha
    if agent is not None:
        # ``enforce`` anchors the turn on the row this agent sent
        # (``senderTaskId``), not on the text: the transcript's copy has a
        # preface and a trailer the queued prompt has not.
        snap["wake_agent"] = agent
    if isinstance(turn_start_size, int) and not isinstance(turn_start_size, bool):
        snap["turn_start_size"] = turn_start_size
    snap["style_text"] = (current.get("style_text") or ""
                          if isinstance(current, dict) else "")
    snap["reply_context"] = ""
    return snap


def _well_formed_rules(rules) -> bool:
    from aipager.peer_auth import well_formed_rules
    return well_formed_rules(rules)


def turn_open_mark(session_name: str) -> str | None:
    """What the turn-open file holds (the time it was written: the running
    turn's mark, new for every turn the hook or the daemon opens), or None
    when no turn is open or it cannot be read. Never raises."""
    try:
        if not _notes_folder(session_name):
            return None
        mark = own_files.read(turn_open_path(session_name)).decode("ascii").strip()
    except (OSError, ValueError):
        return None
    return mark[:64] or None


def turn_is_open(session_name: str) -> bool:
    """True while a turn is running (the turn-open file exists). An error
    other than "not there" reads as open, and so does a notes folder that is
    not ours: the stricter answer."""
    if own_files.foreign(notes_dir(session_name)):
        return True
    try:
        os.stat(turn_open_path(session_name))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


# A non-empty ``allow_tools`` is a whitelist; an EMPTY one means "no
# restriction from this axis" (``safety.tool_violation``: ``if allow_tools
# and tool_name not in allow_tools``). A literal set-intersection of allow
# lists is therefore wrong: empty ∩ non-empty = empty = unrestricted, which
# is WIDER than the non-empty contributor. When every non-empty contributor's
# allow list has been intersected down to nothing (two notes whitelisting
# disjoint tools), the merge must not fall back to "empty = unrestricted" —
# it substitutes this sentinel instead, which cannot equal any real tool
# name, so ``tool_violation`` denies every tool rather than allowing all of
# them.
_ALLOW_TOOLS_SENTINEL: tuple[str, ...] = ("\x00none",)

# The built-in safety floor: no bypass, no tool restriction beyond the
# hard-coded path/bash denies. Extracted here so BOTH fallback sites —
# ``enforce.decide()``'s "no snapshot on disk" branch and
# ``merge_snapshots([])``'s "no outstanding notes" branch — read the exact
# same object rather than two hand-maintained copies that could drift.
# Callers must treat this as read-only; a caller that wants a mutable copy
# should ``dict(FLOOR_SNAPSHOT)`` rather than mutate it in place.
# It is the answer for a turn nobody can be held to, so it is at least as
# strict as the built-in ``user`` role: no code-running tools, writes
# confined (2026-09-27 — it used to leave Bash on).
FLOOR_SNAPSHOT: dict = {
    "bypass_safety": False,
    "confine_writes": True,
    "deny_tools": list(safety.RESTRICTED_DENY_TOOLS),
    "allow_tools": [],
    # The credential files too (roadmap 8.79), as for the ``user`` role.
    "deny_paths_no_access": [*safety.DENY_PATHS_NO_ACCESS,
                             *safety.CREDENTIAL_PATHS],
    "deny_paths_no_write": list(safety.DENY_PATHS_NO_WRITE),
    "deny_bash_patterns": list(safety.DENY_BASH_PATTERNS),
}

# What every snapshot carries whoever it is for: the built-in path and
# command floor, without the floor role's own additions (the credential
# files are a restricted-role default, which an admin's turn never has).
# The operator's ``safety:`` section of policy.yaml adds to it
# (:func:`safety_floor_lists`, roadmap 8.96).
_BASE_FLOOR_LISTS: dict = {
    "deny_paths_no_access": safety.DENY_PATHS_NO_ACCESS,
    "deny_paths_no_write": safety.DENY_PATHS_NO_WRITE,
    "deny_bash_patterns": safety.DENY_BASH_PATTERNS,
}

#: The three safety-floor lists and the ``Policy`` attributes that extend
#: each (``policy.yaml``'s ``safety:`` section, built-ins first).
_FLOOR_LIST_ATTRS: tuple[tuple[str, str], ...] = (
    ("deny_paths_no_access", "safety_deny_paths_no_access"),
    ("deny_paths_no_write", "safety_deny_paths_no_write"),
    ("deny_bash_patterns", "safety_deny_bash_patterns"),
)

# ---------------------------------------------------------------------------
# The effective safety floor (roadmap 8.96).
#
# Every non-owner turn is held to the built-in floor plus the operator's
# ``safety:`` section of policy.yaml. The daemon knows the policy: it
# registers it here (:func:`set_live_policy`, at start and on every live
# reload) and writes the resulting lists to :func:`floor_path`. The hook
# never parses policy.yaml: when it needs the floor without a snapshot
# to read it from (no snapshot, a failed pick-up, an unattributed turn),
# it reads that small file once per process. A missing, unreadable or
# malformed file gives the built-in floor: never less than the built-ins
# (anything the file adds is only ever added).
# ---------------------------------------------------------------------------

#: The largest floor file read; anything bigger reads as corrupt.
_FLOOR_FILE_MAX_BYTES = 1 << 20

#: The daemon's floor lists, set by :func:`set_live_policy`.
_live_floor_lists: dict | None = None
#: The floor lists read from :func:`floor_path` (a process with no live
#: policy, i.e. the hook), cached for the process.
_file_floor_lists: dict | None = None
#: Whether the install has members, as that file says (None: it does not
#: say, or cannot be read), read with the lists (:func:`install_has_members`).
_file_members: bool | None = None


def floor_path() -> Path:
    """The daemon-written effective floor. Under the protected
    ``/tmp/claude-policy-*`` path, named so no session's snapshot can
    collide with it (session names never hold a dot), and per OS user, so
    two users' daemons on one host never share it (each hook ignores a
    file it does not own). A plain function, like :func:`snapshot_path`,
    so tests can redirect it."""
    return Path(instance.runtime_tmp_dir()) / f"claude-policy-.floor-{_own_uid()}.json"


def _with_builtins(base, extra) -> tuple[str, ...]:
    """*base* (a built-in list) followed by the strings of *extra* it
    does not already hold, in order. Anything that is not a list or
    tuple of strings adds nothing."""
    out = list(base)
    if isinstance(extra, (list, tuple)):
        for x in extra:
            if isinstance(x, str) and x not in out:
                out.append(x)
    return tuple(out)


def policy_floor_lists(policy) -> dict:
    """The effective floor lists of *policy*: the built-in lists, then
    the policy's ``safety:`` additions. Pure."""
    return {f: _with_builtins(_BASE_FLOOR_LISTS[f],
                              getattr(policy, attr, ()))
            for f, attr in _FLOOR_LIST_ATTRS}


def _own_uid() -> int:
    """This process's user id (a seam for tests)."""
    return os.getuid()


def _read_floor_file() -> dict:
    """The floor lists in :func:`floor_path`, each on top of the
    built-ins; the built-ins alone when the file is missing, not ours
    (another user could have created the name first in ``/tmp``), too
    big, not JSON, not a mapping, or fails in any other way: fail
    closed, never less, and never raises. Sets :data:`_file_members`
    from the same read."""
    global _file_members
    _file_members = None
    try:
        raw = own_files.read(floor_path(), _FLOOR_FILE_MAX_BYTES, uid=_own_uid())
        if len(raw) > _FLOOR_FILE_MAX_BYTES:
            raise ValueError("floor file too big")
        data = json.loads(raw)
        # Not a mapping: ``.get`` raises below, which reads as corrupt.
        lists = {f: _with_builtins(_BASE_FLOOR_LISTS[f], data.get(f))
                 for f, _attr in _FLOOR_LIST_ATTRS}
        if data.get("members") is False:
            _file_members = False
        return lists
    except Exception:
        # Anything at all (a parser RecursionError on deeply nested
        # brackets included): the built-in floor.
        return {f: tuple(_BASE_FLOOR_LISTS[f]) for f, _a in _FLOOR_LIST_ATTRS}


def safety_floor_lists(policy=None) -> dict:
    """The floor lists every non-owner turn is held to: *policy*'s when
    given, else the daemon's live policy (:func:`set_live_policy`), else
    (the hook) the daemon-written :func:`floor_path`, read once."""
    global _file_floor_lists
    if policy is not None:
        return policy_floor_lists(policy)
    if _live_floor_lists is not None:
        return _live_floor_lists
    if _file_floor_lists is None:
        _file_floor_lists = _read_floor_file()
    return _file_floor_lists


#: Whether the daemon's install has members (:func:`set_live_policy`).
_live_members: bool | None = None


def write_floor_file(lists: dict, members: bool | None = None) -> None:
    """Atomic-write the effective floor lists for the hook (best-effort,
    0600, like the snapshots), and whether the install has members when
    *members* is known (an older hook ignores the key)."""
    path = floor_path()
    out: dict = {f: list(lists[f]) for f, _a in _FLOOR_LIST_ATTRS}
    if isinstance(members, bool):
        out["members"] = members
    try:
        own_files.write(path, json.dumps(out))
    except OSError:
        log.warning("could not write the safety floor %s: the hook's "
                    "fallbacks use the built-in floor", path, exc_info=True)


def set_live_policy(policy, members: bool | None = None) -> None:
    """Make *policy*'s safety section the floor of every snapshot this
    process writes from now on, and hand it to the hook
    (:func:`write_floor_file`), with whether the install has members
    (``hook_guard.has_members``; None: unknown, which the hook takes as
    yes). Called by the daemon at start and after every live reload."""
    global _live_floor_lists, _live_members
    _live_floor_lists = policy_floor_lists(policy)
    _live_members = members
    write_floor_file(_live_floor_lists, members)


def floor_snapshot(policy=None) -> dict:
    """:data:`FLOOR_SNAPSHOT` with the effective floor lists
    (:func:`safety_floor_lists`) added: the answer for a turn nobody can
    be held to. Equal to :data:`FLOOR_SNAPSHOT`, list order included,
    when policy.yaml adds nothing. A fresh dict each call. Never raises:
    it is the last-resort answer of every failure path (the hook's
    ``snapshot_after_failure`` included), so anything going wrong here
    gives the built-in floor."""
    try:
        lists = safety_floor_lists(policy)
        snap = dict(FLOOR_SNAPSHOT)
        for f, _attr in _FLOOR_LIST_ATTRS:
            snap[f] = list(_with_builtins(FLOOR_SNAPSHOT[f], lists[f]))
        return snap
    except Exception:
        log.debug("effective floor failed, using the built-in one",
                  exc_info=True)
        return {k: list(v) if isinstance(v, list) else v
                for k, v in FLOOR_SNAPSHOT.items()}


def resolve_snapshot(role, scope, member, style_text: str = "",
                     reply_context: str = "", *, policy=None,
                     root_bound=None) -> dict:
    """Compute the effective rule sets for a driver (pure).

    ``role`` is a policy.Role (or None), ``scope`` a scope.Scope (or
    None), ``member`` a scope.Member (or None). Deny lists union across
    scope + role + member; the safety floor (paths + bash) always
    applies on top of any role/member additions.

    ``style_text`` is unrelated to safety — it's the precomputed
    `/settings` reply-style instruction block (see
    ``aipager.preferences.style_text``) for the ``UserPromptSubmit``
    hook to print verbatim. Carried on this snapshot rather than a
    second file because it's the same "what does the hook need to know
    about this turn" write, already firing at the right time.

    ``reply_context`` is likewise unrelated to safety — the rendered
    reply-pointer wording (design.md "reply context" feature) for the
    same hook to print alongside ``style_text``. Defaulted to ``""`` so
    a caller that forgets to pass it clears any stale value from a
    prior turn rather than leaking it (the staleness guard — see
    ``write_snapshot`` below and ``session_ops._inject_prompt``).

    The safety floor is the built-in one plus policy.yaml's ``safety:``
    section (roadmap 8.96): *policy*'s when given, else the daemon's
    live policy (:func:`safety_floor_lists`).

    ``root_bound`` (``member_root.RootBound``: ``root`` and ``deny``,
    computed by the daemon for the scope the sender's role comes from)
    holds a role without ``can_manage`` to its members' root folder: the
    result gains ``root``, and every other scope's root goes into
    ``deny_paths_no_access``. Ignored for a role with ``can_manage`` and
    for no role, so an owner's or admin's snapshot has no ``root``.
    """
    floor_lists = safety_floor_lists(policy)
    bypass_safety = bool(role and role.bypass_safety)
    bypass_role_denies = bool(role and role.bypass_role_denies)

    deny_tools: set[str] = set()
    allow_tools: set[str] = set()
    no_access: set[str] = set(floor_lists["deny_paths_no_access"])
    no_write: set[str] = set(floor_lists["deny_paths_no_write"])
    bash: set[str] = set(floor_lists["deny_bash_patterns"])

    if role is None:
        # No role: a sender aipager cannot attribute. Held to the floor's
        # tools, like a turn with no note at all (2026-09-27), and kept off
        # the credential files like the floor (roadmap 8.79).
        deny_tools |= set(FLOOR_SNAPSHOT["deny_tools"])
        no_access |= set(FLOOR_SNAPSHOT["deny_paths_no_access"])
    if not bypass_role_denies:
        if scope:
            deny_tools |= set(scope.deny_tools)
        if role:
            deny_tools |= set(role.deny_tools)
            allow_tools |= set(role.allow_tools)
            no_access |= set(role.deny_paths_no_access)
            no_write |= set(role.deny_paths_no_write)
            bash |= set(role.deny_bash_patterns)
        if member:
            deny_tools |= set(getattr(member, "deny_tools", ()))
            allow_tools |= set(getattr(member, "allow_tools", ()))

    root = None
    if (root_bound is not None and role is not None
            and getattr(role, "can_manage", False) is not True):
        # Applied whatever the bypasses, like the floor lists: the root
        # follows can_manage, not bypass_role_denies.
        root = safety.normalise_root(getattr(root_bound, "root", None))
        for p in getattr(root_bound, "deny", ()) or ():
            if isinstance(p, str) and p and "\x00" not in p:
                no_access.add(p.rstrip("/") + "/**")
        for g in getattr(root_bound, "deny_globs", ()) or ():
            if isinstance(g, str) and g.startswith("/") and "\x00" not in g:
                no_access.add(g)
        for b in getattr(root_bound, "deny_bash", ()) or ():
            if isinstance(b, str) and b and "\x00" not in b:
                bash.add(b)

    out = {
        "origin": "telegram",
        "bypass_safety": bypass_safety,
        # Writes confined to the session's folder + scratchpad (roadmap
        # 8.50) for every sender without the owner's bypass or an
        # admin's role-deny bypass — an unknown sender (no role) too.
        "confine_writes": not (bypass_safety or bypass_role_denies),
        "deny_tools": sorted(deny_tools),
        "allow_tools": sorted(allow_tools),
        "deny_paths_no_access": sorted(no_access),
        "deny_paths_no_write": sorted(no_write),
        "deny_bash_patterns": sorted(bash),
        "style_text": style_text,
        "reply_context": reply_context,
    }
    if root is not None:
        out["root"] = root
    return out


def write_snapshot(session_name: str, role, scope, member,
                   style_text: str = "", reply_context: str = "", *,
                   policy=None, root_bound=None) -> None:
    """Atomic-write the resolved snapshot for a session (best-effort).

    ``reply_context`` defaults to ``""`` — every one of the (12+)
    ``_inject_prompt`` call sites unrelated to a reply passes nothing,
    so the snapshot is overwritten with an explicit "not a reply" on
    every turn rather than silently keeping a prior turn's value.
    """
    data = resolve_snapshot(role, scope, member, style_text, reply_context,
                            policy=policy, root_bound=root_bound)
    path = snapshot_path(session_name)
    try:
        own_files.write(path, json.dumps(data))
    except OSError:
        log.debug("could not write policy snapshot %s", path, exc_info=True)


def read_snapshot(session_name: str) -> dict | None:
    """Read a session's snapshot, or None if absent/unreadable, or not this
    user's own (another user's rules: held to the strictest instead)."""
    try:
        return json.loads(own_files.read(snapshot_path(session_name)).decode("utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def write_merged_snapshot(session_name: str, snap: dict) -> None:
    """Atomic-write an already-computed snapshot dict (best-effort).

    Used by the ``UserPromptSubmit`` hook to persist the output of
    :func:`merge_snapshots`, and by the daemon's live reload to narrow a
    running turn (:func:`narrow_snapshot`, roadmap 8.80): two processes
    write the canonical ``/tmp/claude-policy-<session>.json``, so every
    write has a temporary file of its own (:func:`aipager.own_files.write`;
    two writers sharing one could interleave or lose a write). Kept separate so
    :func:`write_snapshot`'s own role/scope/member-based signature stays
    unchanged.
    """
    path = snapshot_path(session_name)
    try:
        own_files.write(path, json.dumps(snap))
    except OSError:
        log.debug("could not write merged policy snapshot %s", path,
                  exc_info=True)


# ---- Per-message notes -----------------------------------------------------

# Default for write_note's author_user_id: derive it from sender_key.
_FROM_SENDER_KEY = object()


def write_note(
    session_name: str, role, scope, member, *,
    msg_id: int | None, chat_id: int | None,
    sender_key: tuple[int, int] | None,
    body: str, raw_text: str,
    style_text: str = "", reply_context: str = "",
    author_user_id=_FROM_SENDER_KEY,
    scope_mode: bool = False,
    policy=None,
    root_bound=None,
    role_chat_id: int | None = None,
) -> Path | None:
    """Write one per-message policy note (design.md "queue handoff").

    ``scope_mode`` marks a note written by a daemon running with scopes
    (``aipager.yaml``). Only such notes make a slash-command record count
    as a Telegram prompt at the hook (roadmap 8.74,
    ``enforce._command_from_telegram``): in personal and legacy team mode
    every Telegram prompt is the operator's and stays unrestricted, as
    before.

    Carries the same resolved permission fields ``write_snapshot`` would
    have written (via :func:`resolve_snapshot`), plus everything the
    pick-up matcher and the daemon need: the originating ``msg_id`` /
    ``chat_id``, ``sender_key`` (``(scope_chat_id, driver_user_id)``, for
    the mixed-sender hold), ``body`` (the literal text sent to the pty,
    marker included — what the matcher searches for) and ``raw_text``
    (before the marker, so Retry does not double it), and ``queued_at``
    (wall-clock, for the TTL prune in :func:`list_outstanding_notes`).

    Best-effort, mirroring :func:`write_snapshot`: any I/O failure is
    logged and swallowed rather than raised, so a full ``/tmp`` or a
    permissions problem never blocks sending a prompt. Returns the
    written path, or ``None`` on failure.

    ``policy`` supplies the safety floor's policy.yaml additions (the
    daemon's live policy when ``None``, :func:`resolve_snapshot`).
    """
    note = resolve_snapshot(role, scope, member, style_text, reply_context,
                            policy=policy, root_bound=root_bound)
    note["msg_id"] = msg_id
    note["chat_id"] = chat_id
    if isinstance(role_chat_id, int) and not isinstance(role_chat_id, bool):
        # The chat the author's role came from: what they may do later is
        # looked up there (a scheduled prompt, ``bot.schedule_rights``).
        note["role_chat_id"] = role_chat_id
    note["sender_key"] = list(sender_key) if sender_key is not None else None
    # The prompt's real author (see note_driver_id). Callers that know
    # the sender was only a fallback pass author_user_id=None explicitly.
    if author_user_id is _FROM_SENDER_KEY:
        author_user_id = sender_key[1] if sender_key else None
    note["author_user_id"] = author_user_id if author_user_id else None
    # Who wrote it, for display only (a receipt names the turn's driver;
    # roadmap "peer message authority"). Never read for a decision.
    note["author_label"] = (str(getattr(member, "label", "") or "")[:64]
                            if member is not None else "")
    note["author_role"] = (str(getattr(member, "role", "") or "")[:32]
                           if member is not None else "")
    note["body"] = body
    note["raw_text"] = raw_text
    note["queued_at"] = time.time()
    note["scope_mode"] = scope_mode is True

    d = notes_dir(session_name)
    try:
        if not _notes_folder(session_name, create=True):
            return None
    except OSError:
        log.debug("could not create notes dir %s", d, exc_info=True)
        return None

    fname = f"{int(note['queued_at'] * 1_000_000)}-{secrets.token_hex(2)}.json"
    path = d / fname
    try:
        own_files.write(path, json.dumps(note))
    except OSError:
        log.debug("could not write note %s", path, exc_info=True)
        return None
    return path


def list_outstanding_notes(
    session_name: str, *, now: float | None = None,
    expired_out: list | None = None, damaged_out: list | None = None,
) -> list[dict]:
    """Every not-yet-consumed note for a session, oldest first.

    A note that is there but cannot be read as one (cut off, bad bytes, not
    ours, a read error) is not in the list: whose message it was, and what
    that one may do, nobody can tell. A caller that derives rights from the
    list passes ``damaged_out`` and counts what it collects, one entry with
    the strictest rules for each (:func:`_damaged_note`); without it a
    member's message would get the rights of whoever else is waiting. It
    ages like any other note, by its file's time. One that is gone by the
    time it is read was consumed.

    TTL-prunes as a side effect: any note whose ``queued_at`` is older
    than ``QUEUE_MAX_AGE_SECONDS`` is unlinked from disk (best-effort)
    and excluded from the returned list — a note this old will never
    plausibly still be the thing a live pick-up is matching against, and
    dropping it only ever makes a later fallback merge MORE restrictive
    (never less), so nothing on the safety side is lost by bounding the
    directory this way. Pass ``expired_out`` (a list) to also collect the
    pruned notes themselves — callers that need to raise a best-effort
    notice about them (e.g. the ``UserPromptSubmit`` hook) pass a list;
    everyone else leaves it ``None`` and pays nothing extra.

    Each returned dict carries an internal ``"_path"`` key (its file's
    ``Path``) for :func:`delete_notes` — not part of the JSON on disk,
    and not meaningful to callers beyond passing the dict back in.
    ``now`` is injectable for tests; real ``time.time()`` otherwise.
    """
    # Imported here, not at module level: every hook event imports this
    # module, and aipager.state pulls in the config, scope and yaml modules.
    from aipager.state import QUEUE_MAX_AGE_SECONDS

    now = now if now is not None else time.time()
    cutoff = now - QUEUE_MAX_AGE_SECONDS
    d = notes_dir(session_name)
    if not _notes_folder(session_name):
        return []
    try:
        entries = sorted(d.iterdir())
    except OSError:
        return []

    out: list[dict] = []
    for p in entries:
        if p.suffix == _RAN_SUFFIX and not p.with_suffix(".json").exists():
            # Its note is gone (consumed, swept): the mark means nothing.
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if p.suffix != ".json":
            continue
        try:
            note = json.loads(own_files.read(p))
        except (OSError, ValueError, RecursionError):
            note = None             # or gone meanwhile (_damaged_note looks)
        if not _reads_as_note(note):
            damaged = _damaged_note(p, cutoff)
            if damaged is not None and damaged_out is not None:
                damaged_out.append(damaged)
            continue
        try:
            queued_at_f = float(note.get("queued_at"))
        except (TypeError, ValueError):
            queued_at_f = now
        note["_path"] = p
        if _ran_long_enough(p, now):
            # A command that already ran (roadmap 8.37): not a message
            # anyone is waiting on, so not reported as expired either.
            _unlink_note(p)
            continue
        if queued_at_f < cutoff:
            _unlink_note(p)
            if expired_out is not None:
                expired_out.append(note)
            continue
        out.append(note)

    out.sort(key=lambda n: (n.get("queued_at") if isinstance(
        n.get("queued_at"), (int, float)) else now, str(n.get("_path"))))
    return out


def _reads_as_note(note) -> bool:
    """*note* has the parts its rules and its match are made of."""
    return (isinstance(note, dict) and isinstance(note.get("bypass_safety"), bool)
            and isinstance(note.get("body", ""), str)
            and all(isinstance(note.get(f) or [], list)
                    and all(isinstance(x, str) for x in note.get(f) or [])
                    for f in _LIST_FIELDS))


def _damaged_note(path: Path, cutoff: float) -> dict | None:
    """What stands for the note at *path*, which cannot be read, in a merge:
    the strictest rules, no text, no sender. ``None`` when it is gone, or
    older than *cutoff*: then it is removed."""
    try:
        written = os.lstat(path).st_mtime
    except FileNotFoundError:
        return None
    except OSError:
        written = cutoff
    if written < cutoff:
        _unlink_note(path)
        return None
    return {**_oldest(peer_floor_snapshot()), "body": "", "_path": path}


def damaged_notes(session_name: str) -> list[dict]:
    """The stand-ins (:func:`_damaged_note`) of the session's notes that
    cannot be read."""
    damaged: list[dict] = []
    list_outstanding_notes(session_name, damaged_out=damaged)
    return damaged


def notes_at_turn_end(session_name: str) -> list[dict]:
    """What :func:`expire_notes_after_turn_end` may sweep: every note that
    waits, one that cannot be read included. Claude Code reports a message
    when it is typed, so by then its message has come."""
    damaged: list[dict] = []
    return [*list_outstanding_notes(session_name, damaged_out=damaged), *damaged]


def count_damaged_notes(
    prompt: str, outstanding: list[dict], consumed: list[dict], damaged: list[dict],
) -> tuple[list[dict], list[dict]]:
    """``(outstanding, consumed)`` with the notes that cannot be read
    (*damaged*) counted, for :func:`snapshot_for_prompt`.

    Each waits with the strictest rules, so *prompt* gets them unless it
    matched a note of its own: a message carries its sender's marker, so a
    match says whose it is. A slash command is typed without one. With a
    damaged note beside it, it may be that note's, whoever else sent or
    typed the same command: it is held to the strictest rules too, and
    counts as a Telegram message.

    Nothing changes in an install only the owner uses."""
    if not damaged or not install_has_members():
        return outstanding, consumed
    if _first_token(prompt).startswith("/"):
        consumed = [{**damaged[0], "body": prompt, "scope_mode": True}, *consumed]
    return [*outstanding, *damaged], consumed


#: How long a slash command's note outlives the moment it ran (roadmap
#: 8.37). A local command (``/model``) fires no prompt hook, so nothing
#: would ever consume its note; a prompt-type one fires UserPromptSubmit
#: within a fraction of a second of the Enter and needs its note there to
#: be matched.
RAN_COMMAND_NOTE_GRACE_SECONDS: float = 10.0


#: The mark :func:`mark_command_notes_ran` leaves beside a note. A file of
#: its own, never a rewrite of the note: the pick-up hook may be deleting
#: that note at the same moment, and a rewrite could bring it back.
_RAN_SUFFIX = ".ran"


def _is_command_note(note: dict) -> bool:
    return str(note.get("raw_text") or "").lstrip().startswith("/")


def _unlink_note(path: Path) -> None:
    """Remove a note file and its ran mark (best-effort)."""
    for p in (path, path.with_suffix(_RAN_SUFFIX)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _ran_long_enough(path: Path, now: float) -> bool:
    try:
        ran_at = float(own_files.read(path.with_suffix(_RAN_SUFFIX), 64))
    except (OSError, ValueError):
        return False
    return now - ran_at >= RAN_COMMAND_NOTE_GRACE_SECONDS


def mark_command_notes_ran(
    session_name: str, notes: list[dict] | None = None, *,
    msg_id: int | None = None, chat_id: int | None = None,
    now: float | None = None,
) -> int:
    """Record that slash commands have run, so their notes expire
    :data:`RAN_COMMAND_NOTE_GRACE_SECONDS` later instead of lingering as
    "outstanding" for a day (roadmap 8.37). A lingering one read as a
    queued message to ``/clearqueue`` and, at the head of the queue,
    stopped every later pick-up from matching.

    Marks *notes* (from :func:`list_outstanding_notes`), or, when that is
    ``None``, the outstanding notes of message *msg_id* in chat *chat_id*.
    Only a command's note (its ``raw_text`` starts with ``/``) is ever
    marked, and a mark already made is kept. The note itself is never
    rewritten. Best-effort; returns how many notes were marked.
    """
    if notes is None:
        if msg_id is None:
            return 0
        notes = [n for n in list_outstanding_notes(session_name)
                 if n.get("msg_id") == msg_id and n.get("chat_id") == chat_id]
    stamp = time.time() if now is None else now
    marked = 0
    for note in notes:
        path = note.get("_path")
        if path is None or not _is_command_note(note):
            continue
        mark = Path(path).with_suffix(_RAN_SUFFIX)
        if mark.exists():
            continue
        try:
            own_files.write(mark, repr(stamp))
        except OSError:
            log.debug("could not mark note %s ran", path, exc_info=True)
            continue
        marked += 1
    return marked


def delete_notes(session_name: str, notes: list[dict]) -> None:
    """Best-effort unlink of a specific set of notes (matched or expired).

    Never touches any note NOT in ``notes`` — an unmatched note stays
    outstanding and feeds the next merge (design.md's soundness
    argument: an over- or under-eager match can only make a later turn
    MORE restrictive, never less).
    """
    for note in notes:
        path = note.get("_path")
        if path is None:
            continue
        _unlink_note(Path(path))


#: Claude Code's local slash commands: they run in the terminal with no
#: prompt (no UserPromptSubmit), so nothing ever consumes their note.
LOCAL_COMMANDS = frozenset({
    "/compact", "/model", "/effort", "/clear", "/cost", "/context", "/status",
    "/config", "/help", "/memory", "/permissions", "/usage", "/exit",
    "/quit", "/mcp", "/agents", "/hooks", "/doctor", "/export", "/rewind",
    "/resume", "/add-dir", "/theme", "/statusline", "/fast", "/output-style",
    "/release-notes", "/upgrade", "/login", "/logout", "/ide", "/vim",
})


def match_notes_prefix_run(outstanding: list[dict], content: str) -> list[dict]:
    """The longest PREFIX run of *outstanding* (oldest-first) whose
    ``body`` appears, in order, as a substring of *content*.

    Pure — no I/O, no TTL pruning, no snapshot writes. This is the exact
    matching loop ``notify_hook._match_and_promote`` has always used
    (design.md "turn anchor follows consumption"), extracted so it can
    also drive absorption detection (:func:`consume_notes_matching`)
    without duplicating the substring-run rule. Walks *outstanding* in
    order, searching for each note's ``body`` starting where the
    previous match left off; the first note whose body can't be found
    stops the run — everything before it is "matched", everything from
    it onward is not.

    Slash-command notes follow two extra rules ("peer message authority",
    C13):

    - A command is never batched with other text, so its note matches only
      a prompt that STARTS with that command (its first token), never one
      that merely contains it.
    - A LOCAL command's note (:data:`LOCAL_COMMANDS`: ``/compact``,
      ``/model``…) that does not match is passed over, not a stop. A local
      command runs with no prompt of its own and no hook that consumes its
      note, so its note lingers until a turn end marks it ran. Stopping
      there left the next real message unmatched, and its turn fell back
      to the strictest merge of everything waiting: the owner's own
      message ran with the lingering note's rights (a user's VM,
      2026-10-09). Passed over, it stays outstanding: it can still only
      make a fallback merge stricter.
    """
    # A message Claude Code held back for an invisible character it removes
    # only in some contexts was sent cleaned (roadmap 8.124): those
    # characters do not count on either side. Only here, where a note is
    # consumed: the later body checks (_only_note_bodies,
    # snapshot_for_unattributed_prompt, enforce._command_from_telegram)
    # compare raw text and fail closed (a stricter merge or the floor).
    content = invisible.without_context_dependent(content)
    matched: list[dict] = []
    cursor = 0
    for note in outstanding:
        body = invisible.without_context_dependent(note.get("body") or "")
        if not body:
            break
        if body.lstrip().startswith("/"):
            name = _first_token(body)
            if cursor == 0 and _first_token(content) == name \
                    and body.strip() in content:
                idx = content.find(body.strip())
                matched.append(note)
                cursor = idx + len(body.strip())
                continue
            if name in LOCAL_COMMANDS:
                continue
            break
        idx = content.find(body, cursor)
        if idx == -1:
            break
        matched.append(note)
        cursor = idx + len(body)
    return matched


def _first_token(text) -> str:
    parts = str(text or "").split(None, 1)
    return parts[0] if parts else ""


def match_notes_for_prompt(outstanding: list[dict], prompt: str) -> list[dict]:
    """The notes a ``UserPromptSubmit`` with *prompt* consumes:
    :func:`match_notes_prefix_run`, plus, for a slash command, the oldest
    command note that sent it when the run missed it (roadmap 8.74).

    A slash command is never batched with other messages, but a note
    still outstanding ahead of it (a local command such as ``/model`` or
    ``/clear``, which fires no prompt hook and lingers for
    :data:`RAN_COMMAND_NOTE_GRACE_SECONDS`) stops the prefix run at once.
    Unconsumed, the command's turn would keep the previous turn's
    snapshot and provenance, and the hook would read it as a terminal
    prompt: no rules at all. So for a prompt whose first token is ``/x``
    the oldest outstanding note whose body is in the prompt and whose own
    first token is ``/x`` is consumed too. Taking it can only hold the
    turn to that note's sender (fail closed). A command typed in the
    terminal at the same moment can take a Telegram note of the same text;
    the Telegram command, picked up later with no note, is still named by
    the bodies :func:`snapshot_for_prompt` carries forward. Pure.
    """
    matched = match_notes_prefix_run(outstanding, prompt)
    prompt = invisible.without_context_dependent(prompt)
    name = _first_token(prompt)
    if not name.startswith("/"):
        return matched
    if any(_first_token(n.get("body")) == name for n in matched):
        return matched
    for note in outstanding:
        if note in matched:
            continue
        body = invisible.without_context_dependent(note.get("body") or "")
        if body and _first_token(body) == name and body.strip() in prompt:
            return [*matched, note]
    return matched


def consume_notes_matching(session_name: str, content: str) -> list[dict]:
    """Match *content* (a transcript ``queue-operation`` line's own
    ``content`` field) against *session_name*'s outstanding notes and
    delete whichever ones matched — the absorption/pick-up-adjacent half
    of design.md "turn anchor follows consumption".

    Returns the matched notes (oldest first, :func:`match_notes_prefix_run`'s
    own order) so the caller can react/track/re-anchor on them. Returns
    ``[]`` when nothing outstanding matches — including a note the 5s
    Stop-triggered sweep (:func:`expire_notes_after_turn_end`) already
    swept: :func:`list_outstanding_notes` simply won't find it (R7 — the
    sweep stays the safety net, this function never resurrects anything
    it already dropped).

    Deliberately does NOT touch the merged policy snapshot
    (``merge_snapshots``/``write_merged_snapshot``) — unlike
    ``notify_hook._match_and_promote``, this path has no PreToolUse
    enforcement to feed: a message absorbed mid-turn never gets its own
    ``UserPromptSubmit``, so its safety fields were never merged in
    either, before or after this feature (spec.md: the notes' TTL and
    queue safety semantics are out of scope here). This function's only
    job is telling the reply-target machinery which notes were consumed,
    in order.

    Do NOT make ``notify_hook._match_and_promote`` call this function —
    that would call :func:`list_outstanding_notes` TWICE per pick-up
    (once here, once for ``_match_and_promote``'s own
    ``expired_out=expired`` collection), and ``list_outstanding_notes``
    TTL-prunes as a side effect: the first call would silently swallow
    the truly-expired notes before the second call ever sees them,
    under-reporting ``expired`` on the datagram. ``_match_and_promote``
    instead calls :func:`match_notes_prefix_run` directly, reusing ONLY
    the pure matcher.
    """
    outstanding = list_outstanding_notes(session_name)
    consumed = match_notes_prefix_run(outstanding, content)
    if consumed:
        delete_notes(session_name, consumed)
    return consumed


# Grace window for the Stop-triggered sweep below. A message injected
# into an already-BUSY session goes straight into Claude Code's own
# input handling; whether it becomes a fresh UserPromptSubmit (the
# normal `_match_and_promote` pick-up path deletes its note right
# then) or gets silently folded into the turn that was already running
# (no fresh UserPromptSubmit ever fires for it — the leak this fixes)
# is Claude Code's call, not ours, and both outcomes look identical
# from here until one of them happens. A genuine pick-up — including
# Claude Code auto-resubmitting queued input the instant a turn's Stop
# fires — completes within low single-digit milliseconds in practice
# (a hook round-trip plus one UDP datagram); 5s is generously larger
# than that while being negligible next to how long a real turn runs,
# so the sweep below essentially never races a legitimate pick-up.
MID_TURN_NOTE_GRACE_SECONDS: float = 5.0


async def expire_notes_after_turn_end(
    session_name: str, pre_notes: list[dict] | None = None, *,
    grace: float | None = None,
) -> int:
    """Sweep away notes that were outstanding when a session's turn
    ended and are STILL outstanding after a short grace period.

    Call once per Stop/StopFailure (turn end) event, with ``pre_notes``
    captured (:func:`notes_at_turn_end`) BEFORE any turn-end
    side effect (notably ``_drain_next_queued``, which may inject a
    brand-new prompt and write a brand-new note) has had a chance to
    run — that ordering is what keeps this sweep from ever touching a
    note some LATER turn wrote, even if that note happens to still be
    outstanding when the grace period elapses. If ``pre_notes`` is
    omitted, it's captured right here instead (fine for direct/test
    callers that don't need that ordering guarantee).

    After ``grace`` seconds (:data:`MID_TURN_NOTE_GRACE_SECONDS` by
    default), any of ``pre_notes`` still present on disk is deleted —
    the turn they belonged to has already ended, so if the normal
    pick-up path (a fresh ``UserPromptSubmit`` matching and deleting
    the note) hasn't happened by now, it isn't going to: the message
    was silently absorbed into the turn that just finished. Deleting
    the note makes a LATER merge AT LEAST as restrictive in the common
    case (the same soundness argument :func:`list_outstanding_notes`'s
    TTL prune relies on) — with one narrow, deliberately-accepted
    exception: if a genuine (not absorbed) resubmit takes longer than
    ``grace`` and the swept note was the note's session's ONLY
    outstanding one, the next merge falls back to
    :func:`floor_snapshot` instead of that note's own resolved rules.
    For the common ``bypass_safety`` case this is still safe (the floor
    denies more, never less); for a team/scope-mode member whose ROLE
    adds ``deny_tools``/``deny_paths`` beyond the hardcoded floor, that
    turn would then run under fewer restrictions than the role
    configures until the next note re-establishes them. Review
    rev-iter1-001: accepted because it requires the intersection of
    team/scope mode + a role with extra denies + a resubmit slower than
    ``MID_TURN_NOTE_GRACE_SECONDS`` + no other outstanding note — far
    narrower than the 24h-TTL status quo this replaces for the common
    case. Notes written AFTER this snapshot (e.g. by a queued message
    the same turn-end drains into a fresh BUSY turn) are never touched,
    matched or not.

    Best-effort and safe to call with nothing outstanding (returns 0
    immediately, no sleep). Returns the number of notes removed.
    """
    if pre_notes is None:
        pre_notes = notes_at_turn_end(session_name)
    if not pre_notes:
        return 0
    await asyncio.sleep(MID_TURN_NOTE_GRACE_SECONDS if grace is None else grace)
    still_paths = {n.get("_path") for n in notes_at_turn_end(session_name)}
    survivors = [n for n in pre_notes if n.get("_path") in still_paths]
    if survivors:
        delete_notes(session_name, survivors)
    return len(survivors)


def clear_notes_dir(session_name: str, *, keep: Iterable[str | Path] = ()) -> int:
    """Delete every outstanding note for a session (best-effort).

    Called by Stop, ``/clearqueue`` (and the Mini App's equivalent
    route), and session GONE/kill cleanup — so nothing lingers to
    restrict an unrelated future turn for the rest of its TTL. Returns
    the number of note files actually removed. The turn-open file is not
    a note and stays (:func:`clear_turn_open` removes it), as does every
    path in *keep* (exact paths: ``/clearqueue`` keeps the note of a
    message Claude Code still holds back in its input box when it does
    not wipe that box, roadmap 8.144).
    """
    d = notes_dir(session_name)
    if not _notes_folder(session_name):
        return 0
    try:
        entries = list(d.iterdir())
    except OSError:
        return 0
    kept = {Path(k) for k in keep}
    removed = 0
    for p in entries:
        if p in kept:
            continue
        if p.name in (TURN_OPEN_FILE, TURN_ENDED_FILE):
            # Not a note: clearing the queue mid-turn must not make the
            # running turn look over (roadmap 8.77), nor clearing it at a
            # Stop forget when that turn ended (a wake-up right after it
            # may still be its job's). Session teardown clears both.
            continue
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    try:
        d.rmdir()
    except OSError:
        pass
    return removed


def outstanding_sender_keys(
    session_name: str, *, max_age: float | None = None, now: float | None = None,
) -> set[tuple[int, int]]:
    """``{sender_key, ...}`` for outstanding notes younger than ``max_age``.

    Used by the mixed-sender hold (design.md): an inbound prompt from a
    Telegram user different from whoever already has a note outstanding
    must be held rather than merged in blind — this is what keeps two
    different humans' permissions from silently combining into one turn.

    ``max_age`` defaults to :data:`aipager.state.MIXED_SENDER_HOLD_WINDOW_SECONDS`
    — deliberately much shorter than :func:`list_outstanding_notes`'s own
    (24h) TTL. That longer TTL bounds a note's contribution to
    ``merge_snapshots``' safety-floor computation and must stay generous;
    THIS bound only decides how long a note may keep holding a
    different-looking sender's messages, which is a much narrower
    window in practice (see the constant's own comment). ``now`` is
    injectable for tests, exactly like :func:`list_outstanding_notes`.
    """
    from aipager.state import MIXED_SENDER_HOLD_WINDOW_SECONDS

    now = now if now is not None else time.time()
    cutoff_age = MIXED_SENDER_HOLD_WINDOW_SECONDS if max_age is None else max_age
    out: set[tuple[int, int]] = set()
    for note in list_outstanding_notes(session_name, now=now):
        try:
            age = now - float(note.get("queued_at"))
        except (TypeError, ValueError):
            age = 0.0  # malformed/missing timestamp: treat as fresh, don't hide it
        if age > cutoff_age:
            continue
        key = note.get("sender_key")
        if isinstance(key, list) and len(key) == 2:
            out.add((key[0], key[1]))
    return out


def queue_depth_parts(sess) -> tuple[int, int]:
    """``(queued, outstanding)`` — the two components summed by
    :func:`combined_queue_depth`.

    Split out so a display surface can show BOTH counts instead of one
    opaque total: a pile of stale/orphaned notes and a real held
    message are indistinguishable in a bare integer (the live incident
    this fixes: "Queue 16 pending" was 15 stale notes and one real
    message — intent.md).
    """
    return len(sess.pending_queue), len(list_outstanding_notes(sess.name))


def combined_queue_depth(sess) -> int:
    """``len(pending_queue) + len(outstanding notes)`` for a session.

    THE single place both chat (Stop's ack, ``/clearqueue``) and the
    Mini App (``queue_depth``, the clearqueue route) compute "how many
    prompts are behind this session's current turn", so the two
    surfaces can never disagree about the count (design.md file plan).
    Takes the whole session object (duck-typed: needs only ``.name`` and
    ``.pending_queue``) rather than a bare name, mirroring
    :func:`clear_session_files`'s shape.
    """
    queued, outstanding = queue_depth_parts(sess)
    return queued + outstanding


def merge_snapshots(notes: list[dict]) -> dict:
    """The single, pure implementation of "most restrictive of N notes".

    ``notes`` is any list of note dicts (as returned by
    :func:`list_outstanding_notes`, or a subset of them) — this function
    never touches disk and never mutates its input. Order of ``notes``
    does not affect the safety fields (they are ANDed/unioned/
    intersected, all order-independent); the LAST note by ``queued_at``
    supplies ``style_text``/``reply_context`` (those aren't safety
    fields — "what should the hook print for this turn" is naturally
    "whatever the most recent contributor asked for").

    At ``notes == []`` returns :func:`floor_snapshot` (the "empty floor"
    promotion path): the most restrictive answer when there is nothing
    to reason from at all. That is the only case that reads anything
    (in the hook, the daemon-written floor file, once per process).

    The merge never widens:

    - ``bypass_safety`` is True only if EVERY note's is True (vacuously
      False at n=0) — ANDed, not ORed.
    - Every ``deny_*`` list is the UNION across notes — a superset of
      every contributor's own list.
    - ``allow_tools`` is the tricky one. A non-empty ``allow_tools`` is a
      whitelist; an EMPTY one means "no restriction from this axis" —
      see ``safety.tool_violation``. A literal set-intersection of allow
      lists is therefore WRONG in the dangerous direction: empty ∩
      non-empty = empty = unrestricted, i.e. WIDER than the non-empty
      contributor. So this merge intersects only the NON-EMPTY allow
      lists (ignoring contributors that impose no restriction on this
      axis at all); if every contributor's allow_tools is empty, the
      merge's is empty too (no note restricts, so nothing should be
      restricted). If the intersection of the non-empty lists is itself
      empty (two notes whitelisting disjoint tools), the merge
      substitutes :data:`_ALLOW_TOOLS_SENTINEL` — a value that can never
      equal a real tool name — so ``tool_violation`` denies every tool
      rather than reading the empty result as "unrestricted".
    - ``root`` (a members' root folder) is :func:`safety.merge_roots`: a
      note without one imposes nothing on this axis, a narrower nested
      root wins, and roots that do not nest (or a malformed one) give
      :data:`safety.ROOT_SENTINEL`, never "no root".
    """
    if not notes:
        return floor_snapshot()

    ordered = sorted(notes, key=lambda n: n.get("queued_at") or 0)

    bypass_safety = all(bool(n.get("bypass_safety")) for n in ordered)
    # ORed: confined if any contributor is. A note without the field
    # (written before it existed) counts as confined unless it bypasses.
    confine_writes = any(
        n.get("confine_writes") is not False and not n.get("bypass_safety")
        for n in ordered
    )

    deny_tools: set[str] = set()
    deny_paths_no_access: set[str] = set()
    deny_paths_no_write: set[str] = set()
    deny_bash_patterns: set[str] = set()
    non_empty_allow_lists: list[set[str]] = []

    for n in ordered:
        deny_tools |= set(n.get("deny_tools") or ())
        deny_paths_no_access |= set(n.get("deny_paths_no_access") or ())
        deny_paths_no_write |= set(n.get("deny_paths_no_write") or ())
        deny_bash_patterns |= set(n.get("deny_bash_patterns") or ())
        allow = n.get("allow_tools") or ()
        if allow:
            non_empty_allow_lists.append(set(allow))

    if not non_empty_allow_lists:
        allow_tools: list[str] = []
    else:
        intersected = set.intersection(*non_empty_allow_lists)
        allow_tools = sorted(intersected) if intersected else list(
            _ALLOW_TOOLS_SENTINEL)

    last = ordered[-1]
    merged = {
        "origin": "telegram",
        "bypass_safety": bypass_safety,
        "confine_writes": confine_writes,
        "deny_tools": sorted(deny_tools),
        "allow_tools": allow_tools,
        "deny_paths_no_access": sorted(deny_paths_no_access),
        "deny_paths_no_write": sorted(deny_paths_no_write),
        "deny_bash_patterns": sorted(deny_bash_patterns),
        "style_text": last.get("style_text") or "",
        "reply_context": last.get("reply_context") or "",
    }
    root = safety.merge_roots(n.get("root") for n in ordered)
    if root is not None:
        merged["root"] = root
    return merged


# The line ``session_ops._inject_prompt`` prepends to every Telegram
# message in team/scope mode — the same test ``enforce._origin_from_transcript``
# uses to call a prompt Telegram-originated.
_TELEGRAM_MARKER = "[via Telegram"

# The safety fields a snapshot carries (everything ``merge_snapshots``
# reasons about). ``note_bodies`` is provenance, not a rule.
_LIST_FIELDS = ("deny_tools", "allow_tools", "deny_paths_no_access",
                "deny_paths_no_write", "deny_bash_patterns")


def telegram_marker(label: str | None = None, role: str | None = None) -> str:
    """The marker line of a Telegram message in scope mode, for its sender's
    *label* and, in a group, *role*: the one place that writes it, beside
    the one that finds it (:func:`marker_on_its_own_line`). A label may hold
    anything, a ``]`` too, and be of any length; what could end the line is
    written as a blank."""
    parts = [_TELEGRAM_MARKER]
    if label is not None:
        parts.append(f"@{label}")
        if role is not None:
            parts.append(f"role:{role}")
    return _LINE_BREAKERS.sub(" ", _MARKER_GAP.join(parts)) + "]"


_MARKER_GAP = " \u00b7 "
_LINE_BREAKERS = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]+")


def marker_on_its_own_line(prompt_text: str) -> str:
    """*prompt_text* with every marker line of :func:`telegram_marker` that
    something stands in front of put on a line of its own, where the rules
    look for it; the text itself when there is none. Read by the line, since
    a label may hold any character: the marker's start, then nothing or a
    name, and a ``]`` that ends the line, with another line after it."""
    lines = (prompt_text or "").split("\n")
    for i, line in enumerate(lines[:-1]):
        head = line.rstrip(" \t")
        if not head.endswith("]"):
            continue
        at = head.find(_TELEGRAM_MARKER, 1)
        while at != -1:
            rest = head[at + len(_TELEGRAM_MARKER):]
            if rest == "]" or rest.startswith(_MARKER_GAP):
                lines[i] = line[:at] + "\n" + line[at:]
                break
            at = head.find(_TELEGRAM_MARKER, at + 1)
    return "\n".join(lines)


def telegram_text_in(prompt_text: str) -> bool:
    """*prompt_text* holds a Telegram message's marker line, also one typed
    behind something that stood in the input box."""
    return _has_telegram_marker(marker_on_its_own_line(prompt_text))


def _has_telegram_marker(text: str) -> bool:
    return any(line.lstrip().startswith(_TELEGRAM_MARKER)
               for line in text.split("\n"))


def snapshot_for_unattributed_prompt(
    current: dict | None, outstanding: list[dict], prompt_text: str,
) -> dict | None:
    """The snapshot a ``UserPromptSubmit`` with NO matching note should
    leave behind, or ``None`` to fall back to the old answer
    (``merge_snapshots(outstanding)``, i.e. the floor when nothing waits).

    Roadmap 8.49. Claude Code fires ``UserPromptSubmit`` for prompts no
    Telegram note accounts for while a Telegram turn is still running:
    a message typed in the terminal and queued behind the turn (the hook
    fires at ENQUEUE — measured 2026-09-26, and on record since 2.1.259),
    a message from another local Claude session, the same Telegram
    message delivered a second time after a compact. Rebuilding the
    snapshot from "no notes" wrote the floor, demoting an owner's running
    turn mid-flight. Such a prompt adds no Telegram sender to the turn, so
    the turn keeps the snapshot it is running under — the last one written
    for this session — narrowed by every note still waiting
    (most-restrictive-wins, never wider than ``current`` on any axis).

    Kept only when the prompt carries no UNATTRIBUTED Telegram text: after
    removing every message body already merged into ``current``
    (``note_bodies``), no line may start with the Telegram marker. Anything
    else — a marked prompt no note matches and ``current`` was not built
    from — still cannot be attributed and falls back, fail closed.

    Returns ``None`` (fall back) as well when ``current`` is missing or not
    a well-formed snapshot. ``style_text``/``reply_context`` come from the
    newest outstanding note, else are blank — the kept snapshot must not
    re-inject the previous message's reply pointer into this prompt.
    """
    if not isinstance(current, dict):
        return None
    bodies = current.get("note_bodies") or []
    if not isinstance(bodies, list):
        return None
    bodies = [b for b in bodies if isinstance(b, str) and b]
    rest = prompt_text or ""
    for body in bodies:
        rest = rest.replace(body, "")
    if _has_telegram_marker(rest):
        return None
    carried = carried_snapshot(current)
    if carried is None:
        return None
    merged = merge_snapshots([carried, *outstanding])
    merged["note_bodies"] = bodies
    merged["scope_mode"] = current.get("scope_mode") is True
    return merged


def carried_snapshot(current) -> dict | None:
    """*current* (the snapshot a running turn is held to) as a note
    :func:`merge_snapshots` can merge, or ``None`` when it is missing or
    not a well-formed snapshot.

    The effective path and command floor (:func:`safety_floor_lists`) is
    re-applied (a hand-edited
    snapshot missing its deny lists is not carried without them; the
    credential files only for a confined turn, so an owner's or admin's
    turn does not gain them), the bypass is
    kept only if *current* had it, writes stay confined unless *current*
    explicitly was not, and it is the oldest contributor
    (``queued_at = -inf``), so it never supplies ``style_text`` or
    ``reply_context``. Shared by :func:`snapshot_for_unattributed_prompt`
    (roadmap 8.49) and the running-turn merge in :func:`snapshot_for_prompt`
    (roadmap 8.77). Pure.
    """
    if not isinstance(current, dict):
        return None
    for f in _LIST_FIELDS:
        v = current.get(f)
        if v is not None and not (
            isinstance(v, list) and all(isinstance(x, str) for x in v)
        ):
            return None
    carried = {f: list(current.get(f) or []) for f in _LIST_FIELDS}
    carried["bypass_safety"] = current.get("bypass_safety") is True
    carried["confine_writes"] = current.get("confine_writes") is not False
    root = safety.normalise_root(current.get("root"))
    if root is not None:
        carried["root"] = root
    # A confined turn gets the whole floor back, credential files included;
    # an owner's or admin's only the part every snapshot carries.
    floor = (floor_snapshot() if carried["confine_writes"]
             and not carried["bypass_safety"] else safety_floor_lists())
    for f in ("deny_paths_no_access", "deny_paths_no_write",
              "deny_bash_patterns"):
        carried[f] = sorted(set(carried[f]) | set(floor[f]))
    carried["queued_at"] = float("-inf")  # oldest: never supplies style/reply
    carried["style_text"] = ""
    carried["reply_context"] = ""
    return carried


#: How many earlier Telegram slash-command bodies a snapshot keeps
#: (roadmap 8.74). Enough for every command queued behind a running turn.
CARRIED_COMMAND_BODIES = 16


def _carried_command_bodies(current, fresh: list[str]) -> list[str]:
    """The slash-command bodies of *current* (the snapshot being replaced)
    to keep beside *fresh* (roadmap 8.74).

    Claude Code fires ``UserPromptSubmit`` when a message is queued, not
    when it runs, so a message sent while a Telegram slash command's turn
    runs (or a second command queued behind it) replaces the snapshot
    before that command is done or has even started. The command's turn
    is still governed by its ``<command-name>`` record, and the hook can
    only tell it came from Telegram while some body still names it. Kept
    newest first, without duplicates, at most
    :data:`CARRIED_COMMAND_BODIES`. Keeping one longer can only make a
    later prompt of the same command Telegram (held to the snapshot's
    rules), never unrestricted.
    """
    if not isinstance(current, dict):
        return []
    old = current.get("note_bodies")
    if not isinstance(old, list):
        return []
    out: list[str] = []
    for body in old:
        if (isinstance(body, str) and body.lstrip().startswith("/")
                and body not in fresh and body not in out):
            out.append(body)
    return out[:CARRIED_COMMAND_BODIES]


def snapshot_for_prompt(
    session_name: str, prompt_text: str,
    outstanding: list[dict], consumed: list[dict], *,
    turn_open: bool = False,
    envelope: dict | None = None,
    whole: str | None = None,
) -> dict:
    """The canonical snapshot a ``UserPromptSubmit`` writes
    (``notify_hook._match_and_promote``). *whole*: the prompt as Claude
    Code gave it, when *prompt_text* is only the part notes are matched in.

    A fresh turn (``turn_open`` False):

    - Notes matched (``consumed``): their merge, exactly as before — this
      is how a different, less-privileged sender's message lowers the turn.
      The merged bodies are recorded as ``note_bodies``.
    - No note matched and the prompt is only the bodies the current
      snapshot already ran (Claude Code delivering a Telegram message a
      second time after a compact, 8.49): the current snapshot is kept.
    - Any other prompt no note matched never keeps the previous turn's
      rights ("peer message authority", I3): with no Telegram marker the
      floor (a terminal prompt is still unrestricted: ``enforce`` reads
      its origin), with one the old answer (every outstanding note's
      merge, or the floor). Both are marked ``verify_origin`` so
      ``enforce`` checks what Claude Code recorded as the prompt's origin.
    - A message from another session (*envelope*, parsed by the caller
      with :func:`aipager.peer_auth.parse_envelope`) gets the peer floor
      until ``enforce`` verifies its sender (:func:`_fresh_peer_snapshot`).

    It also records the turn's origin (``turn_origin``, see
    :func:`_fresh_turn_origin`).

    While a turn is running (``turn_open``, roadmap 8.77) the prompt is a
    message joining it: Claude Code fires this hook when it queues the
    message, and the running turn goes on under whatever is written here.
    So the answer above is merged, strictest wins, with the running turn's
    own snapshot (:func:`_join_running_turn`): a message from someone with
    more rights never widens it.
    """
    current = read_snapshot(session_name)
    if envelope is not None:
        # A message from another session ("peer message authority"): its
        # rights come from its sender, never from this session's previous
        # turn (I3) nor from the text.
        if turn_open:
            return _join_peer(session_name, current, envelope, consumed,
                              prompt_text)
        return _fresh_peer_snapshot(current, envelope, consumed)
    recorded = None if turn_open else trigger_record(session_name, prompt_text)
    scheduled = recorded["rules"] if recorded else None
    answer = _fresh_turn_snapshot(
        current, prompt_text, outstanding, consumed, fresh=not turn_open,
        scheduled=scheduled, whole=whole)
    if (not turn_open and scheduled is None and answer.get("verify_origin") is True
            and not consumed and not _has_telegram_marker(prompt_text or "")):
        # Unattributed: if it turns out to be a bare /loop firing (its
        # transcript entry says so), ``enforce`` applies the loop's rights.
        loop = read_trigger(session_name, LOOP_SENTINELS[0])
        if loop is not None:
            answer["loop_rules"] = loop
    if turn_open:
        job_part = _ANSWER
        if not consumed and snapshot_for_unattributed_prompt(
                current, outstanding, prompt_text) is not None:
            # Text with no rules of its own (typed in the terminal): its
            # answer is the running turn's own rules, which a wake-up may
            # have narrowed for its turn alone. Only what still waits from
            # Telegram narrows the job's own rules.
            job_part = (safety_rules(merge_snapshots(outstanding))
                        if outstanding else None)
        merged = _join_running_turn(current, answer, consumed, prompt_text,
                                    job_part=job_part)
        if not consumed and _typed_text(prompt_text):
            _typed_beside_pending(merged, current, outstanding)
        _record_joined_prompt(merged, prompt_text, answer, consumed)
        if answer.get("beside") is True:
            merged["beside"] = True
        return merged
    answer["prompt_sha"] = prompt_sha(prompt_text)
    answer["turn_origin"] = _fresh_turn_origin(prompt_text, consumed, answer)
    if answer.get("scheduled") is True:
        # Never a pure terminal turn: a message joining it keeps its rules.
        answer["turn_origin"] = "scheduled"
        if recorded is not None:
            # Whose it is: what it schedules in its turn is theirs too, and
            # goes with their rights.
            answer["drivers"] = _merge_drivers(record_drivers(recorded),
                                               _drivers_of(outstanding))
    return answer


def _typed_beside_pending(merged: dict, current, outstanding: list[dict]) -> None:
    """Text typed in the terminal came while the sender of the message that
    started the turn (*current*) is still being checked. It has no rules of
    its own: a running turn it joins keeps its rules (roadmap 8.49). Those
    of *current* are only the floor held until the check ends, so *merged*
    must not hand them on as the text's (``pending_joins``): the verified
    turn was dragged down to them and halted (2026-12-22). What still waits
    from Telegram narrows as ever, and ``enforce`` narrows the turn when
    Claude Code records the text as anything but this session's own."""
    peer = current.get("peer") if isinstance(current, dict) else None
    if not (isinstance(peer, dict) and peer.get("status") == "pending"):
        return
    merged["pending_joins"] = [
        *_rule_list(current.get("pending_joins")),
        *([safety_rules(merge_snapshots(outstanding))] if outstanding else [])]


def snapshot_after_failure(
    session_name: str, prompt_text: str, *, turn_open: bool,
) -> dict:
    """What the UserPromptSubmit hook writes when its pick-up failed.

    A fresh turn: :func:`floor_snapshot`, as before. A running turn
    (roadmap 8.77): the floor joined to the running turn as any other
    answer is (:func:`_join_running_turn`), so the turn keeps its own
    rules where they are stricter (a ``read_only`` turn's ``allow_tools``)
    and Telegram text joining a terminal turn is still enforced. If even
    that fails: the floor, read as a Telegram turn.
    """
    floor = floor_snapshot()
    if not turn_open:
        return floor
    try:
        merged = _join_running_turn(read_snapshot(session_name), floor, [],
                                    prompt_text)
        # What this message may do is not known: no later turn is read as
        # one message's alone until a fresh one (``queued_turn``).
        merged["queued_full"] = True
        return merged
    except Exception:
        log.debug("running-turn floor failed", exc_info=True)
        floor["joined_from_telegram"] = True
        return floor


def _fresh_turn_snapshot(
    current, prompt_text: str, outstanding: list[dict], consumed: list[dict],
    *, fresh: bool = False, scheduled: dict | None = None, whole: str | None = None,
) -> dict:
    """:func:`snapshot_for_prompt`'s answer for a prompt that starts a turn
    (*fresh*), or what a message joining a running turn would write alone
    (the behaviour before roadmap 8.77). Only a fresh turn applies the
    "no previous rights" rule (I3): a message joining a running turn is
    merged with it, strictest wins, and must not demote it for nothing
    (roadmap 8.49)."""
    if consumed:
        # Text beside the matched messages (one a Stop put back into
        # Claude Code's input box, which this one was typed onto) never
        # rides their sender's rights.
        beside = _rules_beside(current, whole or prompt_text, consumed)
        merged = merge_snapshots([*consumed, *beside])
        bodies = [
            n["body"] for n in consumed
            if isinstance(n.get("body"), str) and n["body"]
        ]
        carried = _carried_command_bodies(current, bodies)
        merged["note_bodies"] = bodies + carried
        # Any scope-mode contributor makes the bodies count at the hook
        # (roadmap 8.74): stricter, never looser.
        merged["scope_mode"] = any(n.get("scope_mode") is True for n in consumed)
        drivers = _drivers_of(consumed)
        if drivers:
            merged["drivers"] = drivers
        if beside:
            merged["beside"] = True
        return merged
    if fresh and not _only_note_bodies(current, prompt_text):
        # A fresh turn no Telegram message accounts for ("peer message
        # authority", I3): never the previous turn's rights. Typed in the
        # terminal it is still unrestricted (``enforce`` reads its origin
        # from the transcript); a message from another session, a channel
        # push or anything else Claude Code delivers gets the floor. The
        # all-outstanding fallback below stays for marked Telegram text
        # no note matched (it is the strictest of what waits).
        if not _has_telegram_marker(prompt_text or ""):
            # The floor, and never less than any message still waiting
            # (strictest of them all); the newest waiting message's style,
            # else the chat's current one. A prompt this session scheduled
            # (a /loop, a cron: :func:`read_trigger`) gets the rights of
            # the turn that scheduled it instead of the floor.
            base = floor_snapshot()
            if scheduled is not None:
                base.update(safety_rules({**base, **scheduled}))
            base["queued_at"] = float("-inf")
            base["style_text"] = (current.get("style_text") or ""
                                  if isinstance(current, dict) else "")
            base["reply_context"] = ""
            if outstanding:
                snap = merge_snapshots([base, *outstanding])
            elif scheduled is not None:
                snap = dict(base)
                del snap["queued_at"]
            else:
                snap = floor_snapshot()
                snap["style_text"] = base["style_text"]
                snap["reply_context"] = ""
            if scheduled is not None:
                snap["scheduled"] = True
            snap["verify_origin"] = True
            return snap
        merged = merge_snapshots(outstanding)
        carried = _carried_command_bodies(current, [])
        if carried:
            merged["note_bodies"] = carried
            merged["scope_mode"] = current.get("scope_mode") is True
        merged["verify_origin"] = True
        if outstanding:
            # Whose rights these are, though which message it was is not known.
            merged["drivers"] = _drivers_of(outstanding)
        return merged
    kept = snapshot_for_unattributed_prompt(current, outstanding, prompt_text)
    if kept is not None:
        # The kept snapshot keeps its bodies whole, the carried commands
        # included (roadmap 8.74). Dropping one here because this prompt
        # names it (the operator typing the same command) cannot be told
        # apart from Claude Code delivering a running Telegram command a
        # second time after a compact, and that turn would then run with
        # no rules. Kept, a terminal command Telegram also sent in this
        # session runs under the turn's rules instead: fail closed. The
        # snapshot, carried bodies and all, goes when the session ends.
        return kept
    merged = merge_snapshots(outstanding)  # all-outstanding fallback, or floor
    carried = _carried_command_bodies(current, [])
    if carried:
        # Telegram text no note matched: keep the commands still queued
        # or running named, as the consumed branch does (8.74).
        merged["note_bodies"] = carried
        merged["scope_mode"] = current.get("scope_mode") is True
    if outstanding:
        merged["drivers"] = _drivers_of(outstanding)
    return merged


def _fresh_turn_origin(prompt_text: str, consumed: list[dict], snap) -> str:
    """``"terminal"`` when a turn starts from a prompt no Telegram message
    accounts for, else ``"telegram"`` (roadmap 8.77).

    Telegram when a note was consumed, when the prompt carries the
    Telegram marker on any line, or, in scope mode, when it is a slash
    command (or a whole body) that *snap*'s ``note_bodies`` name: *snap*
    is the snapshot being written, so this is the evidence
    ``enforce._command_from_telegram`` will read. Only a
    terminal turn's own snapshot is left out of a later join
    (:func:`_join_running_turn`), and the turn really is the operator's
    then: the hook runs a terminal prompt with no rules. Every doubt
    reads as Telegram, which keeps the snapshot in a join (stricter).
    """
    if consumed or _has_telegram_marker(prompt_text or ""):
        return "telegram"
    if isinstance(snap, dict) and snap.get("scope_mode") is True:
        bodies = snap.get("note_bodies")
        if isinstance(bodies, list):
            whole = (prompt_text or "").strip()
            name = _first_token(prompt_text)
            for body in bodies:
                if not isinstance(body, str) or not body.strip():
                    continue
                if body.strip() == whole or (
                        name.startswith("/") and _first_token(body) == name):
                    return "telegram"
    return "terminal"


def pure_terminal_turn(snap) -> bool:
    """True when *snap* is the snapshot of a turn typed in the terminal
    that nothing has joined yet: its rules are only a placeholder (the
    hook runs a typed turn with no rules), so a message joining it brings
    the turn's first real rules. Not once a Telegram message, a message
    from another session or a bare /loop's fire may have joined it: those
    rules are the turn's own from then on, and a later join must never
    drop them (a second message from another session, sent by an owner,
    would otherwise widen a turn the first one narrowed)."""
    return (isinstance(snap, dict) and snap.get("turn_origin") == "terminal"
            and snap.get("joined_from_telegram") is not True
            and "loop_rules" not in snap  # maybe a bare /loop firing
            and not (snap.get("peer") or snap.get("joined_from_peer")
                     or snap.get("joined_peers")))


#: :func:`_join_running_turn`'s default: the answer narrows the job's own
#: rules (``job_rules``) as it narrows the turn.
_ANSWER = object()


def _join_running_turn(
    current, answer: dict, consumed: list[dict], prompt_text: str, *,
    job_part=_ANSWER,
) -> dict:
    """The snapshot after a message joins the running turn (roadmap 8.77):
    the strictest of the turn's own snapshot (*current*, carried as
    :func:`carried_snapshot` carries it) and *answer* (what the message
    alone would have written).

    - A turn that started in the terminal and nothing has joined yet
      (:func:`pure_terminal_turn`) has no rules of its own (the hook
      allows a terminal prompt everything), so *answer* alone is its
      snapshot: the joining message's rules.
    - Any other turn: *current* is carried. Missing or malformed, the
      floor is carried instead (fail closed).
    - ``note_bodies`` accumulate (*answer*'s first, then *current*'s),
      ``scope_mode`` is set if either had it, and ``turn_origin`` stays the
      running turn's.
    - ``joined_from_telegram`` is set once a Telegram message (a consumed
      scope-mode note, or text carrying the marker) joins, and kept until
      the next fresh turn: a message absorbed into a running turn is not
      a prompt of its own in the transcript, so ``enforce`` would keep
      reading a terminal turn as terminal and run the message's text with
      no rules. The flag makes it read the turn as Telegram.
    """
    cur = current if isinstance(current, dict) else {}
    if pure_terminal_turn(cur):
        merged = dict(answer)
    else:
        base = carried_snapshot(current)
        if base is None:
            base = floor_snapshot()
            base["queued_at"] = float("-inf")
            base["style_text"] = ""
            base["reply_context"] = ""
        merged = merge_snapshots([base, answer])
    bodies = [b for b in (answer.get("note_bodies") or [])
              if isinstance(b, str) and b]
    old = cur.get("note_bodies")
    if isinstance(old, list):
        bodies += [b for b in old
                   if isinstance(b, str) and b and b not in bodies]
    merged["note_bodies"] = bodies
    merged["scope_mode"] = (answer.get("scope_mode") is True
                            or cur.get("scope_mode") is True)
    origin = cur.get("turn_origin")
    merged["turn_origin"] = origin if origin in (
        "terminal", "telegram", "peer", "scheduled", "self") else "telegram"
    merged["joined_from_telegram"] = (
        cur.get("joined_from_telegram") is True
        or any(n.get("scope_mode") is True for n in consumed)
        or _has_telegram_marker(prompt_text or ""))
    # A turn started by a message from another session keeps its peer
    # state through every join ("peer message authority", C2/C3). While
    # its sender is still being checked, each joining message's rules are
    # kept apart too, so the check's result is merged with them: a member
    # whose message joined a pending turn never rides an owner's receipt.
    _carry_peer_state(cur, merged)
    peer = cur.get("peer")
    if isinstance(peer, dict) and peer.get("status") == "pending":
        merged["pending_joins"] = [
            *_rule_list(cur.get("pending_joins")), safety_rules(answer)]
    # A scheduled prompt's turn stays one ("peer message authority").
    for k in (*SCHEDULED_STATE_FIELDS, *QUEUE_STATE_FIELDS, HELD_WAKES_FIELD):
        if k in cur:
            v = cur[k]
            merged[k] = (json.loads(json.dumps(v))
                         if isinstance(v, (dict, list)) else v)
    if "loop_rules" in cur and (consumed or _has_telegram_marker(prompt_text or "")):
        # Telegram text joined before the loop's rights were adopted: they
        # will be merged with its rules. (Text typed in the terminal adds
        # none: its answer is only the running turn's own snapshot.)
        merged["loop_joins"] = [*_rule_list(cur.get("loop_joins")),
                                safety_rules(answer)]
    kept = job_rules(cur)
    if kept is not None and not pure_terminal_turn(cur):
        # The message joins the job, not only the wake-up's turn: the next
        # wake-up starts from the job's rules with it (*job_part*: what it
        # adds to them, None for nothing; by default its whole answer).
        part = safety_rules(answer) if job_part is _ANSWER else job_part
        merged[JOB_RULES_FIELD] = (_strictest_rules([kept, part])
                                   if part is not None else kept)
    drivers = _merge_drivers(cur.get("drivers"), answer.get("drivers"))
    if drivers:
        merged["drivers"] = drivers
    return merged


# ---- Messages between sessions ("peer message authority") -----------------
#
# A message one Claude session sends another (Claude Code's SendMessage)
# runs with exactly the rights the sending turn had, proven by a receipt
# (:mod:`aipager.peer_auth`), and with the peer floor until then or when
# that cannot be proven. These helpers write the receiver's side of it at
# UserPromptSubmit; ``enforce`` verifies the sender before any tool runs.

#: Snapshot fields that describe a turn's peer state. Carried through
#: every join and narrowing: losing one would let ``enforce`` read the
#: turn as an ordinary one again.
PEER_STATE_FIELDS = ("peer", "pending_joins", "joined_peers",
                     "joined_from_peer", "verify_origin", "peer_notice",
                     "prior_turn")

#: A scheduled prompt's turn ("peer message authority", review 5): kept
#: through every join and narrowing, so the turn is still read from its
#: own bytes and a bare /loop's rights, once adopted, are merged with
#: every message that joined it meanwhile (``loop_joins``).
SCHEDULED_STATE_FIELDS = ("scheduled", "turn_start_size", "loop_rules",
                          "loop_joins", "loop_waited", "wake_sha")


#: What the snapshot remembers of the messages that joined the running
#: turn, so that one Claude Code then runs as a turn of its own can be given
#: its own rights ("A queued message's own turn" below). Kept through every
#: join and narrowing, gone with the next fresh turn.
QUEUE_STATE_FIELDS = ("prompt_sha", "queued_prompts", "queued_rules",
                      "queued_full", "earlier_turns", "reports_from")


def peer_floor_snapshot() -> dict:
    """The floor plus no file changes and no web: the rights of a message
    from another session whose sender could not be proven."""
    from aipager.peer_auth import PEER_EXTRA_DENY_TOOLS
    snap = floor_snapshot()
    snap["deny_tools"] = sorted(set(snap["deny_tools"]) | set(PEER_EXTRA_DENY_TOOLS))
    return snap


def verify_flag_path(session_name: str) -> Path:
    return snapshot_path(session_name).with_suffix(".verify")


def mark_verify_origin(session_name: str) -> None:
    """Flag the running job for an origin check (a continuation woke it:
    Claude Code also delivers another session's text as a task
    notification). Best-effort."""
    if not session_name:
        return
    try:
        own_files.touch(verify_flag_path(session_name))
    except (OSError, ValueError):
        log.debug("could not flag %s for an origin check", session_name,
                  exc_info=True)


def clear_verify_origin(session_name: str) -> None:
    try:
        verify_flag_path(session_name).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def verify_origin_flagged(session_name: str) -> bool:
    """True when the flag is set; an error other than "not there" reads as
    set (the stricter answer)."""
    if not session_name:
        return False
    try:
        os.stat(verify_flag_path(session_name))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    return True


def marked_for_verification(snap) -> bool:
    """True when ``enforce`` must check the turn's origin before trusting
    *snap*'s rights, the owner's bypass included."""
    if not isinstance(snap, dict):
        return False
    if snap.get("turn_origin") == "peer":
        return True
    return any(snap.get(k) for k in ("peer", "pending_joins", "joined_peers",
                                     "joined_from_peer", "verify_origin"))


def _only_note_bodies(current, prompt_text: str) -> bool:
    """True when *prompt_text* is nothing but bodies the current snapshot
    already ran (a Telegram message delivered a second time after a
    compact, roadmap 8.49)."""
    if not isinstance(current, dict):
        return False
    bodies = current.get("note_bodies")
    if not isinstance(bodies, list):
        return False
    bodies = [b for b in bodies if isinstance(b, str) and b]
    if not bodies:
        return False
    rest = prompt_text or ""
    for body in bodies:
        rest = rest.replace(body, "")
    return not rest.strip()


def _text_beside(prompt_text: str, consumed: list[dict]) -> str:
    """What *prompt_text* holds besides the bodies of the *consumed*
    notes, each taken out once, in order (compared as
    :func:`match_notes_prefix_run` compares them)."""
    rest = invisible.without_context_dependent(prompt_text or "")
    at = 0
    for note in consumed:
        body = invisible.without_context_dependent(str(note.get("body") or ""))
        if body.lstrip().startswith("/"):
            body = body.strip()
        idx = rest.find(body, at) if body else -1
        if idx == -1:
            idx = rest.find(body) if body else -1
        if idx != -1:
            rest = rest[:idx] + "\n" + rest[idx + len(body):]
            at = idx + 1
    return rest


#: A line that opens with the tag Claude Code puts around another session's
#: message or a channel's push.
_OUTSIDE_TAG = re.compile(r"^\s*<(?:cross-session-message|channel)(?=[\s>])", re.M | re.I)


#: A slash command at the start of a text (not a path, ``/tmp/x``).
_COMMAND_START = re.compile(r"\s*/[^\s/]+(?:\s|$)")


def _rules_beside(current, prompt_text: str, consumed: list[dict]) -> list[dict]:
    """The rules to hold a prompt to for the text it carries beside the
    Telegram messages it was matched to (*consumed*): ``[]`` when there is
    none, or when it can only be a person's at the terminal.

    A message stopped before Claude began to answer goes back into Claude
    Code's input box, and the next message is typed onto it: both go out as
    one prompt (measured with 2.1.358). Only the second has a note, so a
    member's stopped message ran with the owner's rights when the owner
    wrote next (2026-12-29). The messages the current snapshot ran
    (``note_bodies``) bring its rules; any other text that came through
    Telegram (it carries the marker, or is a slash command, typed raw) or
    from another session brings the strictest. Text typed at the terminal
    adds nothing, as ever: whoever sits there has no limits.

    Nothing in an install the owner alone uses: every message is theirs."""
    rest = _text_beside(prompt_text, consumed)
    if not rest.strip() or not install_has_members():
        return []
    out: list[dict] = []
    ran = current.get("note_bodies") if isinstance(current, dict) else None
    known = [b for b in (ran if isinstance(ran, list) else ())
             if isinstance(b, str) and b.strip()]
    for body in sorted(known, key=len, reverse=True):
        body = invisible.without_context_dependent(body).strip()
        if body and body in rest:
            rest = rest.replace(body, "\n")
            if not out:
                out.append(carried_snapshot(current) or _oldest(floor_snapshot()))
    if (_TELEGRAM_MARKER in rest or _COMMAND_START.match(rest)
            or _OUTSIDE_TAG.search(rest)):
        out.append(_oldest(peer_floor_snapshot()))
    return out


def _oldest(snap: dict) -> dict:
    """*snap* as a contributor that never supplies the merge's style or
    reply context."""
    return {**snap, "queued_at": float("-inf"), "style_text": "", "reply_context": ""}


def _rule_list(v) -> list[dict]:
    return [safety_rules(r) for r in v if isinstance(r, dict)] \
        if isinstance(v, list) else []


def _drivers_of(notes) -> list[dict]:
    """Who wrote *notes* (display only): ``[{user_id, label, role}]``."""
    out: list[dict] = []
    for n in notes or ():
        if not isinstance(n, dict):
            continue
        d = {"user_id": note_driver_id(n),
             "label": str(n.get("author_label") or "")[:64],
             "role": str(n.get("author_role") or "")[:32]}
        if isinstance(n.get("role_chat_id"), int):
            d["chat"] = n["role_chat_id"]
        if d not in out:
            out.append(d)
    return out[:8]


def _merge_drivers(a, b) -> list[dict]:
    out: list[dict] = []
    for d in [*(a if isinstance(a, list) else []),
              *(b if isinstance(b, list) else [])]:
        if isinstance(d, dict) and d not in out:
            out.append(d)
    return out[:8]


def _carry_peer_state(cur: dict, merged: dict) -> None:
    for k in PEER_STATE_FIELDS:
        if k in cur:
            v = cur[k]
            merged[k] = (json.loads(json.dumps(v))
                         if isinstance(v, (dict, list)) else v)


def _fresh_peer_snapshot(current, envelope: dict, consumed: list[dict]) -> dict:
    """A fresh turn started by a message from another session: the peer
    floor, marked pending, until ``enforce`` verifies its sender before
    the first tool call. Any Telegram note matched OUTSIDE the envelope
    (the caller matched only there, C4) is kept apart as a join, so the
    verified result is merged with it."""
    from aipager.peer_auth import NOTICE_PENDING, NOTICE_UNVERIFIED, body_sha256
    body = envelope.get("body")
    sha = body_sha256(body) if isinstance(body, str) else None
    snap = peer_floor_snapshot()
    joins = [safety_rules(merge_snapshots(consumed))] if consumed else []
    if sha is None and joins:
        snap = merge_snapshots([snap, *joins])
    snap["turn_origin"] = "peer"
    snap["verify_origin"] = True
    snap["peer"] = {
        "status": "pending" if sha else "unverified",
        "body_sha256": sha,
        "name": str(envelope.get("name") or "")[:64],
        "claimed_pid": envelope.get("claimed_pid"),
    }
    snap["pending_joins"] = joins if sha else []
    snap["joined_peers"] = []
    snap["peer_notice"] = NOTICE_PENDING if sha else NOTICE_UNVERIFIED
    snap["note_bodies"] = [n["body"] for n in consumed
                           if isinstance(n.get("body"), str) and n["body"]]
    snap["scope_mode"] = (any(n.get("scope_mode") is True for n in consumed)
                          or (isinstance(current, dict)
                              and current.get("scope_mode") is True))
    snap["style_text"] = (current.get("style_text") or ""
                          if isinstance(current, dict) else "")
    snap["reply_context"] = ""
    if sha and isinstance(current, dict):
        # The turn this message may in fact have joined: Claude Code can
        # absorb it into a turn it runs with no UserPromptSubmit (a /goal
        # continuation) while no turn was marked open. ``enforce`` then
        # resolves the check as a join of that turn
        # (:func:`join_absorbed_peer`), and an earlier join's record of
        # this same message (:func:`joined_record_for`) stays readable.
        snap["prior_turn"] = {k: v for k, v in current.items()
                              if k != PRIOR_TURN}
    return snap


#: Where a fresh peer turn keeps the snapshot it replaced while its sender
#: is checked (:func:`_fresh_peer_snapshot`). Dropped once the check ends.
PRIOR_TURN = "prior_turn"

#: How many of a joined message's receipts a record keeps the senders of.
JOINED_CHAINS_MAX = 4


def joined_record(sha, status: str, receipts: list[dict], rules: dict,
                  **extra) -> dict:
    """A ``joined_peers`` entry for a message from another session that
    joined a running turn: its body hash and status, and, when receipts
    were claimed for it, the rules they gave and the sender processes they
    named. A join claims receipts by body hash only; with the senders
    recorded, the message's own turn (if Claude Code runs it as one later)
    can still be verified by its sender process
    (:func:`joined_record_for`) although its receipt is gone."""
    rec = {"body_sha256": sha, "status": status,
           "sender_session": receipts[0].get("sender_session") if receipts else None,
           **extra}
    if receipts:
        created = [r.get("created") for r in receipts
                   if isinstance(r.get("created"), (int, float))
                   and not isinstance(r.get("created"), bool)]
        rec["created"] = min(created) if created else None
        rec["rules"] = safety_rules(rules)
        rec["chains"] = [r.get("chain") for r in receipts
                         if isinstance(r.get("chain"), list)][:JOINED_CHAINS_MAX]
        driver = receipts[0].get("driver")
        rec["driver"] = driver if isinstance(driver, dict) else None
        rec["via"] = receipts[0].get("via")
    return rec


def joined_record_for(snap, sha, pid, start) -> dict | None:
    """The record of a join of body *sha* in the turn the fresh peer turn
    *snap* replaced (its ``prior_turn``'s ``joined_peers``) whose claimed
    receipts named sender process (*pid*, *start*), with readable rules;
    else None. A record without receipts (the floor) never matches: the
    message's own check then finds what the store holds, as before. Nor
    does one whose receipts are an hour old by now (a record is never
    proof for longer than the receipt it stands for), and the records are
    read only while the fresh check runs (``prior_turn`` goes with it): a
    record is proof only for the fresh turn that replaced the turn holding
    it, never again after that check."""
    from aipager.peer_auth import (
        JOINED_RECORD_TTL_SECONDS, chain_matches, well_formed_rules,
    )
    if not isinstance(sha, str) or not isinstance(snap, dict):
        return None
    now = time.time()
    prior = snap.get(PRIOR_TURN)
    records = list(prior.get("joined_peers") or ()) if isinstance(prior, dict) else []
    for rec in reversed(records):
        if not isinstance(rec, dict) or rec.get("body_sha256") != sha:
            continue
        if not well_formed_rules(rec.get("rules")):
            continue
        created = rec.get("created")
        if (not isinstance(created, (int, float)) or isinstance(created, bool)
                or not 0 <= now - created <= JOINED_RECORD_TTL_SECONDS):
            continue
        if any(chain_matches(c, pid, start) for c in rec.get("chains") or ()):
            return rec
    return None


def narrowed_for_join(current, rules: list[dict]) -> dict:
    """:func:`narrowed_snapshot` for messages joining a running turn. A
    turn typed in the terminal that nothing joined yet
    (:func:`pure_terminal_turn`) has no rules of its own to narrow from
    (its snapshot is only a placeholder; the hook runs a typed turn with
    no rules), so it takes the strictest of *rules* alone, each with the
    floor a carried turn gets, as a join at its pick-up does
    (:func:`_join_running_turn`). Never wider than any one of *rules*, nor
    than *current* otherwise. Everything that is not a rule is kept from
    *current*. Pure."""
    if not rules or not pure_terminal_turn(current):
        return narrowed_snapshot(current, rules)
    parts = []
    for r in rules:
        part = carried_snapshot(r)
        if part is None:
            part = floor_snapshot()
            part["queued_at"] = float("-inf")
        parts.append(part)
    merged = merge_snapshots(parts)
    for k in _KEPT_ON_NARROW:
        if k in current:
            merged[k] = current[k]
    return merged


def join_absorbed_peer(session_name: str, pending: dict,
                       receipts: list[dict]) -> tuple[dict, dict]:
    """A fresh peer turn's snapshot (*pending*, its sender still being
    checked) turned into what it should have been: the message joined the
    turn Claude Code was running (the transcript shows it absorbed there),
    so the snapshot is that turn's (*pending*'s ``prior_turn``; missing,
    the floor) joined by the message, strictest wins, exactly as a join at
    the pick-up writes it (:func:`_join_running_turn`): the rules of
    *receipts* (claimed for it, else the peer floor) and of any Telegram
    message picked up with it (``pending_joins``). Never wider than that
    turn. (A record that turn kept for this body while the message waited
    in Claude Code's queue is settled by ``enforce._missed_joins`` in the
    same call: the transcript shows the message taken in.)

    Returns ``(snapshot, record)``: *record* is the message's
    ``joined_peers`` entry. Pure but for :func:`receipt_rules`'s read of
    the session's chat."""
    prior = pending.get(PRIOR_TURN)
    prior = prior if isinstance(prior, dict) else None
    peer = pending.get("peer") if isinstance(pending.get("peer"), dict) else {}
    sha = peer.get("body_sha256")
    joins = _rule_list(pending.get("pending_joins"))
    rules, status = receipt_rules(session_name, receipts)
    answer = merge_snapshots([{**rules, "queued_at": float("-inf")},
                              *({**j, "queued_at": float("-inf")} for j in joins)])
    answer["style_text"] = pending.get("style_text") or ""
    answer["reply_context"] = ""
    bodies = pending.get("note_bodies")
    answer["note_bodies"] = list(bodies) if isinstance(bodies, list) else []
    answer["scope_mode"] = pending.get("scope_mode") is True
    merged = _join_running_turn(prior, answer, [], "")
    old = (prior.get("joined_peers") if prior is not None
           and isinstance(prior.get("joined_peers"), list) else [])
    record = joined_record(sha, status, receipts, rules, absorbed=True)
    merged["joined_peers"] = [*old, record][-JOINED_PEERS_MAX:]
    if joins:
        # A Telegram message picked up with it joined the turn too.
        merged["joined_from_telegram"] = True
        merged["queued_full"] = True  # no record says what it narrows
    merged["joined_from_peer"] = True
    merged["verify_origin"] = True
    merged.pop(PRIOR_TURN, None)
    return merged, record


def session_chat(session_name: str):
    """The chat a session name's suffix names, as ``[id, kind]``, or None
    for a name without one (a single-chat install)."""
    try:
        from aipager.scope import chat_from_suffix
        chat = chat_from_suffix(session_name or "")
    except Exception:
        return None
    return list(chat) if chat else None


def receipt_rules(session_name: str, receipts: list[dict]) -> tuple[dict, str]:
    """The rules a set of claimed receipts gives *session_name*: their
    strictest merge, with the peer floor added when any one of them may not
    cross into this session's chat (roles are per chat, 8.73), or when
    there are none. Returns ``(rules, status)``, status ``verified`` or
    ``unverified``."""
    from aipager.peer_auth import receipt_honoured_across_chats
    if not receipts:
        return safety_rules(peer_floor_snapshot()), "unverified"
    mine = session_chat(session_name)
    parts: list[dict] = []
    status = "verified"
    for r in receipts:
        if r.get("sender_chat") != mine and not receipt_honoured_across_chats(r):
            parts.append(peer_floor_snapshot())
            status = "unverified"
            continue
        parts.append(dict(r["rules"]))
    return safety_rules(merge_snapshots(parts)), status


def _join_peer(session_name: str, current, envelope: dict,
               consumed: list[dict], prompt_text: str) -> dict:
    """A message from another session joining a running turn: the turn
    narrows to the strictest of itself and the message's rights. Those
    come from receipts for this body (claimed by body hash: joining can
    only narrow, so no sender process check is needed), else the peer
    floor. The same message delivered again (after a compact, C9) changes
    nothing.

    A message that narrowed the turn while it waited in Claude Code's
    queue (a ``queued`` record: its receipts read, not claimed) is taken in
    now (this hook fires as Claude Code absorbs it): its receipts are
    claimed and narrow the turn too, and its record is settled, so a later
    message of the same text is never taken for this one."""
    from aipager.peer_auth import body_sha256, claim_receipts
    cur = current if isinstance(current, dict) else {}
    body = envelope.get("body")
    sha = body_sha256(body) if isinstance(body, str) else None
    peer = cur.get("peer")
    if sha and isinstance(peer, dict) and peer.get("body_sha256") == sha:
        return dict(cur)
    joined = cur.get("joined_peers") if isinstance(cur.get("joined_peers"), list) else []
    if sha and any(isinstance(j, dict) and j.get("body_sha256") == sha
                   for j in joined):
        if not any(isinstance(j, dict) and j.get("body_sha256") == sha
                   and j.get("queued") is True for j in joined):
            return dict(cur)
        receipts = claim_receipts(sha, exclude_session=session_name)
        settled = (narrowed_snapshot(cur, [receipt_rules(session_name, receipts)[0]])
                   if receipts else dict(cur))
        settled["joined_peers"] = [
            ({k: v for k, v in j.items() if k != "queued"}
             if isinstance(j, dict) and j.get("body_sha256") == sha else j)
            for j in joined]
        return settled
    receipts = (claim_receipts(sha, exclude_session=session_name)
                if sha else [])
    rules, status = receipt_rules(session_name, receipts)
    answer = dict(rules)
    answer["style_text"] = cur.get("style_text") or ""
    answer["reply_context"] = ""
    if consumed:
        answer = merge_snapshots([answer, *consumed])
    merged = _join_running_turn(current, answer, consumed, prompt_text)
    merged["joined_from_peer"] = True
    merged["joined_peers"] = [*joined, joined_record(sha, status, receipts, rules)][-JOINED_PEERS_MAX:]
    if consumed:
        # Telegram text beside the envelope: it narrows until a fresh turn
        # (no row of its own could tell when it is done).
        _record_joined_prompt(merged, None, merge_snapshots(consumed), consumed)
    return merged


# ---- A queued message's own turn -------------------------------------------
#
# Claude Code fires ``UserPromptSubmit`` when it QUEUES a message sent while a
# turn runs. What becomes of it is not known then: it is taken into that
# turn, or it runs as the next turn, with no hook of its own (measured
# 2.1.355; the same after an interrupt, which may fire no Stop). So the
# message joins the running turn, strictest wins, and before 2026-12-23 it
# kept those merged rules when it ran as its own turn: an owner's messages
# queued behind a turn that a message from another session had started all
# ran on that turn's restricted rights, one after another.
#
# So every joining message also leaves its own rules here (``queued_prompts``),
# and ``enforce`` gives a turn its own message's rights once the transcript
# proves that this message, and nothing else, started it
# (``enforce._queued_turn``; :func:`own_turn_snapshot`). Until then, and
# whenever that cannot be shown, the merged rules stand.

#: How many joined messages are remembered. Past it none of them gets a turn
#: of its own rights (``queued_full``) until a fresh turn: forgetting one
#: would forget what it narrows.
QUEUED_PROMPTS_MAX = 32

#: How many ``joined_peers`` entries a snapshot keeps.
JOINED_PEERS_MAX = 16


def prompt_sha(text) -> str | None:
    """The fingerprint a prompt is found by in the transcript."""
    if not isinstance(text, str) or not text.strip():
        return None
    return hashlib.sha256(text.strip().encode("utf-8", "surrogatepass")).hexdigest()


def _typed_text(text) -> bool:
    """*text*, which no Telegram message accounts for, reads as typed in the
    terminal: no Telegram marker, no command (it may be one sent raw from
    Telegram) and none of Claude Code's own wrappers and notices."""
    from aipager.idle_notice import is_notice
    return (isinstance(text, str) and bool(text.strip())
            and text.lstrip()[:1] not in ("/", "<")
            and "<cross-session-message" not in text
            and "<agent-message" not in text
            and "<task-notification" not in text
            and not is_notice(text)
            and not _has_telegram_marker(text))


def sent_to_this_session(text) -> bool:
    """*text* reads as this session's own person's: a Telegram message, a
    slash command or typed text, not input from outside. For what Claude is
    told only, never for a right."""
    return (isinstance(text, str) and "<cross-session-message" not in text
            and (_has_telegram_marker(text) or text.lstrip().startswith("/")
                 or _typed_text(text)))


def _record_joined_prompt(merged: dict, prompt_text, answer: dict,
                          consumed: list[dict]) -> None:
    """Remember in *merged* (the running turn's snapshot this message just
    joined) what the message alone may do: *answer*'s rules, or, typed in
    the terminal, everything (its row must then say a person sent it)."""
    typed = not consumed and _typed_text(prompt_text)
    if typed:
        from aipager.peer_auth import UNRESTRICTED_RULES
        rules = safety_rules(UNRESTRICTED_RULES)
    else:
        rules = safety_rules(answer)
    records = [r for r in merged.get("queued_prompts") or () if isinstance(r, dict)]
    if len(records) >= QUEUED_PROMPTS_MAX:
        merged["queued_full"] = True
        return
    table = dict(merged.get("queued_rules") or {})
    key = hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()[:16]
    table[key] = rules
    merged["queued_rules"] = table
    merged["queued_prompts"] = [*records, {
        "sha": prompt_sha(prompt_text), "rules": key, "typed": typed,
        "drivers": _drivers_of(consumed),
        "authors": [a for a in (note_driver_id(n) for n in consumed) if _is_author(a)]}]


def queued_records(snap) -> list[dict] | None:
    """The remembered messages of *snap*, each with its ``rules`` filled in;
    None when there are none, or when they cannot be trusted to be all of
    what joined the turn (then nothing is ever re-read from them)."""
    from aipager.peer_auth import well_formed_rules
    if not isinstance(snap, dict) or snap.get("queued_full"):
        return None
    records, table = snap.get("queued_prompts"), snap.get("queued_rules")
    if not isinstance(records, list) or not records or not isinstance(table, dict):
        return None
    peers = snap.get("joined_peers")
    if isinstance(peers, list) and len(peers) >= JOINED_PEERS_MAX:
        return None  # older ones may have been dropped
    out = []
    for r in records:
        rules = table.get(r.get("rules")) if isinstance(r, dict) else None
        if not isinstance(rules, dict) or not well_formed_rules(rules):
            return None
        out.append({**r, "rules": rules})
    return out


def own_turn_snapshot(current: dict, own: list[dict], waiting: list[dict],
                      peers: list[dict], start: int, reports_from: int,
                      *, typed_before: bool = False) -> dict:
    """The snapshot of a turn the message(s) *own* started from Claude
    Code's queue (records of :func:`queued_records`; ``enforce`` proved it
    from the transcript), replacing *current*, the turn before's:

    - its rules are its own messages', narrowed by everything that joined
      since and may still come into this turn: *waiting* (the messages not
      seen taken yet) and *peers* (``joined_peers`` entries likewise, their
      proven rules or the peer floor);
    - nothing else of the turn before stays: not its peer check, its joins,
      nor its scheduled or self-woken state. Its rules are kept aside
      (``earlier_turns``) for a background task of it that reports later
      (:func:`narrow_for_continuation`): its real ones. When a person typed
      it in the terminal and nothing with rules joined it (*typed_before*,
      which ``enforce`` read from the transcript), it had no rules, and the
      floor in its snapshot is only a placeholder;
    - *start* is where the turn's own entries begin in the transcript, and
      *reports_from* where the turn before had ended
      (``enforce._later_continuations``).

    Its origin stays to be checked at every tool call (``verify_origin``)."""
    parts = [dict(r["rules"]) for r in [*own, *waiting]]
    for j in peers:
        rules = j.get("rules")
        parts.append(safety_rules(rules) if _well_formed_rules(rules)
                     else safety_rules(peer_floor_snapshot()))
    rules = _strictest_rules(parts)
    if rules.get("bypass_safety") is not True:
        lists = safety_floor_lists()
        for f in ("deny_paths_no_access", "deny_paths_no_write",
                  "deny_bash_patterns"):
            rules[f] = sorted(set(rules.get(f) or []) | set(lists[f]))
    if typed_before and pure_terminal_turn(current):
        from aipager.peer_auth import UNRESTRICTED_RULES
        earlier = [safety_rules(UNRESTRICTED_RULES)]
    else:
        earlier = [safety_rules(current)]
    if isinstance(current.get("earlier_turns"), dict):
        earlier.append(safety_rules(current["earlier_turns"]))
    new = {k: current[k] for k in ("origin", "style_text", "reply_context",
                                   "note_bodies", "scope_mode") if k in current}
    new.update(rules)
    new["turn_origin"] = "telegram"
    new["joined_from_telegram"] = True
    new["verify_origin"] = True
    new["turn_start_size"] = start
    new["reports_from"] = reports_from
    new["earlier_turns"] = _strictest_rules(earlier)
    if peers:
        new["joined_peers"] = peers
        new["joined_from_peer"] = True
    if waiting:
        table = {}
        records = []
        for r in waiting:
            key = hashlib.sha256(json.dumps(r["rules"], sort_keys=True)
                                 .encode()).hexdigest()[:16]
            table[key] = r["rules"]
            records.append({**r, "rules": key})
        new["queued_prompts"], new["queued_rules"] = records, table
    drivers: list[dict] = []
    for r in [*own, *waiting]:
        drivers = _merge_drivers(drivers, r.get("drivers"))
    if drivers:
        new["drivers"] = drivers
    return new


def record_own_turn(session_name: str, own: list[dict], waiting: list[dict]) -> None:
    """The session's own rights (:func:`read_own_rights`) once a queued
    message runs as a turn of its own: that message's (*own*, *waiting*: as
    :func:`own_turn_snapshot` takes them), narrowed by those still waiting,
    as if it had started a fresh turn and they had joined it. Not those of
    the turn before, which :func:`record_own_prompt` had merged in while
    the message was only joining it."""
    if all(r.get("typed") is True for r in [*own, *waiting]):
        write_own_rights(session_name, {"terminal": True})
        return
    authors: list[int] = []
    for r in [*own, *waiting]:
        authors += [a for a in r.get("authors") or () if a not in authors]
    write_own_rights(session_name, {
        "rules": _strictest_rules([r["rules"] for r in [*own, *waiting]]),
        "authors": authors[:8]})


def narrow_for_continuation(session_name: str, prompt: str, transcript_path=None) -> None:
    """A task notification, a background agent's message or a goal
    check-in wakes the session while a queued message's own turn
    (:func:`own_turn_snapshot`) is the one its snapshot is for. The task may
    be an earlier turn's, which had fewer rights: the session is held to
    the rights of the turn that launched it (its pin), or, when it names no
    task whose launch is known, to those of every turn before
    (``earlier_turns``). A task that message's own turn started is pinned to
    that turn's rights, so it narrows nothing. Called when its prompt hook
    fires and again from the transcript (``enforce._later_continuations``):
    one taken into a running turn may fire none. A task the session's own
    transcript (*transcript_path*) shows launched after the turns before
    ended is none of theirs: it narrows nothing (batch s2a)."""
    pins: list = []   # (pin, the call that launched its task)
    agent = agent_message_sender(prompt)
    if agent is not None:
        pins.append((agent_sender_pin(session_name, agent, transcript_path), None))
        pins += [(m, None) for m in agent_message_pins(
            session_name, agent_message_keys(session_name, agent, transcript_path))]
    elif _names_a_task(prompt):
        for block in _task_blocks(prompt):
            pins += [(p, _header_tool_use_id(block))
                     for p in _block_pins(session_name, block)]
    # Without the lock it goes ahead: a narrowing must not wait on a stuck
    # one, and it reads back what is there (:func:`narrow_snapshot`).
    with snapshot_lock(session_name, timeout=5.0):
        for _attempt in range(3):
            cur = read_snapshot(session_name)
            if not isinstance(cur, dict):
                hold_linked_rules(session_name)
                return
            if not isinstance(cur.get("earlier_turns"), dict):
                return
            parts = []
            for pin, tid in pins or [(None, None)]:
                rules = pin.get("rules") if isinstance(pin, dict) else None
                if _well_formed_rules(rules):
                    parts.append(safety_rules(rules))
                elif not (pin is None and launched_since(
                        transcript_path, tid, cur.get("reports_from"))):
                    parts.append(safety_rules(cur["earlier_turns"]))
            if not parts:
                return
            new = narrowed_snapshot(cur, parts)
            if safety_rules(new) == safety_rules(cur):
                return
            write_merged_snapshot(session_name, new)
    log.warning("could not hold %s to the rights of an earlier turn's task",
                session_name)


# ---------------------------------------------------------------------------
# A wake-up inside a job.
#
# A task notification or a background agent's message that wakes the session
# while a job runs (its turn-open mark is there) or moments after a turn
# ended (:func:`turn_ended_lately`) starts a turn of its own, as one with no
# job running does (:func:`self_woken_snapshot`). Its rights are the
# strictest of the job's own rules and the launch rights of every task it
# reports: an admin's Monitor that reports seconds after the owner's turn,
# or while the owner's job waits for an agent of its own, never runs with
# the owner's rights. They are worked out at every wake-up from the job's
# own rules (``job_rules``), so a stricter report does not narrow what comes
# after it: the next report of the owner's own task, or the next /goal
# check-in, has the job's rules again. Everything else that narrows a turn
# (a second sender joining, a message from another session, live reload,
# the floor of a failed pick-up) narrows ``job_rules`` too
# (:func:`narrowed_snapshot`, :func:`_join_running_turn`). A task whose
# launch is not known keeps today's treatment: the snapshot as it stands.
# A queued message's own turn (``earlier_turns``) keeps its own rule
# (:func:`narrow_for_continuation`).
# ---------------------------------------------------------------------------

#: The job's own rules, without what the last wake-up's reports took away.
#: Only in a snapshot a wake-up narrowed, or a self-woken turn's (its own
#: rights); gone with the next fresh turn.
JOB_RULES_FIELD = "job_rules"


def _held_rules(snap) -> tuple:
    """What a narrowing of *snap* changes: its rules and the job's own
    (:func:`job_rules`), which a wake-up's reports may have made wider
    than its rules."""
    return safety_rules(snap), job_rules(snap)


def job_rules(snap) -> dict | None:
    """The job's own rules kept in *snap* (:data:`JOB_RULES_FIELD`), or
    None (none kept, or malformed)."""
    v = snap.get(JOB_RULES_FIELD) if isinstance(snap, dict) else None
    return safety_rules(v) if _well_formed_rules(v) else None


#: The wake-ups of the job whose turns a report held to stricter rules than
#: the job's (:func:`held_wake_mark`): a refusal in one of those turns ends
#: with it (``enforce._turn_already_blocked``). The newest few; gone with
#: the next fresh turn.
HELD_WAKES_FIELD = "held_wakes"
HELD_WAKES_MAX = 32


def held_wake_mark(prompt) -> str | None:
    """What names a wake-up's turn in the transcript: the text of a task
    notification's row (its hash), or the agent a message to the main
    thread came from (Claude Code stamps ``senderTaskId`` on its row)."""
    agent = agent_message_sender(prompt)
    if agent is not None:
        return "agent:" + agent
    return wake_sha(prompt)


def held_wakes(snap) -> list[str]:
    v = snap.get(HELD_WAKES_FIELD) if isinstance(snap, dict) else None
    return [m for m in v if isinstance(m, str)] if isinstance(v, list) else []


def _with_floor_lists(rules: dict) -> dict:
    out = dict(rules)
    if out.get("bypass_safety") is not True:
        lists = safety_floor_lists()
        for f in ("deny_paths_no_access", "deny_paths_no_write",
                  "deny_bash_patterns"):
            out[f] = sorted(set(out.get(f) or []) | set(lists[f]))
    return out


def agent_sender_pin(session_name: str, agent_id, transcript_path=None) -> dict | None:
    """The launch rights of the background agent *agent_id* that sent the
    session's main thread a message (``<agent-message>``): its launch link,
    else the pin it got when it started (SubagentStart), else what Claude
    Code's record of its launch names (:func:`agent_rights`, its meta file:
    an agent another agent started has no link, and its pin goes when it
    stops, which can be before its message is taken in). When none of
    them is found: the strictest rules in an install with members (an
    agent whose launch was recorded must not count as one nobody knows),
    None (not known) with the owner alone. ``{}`` (a link that cannot be
    trusted) is returned as it is: callers count the peer floor."""
    pin = launch_pin_for_agent(session_name, agent_id)
    if pin is None:
        pin = read_pin(session_name, agent_id)
    if pin is None:
        found = agent_rights(session_name, agent_id, transcript_path, write=False)
        if isinstance(found, dict) and found.get("unknown") is not True:
            pin = found
        elif install_has_members():
            parts = [safety_rules(peer_floor_snapshot())]
            if isinstance(found, dict) and _well_formed_rules(found.get("rules")):
                parts.append(safety_rules(found["rules"]))
            pin = {"rules": _strictest_rules(parts)}
    return pin


def wake_report_rules(session_name: str, prompt: str,
                      transcript_path=None) -> tuple[list[dict], bool]:
    """The launch rights of every task, and of the agent, a wake-up
    *prompt* reports (each block's, as :func:`self_woken_snapshot` reads
    them; a link that cannot be trusted counts the peer floor), and True
    when the launch of one of them is not known. A /goal check-in reports
    none."""
    pins: list = []
    agent = agent_message_sender(prompt)
    if agent is not None:
        pins.append(agent_sender_pin(session_name, agent, transcript_path))
        pins += agent_message_pins(
            session_name, agent_message_keys(session_name, agent, transcript_path))
    elif _names_a_task(prompt):
        blocks = _task_blocks(prompt)
        if not blocks:
            pins.append(None)
        for block in blocks:
            pins += _block_pins(session_name, block)
    parts: list[dict] = []
    unknown = False
    for pin in pins:
        if pin is None:
            unknown = True
            continue
        rules = pin.get("rules") if isinstance(pin, dict) else None
        parts.append(safety_rules(rules) if _well_formed_rules(rules)
                     else safety_rules(peer_floor_snapshot()))
    return parts, unknown


def wake_in_job_snapshot(cur: dict, parts: list[dict], unknown: bool,
                         mark: str | None = None) -> dict:
    """*cur* (the job's snapshot) as the turn a wake-up starts: its rules
    the strictest of the job's own (``job_rules``, else *cur*'s) and
    *parts* (:func:`wake_report_rules`). With a launch not known
    (*unknown*), *cur*'s rules as they stand instead of the job's, narrowed
    by *parts*. Everything that is not a rule is kept.

    While the sender of another session's message is still checked, *cur*'s
    rules are the strictest floor until the check ends: *parts* wait beside
    it (``pending_joins``) to be merged with its result, also when the floor
    covers them now, and the floor is not kept as the job's own rules. Pure."""
    from aipager.peer_auth import UNRESTRICTED_RULES
    terminal = pure_terminal_turn(cur)
    kept = job_rules(cur)
    own = _with_floor_lists(safety_rules(UNRESTRICTED_RULES) if terminal
                            else safety_rules(cur))
    base = _with_floor_lists(kept) if kept is not None else own
    start = own if unknown else base
    rules = _with_floor_lists(_strictest_rules([start, *parts]) if parts else dict(start))
    new = {k: v for k, v in cur.items()
           if k not in SAFETY_FIELDS and k != JOB_RULES_FIELD}
    checking = isinstance(cur.get("peer"), dict) and cur["peer"].get("status") == "pending"
    waiting = False
    for field, waits in (("pending_joins", checking), ("loop_joins", "loop_rules" in cur)):
        there = _rule_list(cur.get(field))
        more = [p for p in parts if p not in there] if waits else []
        if more:
            new[field] = [*there, *more]
            waiting = True
    if rules == base:
        if kept is None and not waiting:
            return dict(cur)  # nothing to narrow, nothing to give back
        new.update(base)
        return new
    new.update(rules)
    if kept is not None or not checking:
        new[JOB_RULES_FIELD] = base
    if mark is not None:
        # This turn is held to stricter rules than the job's: a refusal in
        # it does not halt the job's next wake-up.
        new[HELD_WAKES_FIELD] = [*(m for m in held_wakes(cur) if m != mark),
                                 mark][-HELD_WAKES_MAX:]
    if terminal:
        # Its rules are this turn's now, no placeholder: ``enforce`` reads
        # the turn as one a message joined (the job's rules, the
        # terminal's, stay kept).
        new["joined_from_telegram"] = True
    return new


def hold_wake_in_job(session_name: str, prompt: str, transcript_path=None) -> None:
    """A task notification or a background agent's message wakes the
    session while a job runs, or moments after a turn ended: the snapshot
    becomes that wake-up's turn (:func:`wake_in_job_snapshot`). A queued
    message's own turn (``earlier_turns``) is held as before
    (:func:`narrow_for_continuation`). Without the lock: the floor, as a
    self-woken turn without it."""
    cur = read_snapshot(session_name)
    if isinstance(cur, dict) and isinstance(cur.get("earlier_turns"), dict):
        narrow_for_continuation(session_name, prompt, transcript_path)
        return
    try:
        parts, unknown = wake_report_rules(session_name, prompt, transcript_path)
    except Exception:
        # What it reports cannot be read: this turn alone gets the strictest
        # rules (the job's own are kept for the next wake-up).
        log.warning("could not read what woke %s", session_name, exc_info=True)
        parts, unknown = [safety_rules(peer_floor_snapshot())], True
    with snapshot_lock(session_name, timeout=5.0) as locked:
        if not locked:
            # Another writer kept the lock past the limit: a narrowing
            # written now could be lost under its write. As a self-woken
            # turn that cannot get the lock: the floor, a turn of its own.
            snap = floor_snapshot()
            snap["turn_origin"] = "self"
            snap["verify_origin"] = True
            try:
                snap["turn_start_size"] = os.stat(transcript_path).st_size
            except (OSError, TypeError, ValueError):
                pass
            write_merged_snapshot(session_name, snap)
            return
        for _attempt in range(3):
            cur = read_snapshot(session_name)
            if not isinstance(cur, dict):
                # No snapshot: the hook holds the turn to the floor.
                hold_linked_rules(session_name)
                return
            if isinstance(cur.get("earlier_turns"), dict):
                # A queued message's own turn meanwhile: ``enforce`` reads
                # this report again (``_later_continuations``).
                return
            new = wake_in_job_snapshot(cur, parts, unknown, held_wake_mark(prompt))
            if new == cur:
                return
            write_merged_snapshot(session_name, new)
            if read_snapshot(session_name) == new:
                return
    log.warning("could not hold %s to the rights of the task that woke it",
                session_name)


def narrow_queued_prompts(session_name: str, rules_for) -> bool:
    """Live reload: hold every remembered message to what its author may
    still do (*rules_for* as in :func:`narrow_triggers`), whatever the
    running turn's own rules are. Without the lock it goes ahead and reads
    back what is there, as :func:`narrow_snapshot`. Never raises."""
    try:
        with snapshot_lock(session_name, timeout=0.05):
            wrote = False
            for _attempt in range(3):
                cur = read_snapshot(session_name)
                if not any(rules_for(uid) for r in queued_records(cur) or ()
                           for uid in r.get("authors") or ()):
                    return wrote  # none of them, or it is on disk
                # The simplest answer that can never be too wide: none of
                # them gets a turn of its own rights any more, until a
                # fresh one.
                write_merged_snapshot(session_name, {**cur, "queued_full": True})
                wrote = True
            log.warning("could not hold the queued messages of %s to their "
                        "authors' new rights", session_name)
            return False
    except Exception:
        log.debug("could not narrow the queued messages of %s", session_name,
                  exc_info=True)
        return False


def has_waiting_records(session_name: str) -> bool:
    """True when the session's snapshot holds a ``queued`` record (a
    message that narrowed the turn while it waited in Claude Code's queue,
    its receipts only read). Never raises."""
    try:
        snap = read_snapshot(session_name)
        return isinstance(snap, dict) and any(
            isinstance(j, dict) and j.get("queued") is True
            for j in snap.get("joined_peers") or ())
    except Exception:
        return False


def settle_taken_waiting(session_name: str, still_queued: list) -> None:
    """At a turn's end: every message that narrowed the turn while it waited
    in Claude Code's queue (a ``queued`` record) and is no longer in it
    (*still_queued*: the contents Claude Code still holds) was taken in,
    by this turn or as the next one. Its receipts are claimed and its
    record settled now, so a later message of the same text is never taken
    for it. Only under the snapshot lock, if free at once; never raises."""
    try:
        from aipager.peer_auth import body_sha256, claim_receipts, parse_envelope
        snap = read_snapshot(session_name)
        if not isinstance(snap, dict) or not any(
                isinstance(j, dict) and j.get("queued") is True
                for j in snap.get("joined_peers") or ()):
            return
        waiting = set()
        for content in still_queued:
            env = parse_envelope(content)
            if env is not None and isinstance(env.get("body"), str):
                waiting.add(body_sha256(env["body"]))
        with snapshot_lock(session_name, timeout=0) as held:
            if not held:
                return
            cur = read_snapshot(session_name)
            if not isinstance(cur, dict):
                return
            taken = {j["body_sha256"] for j in cur.get("joined_peers") or ()
                     if isinstance(j, dict) and j.get("queued") is True
                     and isinstance(j.get("body_sha256"), str)
                     and j["body_sha256"] not in waiting}
            if not taken:
                return
            rules = []
            for sha in taken:
                receipts = claim_receipts(sha, exclude_session=session_name)
                if receipts:
                    rules.append(receipt_rules(session_name, receipts)[0])
            new = narrowed_snapshot(cur, rules) if rules else dict(cur)
            new["joined_peers"] = [
                ({k: v for k, v in j.items() if k != "queued"}
                 if isinstance(j, dict) and j.get("body_sha256") in taken else j)
                for j in cur.get("joined_peers") or ()]
            write_merged_snapshot(session_name, new)
    except Exception:
        log.debug("settling waiting messages failed for %s", session_name,
                  exc_info=True)


def narrow_for_peer_join(session_name: str, content) -> bool:
    """The daemon's backstop for a message from another session queued
    into a running turn (a transcript ``enqueue`` line whose content is a
    peer envelope): narrow the turn to the message's proven rights, or the
    peer floor, unless a UserPromptSubmit already accounted for it. Returns
    True when it narrowed. Never raises, and never blocks the daemon's
    loop: it takes the snapshot lock only if it is free at once.

    The message is still in Claude Code's queue, so its receipts are read
    and left in the store (``queued`` in its record): the turn that takes
    it in claims them. A turn typed in the terminal narrows to the
    message's rules (:func:`narrowed_for_join`).

    When it cannot narrow (no turn running, so the message will start the
    next one with no UserPromptSubmit; the lock is held by a hook) it
    marks the session for an origin check instead (:func:`mark_verify_origin`),
    so the hook's own check accounts for the message at the next tool call.
    It never writes the snapshot without the lock.
    """
    try:
        from aipager.peer_auth import body_sha256, parse_envelope, peek_receipts
        env = parse_envelope(content)
        if env is None:
            return False
        body = env.get("body")
        sha = body_sha256(body) if isinstance(body, str) else None
        if not turn_is_open(session_name):
            # No turn is running: the message starts a turn of its own,
            # whose UserPromptSubmit (or ``enforce``) checks its sender.
            # Claiming its receipt here would leave that check nothing; the
            # mark ends the owner short-circuit until a fresh prompt.
            mark_verify_origin(session_name)
            return False
        with snapshot_lock(session_name, timeout=0) as held:
            if not held:
                mark_verify_origin(session_name)
                return False
            cur = read_snapshot(session_name)
            if not isinstance(cur, dict):
                hold_linked_rules(session_name)
                return False  # no turn to narrow; enforce holds it to the floor
            peer = cur.get("peer")
            seen = {j.get("body_sha256") for j in cur.get("joined_peers") or ()
                    if isinstance(j, dict)}
            if isinstance(peer, dict):
                seen.add(peer.get("body_sha256"))
            if sha is not None and sha in seen:
                return False
            # Still in Claude Code's queue: its rights narrow the turn now,
            # but its receipt is read, not claimed. The turn that takes the
            # message in claims it (``enforce``), even if that turn is the
            # message's own (a fresh check, by its sender process).
            receipts = (peek_receipts(sha, exclude_session=session_name)
                        if sha else [])
            rules, status = receipt_rules(session_name, receipts)
            new = narrowed_for_join(cur, [rules])
            new["verify_origin"] = True
            new["joined_from_peer"] = True
            prev = new.get("joined_peers") if isinstance(new.get("joined_peers"), list) else []
            new["joined_peers"] = [*prev, joined_record(sha, status, receipts, rules,
                                                        missed=True, queued=True)][-JOINED_PEERS_MAX:]
            write_merged_snapshot(session_name, new)
            return True
    except Exception:
        log.debug("peer join narrowing failed for %s", session_name, exc_info=True)
        return False


# ---- Serialising snapshot writes --------------------------------------------

def lock_path(session_name: str) -> Path:
    """Beside the snapshot (``claude-policy-<session>.lock``), under the
    same protected name and wherever the snapshot itself lives."""
    return snapshot_path(session_name).with_suffix(".lock")


class snapshot_lock:
    """``with snapshot_lock(name, timeout) as held:``: an exclusive
    ``flock`` on the session's lock file around a read-modify-write of its
    snapshot (the hook's pick-up and peer check, the daemon's narrowing),
    so no writer works from a snapshot another one is replacing. *held* is
    False when the lock could not be taken in *timeout* seconds; the
    caller decides (the hook falls back to the stricter answer)."""

    def __init__(self, session_name: str, timeout: float = 5.0):
        self.session_name = session_name
        self.timeout = timeout
        self.fd: int | None = None
        self.held = False

    def __enter__(self) -> bool:
        import fcntl
        try:
            # Not ours, or another session's lock under this name: not
            # taken, and not waited for.
            self.fd = own_files.open_own(lock_path(self.session_name),
                                         os.O_RDWR | os.O_CREAT)
        except (OSError, ValueError):
            return False
        deadline = time.monotonic() + max(0.0, self.timeout)
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.01)

    def __exit__(self, *exc) -> None:
        if self.fd is None:
            return
        try:
            if self.held:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None


# ---- Per-agent pins (phase C) -------------------------------------------------
#
# A background agent can outlive the turn that launched it, and there is one
# snapshot per session: the next turn's rights would apply to it. At
# SubagentStart the hook pins the launching turn's rights for that agent;
# ``enforce`` holds the agent's tool calls to the strictest of its pin and
# the session's current rights, so an agent never gains rights from a later
# turn (and a later, stricter turn still restricts it).

PIN_TTL_SECONDS = 24 * 3600.0
#: How often :func:`write_pin` purges expired pins, and its stamp file.
PIN_PURGE_EVERY_SECONDS = 600.0
PIN_PURGE_STAMP = "purged"
_AGENT_ID_OK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def pins_dir(session_name: str) -> Path:
    return snapshot_path(session_name).with_suffix(".pins")


#: Pins a background task that may still be running needs (its launch link,
#: the launch pin that link names, an agent's own pin) stay for the
#: session's life instead of PIN_TTL_SECONDS (:func:`clear_pins` drops them
#: with the session): a persistent Monitor or a long shell can report days
#: later. Up to this many of each kind per session (the links of Monitors,
#: of background shells, of agents, and agents' own pins), the most
#: recently started, so many short shells never push a Monitor out; older
#: ones past the TTL expire as before (their tasks' notices then fail
#: closed).
PIN_KEEP_MAX = 256
_LAUNCH_PREFIX = "launch-"
_TASK_PREFIX = "task-"
#: Every pin that holds a call's rights with their authors: a task's and a
#: request for an idle notice (:mod:`aipager.idle_notice`).
_RIGHTS_PREFIXES = (_TASK_PREFIX, "idle-")
#: The kinds of launch link kept apart (:func:`link_agent_launch`'s *tool*);
#: anything else (an agent's, a link written before kinds) is "other".
_LINK_KINDS = ("Monitor", "Bash")


def _read_link(path: Path) -> dict:
    """The launch link at *path*, or {} when it cannot be read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            link = json.loads(fh.read(4096 + 1))
    except (OSError, ValueError, RecursionError):
        return {}
    return link if isinstance(link, dict) else {}


def _purge_pins(d: Path, now: float) -> None:
    """Delete the pins in *d* older than PIN_TTL_SECONDS, except those a
    still-running background task may need (PIN_KEEP_MAX). Never raises."""
    links: list[tuple[float, Path]] = []
    agents: list[tuple[float, Path]] = []
    kept: dict[str, list[tuple[float, Path]]] = {"names": []}
    rest: list[tuple[float, Path]] = []
    try:
        entries = list(d.iterdir())
    except OSError:
        return
    for p in entries:
        name = p.name
        if name == PIN_PURGE_STAMP:
            continue
        try:
            mtime = p.lstat().st_mtime
        except OSError:
            continue
        if not name.endswith(".json"):
            rest.append((mtime, p))  # a write's leftover temp file
        elif name.startswith(_LAUNCH_PREFIX):
            links.append((mtime, p))
        elif name.startswith((*_RIGHTS_PREFIXES, SPAWN_PREFIX)):
            rest.append((mtime, p))
        elif name.startswith((MSG_PREFIX, MSGS_PREFIX)):
            continue  # an agent may be started again days later: kept with the session
        elif name.startswith(NAME_PREFIX):
            kept["names"].append((mtime, p))
        else:
            # An agent's own pin (_pin_agent): every other pin name has
            # one of the prefixes above, and an agent id is hex.
            agents.append((mtime, p))
    old = [p for mtime, p in rest if now - mtime > PIN_TTL_SECONDS]
    if not old and all(now - mtime <= PIN_TTL_SECONDS for mtime, _ in
                       links + agents + kept["names"]):
        return
    read = {p: _read_link(p) for _, p in links}
    groups: dict[str, list[tuple[float, Path]]] = {"agents": agents, **kept}
    for mtime, p in links:
        tool = read[p].get("tool")
        kind = tool if tool in _LINK_KINDS else "other"
        groups.setdefault(kind, []).append((mtime, p))
    expired: list[Path] = []
    for group in groups.values():
        group.sort(key=lambda e: e[0], reverse=True)
        expired += [p for i, (mtime, p) in enumerate(group)
                    if i >= PIN_KEEP_MAX and now - mtime > PIN_TTL_SECONDS]
    gone = set(expired)
    kept = {_pin_name(task_pin_key(read[p].get("tool_use_id")))
            for _, p in links if p not in gone}
    expired += [p for p in old if p.name not in kept]
    for p in expired:
        try:
            p.unlink()
        except OSError:
            pass


def _pins_dir_state(d: Path) -> str:
    """``"missing"``, ``"ours"`` (a real directory of this user that no one
    else can write) or ``"foreign"`` (anything else: a symlink, another
    user's directory, a shared one). The pins sit in a shared temp folder."""
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "foreign"
    if (stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
            and not st.st_mode & 0o077):
        return "ours"
    return "foreign"


def _pin_name(agent_id) -> str | None:
    if not isinstance(agent_id, str) or not 0 < len(agent_id) <= 64:
        return None
    if not set(agent_id) <= _AGENT_ID_OK:
        return None
    return f"{agent_id}.json"


def write_pin(session_name: str, agent_id, pin: dict, *, exclusive: bool = False) -> bool:
    """Pin *pin* (``{"rules": …, "terminal": bool}``) for *agent_id*.
    *exclusive*: only when no pin of that name exists (one that does counts
    as written)."""
    name = _pin_name(agent_id)
    if name is None or not session_name:
        return False
    d = pins_dir(session_name)
    try:
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if _pins_dir_state(d) != "ours":
            return False
        now = time.time()
        stamp = d / PIN_PURGE_STAMP
        try:
            due = now - stamp.stat().st_mtime > PIN_PURGE_EVERY_SECONDS
        except OSError:
            due = True
        if due:
            # At most every few minutes: every main-thread Bash call writes
            # a pin (a task's launch rights), so a purge per write would
            # cost each call a stat of the day's pins.
            _purge_pins(d, now)
            try:
                stamp.touch()
                os.utime(stamp, (now, now))
            except OSError:
                pass
        path = d / name
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        if exclusive:
            # Written whole under another name first, then put in place only
            # if nothing is there: a full disk leaves no empty pin behind.
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(pin))
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
                return True
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(pin))
        os.replace(tmp, path)
        return True
    except (OSError, ValueError):
        return False


def read_pin(session_name: str, agent_id) -> dict | None:
    name = _pin_name(agent_id)
    if name is None or not session_name:
        return None
    d = pins_dir(session_name)
    state = _pins_dir_state(d)
    if state == "missing":
        return None
    if state == "foreign":
        return {}  # pins no one can trust: the caller fails closed
    try:
        fd = os.open(d / name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            data = json.loads(fh.read(64 * 1024 + 1))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}  # pinned but unreadable: no rules, so the caller fails closed
    return data if isinstance(data, dict) else {}


def agent_launch_key(agent_id) -> str | None:
    """The pin name an agent's launch link is kept under
    (:func:`link_agent_launch`), or None for an id that cannot be one."""
    if not isinstance(agent_id, str) or not agent_id:
        return None
    key = f"launch-{agent_id}"
    return key if _pin_name(key) is not None else None


def link_agent_launch(session_name: str, agent_id, tool_use_id, tool=None) -> bool:
    """Record that background agent *agent_id* was launched by the call
    *tool_use_id*: its later reports name only the agent, and its launch
    rights are that call's pin (:func:`task_pin_key`). A reference, never
    a copy, so a live reload narrowing the call's pin narrows them too.
    *tool* (``"Monitor"``, ``"Bash"``) is the kind of task, kept apart
    from the others by the purge (PIN_KEEP_MAX). False when nothing was
    written."""
    key = agent_launch_key(agent_id)
    pin_key = task_pin_key(tool_use_id)
    if key is None or pin_key is None or _pin_name(pin_key) is None:
        return False
    link = {"tool_use_id": tool_use_id, "at": time.time()}
    if tool in _LINK_KINDS:
        link["tool"] = tool
    return write_pin(session_name, key, link)


def launch_pin_for_agent(session_name: str, agent_id) -> dict | None:
    """The launch pin of the call that launched agent *agent_id*
    (:func:`link_agent_launch`): None when no link was recorded or that
    pin is gone, ``{}`` when the link or the pin cannot be trusted or read
    (callers fail closed)."""
    key = agent_launch_key(agent_id)
    if key is None:
        return None
    link = read_pin(session_name, key)
    if link is None:
        return None
    tool_use_id = link.get("tool_use_id") if isinstance(link, dict) else None
    pin_key = task_pin_key(tool_use_id) if isinstance(tool_use_id, str) else None
    if pin_key is None or _pin_name(pin_key) is None:
        return {}
    return read_pin(session_name, pin_key)


def drop_pin(session_name: str, agent_id) -> None:
    name = _pin_name(agent_id)
    if name is None or not session_name:
        return
    try:
        (pins_dir(session_name) / name).unlink(missing_ok=True)
    except OSError:
        pass


def clear_pins(session_name: str) -> None:
    d = pins_dir(session_name)
    try:
        for p in d.iterdir():
            try:
                p.unlink()
            except OSError:
                pass
        d.rmdir()
    except OSError:
        pass


# ---- An agent's own rights (batch s2a) ---------------------------------------
#
# An agent runs with the rights of the call that launched it, never the
# session's current turn's: SubagentStart names only the agent, so its pin is
# written there as a stand-in (``pending``) and settled at the agent's first
# tool call from Claude Code's own record of the launch, the agent's meta file
# beside the transcript (``toolUseId``: the Agent call, whose pin holds the
# rights it ran with, an agent's own launches included). Every message sent
# into the agent counts too (``msg-`` pins): the strictest of all of them.

#: The mark that messages went into an agent, named by the call that
#: launched it (or the agent's id when that is not known), and the files of
#: those messages, one per message (:func:`note_agent_message`).
MSG_PREFIX = "msg-"
MSGS_PREFIX = "msgs-"
#: An agent's name (Agent ``name``) -> the calls that launched one so named.
NAME_PREFIX = "name-"
#: An Agent call let through whose agent is not settled yet
#: (:func:`note_spawn`).
SPAWN_PREFIX = "spawn-"
#: How long after its call an agent's own launch counts for the stand-in.
SPAWN_WINDOW_SECONDS = 120.0
#: The largest meta file read.
_META_MAX_BYTES = 64 * 1024
#: Tools whose call launches an agent.
AGENT_TOOLS = ("Agent", "Task")
#: Pin names that are no agent's own pin.
_NOT_AGENT_PREFIXES = ("launch-", "task-", "idle-", MSG_PREFIX, MSGS_PREFIX, NAME_PREFIX,
                       SPAWN_PREFIX)


def install_has_members() -> bool:
    """Someone other than the owner can use this install, as the daemon
    wrote it into the floor file (``members``). Unknown (no file, an older
    daemon's, unreadable) counts as yes, the stricter answer."""
    if _live_floor_lists is not None:
        return _live_members is not False
    safety_floor_lists()
    return _file_members is not False


def agent_meta(transcript_path, agent_id) -> dict:
    """Claude Code's meta file of agent *agent_id* (2.1.358:
    ``<session transcript without .jsonl>/subagents/agent-<id>.meta.json``):
    ``toolUseId`` is the call that launched it, ``parentAgentId`` the agent
    that made that call. ``{}`` when it is not there yet (it is written 0.1
    to 0.25 s after SubagentStart, before the agent's first tool call:
    measured) or cannot be trusted (an id that is no agent's, a link, not
    ours, too big, not an object; opened without waiting, so a pipe in its
    place is read as nothing). The file's time is kept as ``_mtime``."""
    if (_pin_name(agent_id) is None or not isinstance(transcript_path, str)
            or not transcript_path.endswith(".jsonl") or "\x00" in transcript_path):
        return {}
    path = os.path.join(transcript_path[:-len(".jsonl")], "subagents",
                        f"agent-{agent_id}.meta.json")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if st.st_uid != _own_uid():
                return {}
            meta = json.loads(fh.read(_META_MAX_BYTES + 1))
    except (OSError, ValueError, RecursionError):
        return {}
    return {**meta, "_mtime": st.st_mtime} if isinstance(meta, dict) else {}


#: How long an agent's first tool call waits for Claude Code's meta file of
#: the agent (measured 0.10 to 0.25 s after SubagentStart, the first call
#: 0.2 to 0.3 s after it), and how often it looks.
META_WAIT_SECONDS = 1.0
META_WAIT_STEP = 0.02
#: How far back in a transcript the row of an agent's launch is looked for.
LAUNCH_ROW_BYTES = 8 * 1024 * 1024


def _meta_wait() -> None:
    """One step of the wait for a meta file (a seam for the tests)."""
    time.sleep(META_WAIT_STEP)


def _launch_row_in(path, tool_use_id) -> bool:
    """The transcript at *path* (its last :data:`LAUNCH_ROW_BYTES`) holds an
    assistant row whose own ``tool_use`` of an Agent tool has the id
    *tool_use_id*."""
    if not isinstance(path, str) or not isinstance(tool_use_id, str) or not tool_use_id:
        return False
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            fh.seek(max(0, size - LAUNCH_ROW_BYTES))
            data = fh.read(LAUNCH_ROW_BYTES)
    except (OSError, ValueError):
        return False
    return _assistant_call_in(data, tool_use_id, AGENT_TOOLS)


def _assistant_call_in(data: bytes, tool_use_id: str, tools=None) -> bool:
    needle = tool_use_id.encode("utf-8", "surrogatepass")
    for line in data.split(b"\n"):
        if needle not in line or b'"assistant"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        if any(isinstance(b, dict) and b.get("type") == "tool_use"
               and b.get("id") == tool_use_id
               and (tools is None or b.get("name") in tools) for b in content):
            return True
    return False


def meta_launch(session_name: str, transcript_path, agent_id) -> tuple:
    """``(call id, its pin)`` of agent *agent_id*'s launch as Claude Code's
    meta file names it, only when everything agrees: the pin was written for
    an Agent call (``tool``), the transcript of whoever launched it (this
    session's, or the parent agent's beside it) holds that call, and the
    file is not older than the call. ``(None, None)`` otherwise."""
    meta = agent_meta(transcript_path, agent_id)
    tid = meta.get("toolUseId")
    key = launch_pin_key(tid) if isinstance(tid, str) else None
    if key is None:
        return None, None
    pin = read_pin(session_name, key)
    if not (_launch_pin(pin) and pin.get("tool") in AGENT_TOOLS):
        return None, None
    at = pin.get("at")
    if not isinstance(at, (int, float)) or meta["_mtime"] < at - 2.0:
        return None, None
    parent = meta.get("parentAgentId")
    if parent is None:
        where = transcript_path
    elif _pin_name(parent) is not None:
        where = os.path.join(transcript_path[:-len(".jsonl")], "subagents",
                             f"agent-{parent}.jsonl")
    else:
        return None, None
    if not _launch_row_in(where, tid):
        return None, None
    return tid, pin


def _launch_pin(pin) -> bool:
    """*pin* can stand for an agent's launch: well-formed rules with
    authors, written for a call that launches (not a message's, not a
    request for a notice)."""
    return (isinstance(pin, dict) and _well_formed_rules(pin.get("rules"))
            and isinstance(pin.get("authors"), list)
            and pin.get("tool") in (None, *AGENT_TOOLS))


def _authors(*lists) -> list:
    out: list = []
    for a in (x for lst in lists if isinstance(lst, list) for x in lst):
        if _is_author(a) and a not in out:
            out.append(a)
    return out[:16]


def _id_part(ident, room: int = 59) -> str | None:
    """*ident* as part of a pin name: as it is when it fits the names'
    letters and *room*, else under a hash of it."""
    if not isinstance(ident, str) or not ident:
        return None
    if len(ident) <= room and set(ident) <= _AGENT_ID_OK:
        return ident
    return "h" + hashlib.sha256(ident.encode("utf-8", "surrogatepass")).hexdigest()[:40]


def message_key(ident) -> str | None:
    """The name of the mark that messages went into the agent known by
    *ident* (the call that launched it, or its own id)."""
    part = _id_part(ident)
    return f"{MSG_PREFIX}{part}" if part else None


def agent_message_keys(session_name: str, agent_id, transcript_path=None,
                       launch=None) -> list[str]:
    """The names the messages sent into agent *agent_id* are kept under: by
    the call that launched it (*launch*, else its meta file, else its launch
    link) and by its own id."""
    keys = []
    if launch is None:
        launch = agent_meta(transcript_path, agent_id).get("toolUseId")
        if launch_pin_key(launch) is None:
            link = read_pin(session_name, agent_launch_key(agent_id))
            launch = link.get("tool_use_id") if isinstance(link, dict) else None
    for ident in (launch, agent_id):
        key = message_key(ident)
        if key is not None and key not in keys:
            keys.append(key)
    return keys


def _message_file_prefix(key: str) -> str:
    return f"{MSGS_PREFIX}{hashlib.sha256(key.encode()).hexdigest()[:20]}-"


def agent_message_pins(session_name: str, keys) -> list[dict]:
    """The messages recorded under *keys* (:func:`note_agent_message`): each
    its rules (an unreadable one the peer floor), with ``authors``. A key's
    mark comes first; without it nothing was sent."""
    out = []
    names = None
    floor = {"rules": safety_rules(peer_floor_snapshot()), "authors": []}
    for key in keys:
        mark = read_pin(session_name, key)
        if mark is None:
            continue
        if not isinstance(mark, dict) or mark == {}:
            out.append(floor)
            continue
        if _well_formed_rules(mark.get("rules")):
            out.append(mark)   # written by this batch before one file per message
        if names is None:
            try:
                names = [p.name for p in pins_dir(session_name).iterdir()]
            except OSError:
                out.append(floor)
                names = []
        prefix = _message_file_prefix(key)
        for name in names:
            if not (name.startswith(prefix) and name.endswith(".json")):
                continue
            pin = read_pin(session_name, name[:-len(".json")])
            out.append(pin if isinstance(pin, dict) and _well_formed_rules(pin.get("rules"))
                       else floor)
    return out


def agent_rights(session_name: str, agent_id, transcript_path, *,
                 write: bool = True) -> dict | None:
    """The pin agent *agent_id*'s calls are held to (Phase C), settled.

    - Settled already (``launch``): it, with every message sent into the
      agent (:func:`agent_message_pins`).
    - A stand-in (``pending``, SubagentStart's), one an older aipager wrote
      (no ``launch``), or none: settled from what is certain about its
      launch: the call its meta file names (:func:`meta_launch`; a stand-in
      younger than :data:`META_WAIT_SECONDS` waits for the file), else its
      launch link (never a guess from the calls made around its start). With
      the messages
      sent into it; an older aipager's pin counts too. Written back when
      *write*, and that call's mark taken away.
    - Not settled: the stand-in or the older pin as it is, with the
      messages; a stand-in is marked ``unknown`` (``enforce`` then holds the
      agent to the strictest rules in an install with members, refused
      softly), as is no pin with messages sent in (their rules). None when
      there is no pin and nothing is found; ``{}`` when the pin cannot be
      read.
    """
    pin = read_pin(session_name, agent_id)
    if isinstance(pin, dict) and isinstance(pin.get("launch"), str):
        msgs = agent_message_pins(session_name,
                                  agent_message_keys(session_name, agent_id,
                                                     launch=pin["launch"]))
        if not msgs:
            return pin
        rules = _strictest_rules([pin["rules"], *(m["rules"] for m in msgs)])
        if rules == safety_rules(pin["rules"]):
            return pin
        new = {**pin, "rules": rules,
               "authors": _authors(pin.get("authors"), *(m.get("authors") for m in msgs))}
        if write:
            write_pin(session_name, agent_id, new)
        return new
    pending = isinstance(pin, dict) and pin.get("pending") is True
    launch_id, launch = meta_launch(session_name, transcript_path, agent_id)
    if launch is None and pending and isinstance(pin.get("at"), (int, float)):
        # Claude Code writes the file just after SubagentStart.
        while launch is None and time.time() < pin["at"] + META_WAIT_SECONDS:
            _meta_wait()
            launch_id, launch = meta_launch(session_name, transcript_path, agent_id)
    if launch is None:
        link = read_pin(session_name, agent_launch_key(agent_id))
        linked = link.get("tool_use_id") if isinstance(link, dict) else None
        found = read_pin(session_name, task_pin_key(linked)) if task_pin_key(linked) else None
        if _launch_pin(found):
            launch_id, launch = linked, found
    msgs = agent_message_pins(session_name, agent_message_keys(
        session_name, agent_id, transcript_path, launch=launch_id if launch else None))
    if launch is None:
        if pin is None and msgs:
            # Nothing saved for it, but messages went in: they hold it.
            return {"rules": _strictest_rules([m["rules"] for m in msgs]), "unknown": True}
        if not isinstance(pin, dict) or pin == {}:
            return pin
        rules = (pin["rules"] if _well_formed_rules(pin.get("rules"))
                 else safety_rules(peer_floor_snapshot()))
        out = {**pin, "rules": _strictest_rules([rules, *(m["rules"] for m in msgs)])
               if msgs else rules}
        if pending:
            out["unknown"] = True
        return out
    parts = [launch["rules"], *(m["rules"] for m in msgs)]
    if isinstance(pin, dict) and not pending:
        # An older aipager's pin (the turn running when the agent started),
        # or one that cannot be read.
        parts.append(pin["rules"] if _well_formed_rules(pin.get("rules"))
                     else safety_rules(peer_floor_snapshot()))
    new = {"rules": _strictest_rules(parts), "at": time.time(), "launch": launch_id,
           "authors": _authors(launch.get("authors"), *(m.get("authors") for m in msgs))}
    if write:
        write_pin(session_name, agent_id, new)
        _claim_spawn(session_name, launch_id)
    return new


def note_agent_message(session_name: str, keys, rules: dict, authors,
                       send_id=None) -> bool:
    """A message with *rules* (its sender's) goes into the agent whose
    message keys are *keys*: for each, a mark that messages went in, then a
    file of its own for this message (*send_id*, the send's tool_use_id),
    created only once, so two sends at the same moment never lose one. False
    when one could not be written."""
    ok = True
    ident = send_id if isinstance(send_id, str) and send_id else secrets.token_hex(12)
    pin = {"rules": safety_rules(rules), "at": time.time(),
           "authors": _authors(list(authors or ()))}
    for key in keys:
        if read_pin(session_name, key) is None:
            ok = write_pin(session_name, key, {"at": time.time(), "messages": True}) and ok
        name = (_message_file_prefix(key)
                + hashlib.sha256(ident.encode("utf-8", "surrogatepass")).hexdigest()[:20])
        ok = write_pin(session_name, name, pin, exclusive=True) and ok
    return ok


def note_agent_name(session_name: str, name, tool_use_id) -> bool:
    """An Agent call *tool_use_id* names its agent *name*: a message sent
    to that name later is counted for it. The last 8 such calls."""
    part = _id_part(name, 58) if isinstance(name, str) else None
    if part is None or launch_pin_key(tool_use_id) is None:
        return True
    key = f"{NAME_PREFIX}{part}"
    cur = read_pin(session_name, key)
    calls = [c for c in (cur.get("calls") if isinstance(cur, dict) else None) or ()
             if isinstance(c, str)]
    return write_pin(session_name, key, {"calls": [*calls, tool_use_id][-8:],
                                         "at": time.time()})


def agent_name_calls(session_name: str, name) -> list[str] | None:
    """The calls that launched an agent named *name*; None when none is
    known (or the record cannot be read)."""
    part = _id_part(name, 58) if isinstance(name, str) else None
    if part is None:
        return None
    cur = read_pin(session_name, f"{NAME_PREFIX}{part}")
    calls = [c for c in (cur.get("calls") if isinstance(cur, dict) else None) or ()
             if launch_pin_key(c) is not None]
    return calls or None


def known_agent(session_name: str, agent_id, transcript_path) -> bool:
    """*agent_id* is one of this session's agents: it has a pin, a launch
    link or a meta file."""
    return (read_pin(session_name, agent_id) is not None
            or read_pin(session_name, agent_launch_key(agent_id)) is not None
            or bool(agent_meta(transcript_path, agent_id)))


def running_agents(session_name: str) -> list[str]:
    """Every agent with a pin of its own (one that runs, as SubagentStop
    drops it)."""
    d = pins_dir(session_name)
    if _pins_dir_state(d) != "ours":
        return []
    try:
        names = [p.name[:-len(".json")] for p in d.iterdir() if p.name.endswith(".json")]
    except OSError:
        return []
    return [n for n in names if not n.startswith(_NOT_AGENT_PREFIXES)]


def note_spawn(session_name: str, tool_use_id, by=None) -> bool:
    """Agent *by* made the Agent call *tool_use_id*, let through: its pin
    holds the rights. Until the agent it starts is settled (which takes the
    mark away), the stand-in of an agent starting now holds those rights too
    (:func:`spawn_rules`)."""
    part = _id_part(tool_use_id, 58)
    if part is None:
        return False
    return write_pin(session_name, f"{SPAWN_PREFIX}{part}",
                     {"tool_use_id": tool_use_id, "at": time.time(), "by": by or ""})


def _claim_spawn(session_name: str, tool_use_id) -> None:
    part = _id_part(tool_use_id, 58)
    if part is not None:
        drop_pin(session_name, f"{SPAWN_PREFIX}{part}")


def _spawns(session_name: str) -> list[tuple]:
    """``(call id, its pin)`` of every Agent call an agent made in the last
    :data:`SPAWN_WINDOW_SECONDS` whose agent is not settled yet. An
    unreadable pin is ``{}``."""
    d = pins_dir(session_name)
    if _pins_dir_state(d) != "ours":
        return []
    now = time.time()
    out = []
    try:
        entries = [p for p in d.iterdir()
                   if p.name.startswith(SPAWN_PREFIX) and p.name.endswith(".json")]
    except OSError:
        return []
    for p in entries:
        mark = read_pin(session_name, p.name[:-len(".json")])
        at = mark.get("at") if isinstance(mark, dict) else None
        tid = mark.get("tool_use_id") if isinstance(mark, dict) else None
        if not isinstance(at, (int, float)) or now - at > SPAWN_WINDOW_SECONDS:
            continue
        key = launch_pin_key(tid)
        pin = read_pin(session_name, key) if key else {}
        out.append((tid, pin if pin is not None else {}))
    return out


def spawn_rules(session_name: str) -> list[dict]:
    """The rights of the Agent calls agents made in the last
    :data:`SPAWN_WINDOW_SECONDS` whose agents are not settled yet: an agent
    that starts now may be one of them (the stand-in, for an older aipager
    and an install with the owner alone). An unreadable one is the peer
    floor."""
    out = []
    for _tid, pin in _spawns(session_name):
        out.append(safety_rules(pin["rules"]) if _launch_pin(pin)
                   else safety_rules(peer_floor_snapshot()))
    return out



def launched_since(path, tool_use_id, start) -> bool:
    """The session's own transcript at *path* holds the call *tool_use_id*
    (an assistant row's own ``tool_use``) at or after byte *start*: the task
    it launched began after that point. False when it cannot be read or
    proven."""
    if (not isinstance(path, str) or task_pin_key(tool_use_id) is None
            or not isinstance(start, int) or isinstance(start, bool) or start < 0):
        return False
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(8 * 1024 * 1024)
    except (OSError, ValueError):
        return False
    return _assistant_call_in(data, tool_use_id)


# ---- Scheduled prompts ("peer message authority", review 2) -----------------
#
# A prompt the session scheduled itself (Claude Code's CronCreate, the
# /loop wakeups of ScheduleWakeup) fires later as a fresh prompt no
# Telegram message accounts for. It carries the rights of the turn that
# scheduled it: the hook records them when it allows the scheduling call,
# keyed by the prompt's text, and the pick-up reads them back. Never more:
# the same text scheduled twice keeps the stricter rights.
#
# Claude Code brings a recurring prompt back whenever the session is resumed,
# for up to 30 days, so the records outlive a restart of the machine: they lie
# in the home (:func:`schedules_root`), not in the temp folder, where a restart
# clears them and the prompt was refused from then on (roadmap 8.170). They
# grant rights, so they are as closed as aipager's own configuration: no turn
# without the owner's rights can reach the folder (``safety``'s
# ``~/.local/state/aipager/**``), and only plain files of this user in private
# folders of this user are read (:mod:`aipager.own_files`). The daemon holds
# them to what their authors may still do, at its start and at every reload.

#: Scheduled prompts recorded per session. A record lasts as long as the
#: session (none is pushed out: a fire that lost its record would fall back
#: to a bare /loop's rights); past this many, scheduling another prompt is
#: refused (``trigger_slot_free``).
TRIGGER_MAX_COUNT = 256

#: Claude Code's tools that schedule a prompt of this session to fire
#: later (a cron, a /loop wakeup).
SCHEDULING_TOOLS = ("CronCreate", "ScheduleWakeup")


def schedules_root() -> Path:
    """The folder of every session's scheduled prompts. Computed at call
    time (tests redirect it); one of its own per instance folder, whose
    sessions can have the same names."""
    from aipager import instance
    root = Path.home() / ".local" / "state" / "aipager" / "schedules"
    inst = instance.instance_dir()
    if inst is None:
        return root / "main"
    import hashlib
    return root / ("i-" + hashlib.sha256(inst.encode("utf-8", "surrogatepass")).hexdigest()[:16])


def triggers_dir(session_name: str) -> Path:
    if session_name in ("", ".", "..") or "/" in session_name or "\0" in session_name:
        raise ValueError(session_name)
    return schedules_root() / session_name


def temp_triggers_dir(session_name: str) -> Path:
    """Where an aipager before 1.10.12 kept them. Still read, for what one
    wrote before the daemon took it over (:func:`adopt_triggers`)."""
    return snapshot_path(session_name).with_suffix(".triggers")


def _trigger_folder(session_name: str, *, create: bool = False) -> Path | None:
    """:func:`triggers_dir` when it, and the folders above it that are for
    these records alone, are private folders of this user, else None. One
    that was open to others is not closed and used: what lies in it may
    have been put there."""
    try:
        d = triggers_dir(session_name)
        for folder in (d.parent.parent, d.parent, d):
            if _pins_dir_state(folder) == "missing" and create:
                own_files.folder(folder, create=True)
            if _pins_dir_state(folder) != "ours":
                return None
    except (OSError, ValueError):
        return None
    return d


#: What a bare /loop (or a loop.md loop) schedules: Claude Code swaps the
#: loop's instructions in when it fires, so its text never matches. One
#: record per session holds the strictest rights of every such loop.
LOOP_SENTINELS = ("<<autonomous-loop-dynamic>>", "<<autonomous-loop>>")
LOOP_RECORD = "loop.json"


def _trigger_name(prompt) -> str | None:
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    if prompt.strip() in LOOP_SENTINELS:
        return LOOP_RECORD
    import hashlib
    return hashlib.sha256(prompt.strip().encode("utf-8", "surrogatepass")).hexdigest() + ".json"


def _pairs(value) -> list[list[int]]:
    """``[[user id, chat id], ...]``, whatever else *value* holds left out."""
    return [[a, c] for a, c in (p for p in value if isinstance(p, (list, tuple)) and len(p) == 2)
            if all(isinstance(x, int) and not isinstance(x, bool) for x in (a, c))] \
        if isinstance(value, (list, tuple)) else []


def _one_record(records: list[dict]) -> dict:
    """The strictest of *records*, by everybody who has a part in them."""
    return {"rules": safety_rules(merge_snapshots([r["rules"] for r in records])),
            "authors": sorted({a for r in records for a in r["authors"]}),
            "chats": [list(p) for p in sorted({tuple(p) for r in records for p in r["chats"]})],
            "unknown": any(r["unknown"] for r in records)}


def record_drivers(record: dict) -> list[dict]:
    """Whose rights a scheduled prompt with *record* runs with, as a
    snapshot's ``drivers``: what it schedules itself is theirs too."""
    out = []
    for a in record["authors"]:
        where = [c for uid, c in record["chats"] if uid == a]
        out += [{"user_id": a, "label": "", "role": "", "chat": c} for c in where] \
            or [{"user_id": a, "label": "", "role": ""}]
    if record["unknown"]:
        out.append({"user_id": None, "label": "", "role": ""})
    return out


def write_trigger(session_name: str, prompt, rules: dict, authors=(), chats=(),
                  unknown: bool = False) -> bool:
    """Record that *prompt*, when it fires, runs with *rules* (strictest
    of these and any record already there), scheduled by *authors* (the
    Telegram users whose turn it was: when one of them loses rights, the
    record is narrowed too). *chats*: ``(author, chat)`` for each whose
    role is known to come from a chat. *unknown*: somebody had a part in
    the turn who is not known, so nobody can say later whether they may
    still do it. Never raises, and never waits long."""
    name = _trigger_name(prompt)
    if name is None or not session_name:
        return False
    new = {"rules": safety_rules(rules), "chats": _pairs(chats), "unknown": unknown is True,
           "authors": [a for a in authors if isinstance(a, int) and not isinstance(a, bool)]}
    try:
        # Read, merged and written under the session's lock: the daemon may
        # be narrowing the same record.
        with snapshot_lock(session_name, timeout=5.0) as held:
            d = _trigger_folder(session_name, create=True) if held else None
            if d is None:
                return False
            old = _trigger_records(session_name, name)
            if not old and _trigger_count(d) >= 2 * TRIGGER_MAX_COUNT:
                # Full: never push another record out. The hard limit sits
                # above the one ``enforce`` checks before allowing the call,
                # so two calls allowed at the same moment are both still
                # recorded.
                return False
            _write_trigger_record(d, name, _one_record([new, *old]))
            return True
    except Exception:
        log.debug("could not record a scheduled prompt for %s", session_name,
                  exc_info=True)
        return False


def _trigger_count(d: Path) -> int:
    try:
        return sum(1 for f in d.iterdir() if f.name.endswith(".json"))
    except OSError:
        return 0


def trigger_slot_free(session_name: str, prompt) -> bool:
    """Whether *prompt* can be recorded: already recorded, or room for one
    more. ``enforce`` refuses scheduling a prompt that could not be."""
    name = _trigger_name(prompt)
    if name is None or not session_name:
        return True  # nothing to record (no text): Claude Code refuses it
    d = _trigger_folder(session_name)
    if d is None:
        # None yet (fine), or not ours: it could not be recorded.
        try:
            d = triggers_dir(session_name)
        except ValueError:
            return False
        states = [_pins_dir_state(f) for f in (d.parent.parent, d.parent, d)]
        return "foreign" not in states
    return (_read_trigger_record(d, name) is not None
            or _trigger_count(d) < TRIGGER_MAX_COUNT)


def _write_trigger_record(d: Path, name: str, record: dict) -> None:
    own_files.write(d / name, json.dumps(record))


def _read_trigger_record(d: Path, name: str) -> dict | None:
    """A record as stored (``rules``, ``authors``), None when missing,
    unreadable, not this user's own or not well formed."""
    limit = 64 * 1024
    try:
        raw = own_files.read(d / name, limit)
        if len(raw) > limit:
            return None
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    from aipager.peer_auth import well_formed_rules
    if not isinstance(data, dict) or not well_formed_rules(data.get("rules")):
        return None
    authors = data.get("authors")
    return {"rules": data["rules"],
            "authors": [a for a in authors if isinstance(a, int) and not isinstance(a, bool)]
            if isinstance(authors, list) else [],
            "chats": _pairs(data.get("chats")), "unknown": data.get("unknown") is True}


def _trigger_records(session_name: str, name: str) -> list[dict]:
    """Every record under *name*: the one in the home, and one an older
    aipager left in the temp folder. Both count (the strictest)."""
    folders = [_trigger_folder(session_name)]
    try:
        old = temp_triggers_dir(session_name)
        folders.append(old if _pins_dir_state(old) == "ours" else None)
    except (OSError, ValueError):
        pass
    records = [_read_trigger_record(d, name) for d in folders if d is not None]
    return [r for r in records if r is not None]


def narrow_triggers(session_name: str, rules_for) -> int:
    """Hold every scheduled prompt of *session_name* to what its authors
    may still do. *rules_for(user_id, record)* gives the rules a user's
    part of *record* must now be held to, or None when nothing was taken;
    for a part of somebody unknown, *user_id* is None. Returns how many
    records were narrowed. Never raises."""
    n = 0
    if _trigger_folder(session_name) is None:
        return 0
    try:
        with snapshot_lock(session_name, timeout=1.0) as held:
            if not held:
                # Somebody holds it, or it is not ours: narrowed all the
                # same, for what is written meanwhile can only be stricter
                # than what stood there, or is narrowed at the next look.
                log.warning("narrowing the scheduled prompts of %s without their lock",
                            session_name)
            d = _trigger_folder(session_name)
            names = [] if d is None else sorted(
                f.name for f in d.iterdir() if f.name.endswith(".json"))
            for name in names:
                n += _narrow_record(d, name, rules_for, session_name)
    except OSError:
        log.warning("could not look at the scheduled prompts of %s", session_name,
                    exc_info=True)
    return n


def _narrow_record(d: Path, name: str, rules_for, session_name: str) -> bool:
    try:
        rec = _read_trigger_record(d, name)
        if rec is None:
            return False
        extra: list[dict] = []
        for uid in [*rec["authors"], *([None] if rec["unknown"] else [])]:
            extra += list(rules_for(uid, rec) or ())
        if not extra:
            return False
        merged = safety_rules(merge_snapshots(
            [{**rec["rules"], "queued_at": float("-inf")},
             *({**r, "queued_at": float("-inf")} for r in extra)]))
        if merged == safety_rules(rec["rules"]):
            return False
        _write_trigger_record(d, name, {**rec, "rules": merged})
        return True
    except Exception:
        # What it may do now is not known: it may do nothing special.
        log.warning("could not narrow a scheduled prompt of %s: its record goes",
                    session_name, exc_info=True)
        try:
            (d / name).unlink(missing_ok=True)
        except OSError:
            pass
        return False


def adopt_triggers() -> int:
    """The daemon's start: what an older aipager recorded in the temp
    folder goes to the home (the strictest where both have one). How many
    records. Never raises."""
    n = 0
    try:
        found = sorted(snapshot_path("*").parent.glob("claude-policy-*.triggers"))
    except OSError:
        return 0
    for old in found:
        session = old.name.removeprefix("claude-policy-").removesuffix(".triggers")
        try:
            if old != temp_triggers_dir(session) or _pins_dir_state(old) != "ours":
                continue
            with snapshot_lock(session, timeout=5.0) as held:
                d = _trigger_folder(session, create=True) if held else None
                if d is None:
                    continue  # still read where it is, taken over next time
                for f in sorted(old.iterdir()):
                    rec = _read_trigger_record(old, f.name) if f.name.endswith(".json") else None
                    if rec is not None:
                        _write_trigger_record(
                            d, f.name, _one_record(_trigger_records(session, f.name)))
                        n += 1
                _remove_records(old)
        except Exception:
            log.warning("could not take over the scheduled prompts of %s", session,
                        exc_info=True)
    return n


_lstat = os.lstat  # a seam


def scheduled_sessions() -> dict[str, float]:
    """Every session with recorded prompts, and when one was last written
    (wall clock). One that cannot be looked at closely counts as written
    now, so it is neither left out nor forgotten."""
    out: dict[str, float] = {}
    try:
        folders = sorted(schedules_root().iterdir())
    except OSError:
        return out
    for d in folders:
        try:
            if _trigger_folder(d.name) is None:
                continue
        except ValueError:
            continue
        try:
            out[d.name] = max(_lstat(f).st_mtime for f in [d, *d.iterdir()])
        except OSError:
            out[d.name] = time.time()  # one was written anew at this moment
    return out


#: How long a bare /loop's record answers for a fire that has none of its
#: own: Claude Code ends a recurring prompt after 30 days, and every new
#: wakeup writes the record again.
LOOP_RECORD_SECONDS = 31 * 86400.0


def trigger_record(session_name: str, prompt) -> dict | None:
    """What is recorded for *prompt* (:func:`write_trigger`): ``rules``,
    ``authors``, ``chats``, ``unknown``; or None: nothing recorded,
    unreadable, or a folder no one can trust."""
    name = _trigger_name(prompt)
    if name is None or not session_name:
        return None
    records = _trigger_records(session_name, name)
    if not records:
        return None
    if name == LOOP_RECORD:
        try:
            age = time.time() - os.lstat(triggers_dir(session_name) / name).st_mtime
            if age > LOOP_RECORD_SECONDS:
                return None
        except (OSError, ValueError):
            pass  # only the older aipager's place has one
    return _one_record(records)


def read_trigger(session_name: str, prompt) -> dict | None:
    """The rules recorded for *prompt* (:func:`trigger_record`), or None."""
    record = trigger_record(session_name, prompt)
    return record["rules"] if record else None


def loop_rights(snap: dict) -> dict | None:
    """A bare /loop's rights for *snap*: the recorded loop rules, never
    wider than anything that joined or narrowed the turn before they were
    adopted (``loop_joins``). None when there are none."""
    loop = snap.get("loop_rules") if isinstance(snap, dict) else None
    from aipager.peer_auth import well_formed_rules
    if not well_formed_rules(loop):
        return None
    joins = _rule_list(snap.get("loop_joins"))
    return safety_rules(merge_snapshots(
        [{**loop, "queued_at": float("-inf")},
         *({**j, "queued_at": float("-inf")} for j in joins)]))


def adopt_loop_rules(session_name: str) -> dict | None:
    """The turn a bare /loop fire started is confirmed (``enforce`` saw its
    scheduled entry): give its snapshot the loop's recorded rights, under
    the lock. Returns the snapshot, or None (no lock, nothing to adopt)."""
    with snapshot_lock(session_name, timeout=5.0) as held:
        if not held:
            return None
        cur = read_snapshot(session_name)
        if not isinstance(cur, dict):
            return None
        rights = loop_rights(cur)
        if rights is None:
            return None
        new = {k: v for k, v in cur.items()
               if k not in ("loop_rules", "loop_joins", "loop_waited", JOB_RULES_FIELD)}
        new.update(rights)
        loop = trigger_record(session_name, LOOP_SENTINELS[0])
        if loop is not None:
            new["drivers"] = _merge_drivers(record_drivers(loop), new.get("drivers"))
        new["scheduled"] = True
        new["turn_origin"] = "scheduled"
        write_merged_snapshot(session_name, new)
        return new


def wait_for_loop(session_name: str, limit: int) -> bool:
    """One more tool call of a possible /loop fire whose entry is not
    written yet: True while it may still wait (a refusal is soft), False
    once it has waited *limit* calls (refusals are real then; the loop's
    rights stay recorded, so a fire written later is still adopted)."""
    with snapshot_lock(session_name, timeout=5.0) as held:
        if not held:
            return True
        cur = read_snapshot(session_name)
        if not isinstance(cur, dict) or "loop_rules" not in cur:
            return False
        waited = cur.get("loop_waited") if isinstance(cur.get("loop_waited"), int) else 0
        if waited >= limit:
            return False
        new = dict(cur)
        new["loop_waited"] = waited + 1
        if waited + 1 >= limit:
            write_merged_snapshot(session_name, new)
            return False
        write_merged_snapshot(session_name, new)
        return True


def _remove_records(d: Path) -> None:
    try:
        for f in d.iterdir():
            try:
                f.unlink()
            except OSError:
                pass
        d.rmdir()
    except OSError:
        pass


def clear_triggers(session_name: str) -> None:
    """Forget every scheduled prompt of *session_name*: it was ended for
    good, or another conversation begins under its name (Claude Code's
    schedules end with the process that is not resumed)."""
    try:
        folders = [_trigger_folder(session_name), temp_triggers_dir(session_name)]
    except (OSError, ValueError):
        return
    for d in folders:
        if d is not None and _pins_dir_state(d) == "ours":
            _remove_records(d)


# ---- Live reload (roadmap 8.80) --------------------------------------------

#: The fields a snapshot's rules are made of: what :func:`merge_snapshots`
#: reasons about and the hook enforces. Everything else is provenance.
SAFETY_FIELDS = ("bypass_safety", "confine_writes", *_LIST_FIELDS, "root")

#: What a narrowed snapshot keeps of the one it replaces: everything that
#: is not a rule (the turn's origin and bodies, the style and reply text).
_KEPT_ON_NARROW = ("origin", "style_text", "reply_context", "note_bodies",
                   "scope_mode", "turn_origin", "joined_from_telegram",
                   "drivers", *PEER_STATE_FIELDS, *SCHEDULED_STATE_FIELDS,
                   *QUEUE_STATE_FIELDS, "held_wakes")


def safety_rules(snap) -> dict:
    """The rules part of a snapshot or note (:data:`SAFETY_FIELDS`), in a
    form two of them can be compared by (lists sorted, flags as bools).
    Pure."""
    snap = snap if isinstance(snap, dict) else {}
    out: dict = {
        "bypass_safety": snap.get("bypass_safety") is True,
        "confine_writes": snap.get("confine_writes") is not False,
    }
    for f in _LIST_FIELDS:
        v = snap.get(f)
        out[f] = sorted(x for x in v if isinstance(x, str)) \
            if isinstance(v, list) else []
    # A members' root folder: only when there is one (absent = no bound).
    root = safety.normalise_root(snap.get("root"))
    if root is not None:
        out["root"] = root
    return out


def narrowed_snapshot(current, rules: list[dict]) -> dict:
    """*current* (a running turn's snapshot) held to the strictest of
    itself and every one of *rules* (each a :func:`resolve_snapshot`-shaped
    dict, or :func:`floor_snapshot`). Never wider than *current* on any
    axis: *current* is carried as :func:`carried_snapshot` carries it (the
    floor when it is missing or malformed) and :func:`merge_snapshots`
    never widens. Everything that is not a rule is kept from *current*.
    Pure."""
    base = carried_snapshot(current)
    if base is None:
        base = floor_snapshot()
        base["queued_at"] = float("-inf")
    parts = [base]
    for r in rules:
        part = dict(r)
        part["queued_at"] = float("-inf")
        parts.append(part)
    merged = merge_snapshots(parts)
    if isinstance(current, dict):
        for k in _KEPT_ON_NARROW:
            if k in current:
                merged[k] = current[k]
        kept = job_rules(current)
        if kept is not None:
            # What narrows the turn narrows the job's own rules too: the
            # next wake-up starts from them (:func:`wake_in_job_snapshot`).
            merged[JOB_RULES_FIELD] = _strictest_rules(
                [kept, *(safety_rules(r) for r in rules)])
        peer = current.get("peer")
        if isinstance(peer, dict) and peer.get("status") == "pending":
            # Still being checked: the narrowing must outlive the check's
            # result too ("peer message authority", C2).
            merged["pending_joins"] = [
                *_rule_list(current.get("pending_joins")),
                *(safety_rules(r) for r in rules)]
        if "loop_rules" in current:
            # A bare /loop's rights not adopted yet: this narrowing must
            # outlive the adoption too.
            merged["loop_joins"] = [
                *_rule_list(current.get("loop_joins")),
                *(safety_rules(r) for r in rules)]
    return merged


def narrow_snapshot(session_name: str, rules: list[dict]) -> bool:
    """Narrow *session_name*'s canonical snapshot with *rules*
    (:func:`narrowed_snapshot`) and write it. Returns True only when a
    narrower snapshot is on disk afterwards (read back). A session with no
    readable snapshot is left alone: the hook already holds such a turn
    to the floor (``enforce.decide``).

    The hook may write the same file at the same moment (a message
    joining the turn): whichever write lands last wins. The hook's join
    reads the snapshot first, so it keeps this narrowing unless it read
    before this write. The read-back makes such a loss visible: one more
    try, then a WARNING. The read-modify-write runs under the session's
    snapshot lock (:class:`snapshot_lock`), shared with the hook, for at
    most 50 ms (it runs on the daemon's loop; the hook holds the lock for
    milliseconds): past that it goes ahead anyway (a narrowing must not
    wait on a stuck lock), the read-back still checking it."""
    with snapshot_lock(session_name, timeout=0.05):
        return _narrow_snapshot_locked(session_name, rules)


def _narrow_snapshot_locked(session_name: str, rules: list[dict]) -> bool:
    for attempt in range(2):
        current = read_snapshot(session_name)
        if not isinstance(current, dict):
            return False
        new = narrowed_snapshot(current, rules)
        if _held_rules(new) == _held_rules(current):
            # Nothing to narrow; on the retry, the snapshot on disk now
            # carries the narrowing (the hook's write kept it).
            return attempt > 0
        write_merged_snapshot(session_name, new)
        on_disk = read_snapshot(session_name)
        if isinstance(on_disk, dict) and _held_rules(
                narrowed_snapshot(on_disk, rules)) == _held_rules(on_disk):
            return True
    log.warning("could not narrow the policy snapshot of %s: it changed "
                "or could not be written", session_name)
    return False


def clear_snapshot(session_name: str) -> None:
    try:
        snapshot_path(session_name).unlink(missing_ok=True)
    except OSError:
        pass


def reply_context_path(session_name: str) -> Path:
    return Path(instance.runtime_tmp_dir()) / f"claude-reply-{session_name}.txt"


def write_reply_context_file(session_name: str, header: str, full_text: str) -> bool:
    """Atomic-write the full text of a replied-to message (best-effort).
    False when it was not written: Claude must then not be pointed at the
    file, which may be another user's.

    Written only for an immediate (not queued), whole-message (not
    highlighted), reply to an older (not latest) message — see
    ``aipager.bot.session_ops._build_reply_context``. Capped at 4000
    chars (Telegram's own message ceiling is 4096) even if the caller
    already truncated — defense in depth, mirrors ``write_snapshot``'s
    atomic-replace + 0600 pattern.
    """
    content = f"{header}\n\n{full_text[:4000]}" if header else full_text[:4000]
    path = reply_context_path(session_name)
    try:
        own_files.write(path, content)
        return True
    except OSError:
        if own_files.foreign(path):
            own_files.warn_foreign(path)
        log.debug("could not write reply context file %s", path, exc_info=True)
        return False


def clear_reply_context_file(session_name: str) -> None:
    try:
        reply_context_path(session_name).unlink(missing_ok=True)
    except OSError:
        pass


def clear_session_files(session_name: str, *, keep_triggers: bool = False) -> None:
    """Best-effort removal of every /tmp file or dir this feature writes.

    Called on session GONE (crash / socket-vanish / SessionEnd hook, via
    ``SessionRegistry.transition``) and on explicit ``/kill`` (via
    ``SessionRegistry.remove``) — design.md Part 5. Never called for a
    resumed session: the reply-context file is fully overwritten on the
    next ``_inject_prompt`` regardless. The policy snapshot is NOT
    overwritten by ``_inject_prompt`` any more (queue-handoff design.md
    moved that write to the ``UserPromptSubmit`` hook's merge, at
    pick-up) — correcting a claim this docstring used to make — so a
    resumed session's first turn genuinely starts from a clean/absent
    snapshot until that hook fires, same as any other never-yet-prompted
    session.

    *keep_triggers* (session GONE): the session's scheduled prompts stay
    recorded. Claude Code brings them back when the session is resumed
    (session crons, a pending /loop wakeup), so a record must outlive the
    process and a restart of the machine; ``/kill`` drops them, and a new
    conversation under the name.
    """
    clear_snapshot(session_name)
    clear_reply_context_file(session_name)
    clear_notes_dir(session_name)
    clear_turn_open(session_name)
    if _notes_folder(session_name):
        try:
            # After clear_turn_open, which records the end of a turn it closes.
            (notes_dir(session_name) / TURN_ENDED_FILE).unlink(missing_ok=True)
        except OSError:
            pass
    clear_own_rights(session_name)
    clear_pins(session_name)
    from aipager.idle_notice import clear_mark, clear_turns
    clear_turns(session_name)
    clear_mark(session_name)
    if not keep_triggers:
        clear_triggers(session_name)
    clear_verify_origin(session_name)
    try:
        notes_dir(session_name).rmdir()
    except OSError:
        pass
