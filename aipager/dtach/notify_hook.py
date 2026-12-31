#!/usr/bin/env python3
"""Claude Code notification hook — fire-and-forget UDP datagram to daemon.

Reads JSON from stdin, detects session name from CLAUDE_DTACH_SESSION env var,
sends datagram to the daemon control socket (see SOCKET_PATH below).
No HTTP calls, <5ms.

Also reads the statusLine JSON file (written by the statusLine hook) to
piggyback accurate token data on every PreToolUse event. The statusLine
fires right before PreToolUse, so the file is always current.
"""

import errno
import json
import os
import re
import resource
import socket
import sys
import time
from pathlib import Path

# Same precedence as aipager.instance.control_socket_path() (kept
# inlined, stdlib-only here rather than importing aipager.config — this
# hook must stay <5ms and importing config transitively pulls in yaml,
# team.py, policy.py, and does I/O). If that function's precedence ever
# changes, mirror the change here and in statusline_notify.py.
# An isolated instance (AIPAGER_INSTANCE_DIR) wins first: its sessions'
# hooks must reach that instance's daemon, never the operator's.
# NOTE: bind the *stripped* runtime dir once and use that same value.
# Reading os.environ["XDG_RUNTIME_DIR"] unstripped while guarding on the
# stripped copy meant a padded value produced a path the daemon never
# bound, silently dropping every hook event.
_INSTANCE_DIR = os.environ.get("AIPAGER_INSTANCE_DIR", "").strip()
_INSTANCE_DIR = os.path.normpath(_INSTANCE_DIR) if _INSTANCE_DIR else ""
_XDG_RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", "").strip()
SOCKET_PATH = (
    (os.path.join(_INSTANCE_DIR, "aipager.sock") if _INSTANCE_DIR else "")
    or os.environ.get("AIPAGER_SOCKET_PATH", "").strip()
    or (os.path.join(_XDG_RUNTIME_DIR, "aipager.sock") if _XDG_RUNTIME_DIR else "")
    or "/tmp/aipager.sock"
)
# Where aipager-statusline writes the per-session status file
# (aipager.instance.runtime_tmp_dir(), inlined for the same reason).
_STATUS_DIR = _INSTANCE_DIR or "/tmp"

# Address-space cap for the hook subprocess. Baseline is ~34 MB VmSize
# and realistic post-streaming-rewrite max is ~100 MB (recent-transcript
# read + JSON parsing overhead). 1 GB is 10× that — no legitimate hook
# ever approaches it. Its job is to catch true runaways (dmesg has shown
# 1.3 GB and 5.2 GB in the past) and die with MemoryError instead of
# eating gigabytes of host RAM. On a 2 GB VPS/container this still means
# a runaway can't eat more than half the box before self-terminating.
_MEMORY_CAP_BYTES = 1024 * 1024 * 1024

_DEBUG = os.environ.get("AIPAGER_DEBUG") == "1"

# This hook's own aipager release, stamped on every forwarded event so the
# daemon notices hooks that already run newer code than it does. A tiny
# constant module (never importlib.metadata); any failure is just "".
try:
    from aipager._version import __version__ as _AIPAGER_VERSION
except Exception:
    _AIPAGER_VERSION = ""

# A self-triggered continuation turn's prompt (design.md "model Claude
# Code background-agent jobs") — Claude Code wakes a session back up when a
# background agent it launched finishes, with a synthetic UserPromptSubmit
# whose prompt carries this prefix instead of any human-typed text. This
# hook must not consume notes or overwrite the pinned policy snapshot for
# it (spec.md's documented safety leak: the all-outstanding fallback would
# otherwise widen the job's restrictions to the floor mid-job). A private
# module constant, deliberately not imported from aipager.dtach.hook_receiver
# / aipager.dtach.enforce's own copies — this hook stays stdlib-only to
# hold its <5ms budget (see the SOCKET_PATH comment above).
#
# Scope (review-1#rev-iter1-002): this is a raw prefix match, not a
# signed/correlated check. Safe by construction in scoped/team mode
# (`session_ops._inject_prompt` always prepends the Telegram marker
# first, so a spoofed user prompt can never win the match here); in
# personal mode (no team configured) a user-typed message literally
# starting with this string is indistinguishable from a real
# continuation — accepted, since personal mode has no role/snapshot
# separation to leak. See enforce.py's own copy of this note for the
# full reasoning.
_TASK_NOTIFICATION_PREFIX = "<task-notification>"

#: A PreToolUse payload, recognised from its raw text before it is decoded
#: (roadmap 8.107): one the hook then cannot decode or handle is denied,
#: never let through by an exit Claude Code reads as non-blocking. An
#: escaped event name in a payload that also cannot be decoded is missed;
#: Claude Code's serializer never escapes ASCII.
_PRE_TOOL_USE_RAW = re.compile(r'"hook_event_name"\s*:\s*"PreToolUse"')

# design.md "answer PermissionRequest hooks with a decision instead of
# keystrokes": how long THIS hook process itself waits, after a
# successful forward send, for the daemon to deliver a verdict over the
# reply socket before giving up and printing nothing (falling through to
# Claude Code's own interactive dialog). 20s leaves a huge margin under
# Claude Code's own external hook timeout for this event (30s once
# settings_patch.py's PermissionRequest entry carries one, 600s
# otherwise) while still giving a genuinely-away-from-desk Telegram user
# a real chance to tap a button. Overridable for tests (and only tests —
# there is no supported production reason to change this) via
# AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS; any non-positive or
# unparseable value silently falls back to this default rather than
# ever raising or hanging the hook.
_PERMISSION_REPLY_DEADLINE_SECONDS = 20


def _permission_reply_deadline_seconds() -> float:
    raw = os.environ.get("AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS", "").strip()
    if raw:
        try:
            val = float(raw)
        except ValueError:
            val = None
        if val is not None and val > 0:
            return val
    return _PERMISSION_REPLY_DEADLINE_SECONDS


def _debug(msg: str) -> None:
    """Print a diagnostic line to stderr when AIPAGER_DEBUG=1.

    Silent by default so we never inject noise into Claude Code's UI.
    """
    if _DEBUG:
        print(f"[aipager-hook] {msg}", file=sys.stderr)


# Big events (roadmap 8.138). An event above this is never sent inline: it
# keeps every inline datagram under the daemon's asyncio receive size
# (256 KiB), past which a datagram arrives cut short. Below it, an event
# the OS refuses for its size (EMSGSIZE; ENOBUFS on macOS and BSD, where
# the daemon's receive buffer is full or too small) spills too: see
# aipager/dtach/hook_spill.py.
_INLINE_MAX_BYTES = 240 * 1024
_SPILL_ERRNOS = frozenset({errno.EMSGSIZE, errno.ENOBUFS})
# macOS gives a Unix datagram socket a 2 KiB send limit by default
# (net.local.dgram.maxdgram) that one SO_SNDBUF raises, up to
# kern.ipc.maxsockbuf, with no privilege. Linux's default limit is already
# about 208 KiB, so it is left alone there.
_RAISE_SNDBUF = not sys.platform.startswith("linux")


def _dgram_socket() -> socket.socket:
    """A fresh socket for one send (a seam for tests)."""
    return socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)


def _send_datagram(data: bytes, path: str) -> None:
    """Send *data* as one datagram to *path*; raises OSError on failure."""
    s = _dgram_socket()
    try:
        if _RAISE_SNDBUF:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, _INLINE_MAX_BYTES)
            except OSError:
                pass
        s.sendto(data, path)
    finally:
        s.close()


def _forward(data: bytes) -> bool:
    """Send one encoded event to the daemon: inline when it fits, else
    through a spill file and a pointer datagram. True only when the inline
    datagram or the pointer was sent (the sendto itself, not delivery)."""
    if len(data) <= _INLINE_MAX_BYTES:
        try:
            _send_datagram(data, SOCKET_PATH)
            return True
        except OSError as e:
            if e.errno not in _SPILL_ERRNOS:
                _debug(f"daemon socket {SOCKET_PATH} unreachable: {e}")
                # daemon not running — session_monitor catches it
                return False
            _debug(f"event of {len(data)} bytes refused inline ({e}); spilling")
    return _spill(data)


def _spill(data: bytes) -> bool:
    """Write *data* to a spill file and send its pointer. The file is
    removed again whenever the pointer was not sent."""
    base = os.path.dirname(SOCKET_PATH) or "/tmp"
    name = None
    sent = False
    hook_spill = None
    try:
        from aipager.dtach import hook_spill

        name = hook_spill.write_spill(base, data)
        if name is None:
            _debug(f"event of {len(data)} bytes not spilled "
                   "(over the cap, or no usable spill folder)")
            return False
        _send_datagram(hook_spill.pointer(name), SOCKET_PATH)
        sent = True
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"spilled event not sent: {e}")
    finally:
        if name is not None and not sent and hook_spill is not None:
            hook_spill.remove_spill(base, name)
    return sent


def _read_statusline_tokens(session: str) -> dict | None:
    """Read token data from the statusLine JSON file for this session."""
    status_file = Path(_STATUS_DIR) / f"claude-status-{session}.json"
    try:
        from aipager import own_files
        sl = json.loads(own_files.read(status_file))
    except (OSError, ValueError) as e:
        _debug(f"statusline read failed: {type(e).__name__}: {e}")
        return None
    ctx = sl.get("context_window", {})
    cur = ctx.get("current_usage") or {}
    cost = sl.get("cost", {})
    return {
        "context_pct": ctx.get("used_percentage", 0),
        "total_output": ctx.get("total_output_tokens", 0),
        "total_input": ctx.get("total_input_tokens", 0),
        "current_output": cur.get("output_tokens", 0),
        "lines_added": cost.get("total_lines_added", 0),
        "lines_removed": cost.get("total_lines_removed", 0),
    }


def _note_wire(note: dict) -> dict:
    """Minimal, JSON-safe shape of a note for the ``queue_pickup``
    datagram — only what the daemon side (hook_receiver.py) needs.

    Deliberately an allow-list, not a passthrough of ``note``: a future
    field added to the note shape (e.g. a permission field, or
    ``sender_key``) must not be forwarded here by accident just because
    it exists on the dict. Add new keys explicitly, one at a time.
    """
    return {
        "msg_id": note.get("msg_id"),
        "chat_id": note.get("chat_id"),
        "raw_text": note.get("raw_text", ""),
        # Who sent it — so the daemon can record the author of the turn's
        # prompt, which decides whether a Retry may run as the tapper
        # (roadmap 8.50). Identity only; no permission field travels.
        "sender_key": note.get("sender_key"),
        # The prompt's real author, never the sender_key fallback (review
        # rev-iter4-002); what note_driver_id reads on the daemon side.
        "author_user_id": note.get("author_user_id"),
    }


def _schedules_a_prompt(tool_name) -> bool:
    """Claude Code's tools that schedule a prompt of this session to fire
    later (a cron, a /loop wakeup)."""
    from aipager.policy_snapshot import SCHEDULING_TOOLS
    return tool_name in SCHEDULING_TOOLS


