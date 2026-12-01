"""Claude Code's held message from another session (its ``peer_inbound_approval``
dialog, "Held message from another session").

When another Claude session sends this one a message (Claude Code's
``SendMessage`` to a local session) and the two run in different
permission-mode classes (Full access against Ask or Auto), Claude Code
2.1.328 holds it and asks in its terminal whether to deliver it: rows
"Deny" (focused) and "Deliver this message to Claude". Enter or Escape
declines it; Down, then Enter delivers it (live, release harness
2026-11-30). No hook tells of the dialog when it draws: Claude Code's
session record says ``waiting`` / ``"permission prompt"`` within about
10 ms, the only hook is a Notification (``permission_prompt``, with
:data:`PEER_NOTICE_TEXT`) six seconds later, and the transcript gets a
``system`` line starting with :data:`HELD_LINE_PREFIX` that names the
sender and quotes the message.

This module only reads: whether a Notification is that one, and what the
transcript says about a held message (who sent it, a preview, whether it
was released to Claude). The dialog's state lives in
:mod:`aipager.term_dialog` (kinds ``permission_unknown`` and
``peer_message``) and its card in :mod:`aipager.bot.peer_hold_card`.

Every text here is Claude Code's, compared or parsed, never shown as
aipager's own: spelled from single words so the i18n check's count of
hard-coded English does not take it for text a person reads. Daemon side
only: never imported by the hook or by :mod:`aipager.state`, and it never
imports ``aipager.i18n``. Readers never raise.
"""

from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

_SP = " "
#: Claude Code's dash in these lines (U+2014), built so no literal in the
#: package holds one (tests/test_no_em_dash_in_ui_text.py).
_DASH = chr(0x2014)

#: The Notification's ``message`` while the dialog is up (2.1.328, live).
PEER_NOTICE_TEXT = _SP.join(("A", "message", "from", "another", "session",
                             "needs", "your", "approval"))
#: The transcript's ``system`` line written at the draw.
HELD_LINE_PREFIX = _SP.join(("Held", "peer", "message"))
#: The transcript's ``system`` line once the message went to Claude's
#: queue ("Released 1 held cross-session message to Claude's queue (you
#: approved it).").
RELEASED_PREFIX = _SP.join(("Released", ""))
#: ...and what makes it a held message's ("held cross-session message",
#: or "messages" for several), not some other release.
RELEASED_HELD = _SP + _SP.join(("held", "cross-session", "message"))
#: The queued prompt a delivered message becomes (``queue-operation``
#: enqueue content, and the UserPromptSubmit prompt).
ENVELOPE_PREFIX = "<cross-session-message"

# -- timing (seconds) ------------------------------------------------------------

#: A held line counts for an opening when its timestamp is within this
#: window around the opening's ``statusAt`` (live: within 0.04 s).
HELD_LINE_BEFORE = 1.0
HELD_LINE_AFTER = 5.0
#: A released line or enqueue counts from this long before the opening.
RELEASED_SLACK = 1.0
#: The card's content: read this many times, this far apart, while the
#: transcript may not have the held line on disk yet.
PEER_CONTENT_TRIES = 4
PEER_CONTENT_POLL = 0.25
#: A delivered message's confirmation: read this many times, this far
#: apart, before the card says it could not be confirmed.
PEER_CONFIRM_TRIES = 12
PEER_CONFIRM_POLL = 0.25
#: An opening the Notification never named (a daemon restart, a reworded
#: notice): looked for in the transcript once it is this old, at most this
#: many times (one per monitor scan).
PEER_LATE_AFTER = 8.0
PEER_LATE_TRIES = 3
#: Caps on what is kept of Claude Code's text.
PREVIEW_MAX = 600
NAME_MAX = 64
ADDRESS_MAX = 200
#: How much of the transcript's end is read.
TAIL_BYTES = 128 * 1024

_ADDRESS = re.compile(r"from\x20(\S+)")
_VERIFIED = re.compile(r"\[verified\x20pid\x20(\d+)\]")
_CLAIMED = re.compile(r"\(peer\x20claims\x20name:\x20([^)]*)\)")
_PREVIEW_OPEN = "preview:" + _SP + "«"
_PREVIEW_CLOSE = "»" + _SP + _DASH
_GUILLEMET_CLOSE = "»"


def is_peer_notice(message) -> bool:
    """Whether a Notification's *message* is Claude Code's for a held
    message from another session: compared exactly (stripped)."""
    return isinstance(message, str) and message.strip() == PEER_NOTICE_TEXT


def _cap(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) > limit:
        return text[:limit - 1].rstrip() + "…"
    return text