#: How long the pick-up waits for the session's snapshot lock (another
#: hook's peer check, the daemon's narrowing) before it gives up and
#: writes the answer for a failed pick-up.
PICKUP_LOCK_SECONDS = 5.0


def _typed_onto_a_draft(session: str, prompt_text: str) -> str:
    """*prompt_text*, its marker on a line of its own, when it reads as a
    Telegram message typed onto something that was in the input box and no
    note says whose it is (swept, or never written); ``""`` otherwise.

    Read as typed at the terminal it would have no limits. The same words
    can be a chat log the person there pastes: told apart by whether aipager
    typed into this session just before (``typing_gate.typed_lately``). When
    that cannot be told it counts as Telegram's, the strictest rules: a
    pasted log that holds the exact marker in the middle of a line, with a
    line break right after it, is rare, and costs its writer one stopped
    turn; the other mistake gives a member the machine. Not in an install
    the owner alone uses."""
    from aipager.policy_snapshot import install_has_members, marker_on_its_own_line
    split = marker_on_its_own_line(prompt_text)
    if split == prompt_text or not install_has_members():
        return ""
    from aipager.dtach import typing_gate
    lately = typing_gate.typed_lately(os.path.dirname(SOCKET_PATH) or "/tmp", session)
    return "" if lately is False else split


def _match_and_promote(
    session: str, prompt_text: str, *, report: dict | None = None,
    transcript_path: str | None = None,
) -> tuple[list[dict], list[dict]]:
    """Consume the longest PREFIX run of outstanding notes matching
    ``prompt_text``, always leaving the canonical policy snapshot
    correctly overwritten before returning.

    Lists the session's outstanding notes oldest-first and walks them in
    order, searching for each note's ``body`` as a substring of
    ``prompt_text`` starting where the previous match left off — so a
    match requires every consumed note's text to appear, in order, as
    the batching format is deliberately NOT assumed (intent.md's
    confirmed unknown: whether/how Claude concatenates several queued
    messages into one prompt). The first note whose body can't be found
    stops the run; everything before it is "consumed", everything from
    it onward stays outstanding.

    Whatever happens — a full match, a partial run, or no match at all —
    this ALWAYS computes a merged snapshot and overwrites the canonical
    ``/tmp/claude-policy-<session>.json`` before returning (design.md):

    - Matched (``consumed`` non-empty): merge from ONLY the consumed
      notes — this turn is attributable, so only its actual contributors
      restrict it — and delete them (confirmed picked up).
    - Unmatched, and the prompt carries no Telegram text the current
      snapshot was not already built from (a message typed in the
      terminal and queued behind the turn, another local session's
      message, a redelivery): the running turn keeps its snapshot,
      narrowed by any outstanding note — never widened
      (``policy_snapshot.snapshot_for_unattributed_prompt``, roadmap 8.49).
    - Otherwise, unmatched but notes exist (the "all-outstanding fallback"): merge
      from EVERY outstanding note. This turn's origin can't be
      attributed to any subset, so the safe answer is "as restrictive as
      the most restrictive thing still waiting" — nothing is deleted, so
      an unmatched note keeps feeding future merges too, never widening
      anything (design.md "Why the fallback is safe").
    - A waiting note that cannot be read counts as the strictest rules in
      both merges above; a match of another note stays as it is, but for a
      slash command, which names no sender
      (``policy_snapshot.count_damaged_notes``).
    - Otherwise, no notes outstanding at all: merges to the floor
      (``policy_snapshot.floor_snapshot``, built-in plus policy.yaml's
      ``safety:`` section; the "empty floor" path) — never assumed
      unrestricted,
      and never labelled terminal origin (that would be
      ``enforce.decide()`` returning ``None``, which this never does).

    While a turn is already running (the session's turn-open file,
    roadmap 8.77) the prompt is a message joining it, and whichever answer
    the rules above give is merged, strictest wins, with the running
    turn's snapshot (``policy_snapshot.snapshot_for_prompt``). The
    turn-open file is written here, after the snapshot, whatever happens.

    Returns ``(consumed, expired)`` — the notes matched (in order) and
    any notes dropped for exceeding the pick-up TTL as a side effect of
    listing, for the caller's daemon-side reactions/notice. A ``report``
    dict is filled with what the daemon needs to know about the turn
    (roadmap 8.77): ``fresh`` (this prompt started a turn: none was
    open), ``origin`` (the turn's origin as written) and ``authors`` (the
    consumed notes' authors, ``None`` where unknown).
    """
    from aipager.peer_auth import parse_envelope
    from aipager.policy_snapshot import (
        delete_notes,
        list_outstanding_notes,
        mark_turn_open,
        match_notes_for_prompt,
        note_driver_id,
        prompt_sha,
        record_own_prompt,
        snapshot_after_failure,
        snapshot_for_prompt,
        clear_own_rights,
        clear_verify_origin,
        count_damaged_notes,
        install_has_members,
        mark_verify_origin,
        _has_telegram_marker,
        snapshot_lock,
        turn_is_open,
        verify_origin_flagged,
        write_merged_snapshot,
    )

    turn_open = turn_is_open(session)
    envelope = None
    # Before anything can fail or be killed ("peer message authority",
    # C1): until this pick-up has written its answer, the session's origin
    # is checked at every tool call, so a hook that dies here never leaves
    # the previous turn's (owner's) snapshot trusted for this prompt.
    was_flagged = verify_origin_flagged(session)
    mark_verify_origin(session)
    if report is not None:
        # Known before anything can fail: the caller's failure path needs
        # it (``snapshot_after_failure``).
        report["fresh"] = not turn_open
    try:
        expired: list[dict] = []
        damaged: list[dict] = []
        outstanding = list_outstanding_notes(session, expired_out=expired,
                                             damaged_out=damaged)

        # Reuse ONLY the pure matcher — never `consume_notes_matching`,
        # which calls `list_outstanding_notes` itself. Doing that here
        # would call it TWICE per pick-up (once inside
        # `consume_notes_matching`, once for the `expired_out=expired`
        # collection just above), and `list_outstanding_notes` TTL-prunes
        # as a side effect: the first call would silently swallow the
        # truly-expired notes before the `expired_out` collection above
        # ever sees them, under-reporting `expired` on the datagram
        # (double-prune trap — see `policy_snapshot.consume_notes_matching`'s
        # own docstring). The prefix run, plus the note that sent a slash
        # command when a lingering note ahead of it stopped the run
        # (roadmap 8.74).
        # A message from another session ("peer message authority", C4):
        # recognised FIRST, and Telegram notes are matched only in the text
        # outside its envelope, so a body that quotes an owner's waiting
        # message cannot consume that owner's note.
        envelope = parse_envelope(prompt_text)
        # The tag with no envelope parsed (Claude Code changed its wrapper):
        # notes are matched only before it, and the turn stays marked.
        drift = envelope is None and "<cross-session-message" in prompt_text
        if envelope is not None:
            match_text = envelope["outside"]
        elif drift:
            match_text = prompt_text[:prompt_text.find("<cross-session-message")]
        else:
            match_text = prompt_text
        consumed = match_notes_for_prompt(outstanding, match_text)
        typed_on = ""
        if not consumed and envelope is None and not drift:
            typed_on = _typed_onto_a_draft(session, prompt_text)

        if consumed:
            delete_notes(session, consumed)
        picked_up = consumed
        if envelope is None and not drift:
            outstanding, consumed = count_damaged_notes(
                match_text, outstanding, consumed, damaged)
        # Matched → the consumed notes' merge; unmatched → keep the running
        # turn's snapshot unless the prompt carries unattributed Telegram
        # text (roadmap 8.49); else the all-outstanding fallback, or the
        # floor. A turn already running is never widened (8.77). Under the
        # session's snapshot lock: the peer check and the daemon's
        # narrowing write the same file.
        with snapshot_lock(session, timeout=PICKUP_LOCK_SECONDS) as held:
            if held:
                # With drift, the text inside the tag is another session's:
                # it never counts as Telegram text (a marker it quotes).
                merged = snapshot_for_prompt(session,
                                             typed_on or (match_text if drift else prompt_text),
                                             outstanding, consumed,
                                             turn_open=turn_open,
                                             envelope=envelope, whole=prompt_text)
                if typed_on:
                    # Telegram's for the check too, which looks at the
                    # transcript's row (its marker opens no line there).
                    merged["joined_from_telegram"] = True
                    if "prompt_sha" in merged:
                        merged["prompt_sha"] = prompt_sha(prompt_text)
            else:
                # Another writer kept the lock past the limit: a write now
                # could be lost under its own, so the stricter answer of a
                # failed pick-up, and the mark set above stays.
                merged = snapshot_after_failure(session, prompt_text,
                                                turn_open=turn_open)
            if drift and turn_open:
                # Another session's text in a form not known: which row it
                # becomes cannot be told (``enforce._queued_turn``).
                merged["queued_full"] = True
            if not turn_open:
                # Where this turn starts in the transcript: what was written
                # before it belongs to earlier turns ("peer message
                # authority": a scheduled prompt's turn, a fire found in
                # it). Only when it starts: a message joining keeps the
                # turn's own start.
                try:
                    merged["turn_start_size"] = os.stat(transcript_path).st_size
                except (OSError, TypeError, ValueError):
                    pass
            write_merged_snapshot(session, merged)
            # A Telegram message no note accounts for: whose it is, nobody
            # knows (its note was swept, or never written).
            unclaimed = bool(not consumed and envelope is None and not drift
                             and (typed_on or _has_telegram_marker(prompt_text))
                             and install_has_members())
            if (consumed or unclaimed) and envelope is None and not drift:
                # Telegram messages the session runs: the rights a turn it
                # wakes itself for later gets (a fresh turn's replace them,
                # a joining message's narrow them).
                if held:
                    record_own_prompt(session, consumed, joining=turn_open, turn=merged,
                                      unclaimed=unclaimed)
                elif install_has_members():
                    # Not under the lock: taken away only, never written.
                    clear_own_rights(session)
            if not held or drift:
                pass  # stays marked
            elif not turn_open:
                # A fresh turn: its snapshot carries its own marks; a
                # previous job's continuation flag no longer applies.
                clear_verify_origin(session)
            elif not consumed and envelope is None:
                # Something no Telegram message accounts for joined the
                # running turn (typed in the terminal, a channel push,
                # another session's text in a form not recognised): the
                # turn keeps its rules (8.49), but its origin is checked
                # before every later tool call ("peer message authority").
                pass  # stays marked
            elif not was_flagged:
                # A join accounted for (a Telegram message, a message from
                # another session, with its own marks): as it was before.
                clear_verify_origin(session)
    finally:
        # After the snapshot: this prompt's own pick-up must see the turn
        # as it was before it. Marked even when the pick-up failed (the
        # caller then writes the floor).
        mark_turn_open(session)
    if report is not None:
        report.update({
            "fresh": not turn_open,
            "origin": merged.get("turn_origin"),
            "authors": [note_driver_id(n) for n in picked_up],
        })
        if envelope is not None and turn_open:
            # A message from another session joined the running turn.
            report["peer_join"] = True
        if merged.get("beside") is True or typed_on:
            # Text that was in the input box before: the daemon's log says so.
            report["beside"] = True
    return picked_up, expired


def _turn_mark(session: str) -> dict:
    """``{"turn_mark": ...}``: the running turn's mark (the turn-open file),
    so the daemon halts a turn once, and never the next one for a refusal
    of this one (roadmap 8.158); ``{}`` when it cannot be told. Never
    raises but MemoryError."""
    try:
        from aipager.policy_snapshot import turn_open_mark
        mark = turn_open_mark(session) if session else None
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"turn mark error: {e}")
        return {}
    return {"turn_mark": mark} if mark else {}


def _note_turn_running(session: str, data: dict) -> None:
    """A tool call of the session's main thread (no ``agent_id``): a turn
    is running, whether or not a UserPromptSubmit started it. Claude Code
    runs a turn with none when a Stop hook blocks the stop (a /goal not
    met yet continues the turn), after the Stop that cleared the turn-open
    file. A message joining that turn (absorbed at its next tool round,
    which this call precedes) must be picked up as a join, strictest of
    the turn and the message, never as a fresh turn of its own (roadmap
    8.77, "peer message authority"). Marked here, at the PreToolUse only:
    a PostToolUse can arrive after the turn's Stop (late, after an
    interrupt), and a turn wrongly left open would make the next fresh
    turn a join. One stat when the file is there. Never raises."""
    if not session or data.get("agent_id"):
        return
    try:
        from aipager.policy_snapshot import mark_turn_open, turn_is_open
        if not turn_is_open(session):
            mark_turn_open(session)
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"turn-open mark error: {e}")


#: SessionStart sources that begin a new conversation in the process. Not
#: ``compact``: an auto-compact can run in the middle of a turn, and
#: clearing the turn state there would let a message joining the rest of
#: that turn widen it (roadmap 8.77).
_NEW_CONVERSATION_SOURCES = ("startup", "resume", "clear")


def _end_turn(session: str, data: dict) -> None:
    """Clear the session's turn-open file at a turn end (roadmap 8.77).

    - Stop / StopFailure: the turn is over, unless the transcript shows a
      message Claude Code still holds in its queue. That message becomes
      the next turn at once, with no UserPromptSubmit (measured
      2026-09-05), and it already joined the turn's snapshot when it was
      queued, so the turn is still open as far as the snapshot goes.
      Missing that evidence is the old behaviour (a fresh turn at the next
      prompt); the daemon's hold covers a different sender there.
    - SessionStart for a new conversation (not a compact).

    Never raises: a missed clear only makes the next fresh turn stricter.
    """
    if not session:
        return
    try:
        from aipager.policy_snapshot import (
            clear_turn_open, has_waiting_records, turn_is_open,
        )

        if (data.get("hook_event_name") == "SessionStart"
                and data.get("source") in _NEW_CONVERSATION_SOURCES):
            from aipager.idle_notice import clear_mark
            clear_mark(session)
        if not turn_is_open(session):
            # Nothing to clear: skip the transcript read, unless a message
            # read while it waited in the queue may need settling (a turn
            # that ran with no mark, e.g. one Claude Code began itself).
            path = data.get("transcript_path")
            if (data.get("hook_event_name") != "SessionStart"
                    and isinstance(path, str) and path
                    and has_waiting_records(session)):
                from aipager.policy_snapshot import settle_taken_waiting
                from aipager.transcript import read_still_queued
                settle_taken_waiting(session, read_still_queued(path))
            return
        if data.get("hook_event_name") == "SessionStart":
            if data.get("source") not in _NEW_CONVERSATION_SOURCES:
                return
        else:
            path = data.get("transcript_path")
            if isinstance(path, str) and path:
                from aipager.transcript import read_still_queued
                still = read_still_queued(path)
                # A message that narrowed the turn while it waited and has
                # been taken in since: its receipt is claimed now.
                from aipager.policy_snapshot import settle_taken_waiting
                settle_taken_waiting(session, still)
                if any(isinstance(c, str) and "<cross-session-message" in c
                       for c in still):
                    # A message from another session runs as the next turn
                    # with no UserPromptSubmit ("peer message authority"):
                    # its origin is checked at that turn's tool calls.
                    from aipager.policy_snapshot import mark_verify_origin
                    mark_verify_origin(session)
                if still:
                    return
        clear_turn_open(session)
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"turn-open clear error (kept): {e}")


def _answer_model_switch(session: str, data: dict) -> None:
    """PreModelSwitch (roadmap 8.35): allow — skipping Claude Code's
    "Switch model?" cache confirmation — only a switch aipager itself
    typed into this session, to that exact model, moments ago. Anything
    else gets no output at all, so Claude Code does exactly what it does
    without aipager.

    Local file checks only (``model_switch_marker``): no socket, no wait,
    nothing forwarded to the daemon — a switch is not turn evidence, and
    this hook runs inside Claude Code's model-switch path. Never raises.
    """
    try:
        from aipager.dtach import model_switch_marker

        decision = model_switch_marker.decide(
            os.path.dirname(SOCKET_PATH) or "/tmp", session, data,
        )
        if decision is not None:
            print(json.dumps(decision))
    except MemoryError:
        raise
    except Exception as e:  # never wedge claude — no decision is the safe answer
        _debug(f"model switch marker error (no decision): {e}")


def _pass_typing_gate(session: str) -> None:
    """The end of a PreToolUse that lets its tool go on (roadmap 8.143).
    Claude Code draws the tool's permission dialog the moment its
    PreToolUse hooks return, and a prompt aipager is typing into the
    session would answer it: its Enter, or a lone digit, picks a "Yes"
    row. So this waits while aipager types (``typing_gate.pass_gate``,
    at most a few seconds) and leaves a stamp the daemon waits out
    otherwise. Never raises."""
    if not session:
        return
    try:
        from aipager.dtach import typing_gate

        result = typing_gate.pass_gate(os.path.dirname(SOCKET_PATH) or "/tmp", session)
        if result != "passed":
            _debug(f"typing gate: {result}")
    except MemoryError:
        raise
    except Exception as e:  # never wedge claude
        _debug(f"typing gate error (going on): {e}")


# What the hook knows of its event when an error escapes (problem reports,
# roadmap 8.112): the event and tool names only, set once they are known.
_ERROR_CONTEXT: dict = {"event": None, "tool": None}


def _report_error(error: BaseException, *, denied: bool) -> None:
    """Tell the daemon about an error this hook hit: its shape only
    (``aipager.report.relay``), never the payload or the error's text.
    Called on an error path only, after any answer was printed. Best
    effort: a non-blocking send to the control socket; never raises.

    Every caller also wraps the call in ``try/except BaseException``: under
    the address-space cap even entering this function can raise
    MemoryError, and an escape after a printed deny would exit 1, which
    Claude Code reads as a non-blocking error: the tool would run."""
    try:
        from aipager.report import relay
        payload = relay.error_datagram(error, where="hook", event=_ERROR_CONTEXT["event"],
                                       tool=_ERROR_CONTEXT["tool"], denied=denied)
        if payload is None:
            return
        from aipager._test_guard import check_send
        check_send(SOCKET_PATH)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            sock.sendto(payload, SOCKET_PATH)
        finally:
            sock.close()
    except BaseException:  # never wedge claude, never change an answer;
        # allocate nothing here (the error may be the cap itself)
        if _DEBUG:
            try:
                _debug("problem report not sent")
            except BaseException:
                pass


def _cap_payload(session: str, bg_job: str = "", tool: str = "") -> bytes:
    """The cap-hit datagram's bytes: a linked worker's carries its job."""
    payload = {"type": "hook_memory_cap_hit", "session": session,
               "hook": "aipager-hook"}
    if tool:
        payload["tool"] = tool
    if bg_job:
        payload["bg_job"] = bg_job
    return json.dumps(payload).encode()


def _prepare_cap_notifier(session: str, bg_job: str = "") -> tuple[socket.socket | None, bytes]:
    """Pre-open the daemon socket + pre-serialize the cap-hit payload.

    MUST be called BEFORE ``resource.setrlimit`` so the allocations here
    (socket object + JSON bytes) can't themselves trigger the cap. Any
    failure — including a MemoryError from an already-tight parent
    address space — returns ``(None, b"")`` so the cap-hit path silently
    gives up on notifying rather than crash the hook.
    """
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        return sock, _cap_payload(session, bg_job)
    except (OSError, MemoryError):
        return None, b""


def _resolve_worker(inherited: str) -> dict | None:
    """Who this hook counts for when it is not simply the session's own
    claude (None): a claude started inside the session, ``"nested"``
    (:mod:`aipager.dtach.nested`), or a background worker
    (``CLAUDE_JOB_DIR`` set), ``{"role": "linked"|"foreign", "job",
    "session"}`` (:mod:`aipager.dtach.bg_jobs`). A worker that cannot be
    judged is foreign: it never counts for the tag it merely inherited."""
    try:
        from aipager.dtach import nested
        inside = nested.find(inherited)
    except Exception:
        inside = None
    if inside is not None:
        return inside
    if not os.environ.get("CLAUDE_JOB_DIR", "").strip():
        return None
    try:
        from aipager.dtach import bg_jobs
        return bg_jobs.resolve_from_env(inherited)
    except Exception:
        return {"role": "foreign", "job": "", "session": inherited}


def _foreign(worker: dict | None) -> bool:
    return worker is not None and worker.get("role") != "linked"


#: ``CLAUDE_PID`` as the hook forwards it (``claude_pid``): digits only.
_CLAUDE_PID = re.compile(r"[0-9]{1,10}")


#: Shown by Claude Code when aipager ends a halted turn at its Stop.
HALTED_STOP_REASON = ("aipager: this turn was halted by the safety policy; "
                      "it ends here until a new message")


def _settle_turn(data: dict, udp) -> None:
    """At a turn's Stop / StopFailure, before the turn-open mark goes:

    - A message from another session started the turn and its sender was
      never checked (the turn ran no tool): check it now, while its receipt
      is fresh, so no later turn inherits a half-done check, and tell the
      daemon who sent it.
    - The turn was halted by the safety policy: answer
      ``{"continue": false}``, so no Stop hook (a /goal not met yet) sends
      it back to be refused again (2026-12-03: 39 rounds). The goal stays
      set. A Stop only.

    Never raises; prints nothing on any error."""
    session = data.get("session", "") or ""
    if not session or data.get("agent_id"):
        return
    try:
        from aipager.dtach import enforce
        resolved = enforce.settle_pending_peer(data)
        if resolved:
            udp({"hook_event_name": "peer_resolved", "session": session, **resolved})
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"peer check at the turn end failed: {e}")
    _note_turn_end(session, data)
    if data.get("hook_event_name") != "Stop":
        return
    try:
        from aipager.dtach import enforce
        halted = enforce.turn_halted(data)
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"halt check at the turn end failed: {e}")
        return
    if halted:
        print(json.dumps({"continue": False, "stopReason": HALTED_STOP_REASON}))