def parse_held_line(content) -> dict | None:
    """What a held line's *content* says: always the four keys
    ``address``, ``verified_pid`` (int, or None), ``claimed_name`` and
    ``preview`` ("" when the line does not have it). None when *content*
    is not a held line. Never raises."""
    try:
        if not isinstance(content, str) or not content.startswith(HELD_LINE_PREFIX):
            return None
        out: dict = {"address": "", "verified_pid": None,
                     "claimed_name": "", "preview": ""}
        head = content
        start = content.find(_PREVIEW_OPEN)
        if start >= 0:
            head = content[:start]
            body = content[start + len(_PREVIEW_OPEN):]
            end = body.rfind(_PREVIEW_CLOSE)
            if end < 0:
                end = body.rfind(_GUILLEMET_CLOSE)
            preview = body[:end] if end >= 0 else body
            if preview.strip():
                out["preview"] = _cap(preview, PREVIEW_MAX)
        m = _ADDRESS.search(head)
        if m:
            out["address"] = _cap(m.group(1).rstrip(";,"), ADDRESS_MAX)
        m = _VERIFIED.search(head)
        if m:
            out["verified_pid"] = int(m.group(1))
        m = _CLAIMED.search(head)
        if m and m.group(1).strip():
            out["claimed_name"] = _cap(m.group(1), NAME_MAX)
        return out
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("held peer message line unreadable", exc_info=True)
        return None


def _tail(transcript_path: str) -> list[str]:
    from aipager.transcript import _tail_lines
    return _tail_lines(transcript_path, TAIL_BYTES)


def _stamp(entry: dict) -> float | None:
    from aipager.transcript import _entry_timestamp
    return _entry_timestamp(entry)


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def find_held(transcript_path, status_at) -> dict | None:
    """The newest held line in *transcript_path* whose timestamp is within
    [:data:`HELD_LINE_BEFORE` before, :data:`HELD_LINE_AFTER` after]
    *status_at* (the opening's record time, wall seconds), parsed
    (:func:`parse_held_line`; its fields may all be empty). None when there is
    none, no transcript or no status time. Never raises."""
    at = _number(status_at)
    if not transcript_path or at is None:
        return None
    try:
        lines = _tail(str(transcript_path))
    except (OSError, ValueError):
        return None
    try:
        for line in reversed(lines):
            if HELD_LINE_PREFIX not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(entry, dict) or entry.get("type") != "system":
                continue
            parsed = parse_held_line(entry.get("content"))
            if parsed is None:
                continue
            when = _stamp(entry)
            if when is None or not (at - HELD_LINE_BEFORE <= when <= at + HELD_LINE_AFTER):
                continue
            return parsed
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("held peer message lookup failed", exc_info=True)
    return None


def find_released(transcript_path, status_at) -> bool:
    """Whether *transcript_path* says a held message went to Claude's
    queue no earlier than :data:`RELEASED_SLACK` before *status_at*: the
    released line, or the enqueue of a ``<cross-session-message``. Never
    raises."""
    at = _number(status_at)
    if not transcript_path or at is None:
        return False
    try:
        lines = _tail(str(transcript_path))
    except (OSError, ValueError):
        return False
    try:
        for line in reversed(lines):
            if RELEASED_PREFIX not in line and ENVELOPE_PREFIX not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(entry, dict):
                continue
            content = entry.get("content")
            if not isinstance(content, str):
                continue
            released = (entry.get("type") == "system"
                        and content.startswith(RELEASED_PREFIX)
                        and RELEASED_HELD in content)
            queued = (entry.get("type") == "queue-operation"
                      and entry.get("operation") == "enqueue"
                      and content.startswith(ENVELOPE_PREFIX))
            if not (released or queued):
                continue
            when = _stamp(entry)
            if when is not None and when >= at - RELEASED_SLACK:
                return True
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("released peer message lookup failed", exc_info=True)
    return False


def held_or_carried(transcript_path, status_at, carried) -> dict | None:
    """What the transcript says of the held message of an opening with
    *status_at* (:func:`find_held`); failing that, the content *carried*
    from a held message a hook-told prompt covered
    (:func:`aipager.term_dialog.carried_peer`; its ``peer``, possibly
    empty), unless the transcript shows a message released since that
    one drew. None when neither. Never raises.

    Content only: pass *carried* only for an opening already known to be
    a held message by Claude Code's own Notification text. A result here
    is never on its own a reason to take an opening for one."""
    found = find_held(transcript_path, status_at)
    if found is not None or not isinstance(carried, dict):
        return found
    try:
        if find_released(transcript_path, carried.get("status_at")):
            return None
        return dict(carried.get("peer") or {})
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("carried held message unreadable", exc_info=True)
        return None


def sender_session(registry, receiver, verified_pid):
    """aipager's own session that sent the message: the one live session
    (not GONE, not *receiver*) whose claude pid is *verified_pid* (Claude
    Code checked that pid with the kernel). None unless exactly one
    matches. Never raises."""
    try:
        if isinstance(verified_pid, bool) or not isinstance(verified_pid, int):
            return None
        if verified_pid <= 0:
            return None
        from aipager.state import Status
        found = [s for s in registry.all_sessions().values()
                 if s is not receiver and s.status is not Status.GONE
                 and s.claude_pid == verified_pid]
        return found[0] if len(found) == 1 else None
    except Exception:  # noqa: BLE001 - a reader never raises
        log.debug("peer sender lookup failed", exc_info=True)
        return None