#: How long the hook holds a turn that is to be stopped for the daemon's
#: Escapes (which end it as a refused call's does), before it ends the turn
#: by its own answer. Escapes that came after that would reach Claude
#: Code's idle prompt.
GUESS_HOLD_SECONDS = 5.0
_GUESS_TOOLS = ("Edit", "NotebookEdit")
#: Claude Code's answer to a file tool a ``permissions.deny`` rule stops.
_DENIED_BY_RULE = " ".join(("denied", "by", "your", "permission", "settings"))


def _hold_for_the_stop() -> None:
    """Wait for the daemon's Escapes (a seam for the tests)."""
    time.sleep(GUESS_HOLD_SECONDS)


def _tell_claude(note: str) -> None:
    """Add *note* to what Claude reads next (measured with 2.1.358: it
    reaches the model in the same turn)."""
    if note:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PostToolBatch", "additionalContext": note}}))


#: What is said when no check could be made at all.
_NOT_RUN = "aipager safety policy: the safety check could not run"


def _guess_check_failed(data: dict, guesses: list) -> dict | None:
    """What stops the turn when the check of its *guesses* broke: as when a
    call's check breaks, everything but the owner's own rights."""
    if not guesses:
        return None
    tool = str(guesses[0].get("tool_name"))
    marker, _, said = _NOT_RUN.partition(": ")
    try:
        from aipager.dtach import enforce
        block = enforce.fail_closed({**data, "tool_name": tool, "tool_input": {}})
        if block is None:
            return None
        marker, said = enforce._BLOCK_MARKER, block["reason"]
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"enforcement unavailable (stopping): {e}")
    return {"tool": tool, "reason": said, "said": f"{marker}: {said}"}


def _check_guesses(session: str, data: dict, udp) -> None:
    """``PostToolBatch``: an Edit Claude Code answered itself, before any
    hook ran ("not found", "found 7 matches", "does not exist"), about a
    file this turn may not read. The answer is out and cannot be taken
    back, so it counts as the refused Read it replaces
    (``enforce.guessed_at``): the turn is stopped, and the chat told.
    When Claude Code refused an edit for one of aipager's own deny rules and
    the turn goes on, Claude is told why (``enforce.closed_to_edits``):
    Claude Code's own words give no reason.
    An error of the check itself stops the turn as an error of a call's
    check refuses the call (``enforce.fail_closed``: not the owner's). A
    payload of an unknown shape is told to the daemon's log.
    Never raises but MemoryError."""
    calls = data.get("tool_calls")
    if not session:
        return
    if not isinstance(calls, list) or any(
            not isinstance(c, dict) or c.get("tool_name") in _GUESS_TOOLS
            and not isinstance(c.get("tool_response"), str) for c in calls):
        try:
            udp({"hook_event_name": "batch_unreadable", "session": session})
        except Exception as e:
            _debug(f"batch_unreadable notify failed: {e}")
        calls = calls if isinstance(calls, list) else []
    failed = [c for c in calls if isinstance(c, dict) and isinstance(c.get("tool_response"), str)
              and c["tool_response"].lstrip().startswith("<tool_use_error>")]
    guesses = [c for c in failed if c.get("tool_name") in _GUESS_TOOLS]
    denied = [c for c in failed if c.get("tool_name") in (*_GUESS_TOOLS, "Write")
              and _DENIED_BY_RULE in c["tool_response"]]
    if not guesses and not denied:
        return
    try:
        from aipager.dtach import enforce
        found = enforce.guessed_at(data, guesses)
        note = enforce.closed_to_edits(data, denied)
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"guess check failed (stopping unless owner): {e}")
        found, note = _guess_check_failed(data, guesses), ""
    if found is None:
        _tell_claude(note)
        return
    sent = False
    try:
        sent = udp({"hook_event_name": "safety_blocked", "session": session,
                    "tool": found["tool"], "reason": found["reason"],
                    **_turn_mark(session)})
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"guess notify failed: {e}")
    if sent:
        _hold_for_the_stop()
    print(json.dumps({"continue": False, "stopReason": found["said"]}))


def _own_agent_message(prompt: str) -> bool:
    """*prompt* is a message one of the session's background agents sent
    its main thread (``<agent-message from="<agent id>">``): a turn the
    session runs for its own job, like a task notification. Never
    raises."""
    try:
        from aipager.policy_snapshot import agent_message_sender
        return agent_message_sender(prompt) is not None
    except Exception:
        return False


def _cross_session_notice(prompt: str) -> bool:
    """*prompt* opens as one of Claude Code's notices about another session
    (:mod:`aipager.idle_notice`). Never raises."""
    try:
        from aipager.idle_notice import is_notice
        return is_notice(prompt)
    except Exception:
        return False


def _note_prompt(session: str, transcript_path) -> None:
    """A prompt came, before anything reads or writes the turn's state:
    recorded for a session that watches this one, and maybe the end of a
    notice's own turn (:mod:`aipager.idle_notice`). Never raises."""
    try:
        from aipager.idle_notice import next_prompt, note_prompt
        from aipager.policy_snapshot import turn_is_open

        def over(mark):
            from aipager.dtach import enforce
            return enforce._notice_over(transcript_path, mark)
        running = turn_is_open(session)
        next_prompt(session, over, running=running)
        note_prompt(session, running=running)
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"turn record error: {e}")


def _note_turn_end(session: str, data: dict) -> None:
    """The turn that ends now ran with these rights: the same record. After
    a pending sender check was settled, before the turn-open mark goes.
    Never raises."""
    try:
        from aipager.dtach import enforce
        from aipager.idle_notice import note_stop, note_turn_end
        from aipager.policy_snapshot import read_snapshot
        snap = read_snapshot(session)
        snap = snap if isinstance(snap, dict) else {}
        note_turn_end(session, enforce.turn_rules(data), snap.get("earlier_turns"),
                      _driver_ids(snap))
        note_stop(session, failed=data.get("hook_event_name") == "StopFailure")
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"turn record error: {e}")


def _driver_ids(snap: dict) -> list[int]:
    """Who the rules of *snap* come from (Telegram user ids), for a live
    reload that narrows what they may do."""
    return [d.get("user_id") for d in snap.get("drivers") or ()
            if isinstance(d, dict) and isinstance(d.get("user_id"), int)][:8]


def _start_self_woken_turn(session: str, transcript_path, prompt: str) -> bool:
    """A ``<task-notification>`` prompt with no job of *session* running
    (no turn-open mark, the last turn end settled): write the self-woken
    turn's snapshot (:func:`aipager.policy_snapshot.self_woken_snapshot`)
    and return True. With a job running: False, the job's snapshot held to
    what the wake-up reports
    (:func:`aipager.policy_snapshot.hold_wake_in_job`). Without the lock: the floor, as a failed
    pick-up writes. An error propagates to the caller (which has already
    marked the turn for an origin check)."""
    from aipager.policy_snapshot import (
        floor_snapshot,
        hold_wake_in_job,
        read_snapshot,
        self_woken_snapshot,
        snapshot_lock,
        turn_ended_lately,
        turn_is_open,
        write_merged_snapshot,
    )
    if turn_is_open(session) or turn_ended_lately(session):
        # The job's snapshot stays, held for this wake-up's turn to the
        # launch rights of what it reports, worked out from the job's own
        # rules (a stricter report never narrows the next one). A notice
        # about another session reports none: ``enforce`` narrows its turn.
        if not _cross_session_notice(prompt):
            hold_wake_in_job(session, prompt, transcript_path)
        return False
    # Claude Code writes this prompt's row after this hook and before the
    # turn's first tool call (measured, 2.1.336): the turn starts here.
    # ``enforce`` holds it to the peer floor unless its own bytes hold a row
    # with exactly this text (``wake_sha``), so an earlier wake-up of the
    # same text never anchors it.
    try:
        start = os.stat(transcript_path).st_size
    except (OSError, TypeError, ValueError):
        start = None
    with snapshot_lock(session, timeout=PICKUP_LOCK_SECONDS) as held:
        if held:
            snap = self_woken_snapshot(session, read_snapshot(session), start,
                                       prompt, transcript_path)
        else:
            snap = floor_snapshot()
            snap["turn_origin"] = "self"
            snap["verify_origin"] = True
            if start is not None:
                snap["turn_start_size"] = start
        write_merged_snapshot(session, snap)
    return True


def _mark_verify_origin(session: str) -> None:
    """Mark *session*'s running job for an origin check (a continuation):
    a flag file beside the snapshot. The job's rules are not changed here
    (:func:`_start_self_woken_turn` holds the wake-up's turn to what it
    reports)."""
    from aipager.policy_snapshot import mark_verify_origin
    mark_verify_origin(session)


def _driver_for_receipt(snap: dict, origin: str, rules: dict) -> dict:
    """Who drove the sending turn, for the receiver's display and its
    Claude: never read for a decision."""
    drivers = snap.get("drivers") if isinstance(snap.get("drivers"), list) else []
    labels = [d.get("label") for d in drivers
              if isinstance(d, dict) and isinstance(d.get("label"), str) and d.get("label")]
    if origin == "terminal":
        return {"class": "terminal", "labels": []}
    peer = snap.get("peer")
    if snap.get("turn_origin") == "peer" and isinstance(peer, dict):
        return {"class": "peer", "labels": [],
                "via": peer.get("sender_session")}
    if rules.get("bypass_safety") is True:
        cls = "owner"
    elif rules.get("confine_writes") is False:
        cls = "admin"
    else:
        cls = "member"
    return {"class": cls, "labels": labels[:4]}


def _write_send_receipt(data: dict, rules: dict, info: dict) -> None:
    """The sender's half of "peer message authority": record that this
    Claude process may send this exact message with the rights this call
    was allowed under."""
    from aipager import peer_auth
    from aipager.policy_snapshot import session_chat
    session = data.get("session", "") or ""
    message = (data.get("tool_input") or {}).get("message")
    if not session or not isinstance(message, str):
        return
    chain = peer_auth.sender_chain(session)
    if not chain:
        _debug("send receipt: sender process chain not found")
        return
    snap = info.get("snapshot") if isinstance(info.get("snapshot"), dict) else {}
    origin = info.get("origin") or "telegram"
    if rules.get("bypass_safety") is True and origin == "terminal":
        turn_origin = "terminal"
    else:
        turn_origin = "peer" if snap.get("turn_origin") == "peer" else origin
    peer = snap.get("peer") if isinstance(snap.get("peer"), dict) else {}
    peer_auth.write_receipt(
        sender_session=session, chain=chain, message=message,
        rules=peer_auth.rules_of(rules), turn_origin=turn_origin,
        driver=_driver_for_receipt(snap, turn_origin, rules),
        via=peer.get("sender_session") if turn_origin == "peer" else None,
        sender_chat=session_chat(session),
        to=(data.get("tool_input") or {}).get("to") or "",
        tool_use_id=data.get("tool_use_id"),
        authors=[d.get("user_id") for d in snap.get("drivers") or ()
                 if isinstance(d, dict)])


def _bind_send_receipt(data: dict) -> None:
    """The send went out: tie its receipt to the message id Claude Code
    gave it (``msg_id``, 2.1.355), which the receiving session's record
    carries too. The same text sent to several sessions leaves one receipt
    for each, and the first receiver must not use up the others'."""
    from aipager import peer_auth
    message = (data.get("tool_input") or {}).get("message")
    response = data.get("tool_response")
    if isinstance(message, str) and isinstance(response, dict):
        peer_auth.bind_receipt(peer_auth.body_sha256(message),
                               tool_use_id=data.get("tool_use_id"),
                               msg_id=response.get("msg_id"))


def _drop_send_receipt(data: dict) -> None:
    """The send failed: its receipt must not be left for a later
    message with the same text."""
    from aipager import peer_auth
    session = data.get("session", "") or ""
    message = (data.get("tool_input") or {}).get("message")
    if not session or not isinstance(message, str):
        return
    chain = peer_auth.sender_chain(session)
    if chain:
        peer_auth.drop_receipts(peer_auth.body_sha256(message), chain,
                                data.get("tool_use_id"))


#: Tools whose call starts work that reports back later with a
#: ``<task-notification>`` naming the call (``<tool-use-id>``).
#: SendMessage starts a finished agent again: its next report names that
#: call, not the one that launched it.
_BACKGROUND_TOOLS = frozenset({"Agent", "Task", "Monitor", "SendMessage"})


def _launches_background_task(data: dict) -> bool:
    """A call that starts (or can become) background work: a tool that runs
    in the background by itself, any Bash call, or any call with
    ``run_in_background``. An agent's calls too, but for SendMessage:
    Claude Code takes the end of an agent's shell into the session's
    running turn (:func:`_pin_task`)."""
    if data.get("agent_id") and data.get("tool_name") == "SendMessage":
        return False
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    # Every Bash call: one already running can be moved to the background
    # (ctrl+b) and then reports with a task notification of its own.
    return (data.get("tool_name") in _BACKGROUND_TOOLS
            or data.get("tool_name") == "Bash"
            or tool_input.get("run_in_background") is True)


def _pin_task(data: dict, rules: dict, info: dict) -> bool | None:
    """Pin the rights this call was allowed under to the background task it
    starts, keyed by its tool_use_id (its notification names it), for a
    turn that notification starts after the job ended
    (:func:`aipager.policy_snapshot.self_woken_snapshot`) or that takes it
    in (:func:`aipager.policy_snapshot.narrow_for_continuation`). An Agent
    call's pin is the agent's launch: the agent's own calls are held to it
    (:func:`aipager.policy_snapshot.agent_rights`).

    A call of a background agent is held to the agent's own launch as well
    (its settled pin, else the launch link), whose authors a live reload may
    narrow later. When that launch is not known (a lost record), a command
    is not pinned: its task counts as one nobody vouches for, as it did when
    no agent's task was pinned (one such shell, of the owner's own agent,
    held the owner's running turn to the floor, 2026-12-26). An agent the
    agent launches gets the agent's own rights, never more, whoever's turn
    runs now (batch s2a).

    True when written, False when the write failed, None when nothing is
    to be pinned."""
    from aipager import peer_auth
    from aipager.policy_snapshot import (
        AGENT_TOOLS, _strictest_rules, launch_pin_for_agent, launch_pin_key, task_pin_key,
        write_pin,
    )
    key = (launch_pin_key if data.get("tool_name") in AGENT_TOOLS
           else task_pin_key)(data.get("tool_use_id"))
    session = data.get("session", "") or ""
    if key is None or not session:
        return None
    snap = info.get("snapshot") if isinstance(info.get("snapshot"), dict) else {}
    pin = {"rules": peer_auth.rules_of(rules), "at": time.time(),
           "authors": _driver_ids(snap)}
    if data.get("tool_name") in AGENT_TOOLS:
        pin["tool"] = data["tool_name"]
    if data.get("agent_id"):
        own = info.get("agent_pin")
        if isinstance(own, dict) and isinstance(own.get("launch"), str):
            launch = own
        else:
            launch = launch_pin_for_agent(session, data["agent_id"])
        launched = launch.get("rules") if isinstance(launch, dict) else None
        authors = launch.get("authors") if isinstance(launch, dict) else None
        if data.get("tool_name") in AGENT_TOOLS:
            # The agent's own rights: its settled pin, else what its calls
            # are held to (a stand-in, or the strictest when none is known).
            if not peer_auth.well_formed_rules(launched):
                # (What its calls are held to; the call's own rights, which
                # already hold the strictest when nothing is known, else.)
                launched = own.get("rules") if isinstance(own, dict) else None
                authors = own.get("authors") if isinstance(own, dict) else None
            if peer_auth.well_formed_rules(launched):
                pin["rules"] = peer_auth.rules_of(launched)
            pin["authors"] = list(dict.fromkeys(
                [*(a for a in authors or () if isinstance(a, int)), *pin["authors"]]))[:16]
            return write_pin(session, key, pin)
        if not peer_auth.well_formed_rules(launched) or not isinstance(authors, list):
            return None
        pin["rules"] = peer_auth.rules_of(_strictest_rules([pin["rules"], launched]))
        # The launcher's first: a live reload must find them.
        pin["authors"] = list(dict.fromkeys([*authors, *pin["authors"]]))[:16]
    if data.get("tool_name") == "SendMessage":
        pin["tool"] = "SendMessage"  # the agent's own launch counts too
        from aipager.idle_notice import record_request
        record_request(session, data, pin["rules"], pin["authors"])
    return write_pin(session, key, pin)


def _message_keys(data: dict) -> list[str] | None:
    """The pin names a SendMessage call records its rights under, one set
    for each agent of this session it goes to (:func:`_record_launch`):
    ``[]`` for none (another session, the main thread), None for an agent
    named that aipager does not know."""
    from aipager.policy_snapshot import (
        _pin_name, agent_message_keys, agent_name_calls, known_agent, message_key,
        running_agents,
    )
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    to, kind = tool_input.get("to"), tool_input.get("recipient_kind")
    session = data.get("session", "") or ""
    if not isinstance(to, str) or to.startswith("uds:") or to == "main" or kind not in (
            None, "agent", "name"):
        return []
    keys: list[str] = []
    if to == "*":
        agents = running_agents(session)
    elif kind in ("name", None):
        # By name (or, with no kind said, by whatever it may be): every
        # agent so named, and the agent with that id.
        calls = agent_name_calls(session, to) or []
        keys = [k for k in (message_key(c) for c in calls) if k]
        path = data.get("transcript_path")
        agents = ([to] if kind is None and _pin_name(to) is not None
                  and known_agent(session, to, path) else [])
        if not keys and not agents:
            return None  # an agent aipager cannot find: it cannot hold it
    else:
        agents = [to]
    for agent in agents:
        keys += [k for k in agent_message_keys(session, agent, data.get("transcript_path"))
                 if k not in keys]
    return keys


def _record_schedule(data: dict, rules: dict, info: dict) -> bool:
    """Before an allowed call that schedules a prompt goes on: keep the
    rights it was allowed under. The prompt fires later as a turn of its
    own, with these and never more. False when they could not be kept: an
    older, wider record under the same text could answer for it then."""
    if not _schedules_a_prompt(data.get("tool_name")):
        return True
    from aipager import peer_auth
    from aipager.policy_snapshot import _trigger_name, write_trigger
    tool_input = data.get("tool_input")
    prompt = tool_input.get("prompt") if isinstance(tool_input, dict) else None
    session = data.get("session", "") or ""
    if _trigger_name(prompt) is None or not session:
        return True  # no text (a /loop that ends): nothing will fire
    snap = info.get("snapshot") if isinstance(info.get("snapshot"), dict) else {}
    drivers = [d for d in snap.get("drivers") or () if isinstance(d, dict)]
    # Typed in the terminal: the operator's, nobody else's. Otherwise the
    # turn says whose it is, or it is not known.
    known = (info.get("origin") == "terminal"
             or ("drivers" in snap and all(isinstance(d.get("user_id"), int) for d in drivers)))
    return write_trigger(session, prompt, peer_auth.rules_of(rules),
                         authors=[d.get("user_id") for d in drivers],
                         chats=[(d.get("user_id"), d.get("chat")) for d in drivers],
                         unknown=not known)


def _record_launch(data: dict, rules: dict, info: dict) -> str | None:
    """Before an allowed call goes on: keep the rights a background task it
    starts reports back with (:func:`_pin_task`), an agent's launch, and a
    message it sends into one of the session's agents (which holds that
    agent's calls to them from then on). The reason to refuse the call when
    one of those could not be kept, in an install with members only (an
    owner alone notices nothing): an agent that would run on guessed rights
    is not started; a background command of a turn without the owner's
    rights does not run; such a message is not sent."""
    from aipager import peer_auth
    from aipager.peer_auth import (
        AGENT_NOT_SAVED_REASON, MESSAGE_NOT_SAVED_REASON, TASK_NOT_SAVED_REASON,
    )
    from aipager.policy_snapshot import (
        AGENT_TOOLS, install_has_members, note_agent_message, note_agent_name, note_spawn,
    )
    tool = data.get("tool_name")
    session = data.get("session", "") or ""
    owners = rules.get("bypass_safety") is True and rules.get("root") is None
    failed = None
    if _launches_background_task(data):
        try:
            pinned = _pin_task(data, rules, info)
        except MemoryError:
            raise
        except Exception as e:
            _debug(f"background task pin failed: {e}")
            pinned = False
        if pinned is False:
            failed = (AGENT_NOT_SAVED_REASON if tool in AGENT_TOOLS
                      else None if owners
                      else MESSAGE_NOT_SAVED_REASON if tool == "SendMessage"
                      else TASK_NOT_SAVED_REASON)
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    try:
        if tool in AGENT_TOOLS and failed is None:
            if not note_agent_name(session, tool_input.get("name"), data.get("tool_use_id")):
                failed = AGENT_NOT_SAVED_REASON
            if data.get("agent_id") and not note_spawn(session, data.get("tool_use_id"),
                                                        data.get("agent_id")):
                failed = AGENT_NOT_SAVED_REASON
        elif tool == "SendMessage" and not owners:
            keys = _message_keys(data)
            snap = info.get("snapshot") if isinstance(info.get("snapshot"), dict) else {}
            own = info.get("agent_pin") if isinstance(info.get("agent_pin"), dict) else {}
            authors = [*(own.get("authors") or ()), *_driver_ids(snap)]
            if keys is None or (keys and not note_agent_message(
                    session, keys, peer_auth.rules_of(rules), authors,
                    data.get("tool_use_id"))):
                failed = MESSAGE_NOT_SAVED_REASON
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"agent record failed: {e}")
        failed = AGENT_NOT_SAVED_REASON if tool in AGENT_TOOLS else (
            MESSAGE_NOT_SAVED_REASON if tool == "SendMessage" else failed)
    if failed is None:
        return None
    try:
        return failed if install_has_members() else None
    except Exception:
        return failed


def _started_task_id(data: dict):
    """The background task id a PostToolUse reports: a ``Monitor`` call's
    ``tool_response.taskId``, or a ``Bash`` call's
    ``tool_response.backgroundTaskId`` (``run_in_background``, ctrl+b, its
    timeout); None when it names none. Unchecked: :func:`link_agent_launch`
    takes only a usable id."""
    field = {"Monitor": "taskId", "Bash": "backgroundTaskId"}.get(data.get("tool_name"))
    response = data.get("tool_response")
    return response.get(field) if field and isinstance(response, dict) else None


def _link_agent_launch(data: dict) -> None:
    """The main loop's Agent call launched an agent, or its Monitor call
    started, or its Bash call went to the background: link the agent (or
    the task) to the call (its tool_use_id), whose launch rights
    :func:`_pin_task` pinned at PreToolUse. A resumed agent's later reports
    and every event of a Monitor name only the agent or the task; the link
    leads them to those rights
    (:func:`aipager.policy_snapshot.self_woken_snapshot`). A link also keeps
    those rights for the session's life, past the pins' 24 h, for a task
    that reports days later.

    Of an agent's own calls only a Monitor is linked, when its call was
    pinned: its events name nothing else."""
    from aipager import agent_tree
    from aipager.policy_snapshot import link_agent_launch, read_pin, task_pin_key
    session = data.get("session", "") or ""
    if not session:
        return
    if data.get("agent_id") and (
            data.get("tool_name") != "Monitor"
            or not read_pin(session, task_pin_key(data.get("tool_use_id")))):
        return
    if data.get("tool_name") in ("Monitor", "Bash"):
        # A Monitor's events (``<task-id>`` only, 2.1.345) and a shell's
        # end may wake the session after this job ended.
        link_agent_launch(session, _started_task_id(data), data.get("tool_use_id"),
                          data.get("tool_name"))
        return
    if data.get("tool_name") not in ("Agent", "Task"):
        return
    agent_id = agent_tree.launched(data)
    tool_use_id = data.get("tool_use_id")
    if not agent_id or task_pin_key(tool_use_id) is None:
        return
    link_agent_launch(session, agent_id, tool_use_id)


def _pin_agent(data: dict) -> None:
    """A starting agent (or one a message starts again) gets a stand-in pin
    (``pending``), settled from its launch at its first tool call
    (:func:`aipager.policy_snapshot.agent_rights`): SubagentStart names
    neither the call nor the agent that launched it, and Claude Code writes
    its record of them only after this hook. The stand-in (for an older
    aipager after a rollback, and for an agent whose launch cannot be
    found) is the session's current turn's rights, held to those of every
    agent one of the agents launched just before. A stopping agent is
    unpinned."""
    from aipager.policy_snapshot import _strictest_rules, drop_pin, spawn_rules, write_pin
    session = data.get("session", "") or ""
    agent_id = data.get("agent_id")
    if not session or not agent_id:
        return
    if data.get("hook_event_name") == "SubagentStop":
        drop_pin(session, agent_id)
        return
    from aipager.dtach import enforce
    main_turn = {k: v for k, v in data.items() if k != "agent_id"}
    rules = enforce.turn_rules(main_turn)
    spawned = spawn_rules(session)
    if spawned:
        rules = _strictest_rules([rules, *spawned])
    write_pin(session, agent_id, {"rules": rules, "at": time.time(), "pending": True})


#: Variables that make OpenSSL load a library of their choosing the moment
#: ``hashlib`` is imported, before any check here runs (measured: a
#: project's ``env`` with ``OPENSSL_CONF`` ended the hook with success and
#: the call went on). This hook needs none of them; they are dropped from
#: its own environment only, not pinned: a project may need them.
_OPENSSL_PREFIXES = ("OPENSSL_", "SSL_", "SSLKEYLOGFILE", "RANDFILE")


def main():
    for name in [k for k in os.environ if k.startswith(_OPENSSL_PREFIXES)]:
        del os.environ[name]
    # Read the session env var first — the cap-hit notifier needs it in
    # its pre-serialized payload.
    session = os.environ.get("CLAUDE_DTACH_SESSION", "")
    # A Claude Code background worker counts by its job, never by the tag
    # it inherited: a linked one is the session parked on the job, a
    # foreign one sends and writes nothing (its PreToolUse is still
    # checked, read-only). Before the cap: its reads are bounded (a link
    # file, at most 64 small registry files).
    worker = _resolve_worker(session)
    if worker is not None and worker.get("role") == "linked":
        session = worker["session"]
    foreign = _foreign(worker)

    # Pre-allocate everything the cap-hit notifier needs BEFORE the cap
    # is set. At MemoryError time no new allocations are possible, so we
    # must hold a live socket and pre-encoded bytes ready for a raw
    # sendto(). A foreign worker has nothing to tell and nothing to undo.
    if foreign:
        cap_sock, cap_payload = None, b""
    else:
        cap_sock, cap_payload = _prepare_cap_notifier(
            session, (worker or {}).get("job", ""))

    try:
        resource.setrlimit(
            resource.RLIMIT_AS, (_MEMORY_CAP_BYTES, _MEMORY_CAP_BYTES),
        )
    except (ValueError, OSError):
        pass  # some kernels/containers reject rlimit tightening; never wedge claude

    # Single-element list acts as a zero-allocation swap slot: ``_run``
    # can replace ``cap_slot[0]`` with an enriched payload (e.g. one
    # tagged with the current tool_name) once it knows more. The except
    # handler below reads ``cap_slot[0]`` without allocating, so it
    # picks up whatever the most recent successful swap left behind.
    # Slot 1 flips to True once ``_run`` knows this is a PreToolUse
    # event: a cap hit while deciding one must deny the tool, not let it
    # through unchecked.
    # Slot 2 flips to True for a UserPromptSubmit: a cap hit while its
    # snapshot is being rewritten must not leave the previous turn's rights
    # in place ("peer message authority", C1). The snapshot's path is
    # encoded now, while allocating is still possible; removing the file
    # leaves the floor (``enforce`` reads a missing snapshot as the floor).
    cap_slot = [cap_payload, False, False]
    snap_path = b"" if foreign else _encoded_snapshot_path(session)

    try:
        if worker is None:
            _run(session, cap_slot)
        else:
            _run(session, cap_slot, worker)
    except MemoryError:
        # Cap tripped mid-work. Fire the pre-baked datagram (best-effort,
        # never raises), then exit non-zero so Claude sees the failure —
        # 2 for a PreToolUse event, which Claude Code reads as "deny".
        if cap_slot[2] and snap_path:
            try:
                os.unlink(snap_path)
            except OSError:
                pass
        if cap_sock is not None:
            try:
                cap_sock.sendto(cap_slot[0], SOCKET_PATH)
            except OSError:
                pass
        sys.exit(2 if cap_slot[1] else 1)
    except Exception as e:
        # Roadmap 8.107: anything else escaping a PreToolUse (a payload
        # nested past the decoder's limit, a non-object, a crash before
        # the decision) used to exit 1, which Claude Code reads as a
        # NON-blocking error: the tool ran unchecked. Give enforce's own
        # fail-closed answer instead. Any other event keeps its old exit:
        # a non-zero one there never blocks Claude.
        # A foreign worker reports nothing (its denial still prints).
        if not cap_slot[1]:
            if not foreign:
                try:
                    _report_error(e, denied=False)
                except BaseException:
                    pass
            raise
        try:
            denied = _deny_unhandled_pre_tool_use(session, e)
        except BaseException:
            # Even the answer could not be written: exit 2, which Claude
            # Code reads as a deny for PreToolUse.
            try:
                if not foreign:
                    _report_error(e, denied=True)
            finally:
                sys.exit(2)
        if not foreign:
            try:
                _report_error(e, denied=denied)
            except BaseException:
                pass  # the answer is out and stands: exit 0


def _encoded_snapshot_path(session: str) -> bytes:
    """The session's policy snapshot path, encoded before the memory cap
    is set (see ``main``); empty when unknown."""
    if not session:
        return b""
    try:
        from aipager.policy_snapshot import snapshot_path
        return os.fsencode(str(snapshot_path(session)))
    except Exception:
        return b""


def _deny_unhandled_pre_tool_use(session: str, error: Exception) -> bool:
    """Answer a PreToolUse the hook could not handle as ``enforce`` answers
    a decision that failed: deny, unless the session's snapshot grants
    the owner's bypass (``enforce.fail_closed``). Called only for an
    error that escaped ``_run`` before any decision was printed (the
    decision branch catches its own errors). Returns whether it denied."""
    denied = True
    try:
        _debug(f"PreToolUse could not be handled (denying unless owner): {error!r}")
        from aipager.dtach import enforce
        # The session is the hook's own (the payload's "session" is set
        # from it), so the owner's bypass is found without the payload.
        block = enforce.fail_closed({"session": session, "tool_name": ""})
        denied = block is not None
        if denied:
            print(enforce.deny_decision_json(block["reason"]))
    except Exception:
        denied = True
        # The enforcer itself is unavailable: nothing can read the
        # snapshot either, so deny.
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason":
                _NOT_RUN,
        }}))
    sys.stdout.flush()
    return denied


def _not_started_by_aipager(session: str, data: dict) -> bool:
    """Whether a PreToolUse comes from a Claude Code session aipager did
    not start (no session name: a plain ``claude``, or a background worker
    of one) in a turn with no Telegram marker. aipager leaves such a call
    alone: no answer, so Claude Code decides as it would without aipager.

    aipager's rules hold Telegram turns (and what joins them) to someone's
    rights, and such a session gets no Telegram input: the daemon ignores
    its events. Checked anyway, a cron or /loop fire there got the floor
    (no rights are recorded for a session with no name) and every later
    fire was halted, unseen (2026-11-14). A prompt typed there was
    unrestricted already. A turn carrying the marker, which only aipager
    types, is still checked as before, so a session of aipager's own that
    somehow lost its name fails closed (``enforce.telegram_in_turn``)."""
    if session:
        return False
    from aipager.dtach import enforce
    return not enforce.telegram_in_turn(data.get("transcript_path"))


def _left_alone(session: str, data: dict) -> bool:
    """:func:`_not_started_by_aipager`, where any failure checks the call as
    before."""
    try:
        return _not_started_by_aipager(session, data)
    except MemoryError:
        raise
    except Exception as e:
        _debug(f"session-owner check failed (checking the call): {e}")
        return False


def _run_foreign(session: str, data: dict, cap_slot: list, worker: dict) -> None:
    """The event of a claude that is not the session's own (a foreign
    background worker, a claude started inside the session): no datagram,
    no file written, consumed or removed, no output, except a PreToolUse's
    deny or soft deny. That one is decided from the inherited session's
    rules, read-only (``enforce.decide(..., read_only=True)``: never looser
    than the writing path; for a nested one by the session's own running
    turn, ``enforce.decide_nested``), and printed exactly as for the
    session's own claude. An error
    escapes to ``main``, which denies it (``_deny_unhandled_pre_tool_use``)
    and reports nothing for a foreign worker."""
    if data.get("hook_event_name") != "PreToolUse":
        return
    if len(cap_slot) > 1:
        cap_slot[1] = True
    if _left_alone(session, data):
        return  # a worker of a session aipager did not start
    if session:
        data["session"] = session
    from aipager.dtach import enforce
    enforce.take_decide_extra()  # nothing stale from before
    if worker.get("role") == "nested":
        block = enforce.decide_nested(data, worker.get("transcript") or "")
    else:
        block = enforce.decide(data, read_only=True)
    enforce.take_decide_error()
    enforce.take_decide_extra()
    if block and block.get("soft"):
        print(enforce.soft_deny_json(block["reason"]))
        sys.stdout.flush()
    elif block:
        print(enforce.deny_decision_json(block["reason"]))
        sys.stdout.flush()


def _run(session: str, cap_slot: list, worker: dict | None = None) -> None:
    """Main hook body — separated so ``main()`` can wrap it in a single
    ``try/except MemoryError``. Any allocation inside here that pushes
    the process past the cap will trip that handler.

    ``worker`` is ``main``'s background-worker record (None for the
    session's own claude): a linked worker runs as *session* (already the
    linked one) and tags every datagram with ``bg_job``; a foreign one
    only answers a PreToolUse (:func:`_run_foreign`).

    ``cap_slot`` holds the pre-serialized cap-hit payload at index 0
    and, when ``main()`` passes it, a PreToolUse flag at index 1 (set
    below, read by main's MemoryError handler); we mutate ``cap_slot[0]`` in place to enrich it
    (e.g. with the current tool name) as we learn more. Best-effort:
    any failure to serialize the richer payload silently keeps the
    fallback bytes, so the notification path never crashes the hook.
    """
    # (A read that fails here, at hundreds of MB or on invalid UTF-8, is
    # still the old non-blocking exit: neither comes from Claude Code.)
    raw = sys.stdin.read()
    if not raw.strip():
        sys.exit(0)
    # A PreToolUse from here on denies on any failure (main()), the
    # decode itself included (roadmap 8.107).
    pre_tool_use = len(cap_slot) > 1 and bool(_PRE_TOOL_USE_RAW.search(raw))
    if pre_tool_use:
        cap_slot[1] = True
        _ERROR_CONTEXT["event"] = "PreToolUse"

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        if pre_tool_use:
            raise
        sys.exit(0)
    if not isinstance(data, dict):
        if pre_tool_use:
            raise TypeError("hook payload is not a JSON object")
        sys.exit(0)
    if len(cap_slot) > 1:
        # Decoded, the event's own name decides (an escaped one the raw
        # match missed, or a nested "PreToolUse" text the raw match took
        # for it): only a PreToolUse may ever answer with a deny.
        cap_slot[1] = data.get("hook_event_name") == "PreToolUse"
    if len(cap_slot) > 2:
        cap_slot[2] = data.get("hook_event_name") == "UserPromptSubmit"
    _ERROR_CONTEXT["event"] = data.get("hook_event_name")
    _ERROR_CONTEXT["tool"] = data.get("tool_name")

    if _foreign(worker):
        _run_foreign(session, data, cap_slot, worker)
        return
    bg_job = worker.get("job", "") if worker is not None else ""

    if data.get("hook_event_name") == "PreModelSwitch":
        _answer_model_switch(session, data)
        return

    # Enrich the cap-hit payload with the tool name now that we know it.
    # If the balloon fires later (typically inside the enforce path),
    # the notification will read "cap hit during Bash" instead of the
    # bare "cap hit". If serialization itself trips the cap or the
    # tool_name is pathological, we silently keep the fallback bytes.
    tool_name = data.get("tool_name", "")
    if tool_name:
        try:
            cap_slot[0] = _cap_payload(session, bg_job, tool_name)
        except (MemoryError, ValueError, TypeError):
            pass

    if session:
        data["session"] = session
    if _AIPAGER_VERSION:
        data["aipager_version"] = _AIPAGER_VERSION
    if worker is None:
        # The session's own claude: its pid, so the daemon can find it in
        # Claude's session registry (a worker's pid is not the session's).
        pid = os.environ.get("CLAUDE_PID", "").strip()
        if _CLAUDE_PID.fullmatch(pid):
            data["claude_pid"] = int(pid)

    # Piggyback statusLine token data on hook events. Skipped for
    # MessageDisplay: it runs synchronously inside Claude Code's display
    # path — a slow hook stalls Claude's own rendering — it fires several
    # times per assistant message, and the card reads token counts from the
    # tool events anyway.
    if session and data.get("hook_event_name") != "MessageDisplay":
        tokens = _read_statusline_tokens(session)
        if tokens:
            data["sl_tokens"] = tokens

    # Fire-and-forget datagram. Returns whether the sendto() itself
    # succeeded (a listener existed at SOCKET_PATH) — NOT delivery/
    # processing confirmation. Every pre-existing call site below ignores
    # this; the new PermissionRequest branch is the only caller that
    # reads it, to skip the reply wait outright when the daemon is
    # provably down rather than blocking for the full deadline. An event
    # too big for one datagram travels through a spill file, and then
    # this says whether its pointer datagram was sent (_forward).
    def _udp(payload: dict) -> bool:
        if bg_job:
            # Every datagram of a linked worker says which job it came
            # from: the daemon drops one whose job is not linked.
            payload["bg_job"] = bg_job
        return _forward(json.dumps(payload).encode())

    hook_event_name = data.get("hook_event_name")

    if hook_event_name == "PermissionRequest":
        # design.md "answer PermissionRequest hooks with a decision
        # instead of keystrokes": the reply-socket address/id must be
        # embedded in `data` BEFORE it is forwarded, so the daemon can
        # reply to THIS specific, still-parked invocation. Lazy import —
        # this is the only branch of this file that pays any cost beyond
        # the stdlib; every other event (including the plain _udp(data)
        # forward in the `else` below) never imports this module.
        sock = None
        reply_path = None
        request_id = None
        try:
            from aipager.dtach import hook_reply

            runtime_dir = os.path.dirname(SOCKET_PATH) or "/tmp"
            # A session aipager did not start: the daemon ignores its
            # events, so no answer can come; never wait for one.
            opened = hook_reply.open_reply_socket(runtime_dir) if session else None
            if opened is not None:
                sock, reply_path, request_id = opened
                data["aipager_reply_addr"] = reply_path
                data["aipager_request_id"] = request_id

            forward_ok = _udp(data)

            if opened is not None and forward_ok:
                decision = hook_reply.wait_for_decision(
                    sock, request_id, _permission_reply_deadline_seconds(),
                )
                if decision is not None:
                    print(json.dumps({
                        "hookSpecificOutput": {
                            "hookEventName": "PermissionRequest",
                            "decision": decision,
                        },
                    }))
                else:
                    # No (or no well-formed, on-time) verdict — best-
                    # effort tell the daemon this specific reply channel
                    # is abandoned, shrinking the window where a stale
                    # Telegram tap thinks it can still reach this hook.
                    # Diagnostic only: its own failure is swallowed.
                    try:
                        _udp({
                            "hook_event_name": "permission_reply_timeout",
                            "session": data.get("session", ""),
                            "aipager_request_id": request_id,
                        })
                    except Exception:
                        pass
        except MemoryError:
            raise  # let main() handle it uniformly
        except Exception as e:  # never wedge claude — fall through to the dialog
            _debug(f"permission reply error (falling through to dialog): {e}")
        finally:
            if sock is not None:
                try:
                    hook_reply.close_reply_socket(sock, reply_path)
                except Exception:
                    pass
    elif hook_event_name == "UserPromptSubmit":
        # design.md "turn anchor follows consumption" R6: the queue-handoff
        # pick-up match + its `queue_pickup` datagram must reach the daemon
        # BEFORE the forwarded UserPromptSubmit does, so the receiver's
        # IDLE→BUSY card for the new turn is built from the ALREADY-updated
        # `trigger_msg_id` — one send, not a send-then-correct. The UDS
        # datagram socket preserves order for one sender, so emission order
        # here is delivery order there. `prompt_text` is a function-scope
        # local (not block-scope) — the SECOND `elif hook_event_name ==
        # "UserPromptSubmit":` branch further down (style/reply-context
        # injection) reads this exact same variable; both branches only
        # ever run when hook_event_name == "UserPromptSubmit", so it is
        # always already bound by the time that branch reads it.
        prompt_text = data.get("prompt", "") or ""
        submit_session = data.get("session", "")
        own_agent_msg = _own_agent_message(prompt_text)
        notice = _cross_session_notice(prompt_text)
        _note_prompt(submit_session, data.get("transcript_path"))
        if (submit_session and not prompt_text.startswith(_TASK_NOTIFICATION_PREFIX)
                and not own_agent_msg and not notice):
            # Continuation turn: the SAME job waking itself up, not a new
            # human prompt (design.md "model Claude Code background-agent
            # jobs") — skip the queue-handoff match entirely so it never
            # consumes notes meant for a real prompt, exactly as the
            # style/reply-context branch below already skips for the same
            # reason.
            turn: dict = {}
            try:
                consumed, expired = _match_and_promote(
                    submit_session, prompt_text, report=turn,
                    transcript_path=data.get("transcript_path"))
                if turn:
                    # Who runs the turn this prompt started, for the
                    # daemon's hold of a different sender's message
                    # (roadmap 8.77, D-H). Rides the forwarded event
                    # below; identity only.
                    data["aipager_turn"] = turn
                if consumed or expired:
                    _udp({
                        "hook_event_name": "queue_pickup",
                        "session": submit_session,
                        "consumed": [_note_wire(n) for n in consumed],
                        "expired": [_note_wire(n) for n in expired],
                    })
            except MemoryError:
                raise
            except Exception as e:
                # Never leave a stale (possibly broader) snapshot in
                # place on an unexpected failure — fail closed to the
                # floor rather than fail open to whatever was written
                # for some earlier turn.
                _debug(f"queue pickup matching error (falling back to "
                       f"floor): {e}")
                try:
                    from aipager.policy_snapshot import (
                        clear_own_rights, install_has_members, snapshot_after_failure,
                        telegram_text_in, write_merged_snapshot,
                    )
                    if telegram_text_in(prompt_text) and install_has_members():
                        # A later wake-up gets the floor, not the turn
                        # before's rights.
                        clear_own_rights(submit_session)
                    # A running turn keeps its own stricter rules too
                    # (roadmap 8.77). Unknown whether one runs: assume so.
                    write_merged_snapshot(submit_session, snapshot_after_failure(
                        submit_session, prompt_text,
                        turn_open=turn.get("fresh") is not True))
                except Exception:
                    pass
        elif submit_session:
            # A continuation wakes the job's turn back up (roadmap 8.77):
            # it is open again, held to the launch rights of what it reports
            # (worked out from the job's own rules), marked for an origin
            # check ("peer message authority", C1): Claude Code
            # also delivers another session's text as a task notification
            # (``peer-send-message``), which must not ride the job's rights.
            # With no job running (no turn-open mark, the last turn end
            # settled) it is a turn of its own: a /goal check-in, the
            # goal's retry, a background task of an ended job finishing,
            # or a message one of its background agents sent the main
            # thread (``<agent-message>``, SendMessage), which before ran
            # as a prompt nobody sent: the floor, so the agent's own next
            # Bash call was refused and the session halted. While a job
            # runs, such a message is held to that agent's launch rights
            # for its turn, and to the job's rules, marked for the origin
            # check.
            # It runs with the session's own rights (a background task's
            # never more than the turn that launched it), never the turn's
            # before (a message from another session whose check never ran,
            # 2026-12-03), from its own bytes (``enforce``).
            try:
                _mark_verify_origin(submit_session)
            except MemoryError:
                raise
            except Exception as e:
                _debug(f"origin-check mark error: {e}")
            # A cross-session notice (``aipager.idle_notice``) quotes another
            # session: its rights are worked out first, and ``enforce`` holds
            # every tool call of its turn to them.
            try:
                if notice:
                    from aipager.idle_notice import settle
                    settle(submit_session, prompt_text, data.get("transcript_path"))
                started = _start_self_woken_turn(
                    submit_session, data.get("transcript_path"), prompt_text)
                if notice:
                    # Nobody's message: the daemon lets none join it, as with
                    # a prompt the session scheduled.
                    data["aipager_turn"] = {"fresh": started, "origin": "scheduled",
                                            "authors": []}
            except MemoryError:
                raise
            except Exception as e:
                _debug(f"self-woken turn error (the snapshot stays, checked): {e}")
            try:
                from aipager.policy_snapshot import mark_turn_open
                mark_turn_open(submit_session)
            except MemoryError:
                raise
            except Exception as e:
                _debug(f"turn-open mark error: {e}")
        _udp(data)
    elif hook_event_name in ("Stop", "StopFailure", "SessionStart"):
        if hook_event_name != "SessionStart":
            _settle_turn(data, _udp)
        # Before the event reaches the daemon: its turn end may send the
        # next message at once, and that one starts a turn of its own.
        _end_turn(data.get("session", ""), data)
        _udp(data)
    elif hook_event_name == "PostToolBatch":
        # Wired only to look (hook_guard.batch_hooks): nothing to forward.
        _check_guesses(data.get("session", ""), data, _udp)
    elif hook_event_name in ("SubagentStart", "SubagentStop"):
        # Phase C ("peer message authority"): an agent keeps the rights of
        # the turn that launched it, never a later turn's.
        try:
            _pin_agent(data)
        except MemoryError:
            raise
        except Exception as e:
            _debug(f"agent pin error: {e}")
        _udp(data)
    elif hook_event_name == "PostToolUse":
        # A background agent's later reports and a Monitor's events name
        # only the agent or the task: link it (and a background shell) to
        # the call that launched it, whose rights are pinned.
        try:
            _link_agent_launch(data)
        except MemoryError:
            raise
        except Exception as e:
            _debug(f"agent launch link error: {e}")
        if data.get("tool_name") == "SendMessage":
            try:
                _bind_send_receipt(data)
            except MemoryError:
                raise
            except Exception as e:
                _debug(f"receipt bind error: {e}")
        _udp(data)
    elif hook_event_name == "PostToolUseFailure":
        if data.get("tool_name") == "SendMessage":
            try:
                _drop_send_receipt(data)
                from aipager.idle_notice import drop_request
                drop_request(data.get("session", "") or "", data.get("tool_use_id"))
            except MemoryError:
                raise
            except Exception as e:
                _debug(f"receipt drop error: {e}")
        _udp(data)
    else:
        _udp(data)

    # Phase E: PreToolUse safety enforcement. The daemon notify above is
    # fire-and-forget; here we may additionally BLOCK the tool by emitting
    # a Claude Code deny decision on stdout. Best-effort — any error falls
    # through to "allow" so the hook never wedges a session.
    if hook_event_name == "PreToolUse":
        # A MemoryError from here on exits 2, which Claude Code treats as
        # a deny for PreToolUse (main()); the slot write allocates nothing.
        if len(cap_slot) > 1:
            cap_slot[1] = True
        if _left_alone(session, data):
            return  # a session aipager did not start: Claude Code decides
        _note_turn_running(data.get("session", ""), data)
        let_through = False
        try:
            from aipager.dtach import enforce
            decide_error = None
            rules = None
            info: dict = {}
            try:
                enforce.take_decide_extra()  # nothing stale from before
                block = enforce.decide(data)
                decide_error = enforce.take_decide_error()
                rules, info = enforce.take_decide_extra()
            except MemoryError:
                raise
            except Exception as e:
                # decide() already fails closed; this covers a bug around
                # it. Deny unless the snapshot grants the owner's bypass.
                _debug(f"enforcement error (denying unless owner): {e}")
                block = enforce.fail_closed(data)
                decide_error = e
            if block and block.get("soft"):
                # A parallel tool call found the peer check still running,
                # or a file Claude asked to send was refused: deny this one
                # call WITHOUT the sticky marker, so the turn is not halted
                # ("peer message authority", C8; SendUserFile).
                print(enforce.soft_deny_json(block["reason"]))
                sys.stdout.flush()
                if info.get("send_refusals"):
                    # After the answer: for the daemon's audit only.
                    try:
                        _udp({
                            "hook_event_name": "send_files_refused",
                            "session": data.get("session", ""),
                            "tool_use_id": data.get("tool_use_id", ""),
                            "files": info["send_refusals"],
                        })
                    except Exception as e:
                        _debug(f"send_files_refused notify failed: {e}")
            elif block:
                # Deny first: a failure reporting it must not undo it.
                print(enforce.deny_decision_json(block["reason"]))
                sys.stdout.flush()
                try:
                    _udp({
                        "hook_event_name": "safety_blocked",
                        "session": data.get("session", ""),
                        "tool": block["tool"],
                        "reason": block["reason"],
                        **_turn_mark(data.get("session", "")),
                        **({"schedule_lost": True} if info.get("schedule_lost") else {}),
                    })
                except Exception as e:
                    _debug(f"safety_blocked notify failed: {e}")
            elif rules is not None and not _record_schedule(data, rules, info):
                # Refused softly: the turn goes on, nothing is scheduled.
                from aipager.peer_auth import SCHEDULE_NOT_SAVED_REASON
                print(enforce.soft_deny_json(SCHEDULE_NOT_SAVED_REASON))
                sys.stdout.flush()
            elif rules is not None and (refused := _record_launch(data, rules, info)):
                # Its rights could not be kept: refused softly, so the turn
                # goes on with what it may do (batch s2a).
                print(enforce.soft_deny_json(refused))
                sys.stdout.flush()
            else:
                let_through = True
                # Allowed. Only additionalContext, never an "allow"
                # decision: that would skip Claude Code's own prompts in
                # its Ask and Auto modes (C12).
                if info.get("context"):
                    print(json.dumps({"hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "additionalContext": info["context"],
                    }}))
                    sys.stdout.flush()
                if data.get("tool_name") == "SendMessage" and rules is not None:
                    try:
                        _write_send_receipt(data, rules, info)
                    except MemoryError:
                        raise
                    except Exception as e:
                        _debug(f"send receipt failed: {e}")
            if info.get("peer_resolved"):
                try:
                    _udp({"hook_event_name": "peer_resolved",
                          "session": data.get("session", ""),
                          **info["peer_resolved"]})
                except Exception as e:
                    _debug(f"peer_resolved notify failed: {e}")
            if decide_error is not None:
                # After the answer: the report can neither delay nor undo it.
                try:
                    _report_error(decide_error, denied=bool(block))
                except BaseException:
                    pass
        except MemoryError:
            raise  # let main() handle it uniformly
        except Exception as e:
            # The enforcer could not even be imported. Nothing can read
            # the snapshot either, so deny.
            _debug(f"enforcement unavailable (denying): {e}")
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason":
                    _NOT_RUN,
            }}))
            sys.stdout.flush()
            try:
                _report_error(e, denied=True)
            except BaseException:
                pass
        if let_through:
            # Last, once its answer is out: a tool that may now draw a
            # permission dialog waits while aipager types into the session.
            _pass_typing_gate(data.get("session", ""))

    # /settings reply-style injection (item 6.2). The daemon precomputes
    # `style_text` on the session's policy snapshot at prompt-injection
    # time (aipager.preferences.style_text); this hook's job is trivial
    # by design — a dict lookup and one print — so it stays fast and
    # can't itself get the instruction text wrong. This is the FIRST
    # event this hook ever writes to stdout on, so the shape mirrors the
    # PreToolUse branch above (try/except Exception, never wedge claude)
    # and prints nothing at all — not even an empty line — when there's
    # nothing to say, matching every other event's existing silence.
    elif hook_event_name == "UserPromptSubmit":
        # The queue-handoff match itself (and its `queue_pickup` emission)
        # already ran in the FIRST `if/elif` chain above, before this
        # event was forwarded (R6) — `prompt_text` is the SAME function-
        # scope local set there, reused rather than re-fetched. Only the
        # continuation early-return and the style/reply-context injection
        # are left here.
        if prompt_text.startswith(_TASK_NOTIFICATION_PREFIX) or own_agent_msg or notice:
            # Continuation turn: the SAME job waking itself up, not a new
            # human prompt (design.md "model Claude Code background-agent
            # jobs"). The style/reply-context additionalContext print
            # (already injected on the real prompt that started this job)
            # is skipped entirely for it, same as the queue-handoff match
            # already was above.
            return
        try:
            from aipager.policy_snapshot import read_snapshot
            snap = read_snapshot(data.get("session", "")) or {}
            style = snap.get("style_text", "")
            reply_context = snap.get("reply_context", "")
            # A message from another session: tell Claude its rights come
            # from the sender aipager verifies, not from what it says.
            peer_notice = snap.get("peer_notice", "")
            from aipager.policy_snapshot import sent_to_this_session
            if peer_notice and sent_to_this_session(prompt_text):
                # Not that message, but one sent while its turn runs.
                from aipager.peer_auth import NOTICE_BESIDE_PEER_TURN
                peer_notice = ("" if snap.get("bypass_safety") is True
                               else NOTICE_BESIDE_PEER_TURN)
            # A missing, corrupt, or old-shape snapshot must not crash
            # the hook — filter out anything that isn't actually a
            # string (e.g. a stray int from manual editing) rather than
            # letting a non-string slip into the join below.
            parts = [p for p in (peer_notice, style, reply_context)
                     if isinstance(p, str) and p]
            combined = "\n\n".join(parts)
            if combined:
                print(json.dumps({
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": combined,
                    },
                }))
        except MemoryError:
            raise
        except Exception as e:  # never wedge claude on a style-lookup bug
            _debug(f"style injection error (skipping): {e}")


if __name__ == "__main__":
    main()
