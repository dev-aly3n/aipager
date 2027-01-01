"""PreToolUse safety enforcement (Phase E).

Runs inside the ``aipager-hook`` process (not the daemon). Decides
whether a Telegram-driven tool call must be blocked, by:
- determining the prompt origin from the transcript marker,
- reading the daemon-written policy snapshot for the session,
- running the pure matchers in :mod:`aipager.safety`.

``decide()`` is pure-ish (only reads files) and unit-tested. The hook
turns its result into a Claude Code deny decision + a daemon notify.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import time
import re
from pathlib import Path
from typing import Iterator

from aipager import invisible, peer_auth, safety, send_check, transcript_io
from aipager.dtach import timed_check
from aipager.idle_notice import (
    holds,
    is_notice,
    note_waited,
    read_mark,
    text_sha,
    unproven_rules,
)
from aipager.policy_snapshot import (
    JOINED_PEERS_MAX,
    LOOP_SENTINELS,
    SCHEDULING_TOOLS,
    adopt_loop_rules,
    agent_message_sender,
    PRIOR_TURN,
    agent_message_keys,
    agent_message_pins,
    agent_rights,
    floor_snapshot,
    held_wakes,
    install_has_members,
    job_rules,
    join_absorbed_peer,
    joined_record,
    joined_record_for,
    loop_rights,
    record_drivers,
    marked_for_verification,
    merge_snapshots,
    narrow_for_continuation,
    narrowed_for_join,
    narrowed_snapshot,
    own_turn_snapshot,
    peer_floor_snapshot,
    prompt_sha,
    queued_records,
    read_pin,
    read_snapshot,
    receipt_rules,
    record_own_terminal,
    record_own_turn,
    reply_context_path,
    safety_floor_lists,
    safety_rules,
    snapshot_lock,
    trigger_record,
    trigger_slot_free,
    verify_origin_flagged,
    wait_for_loop,
    write_merged_snapshot,
)
from aipager.policy_snapshot import wake_sha as _wake_fingerprint

# Marker our deny reasons carry (see deny_decision_json). Once it appears
# in a tool_result this turn, every later tool call is sticky-blocked.
_BLOCK_MARKER = "aipager safety policy"

# A self-triggered continuation turn's prompt (design.md "model Claude
# Code background-agent jobs") — Claude Code wakes a session back up when a
# background agent it launched finishes, with a synthetic UserPromptSubmit
# whose prompt carries this prefix instead of any human-typed text. Both
# scan functions below must skip a transcript entry carrying it, exactly
# the way they already skip tool-result carriers: it is not the prompt
# that governs origin, and it is not the prior-turn boundary for the
# sticky-block scan either. A private module constant, deliberately not
# shared via import with hook_receiver.py / notify_hook.py's own copies —
# see entrypoints.md's "NOT exported" note.
#
# Scope of this guarantee (review-1#rev-iter1-002): the skip below is a
# raw prefix match on the transcript entry's own text, with no signature
# or session-side correlation to the real task-notification Claude Code
# generates. In SCOPED/TEAM mode this is safe by construction —
# `session_ops._inject_prompt` always prepends the "[via Telegram ·
# @label ...]\n" marker before a user's own free-text body, and that
# marker always wins the `startswith`/`lstrip().startswith()` checks here
# and in hook_receiver.py/notify_hook.py — so a Telegram user typing a
# message that literally starts with "<task-notification>" cannot spoof
# a continuation. In PERSONAL mode (`_prompt_marker` returns `""` — no
# team configured, the common default), a user-typed message starting
# with this literal string is genuinely indistinguishable from a real
# continuation. This is accepted, not a new hole: personal mode has no
# role/bypass separation to leak in the first place (no snapshot merge,
# no `bypass_safety` at stake), matching design.md's own success-criteria
# language, which is scoped to "a session whose real prompt carried the
# Telegram marker."
_TASK_NOTIFICATION_PREFIX = "<task-notification>"

# How Claude Code records a slash command in the transcript (roadmap
# 8.74): a non-meta user entry
# ``<command-message>x</command-message>\n<command-name>/x</command-name>\n
# <command-args>…</command-args>``, the expanded body following as an
# ``isMeta`` entry. The text carries no aipager marker (a marker line
# would break the command), so whether it came from Telegram is read from
# the session's snapshot instead: see ``_command_from_telegram``.
_COMMAND_NAME = re.compile(r"<command-name>\s*(/[^<\s]+)\s*</command-name>")


def _open_path(path):
    """``open(path, "rb")`` for a file *path* only. A number (``bool``
    included) is refused with ``OSError(EINVAL)`` before ``open``, which
    would take it as a file descriptor the hook already owns (1 is its
    stdout, where the decision goes) and close it on exit; every reader
    here treats OSError as an unreadable file."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), repr(path))
    return open(path, "rb")


def _iter_raw_lines_reversed(
    path: str | Path, chunk_bytes: int = 65536, end: int | None = None,
) -> Iterator[bytes]:
    """Yield the raw lines of ``path`` last first, as bytes (with *end*,
    of its first *end* bytes: a caller that counts offsets back from it is
    not thrown off by a file that grows).

    Yields exactly ``data.split(b"\\n")`` reversed: the empty piece after
    a final newline is yielded, ``\\r`` is kept, and a file with no
    trailing newline still yields its final line. An empty file yields
    nothing (not ``[b""]``), as the scans have always expected.

    Read from EOF backwards in ``chunk_bytes`` chunks (so a caller that
    stops early reads only the tail) by :func:`aipager.transcript_io.iter_reversed`:
    a line longer than a chunk is kept as pieces and joined once, its
    base64 runs dropped as it is read (an image's data), and one still
    longer than ``transcript_io.LINE_MAX_BYTES`` comes as ``b""``. Peak
    memory is about a chunk plus that bound, whatever the file's size
    (roadmap 8.175).
    """
    with _open_path(path) as f:
        yield from transcript_io.iter_reversed(f, end, chunk_bytes)


def _iter_raw_rows_reversed(path, end: int | None = None) -> Iterator[tuple[int, bytes]]:
    """:func:`_iter_raw_lines_reversed` with the offset each line starts
    at in the file: the thinned line is shorter than the bytes it took, so
    an offset is never worked out from its length."""
    with _open_path(path) as f:
        yield from transcript_io.iter_reversed_at(f, end)


def _iter_lines_reversed(
    path: str | Path, chunk_bytes: int = 65536,
) -> Iterator[str]:
    """Yield lines from ``path`` in reverse (last line first).

    The same lines as :func:`_iter_raw_lines_reversed`, decoded. Streams
    the file in ``chunk_bytes`` chunks from EOF backwards; only the tail
    actually consulted lands in memory. A line is decoded only once it is
    complete, so multi-byte UTF-8 characters never get split
    mid-sequence. Files with no trailing newline still yield their final
    line. Blank lines are yielded as empty strings — callers filter as
    needed.

    Malformed UTF-8 falls back to ``errors="replace"`` per line rather
    than raising, matching the caller's existing
    "skip lines we can't parse" semantics.
    """
    for raw in _iter_raw_lines_reversed(path, chunk_bytes=chunk_bytes):
        try:
            yield raw.decode("utf-8")
        except UnicodeDecodeError:
            yield raw.decode("utf-8", errors="replace")


# ---- which lines the scans parse ----------------------------------------
#
# Both scans walk the transcript back to the governing prompt and used to
# ``json.loads`` every line on the way, seconds of CPU per tool call on a
# long turn. ``_needs_parse`` decides from the raw bytes whether a line
# can change a scan's answer; only those lines go through the old
# per-line logic, unchanged. Every skip below is safe for anything Claude
# Code writes (its serializer is JSON.stringify: no duplicate keys, no
# ``\\u``-escaped ASCII, the entry's own ``"message"`` key comes before
# any nested one). Three documented classes of line Claude Code never
# writes are skipped where the old code parsed them:
#   1. a user line whose FIRST ``"message"`` key is a nested object laid
#      out like a tool result while the entry itself is a prompt;
#   2. duplicate keys where the layout check looks: a second
#      ``"message"``, a second ``"content"`` in the message, or a second
#      ``"type"`` in its first block. The check reads the first,
#      ``json.loads`` keeps the last, so a tool result there can hide a
#      prompt;
#   3. a line that is no prompt candidate but made the old parse raise
#      something other than JSONDecodeError (nesting ~10,000 deep, an
#      integer over 4,300 digits, a truthy non-dict ``"message"`` in the
#      sticky scan). The skip is per scan: the origin scan skips such a
#      line whatever words it holds; the sticky scan skips it only when
#      one of the marker words is missing. The old code denied those
#      only through that accident, so on a terminal turn such a line
#      holding all three words now allows where the old code denied.
# Anything else is parsed, so it behaves (and raises) exactly as before.

# First byte ``bytes.strip()`` would keep: ``\S`` on a bytes pattern is
# exactly its whitespace set (space, \t, \n, \r, \x0b, \x0c).
_FIRST_NON_SPACE = re.compile(rb"\S")
# A ``\u``-escaped printable ASCII character: the only way a JSON writer
# can spell a key or value (``"typ\u0065"``, ``\u0061ipager``) without
# its literal bytes, which every other rule below looks for.
_ASCII_ESCAPE = re.compile(rb"\\u00[2-7][0-9a-fA-F]")
# A key ``type`` with value ``user``. Text inside a JSON string has its
# quotes escaped (``\"``), so user-controlled text cannot form this run.
_USER_TYPE = re.compile(rb'"type"\s*:\s*"user"')
# A tool-result carrier, matched (anchored, ``.match``) at the line's
# FIRST ``"message"``: a user message whose content's first block is a
# tool_result (Claude Code may write ``tool_use_id`` before ``type``). A
# genuine prompt (string content, text or image blocks) never matches.
# Anchored, because a prompt's own ``"message"`` comes first and a nested
# tool-result-shaped one later in the line must not hide it.
_TOOL_RESULT_LAYOUT = re.compile(
    rb'"message"\s*:\s*\{\s*"role"\s*:\s*"user"\s*,\s*"content"\s*:\s*\[\s*\{\s*'
    rb'(?:"tool_use_id"\s*:\s*"[^"\\]*"\s*,\s*)?"type"\s*:\s*"tool_result"'
)
# The words of _BLOCK_MARKER, as bytes that must appear in the line.
# ``_tool_result_text`` joins a tool result's pieces with a space, so
# ``"aipager"`` + ``"safety policy"`` carries the marker without its
# contiguous bytes. It also applies ``str()`` to a list or non-str piece,
# i.e. Python ``repr``, which spells a non-printable character as an
# escape (U+009A becomes ``\x9a``). An escape starts with a backslash and
# only its trailing hex digits (0-9, a-f) can join the literal text after
# it, so a word whose FIRST letter is a hex digit can be completed by an
# escape the raw line never spells: ``\x9a`` + ``ipager`` reads
# "aipager". That is why the third word is ``ipager``. "safety" and
# "policy" start with non-hex letters, so every letter of them is literal
# in the line (or hidden by an ASCII escape, which _ASCII_ESCAPE catches).
_MARKER_WORDS = (b"safety", b"policy", b"ipager")
# Unrolled for _needs_parse (a generator per line costs more than the
# check itself on a long turn), rarest-looking word first:
# 1 = "policy", 2 = "safety", 3 = "ipager".
_MARKER_WORD_1, _MARKER_WORD_2, _MARKER_WORD_3 = (
    _MARKER_WORDS[1], _MARKER_WORDS[0], _MARKER_WORDS[2])


def _needs_parse(raw: bytes, sticky: bool) -> bool:
    """True when ``raw`` could change the scan's answer, so it must go
    through the old per-line logic; False only when skipping it provably
    cannot (see the block comment above for the documented exceptions).

    - Blank (only ``bytes.strip()`` whitespace): the old code stripped
      and skipped it. Not ``raw.strip()``: that copies a 40 MB line.
    - First non-space byte not ``{``: garbage, non-object JSON, or a line
      led by whitespace only ``str.strip`` knows (NBSP, ``\\x1c``). The
      old code parsed it and skipped a decode error or raised on a
      non-dict; parsing keeps that outcome exactly.
    - An ASCII ``\\u`` escape: a key or value could be hidden from every
      byte rule, so parse.
    - A ``"type":"user"`` pair that is not a tool-result layout at the
      first ``"message"``: a prompt candidate (or a line the old helpers
      raise on). Without the pair (and without escapes) no object in the
      line is a user entry, so the origin scan ignores it and the sticky
      scan ignores it unless it holds the marker. With the layout, the
      entry is a tool result: never a prompt nor a turn boundary.
    - The first ``"message"`` byte run is trusted as the entry's own
      key only when the byte before it is not a backslash. A quote
      inside a JSON string is always written ``\\"`` (or as ``\\u0022``,
      which the escape rule catches), so ``"x\\"message":{...}`` puts
      that run inside a key or string, not at a key. A real closing
      quote after an escaped backslash (``\\\\"``) cannot be followed
      directly by ``message"`` in valid JSON, so with no backslash in
      front, a layout match is a real key named ``message``. With one,
      the line is parsed (invalid JSON is then skipped as before).
    - Sticky scan only: all three marker words present. Without one of
      them the marker is not in ``_tool_result_text(entry)``: every
      letter of that text comes verbatim from the line, except a hex
      digit a ``repr`` escape supplies, which is why the third word is
      ``ipager`` (see _MARKER_WORDS).
    """
    if raw[:1] != b"{":  # the usual case skips the regex
        first = _FIRST_NON_SPACE.search(raw)
        if first is None:
            return False
        if raw[first.start()] != 0x7B:  # "{"
            return True
    if b"\\u00" in raw and _ASCII_ESCAPE.search(raw):
        return True
    if (sticky and _MARKER_WORD_1 in raw and _MARKER_WORD_2 in raw
            and _MARKER_WORD_3 in raw):
        return True
    if not sticky and ((b"queue-operation" in raw and _QUEUE_LINE_BYTES.search(raw))
                       or (b"queued_command" in raw and _QUEUED_COMMAND_BYTES.search(raw))):
        # Claude Code's queue in this turn: a message from another session
        # queued, taken in or still waiting (its fate decides whether it
        # joined the turn), or recorded as absorbed.
        return True
    if b'"user"' in raw and _USER_TYPE.search(raw):
        at = raw.find(b'"message"')
        if (at == -1 or raw[at - 1:at] == b"\\"
                or not _TOOL_RESULT_LAYOUT.match(raw, at)):
            return True
    return False


def _is_block(entry: dict) -> bool:
    """The entry is a tool call aipager refused: an error result that Claude
    Code words ``PreToolUse:<tool> hook error: <our reason>`` (or just our
    reason, in a few 2.1.332 records; every one read up to 2.1.358). A command's own output that only quotes
    those words, a log, a test run, a page about aipager, is no refusal: it
    halted a turn nothing had been refused in (2026-12-26). An older layout
    without the lead or without ``is_error`` still counts."""
    content = (entry.get("message") or entry).get("content")
    for block in content if isinstance(content, list) else ():
        if (isinstance(block, dict) and block.get("type") == "tool_result"
                and block.get("is_error") is not False):
            text = _tool_result_text({"content": [block]}).lstrip()
            if text.startswith(_BLOCK_MARKER) or (
                    text.startswith("PreToolUse:") and _BLOCK_MARKER in text):
                return True
    return False


def _tool_result_text(entry: dict) -> str:
    """Concatenated text of any tool_result blocks in a transcript entry."""
    content = (entry.get("message") or entry).get("content")
    if not isinstance(content, list):
        return ""
    out = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            c = b.get("content")
            if isinstance(c, str):
                out.append(c)
            elif isinstance(c, list):
                for piece in c:
                    if isinstance(piece, dict):
                        out.append(str(piece.get("text", "")))
                    else:
                        out.append(str(piece))
    return " ".join(out)


def _is_injected(entry: dict) -> bool:
    """True for a ``type:"user"`` entry Claude Code wrote itself rather
    than a prompt someone sent: the compact summary ("This session is
    being continued…", ``isCompactSummary``) and meta entries
    (``isMeta``). Neither governs a turn's origin nor ends it (roadmap
    8.51): read as a prompt, a compact summary carries no Telegram marker
    and made an auto-compacted restricted turn run as "terminal", i.e.
    unrestricted, and it cleared the turn's sticky block."""
    return bool(entry.get("isCompactSummary") or entry.get("isMeta"))


def _scheduled_fire(entry: dict) -> bool:
    """True for a scheduled prompt's own fire (``turnOrigin: "scheduled"``,
    which Claude Code computes; a local fire is ``isMeta``, so that is no
    reason to pass it over). Never the compact summary: when a scheduled
    turn compacts, Claude Code (2.1.302) copies the turn's ``promptId``
    and ``turnOrigin`` onto its summary, and read as a second fire its
    text has no record, so the turn fell to the floor."""
    return (entry.get("turnOrigin") == "scheduled"
            and not entry.get("isCompactSummary"))


def _is_interrupt(entry: dict) -> bool:
    """The row Claude Code writes when a person interrupts a turn. It names
    no origin and is not ``isMeta``, but nobody sent it as a prompt: read as
    one it carries no Telegram marker, and what went on after it (a
    background task's report into a member's open job) ran as a turn typed
    in the terminal, with no rules (2026-12-25)."""
    return (_origin_kind(entry)[0] == "" and not _is_injected(entry)
            and _INTERRUPTED.fullmatch(_user_text(entry).strip()) is not None)


def _is_tool_result(entry: dict) -> bool:
    """True if a transcript entry is a tool-result carrier.

    Claude records tool results as ``type:"user"`` entries whose content
    is a list of ``tool_result`` blocks — they are NOT user prompts and
    must be skipped when locating the prompt that governs origin.
    """
    content = (entry.get("message") or entry).get("content")
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content
    )


#: The origins Claude Code (2.1.296) gives this session's own input: its
#: person at the terminal (or aipager typing for Telegram), a suggestion
#: they accepted, the composer, the session's own continuation. Decided as
#: before. Every other kind (``peer``, ``channel``, ``remote``, ``plugin``,
#: ``unclassified``, a kind added later) is input from outside this
#: session and never runs on the session's earlier rights.
_LOCAL_KINDS = frozenset({"", "human", "suggestion", "composer",
                          "auto-continuation"})

#: A ``task-notification`` with a ``subkind`` came through Claude Code's
#: bridge (another session, an inbox, a relay), except the session's own
#: scheduled trigger.
_TRUSTED_SUBKINDS = frozenset({"scheduled-trigger"})


def _origin_kind(entry: dict) -> tuple[str, dict]:
    """What Claude Code recorded as a user entry's origin: ``(kind,
    origin)`` (``""`` and ``{}`` when it recorded none). Anything but a
    :data:`_LOCAL_KINDS` kind is never this session's human prompt,
    whatever ``isMeta`` says ("peer message authority")."""
    origin = entry.get("origin")
    if not isinstance(origin, dict):
        return "", {}
    kind = origin.get("kind")
    return (kind if isinstance(kind, str) else "?"), origin


def _own_agent(origin: dict) -> bool:
    """A message from one of this session's own background agents (its
    hand-back, its SendMessage to the main thread, a monitoring agent's report):
    Claude Code stamps ``senderTaskId`` from the sending loop, never from
    tool input, and a message from another session never carries it. The
    job's own, like its task notifications."""
    sid = origin.get("senderTaskId")
    return isinstance(sid, str) and bool(sid)


def _is_notice_row(entry: dict) -> bool:
    """A user row that is one of Claude Code's notices about another session
    (:mod:`aipager.idle_notice`): its text, and no author recorded. The same
    words typed by a person or sent by another session are recorded as
    theirs, and read as that."""
    return (_origin_kind(entry)[0] == "" and not _is_tool_result(entry)
            and is_notice(_user_text(entry)))


def _is_turn_end(raw: bytes) -> bool:
    """The line *raw* is Claude Code's row for a turn's end. Parsed: a tool
    call's input is an object inside its row, so a turn can write the same
    bytes itself."""
    if b'"system"' not in raw or not _TURN_END_BYTES.search(raw):
        return False
    try:
        entry = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    return (isinstance(entry, dict) and entry.get("type") == "system"
            and entry.get("subtype") == _TURN_END_SUBTYPE
            and entry.get("isSidechain") is not True)


def _notice_over(path, mark: dict) -> bool:
    """The transcript proves that the turn of the notice *mark* names has
    ended: after the notice's own row comes an interrupt, a prompt a person
    sent or, once the turn's Stop fired and after a reply of its own, Claude
    Code's row for a turn's end (else it is the end of the turn before,
    written late). Nothing can follow the turn before its Stop fired or
    another prompt came."""
    shas, start = mark.get("shas"), mark.get("start")
    stopped = mark.get("stopped") is True
    if (not path or not isinstance(shas, list) or not shas
            or not isinstance(start, int) or isinstance(start, bool)
            or not (stopped or mark.get("next") is True)):
        return False
    ended = end_row = False
    try:
        size = os.stat(path).st_size
        for _at, _end, what, entry, raw in _turn_rows(path, start, size):
            if what == "unreadable":
                return False    # cannot be told: the notice's rules hold
            if what == "turn_end":
                ended = ended or _is_interrupt(entry)
                end_row = end_row or stopped
            elif what == "assistant":
                ended = ended or (end_row and _is_main_reply(raw))
            elif what == "user":
                if _is_notice_row(entry) or text_sha(_user_text(entry)) in shas:
                    return ended
                if (_origin_kind(entry)[0] == "human" and not _is_injected(entry)
                        and not _user_text(entry).lstrip().startswith("<")):
                    ended = True
    except (OSError, ValueError):
        return False
    # Written before the prompt hook read the size, if at all.
    return ended and _own_row_before(path, start, shas[0]) is not None


def _notice_rights(session: str, path, notices: list[str], bodies=(), *,
                   wait: bool = False) -> dict | None:
    """What a notice about another session leaves the current turn: None
    (none started it), its rules, or :data:`_NOTICE_UNPROVEN`.

    The prompt hook's mark decides (:mod:`aipager.idle_notice`). *notices*,
    those the transcript shows in the turn, only ever make it stricter: one
    no mark tells about is unproven. *wait*: once the notice turn may be
    over, give Claude Code a moment to write that it is, before the first
    call of the turn after it is taken for one of its. Once: a Stop another
    hook blocked sends the same turn on, for many calls."""
    mark = read_mark(session)
    waited = 0.0
    while True:
        live = holds(mark) and not _notice_over(path, mark)
        if mark is not None and not holds(mark):
            notices = [t for t in notices if text_sha(t) not in (mark.get("shas") or ())]
        if not live and not notices:
            return None
        if not wait or (live and (mark.get("waited") is True or not (
                mark.get("stopped") is True or mark.get("next") is True))):
            break
        if waited >= QUEUED_ROW_WAIT_SECONDS:
            if live:
                note_waited(session, mark)
            break
        _queued_row_wait()
        waited += SELF_ROW_WAIT_STEP
        notices = _classify_turn(path, bodies)["notices"]
    rules = mark.get("rules") if live else None
    if (not peer_auth.well_formed_rules(rules)
            or any(text_sha(t) not in mark["shas"] for t in notices)):
        return _NOTICE_UNPROVEN
    return rules


def _hold_to_notice(session: str, rules: dict) -> dict | None:
    """A notice with the rights *rules* started the turn: None when they
    take nothing from it, else the session's snapshot, narrowed for as long
    as its job runs (what this turn starts reports into it)."""
    if rules.get("bypass_safety") is True and rules.get("root") is None:
        return None
    if _read_only():
        new = narrowed_for_join(read_snapshot(session), [rules])
        return {**new, "verify_origin": True, "joined_from_peer": True}
    with snapshot_lock(session, timeout=5.0) as held:
        cur = read_snapshot(session)
        new = narrowed_for_join(cur, [rules])
        new["verify_origin"] = True
        # Read as rules of its own from now on, also in a job typed in the
        # terminal.
        new["joined_from_peer"] = True
        if held and new != cur:
            write_merged_snapshot(session, new)
        return new


#: :func:`_notice_rights`: the rights are not known. This turn alone runs
#: on the strictest rules, and its refusals are soft.
_NOTICE_UNPROVEN: dict = {"unproven": True}


def _foreign_notification(origin: dict) -> bool:
    sub = origin.get("subkind")
    return sub is not None and sub not in _TRUSTED_SUBKINDS


#: How much of the transcript's end the owner short-circuit looks at.
OWNER_TAIL_BYTES = 1024 * 1024

_ORIGIN_OPEN_BYTES = re.compile(rb'"origin"\s*:\s*\{')
_KIND_BYTES = re.compile(rb'"kind"\s*:\s*"([^"\\]{0,64})"')
_SUBKIND_BYTES = re.compile(rb'"subkind"\s*:\s*"([^"\\]{0,64})"')
_QUEUE_LINE_BYTES = re.compile(rb'"type"\s*:\s*"queue-operation"')
_TURN_END_BYTES = re.compile(rb'"subtype"\s*:\s*"turn_duration"')
#: A notice about another session, as a row's or a queue line's own text (a
#: quote inside a longer text is escaped and does not match).
_NOTICE_BYTES = re.compile(rb'"(?:content|text)"\s*:\s*"\[Cross-session [a-z]')
_QUEUED_COMMAND_BYTES = re.compile(rb'"type"\s*:\s*"queued_command"')
#: A scheduled prompt firing: its rights are its own, never the owner
#: turn's before it (the full path reads them). A compact summary of a
#: scheduled turn carries the same key; matching it too only sends the
#: owner down the full path, which passes it over (a cost, never a wrong
#: answer), so the byte check stays structural and simple.
_FIRE_BYTES = re.compile(rb'"turnOrigin"\s*:\s*"scheduled"')
_SENDER_TASK_BYTES = re.compile(rb'"senderTaskId"\s*:\s*"[^"]')
#: A peer origin's last keys: found even when its body pushed the start
#: of the entry out of the tail.
_PEER_PID_BYTES = re.compile(rb'"verifiedPeerPid"\s*:')


def _outside_origin_bytes(obj: bytes) -> bool:
    """*obj*: the start of a recorded ``origin`` object, up to its first
    ``}``. Outside input unless it names a local kind (a missing or
    unreadable kind included: the stricter answer)."""
    if _SENDER_TASK_BYTES.search(obj):
        return False  # this session's own background agent
    k = _KIND_BYTES.search(obj)
    if k is None:
        return True
    kind = k.group(1).decode("utf-8", "replace")
    if kind == "task-notification":
        s = _SUBKIND_BYTES.search(obj)
        return s is not None and s.group(1).decode("utf-8", "replace") not in _TRUSTED_SUBKINDS
    return kind not in _LOCAL_KINDS


def _outside_input_bytes(data: bytes, *, cut: bool) -> bool:
    """True when *data* (raw transcript bytes) holds input from outside
    this session: a user entry whose origin kind is not local, a task
    notification from elsewhere, a verified peer's origin, a message from
    another session in Claude Code's queue, or a scheduled prompt firing
    (its own rights decide, not the turn's before it). *cut*: *data* starts
    inside a line. Structural only: a quote inside a JSON string is
    escaped, so text that merely mentions such an entry does not match."""
    if cut:
        # Starting inside a line: a message from another session longer
        # than what is read hides its start before it. A long cut line
        # (more than a quarter of the read) is taken as one (it only costs
        # the full path).
        nl = data.find(b"\n")
        first = data[:nl if nl != -1 else len(data)]
        if (b"cross-session-message" in first
                or len(first) > OWNER_TAIL_BYTES // 4):
            return True
    if (_PEER_PID_BYTES.search(data) or _FIRE_BYTES.search(data)
            or _NOTICE_BYTES.search(data)):
        return True
    for m in _ORIGIN_OPEN_BYTES.finditer(data):
        close = data.find(b"}", m.end(), m.end() + 1024)
        if _outside_origin_bytes(data[m.end():close if close != -1 else m.end() + 1024]):
            return True
    i = data.find(b"<cross-session-message")
    while i != -1:
        start = data.rfind(b"\n", 0, i) + 1
        end = data.find(b"\n", i)
        end = len(data) if end == -1 else end
        if _QUEUE_LINE_BYTES.search(data, start, end):
            return True
        i = data.find(b"<cross-session-message", end)
    return False


def _foreign_input_near_end(path: str | None) -> bool:
    """True when the transcript's last :data:`OWNER_TAIL_BYTES` hold input
    from outside this session (:func:`_outside_input_bytes`). Raw bytes,
    no parse: the owner short-circuit stays cheap, and a hit only sends the
    call down the full path, which decides it exactly (an old, accounted
    message costs time, never a wrong answer). A transcript that is there
    but cannot be read (no right to it, a folder in its place) says nothing
    about the turn: it takes the full path too (roadmap 8.167). One that is
    not there yet is a new session's, as before."""
    if not path:
        return False
    try:
        with _open_path(path) as fh:
            size = fh.seek(0, os.SEEK_END)
            start_at = max(0, size - OWNER_TAIL_BYTES)
            fh.seek(start_at)
            tail = fh.read(OWNER_TAIL_BYTES)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return _outside_input_bytes(tail, cut=start_at > 0)


#: The most a scheduled prompt's turn reads of its own bytes.
TURN_READ_MAX = 8 * 1024 * 1024


def _turn_region(path: str | None, start, note_bodies=(), wake_sha=None,
                 wake_agent=None) -> dict | None:
    """What the transcript holds since byte *start*: the turn's own
    entries, read forward, for a turn a scheduled prompt may have started
    (its pick-up recorded where it began). One boundary for everything:
    entries written before it are earlier turns', whatever they are and
    whenever this turn's own entry gets written.

    Returns ``{"fire", "prompt", "outside", "untrusted", "peer_enqueues",
    "blocked"}``: whether the transcript shows this session's scheduled
    prompt firing (``turnOrigin: "scheduled"``, which Claude Code computes
    and no text can set, or a ``scheduled-trigger`` task notification);
    the first prompt a person sent (``terminal`` or ``telegram``), if any;
    input from outside the session (a channel push, a remote or plugin
    prompt, ...); a continuation relayed from elsewhere; the body hashes of
    messages from another session queued or delivered in it; whether a
    tool call in it was already blocked; ``fires`` (their texts, in order)
    and ``first`` (``"fire"`` or ``"prompt"``: what started the turn). More
    than :data:`TURN_READ_MAX`
    since the start: its first and last halves of that. None when it
    cannot tell (no start, unreadable, shorter than the start): the
    ordinary scan decides then."""
    if not path or not isinstance(start, int) or isinstance(start, bool) or start < 0:
        return None
    try:
        with _open_path(path) as fh:
            size = fh.seek(0, os.SEEK_END)
            if size < start:
                return None  # rewritten or cut: nothing to go by
            fh.seek(start)
            if size - start <= TURN_READ_MAX:
                data = fh.read(TURN_READ_MAX)
            else:
                # A long turn: its start (the fire, the first prompt) and
                # its newest part. What lies between was the newest part
                # at an earlier tool call, whose check narrowed the turn
                # for good (the snapshot keeps it).
                half = TURN_READ_MAX // 2
                head = fh.read(half)
                fh.seek(size - half)
                tail = fh.read(half)
                head = head[:head.rfind(b"\n") + 1]
                tail = tail[tail.find(b"\n") + 1:]
                data = head + tail
    except (OSError, ValueError):
        return None
    out = {"fire": False, "fires": [], "first": None, "prompt": None,
           "outside": False, "untrusted": False, "peer_enqueues": [],
           "blocked": False, "woke": False}
    ops: list[dict] = []
    seen_user = False  # a user row (not a tool result) came before
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except (ValueError, RecursionError):
            continue  # a line still being written
        if not isinstance(entry, dict):
            continue
        etype = entry.get("type")
        if etype in ("queue-operation", "attachment"):
            ops.append(entry)  # what the queue did: read once all is seen
            continue
        if etype != "user":
            continue
        if _is_tool_result(entry):
            if _is_block(entry):
                out["blocked"] = True
            continue
        kind, origin = _origin_kind(entry)
        if (isinstance(wake_sha, str)
                and (kind == "task-notification" or _is_notice_row(entry)
                     or _user_text(entry).lstrip().startswith(_TASK_NOTIFICATION_PREFIX))
                and hashlib.sha256(_user_text(entry).encode("utf-8", "surrogatepass"))
                .hexdigest() == wake_sha):
            out["woke"] = True  # this wake-up's own row (_self_view)
        if _from_wake_agent(origin, wake_agent) and not seen_user:
            # The agent's message that started it: only the turn's first
            # row, never a later message of that agent the turn took in.
            out["woke"] = True
        seen_user = True
        if _own_agent(origin):
            continue
        if kind == "peer":
            # Delivered into this turn: proven like a join, or the floor.
            out["peer_enqueues"].append(_peer_sha(origin) or "")
            continue
        if kind == "task-notification":
            if _foreign_notification(origin):
                out["untrusted"] = True
            elif origin.get("subkind") == "scheduled-trigger":
                _region_fire(out, entry)
            continue
        if kind not in _LOCAL_KINDS:
            out["outside"] = True
            continue
        if _scheduled_fire(entry):
            _region_fire(out, entry)
            continue
        if _is_injected(entry) or _is_interrupt(entry):
            continue
        text = _user_text(entry)
        if text.lstrip().startswith(_TASK_NOTIFICATION_PREFIX):
            continue
        if out["prompt"] is None:
            marked = (any(ln.lstrip().startswith(peer_auth.TELEGRAM_MARKER)
                          for ln in text.split("\n"))
                      or _command_from_telegram(text, note_bodies))
            out["prompt"] = "telegram" if marked else "terminal"
            if not marked:
                # Only text typed in the terminal can have started a turn a
                # scheduled snapshot was written for (its pick-up found no
                # Telegram message); Telegram text in it joined it.
                out["first"] = out["first"] or "prompt"
    # Messages from another session Claude Code took in from its queue
    # (one still waiting there is not the turn's yet), after those
    # delivered as prompts of their own.
    out["outside"] = out["outside"] or _outside_absorbed(ops)
    taken, out["peer_queued"], out["peer_absorbed"] = _taken_peers(ops)
    out["peer_enqueues"].extend(taken)
    return out


def _region_fire(out: dict, entry: dict) -> None:
    out["fire"] = True
    out["fires"].append(_user_text(entry))
    out["first"] = out["first"] or "fire"


def _fire_rights(session: str, text) -> tuple[dict, list[dict]]:
    """The rights a scheduled prompt fires with, and whose they are
    (``drivers``): those recorded for its text; with none (a bare /loop's fire carries Claude Code's loop
    instructions, never the scheduled placeholder), the session's bare
    loop record; else the floor, and the chat is told why
    (``info["schedule_lost"]``). A record never expires or is pushed out
    while the session is there, so only a bare loop's fire, a prompt
    scheduled before aipager recorded them, or a record that was lost
    lacks one."""
    rec = trigger_record(session, text)
    if rec is None and isinstance(text, str):
        # A scheduled slash command is written as Claude Code's command
        # record; its record is keyed by the text that was scheduled.
        typed = _typed_command(text)
        if typed is not None:
            rec = trigger_record(session, typed)
    if rec is None:
        rec = trigger_record(session, LOOP_SENTINELS[0])
    if rec is None:
        if isinstance(text, str):   # else it could not be read: not known
            _cur["info"]["schedule_lost"] = True
        return safety_rules(floor_snapshot()), []
    if rec["unknown"]:   # held to the strictest rules since the last start or reload
        _cur["info"]["schedule_lost"] = True
    return rec["rules"], record_drivers(rec)


_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)


def _typed_command(text: str) -> str | None:
    """``/name args`` for Claude Code's record of a slash command
    (``<command-name>/name</command-name>`` and its ``<command-args>``),
    else None."""
    name = _COMMAND_NAME.search(text)
    if name is None:
        return None
    args = _COMMAND_ARGS.search(text)
    return f"{name.group(1)} {args.group(1).strip() if args else ''}".strip()


#: :func:`_scheduled_view`'s answer when a scheduled prompt's turn cannot
#: be read: the ordinary path decides, never reading it as the terminal.
_UNREADABLE = ("unreadable",)


def _scheduled_view(session: str, early, path, bodies, *, adopt: bool):
    """For a turn a scheduled prompt may have started (a ``scheduled`` or
    ``loop_rules`` snapshot): ``(scan, snapshot, waiting)`` read from the
    turn's own region (:func:`_turn_region`), or None (not such a turn,
    the region cannot be read, or a person's prompt started it: the
    ordinary path decides).

    The scan's origin is the snapshot's (it holds the rights of the turn
    that scheduled the prompt); what came from outside, relayed
    continuations and messages from another session in the region still
    narrow it, as in any turn. A bare /loop's rights are adopted once its
    fire is written (*adopt*: under the lock, for good); before that the
    floor holds and *waiting* is True."""
    if not isinstance(early, dict):
        return None
    looping = "loop_rules" in early
    if not (early.get("scheduled") is True or looping):
        return None
    region = _turn_region(path, early.get("turn_start_size"), bodies)
    if region is None:
        return _UNREADABLE
    if region["first"] == "prompt":
        return None  # a person's prompt started it; a fire after is queued
    snap, waiting = early, False
    if looping:
        if region["fire"]:
            adopted = adopt_loop_rules(session) if adopt else None
            if adopted is None:
                # Not written (no lock) or a pin's look: the same rights,
                # for this call only; a refusal is soft until written.
                rights = loop_rights(early)
                adopted = ({**early, **rights, "scheduled": True}
                           if rights is not None else early)
                waiting = adopt
            snap = adopted
        else:
            waiting = True
    if len(region["fires"]) > 1:
        # Fires Claude Code ran after this one with no prompt hook: each
        # with its own rights, never wider than the turn's.
        later = [_fire_rights(session, f) for f in region["fires"][1:]]
        snap = {**snap, **_strictest([safety_rules(snap), *(r for r, _who in later)]),
                "drivers": _with_drivers(snap, later)}
    scan = {"origin": "telegram", "entry_origin": {},
            "peer_enqueues": list(region["peer_enqueues"]),
            "peer_queued": list(region["peer_queued"]),
            "peer_absorbed": dict(region["peer_absorbed"]),
            "untrusted": region["untrusted"] or region["outside"],
            "blocked": region["blocked"]}
    return scan, snap, waiting


#: How long :func:`_self_view` waits for a wake-up's own row to be written.
SELF_ROW_WAIT_SECONDS = 2.0
SELF_ROW_WAIT_STEP = 0.05


def _self_row_wait() -> None:
    """One step of :func:`_self_view`'s wait (a seam for the tests)."""
    time.sleep(SELF_ROW_WAIT_STEP)


#: How far before a self-woken turn's start :func:`_own_row_before` looks.
OWN_ROW_BEFORE_BYTES = 1024 * 1024


def _from_wake_agent(origin: dict, wake_agent) -> bool:
    """*origin* (a user row's) is a message from the background agent
    *wake_agent* of this very session: Claude Code stamps ``senderTaskId``
    from the sending loop, never from text, so a prompt that only claims
    to come from it (:func:`aipager.policy_snapshot.agent_message_sender`)
    never matches."""
    return (isinstance(wake_agent, str) and bool(wake_agent)
            and _own_agent(origin) and origin.get("senderTaskId") == wake_agent)


def _own_row_before(path, start, sha, wake_agent=None) -> int | None:
    """The offset of the user row whose text hashes to *sha* (or that
    *wake_agent* sent, :func:`_from_wake_agent`) when it is the last user
    row before *start* and no assistant row lies between it and *start*;
    else None. Never raises."""
    if (not path or not (isinstance(sha, str) or isinstance(wake_agent, str))
            or not isinstance(start, int) or isinstance(start, bool) or start <= 0):
        return None
    try:
        with _open_path(path) as fh:
            begin = max(0, start - OWN_ROW_BEFORE_BYTES)
            fh.seek(begin)
            data = fh.read(start - begin)
    except (OSError, ValueError):
        return None
    if begin:
        cut = data.find(b"\n") + 1
        data, begin = data[cut:], begin + cut
    lines = data.split(b"\n")
    pos = begin + len(data)
    for raw in reversed(lines):
        pos -= len(raw)
        here = pos
        pos -= 1  # the newline before it
        if not raw.strip():
            continue
        if b'"assistant"' not in raw and b'"user"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        if not isinstance(entry, dict):
            return None
        if entry.get("type") == "assistant":
            return None
        if entry.get("type") != "user":
            continue
        if _is_tool_result(entry):
            return None
        if _from_wake_agent(_origin_kind(entry)[1], wake_agent):
            return here
        text = _user_text(entry)
        if (isinstance(sha, str)
                and hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest() == sha):
            return here
        return None
    return None


def _self_view(early, path, bodies):
    """For a turn Claude Code started by itself with no job of the session
    running (a ``turn_origin: "self"`` snapshot, written by the hook with
    the session's own rights): ``(scan, snapshot, False)`` read from the
    turn's own bytes (:func:`_turn_region`, since the start the pick-up
    recorded), never from the turns before it. What came into it from
    outside narrows it as in any turn (a message from another session, a
    channel push, a relayed notification, the one that started it
    included); a block counts only inside it. Unreadable: as input from
    outside (the peer floor). None when it is not such a turn."""
    if not (isinstance(early, dict) and early.get("turn_origin") == "self"):
        return None
    sha = early.get("wake_sha")
    agent = early.get("wake_agent") if isinstance(early.get("wake_agent"), str) else None
    region = _turn_region(path, early.get("turn_start_size"), bodies, sha, agent)
    if region is not None and not region["woke"]:
        # Should Claude Code write the row before the prompt hook (not seen
        # on 2.1.336): the row with this text right before the start, with
        # nothing of a turn (an assistant row) between, never an earlier
        # wake-up of the same text. Tried before waiting for it.
        before = _own_row_before(path, early.get("turn_start_size"), sha, agent)
        if before is not None:
            region = _turn_region(path, before, bodies, sha, agent)
    waited = 0.0
    while (region is not None and not region["woke"]
           and waited < SELF_ROW_WAIT_SECONDS):
        # Claude Code writes the wake-up's row around the turn's first tool
        # call (measured, 2.1.336: before it, or just after this hook
        # starts): wait for it a moment before holding the turn to the floor.
        _self_row_wait()
        waited += SELF_ROW_WAIT_STEP
        region = _turn_region(path, early.get("turn_start_size"), bodies, sha, agent)
    if region is None or not region["woke"]:
        # Its own bytes cannot be read, or they do not hold the row of the
        # prompt that started it (written before the first tool call), so
        # where that came from cannot be read.
        scan = {"origin": "telegram", "entry_origin": {}, "peer_enqueues": [],
                "peer_queued": [], "peer_absorbed": {}, "untrusted": True,
                "blocked": _turn_already_blocked(path)}
        return scan, early, False
    scan = {"origin": "telegram", "entry_origin": {},
            "peer_enqueues": list(region["peer_enqueues"]),
            "peer_queued": list(region["peer_queued"]),
            "peer_absorbed": dict(region["peer_absorbed"]),
            "untrusted": region["untrusted"] or region["outside"],
            "blocked": region["blocked"]}
    return scan, early, False


# ---- A queued message's own turn -------------------------------------------
#
# See "A queued message's own turn" in :mod:`aipager.policy_snapshot`: the
# proof, read from the transcript, that a message which joined the turn
# before (its UserPromptSubmit fired when it was queued) runs as this turn's
# own prompt.

#: The ``system`` row Claude Code writes when a turn is over. Not
#: ``stop_hook_summary``: it is written for a Stop a hook blocked too, after
#: which the same turn goes on (measured, 2.1.355: then no ``turn_duration``).
_TURN_END_SUBTYPE = "turn_duration"
#: The row Claude Code writes when a person interrupts a turn (Escape),
#: which may fire no Stop hook: ``[Request interrupted by user]``, or
#: ``... for tool use]``.
_INTERRUPTED = re.compile(r"\[Request\x20interrupted\x20by\x20user(?:\x20for\x20tool\x20use)?\]")
_ASSISTANT_TYPE = re.compile(rb'"type"\s*:\s*"assistant"')
_SYSTEM_TYPE = re.compile(rb'"type"\s*:\s*"system"')

#: How long a main-thread call that would be REFUSED waits for Claude Code
#: to write its own row, when a queued message may be what started this turn.
#: A call that is allowed anyway never waits.
QUEUED_ROW_WAIT_SECONDS = 1.0


def _turn_rows(path, start: int, size: int,
               ) -> Iterator[tuple[int, int, str, dict | None, bytes]]:
    """The rows of *path* between *start* and *size* that say how its turns
    went, last first: ``(offset, end, what, entry, raw)`` (*end*: the offset
    of the newline that ends it; *raw* is thinned, see
    :mod:`aipager.transcript_io`, so never counted in offsets), *what* one of
    ``tool_result``, ``assistant``, ``turn_end`` (its system row or an
    interrupt), ``user`` (any other user row), ``queue`` (a queue operation
    or an attachment). ``assistant`` rows are told by their bytes and not
    parsed (*entry* None: a turn can hold thousands); :func:`_is_main_reply`
    parses the one that decides. ``unreadable``: a line that could not be
    read (:data:`aipager.transcript_io.UNREADABLE`, or no JSON though it is
    not the last one, which may still be being written); every user of
    these rows takes it for the strictest answer (roadmap 8.175)."""
    nxt = size + 1      # where the line after the current one starts
    for at, raw in _iter_raw_rows_reversed(path, end=size):
        end, nxt, last = nxt - 1, at, nxt == size + 1
        if at < start:
            return
        if transcript_io.is_unreadable(raw):
            yield at, end, "unreadable", None, raw
            continue
        if not raw.strip():
            continue
        parse = _needs_parse(raw, sticky=False)
        if not parse:
            if b'"user"' in raw and _USER_TYPE.search(raw):
                yield at, end, "tool_result", None, raw
                continue
            if b'"assistant"' in raw and _ASSISTANT_TYPE.search(raw):
                yield at, end, "assistant", None, raw
                continue
            if not (b'"system"' in raw and _SYSTEM_TYPE.search(raw)):
                continue
        try:
            entry = json.loads(raw)
        except (ValueError, RecursionError):
            if not last:    # the last one may still be being written
                yield at, end, "unreadable", None, raw
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain") is True:
            continue
        etype = entry.get("type")
        if etype == "assistant":
            yield at, end, "assistant", None, raw
        elif etype == "system" and entry.get("subtype") == _TURN_END_SUBTYPE:
            yield at, end, "turn_end", entry, raw
        elif etype in ("queue-operation", "attachment"):
            yield at, end, "queue", entry, raw
        elif etype == "user":
            if _is_tool_result(entry):
                yield at, end, "tool_result", entry, raw
            elif _is_interrupt(entry):
                yield at, end, "turn_end", entry, raw
            else:
                yield at, end, "user", entry, raw


def _is_main_reply(raw: bytes) -> bool:
    """A row :func:`_turn_rows` took for an assistant row is one, of the
    session's main thread (a progress row can quote one of an agent)."""
    try:
        entry = json.loads(raw)
    except (ValueError, RecursionError):
        return True  # cannot be told: the stricter answer
    return (not isinstance(entry, dict)
            or (entry.get("type") == "assistant" and entry.get("isSidechain") is not True))


def _own_prompt_sha(entry: dict) -> tuple[str | None, bool]:
    """``(fingerprint, a person sent it)`` of a user row that is one of this
    session's own prompts, else ``(None, False)``: input from outside, a
    continuation, a scheduled prompt."""
    kind, _origin = _origin_kind(entry)
    text = _user_text(entry)
    if text.startswith("<command-"):
        # A slash command: its row holds the name and arguments apart.
        text = _typed_command(text) or text
    if (kind not in _LOCAL_KINDS or _scheduled_fire(entry)
            or text.lstrip().startswith(_TASK_NOTIFICATION_PREFIX)):
        return None, False
    return prompt_sha(text), kind == "human"


def _queued_turn(path, snap: dict, tool_use_id) -> tuple[dict | None, bool]:
    """``(found, written)``: *found* tells which messages that joined the
    snapshot's turn (:func:`aipager.policy_snapshot.queued_records`)
    started the turn the call *tool_use_id* is in, or is None when the
    transcript does not prove that any did; *written* whether this call's
    own row is there (every row before it is then, too).

    The proof, all of it needed, read backwards from this call:

    - the newest prompt is a remembered message's: exactly its text, a row
      Claude Code records as this session's own (a peer's, a channel's, a
      notification's or a scheduled prompt's never is), a person's when it
      was typed in the terminal;
    - several prompts in a row (taken from the queue together) must all be;
    - right before them the turn before ENDED (Claude Code's own rows for
      it, or an interrupt). Without that a message may have been taken into
      a turn still running, whose rights then stand;
    - this call is not of the turn before (its row is not further back);
    - it all lies after the turn before began (``turn_start_size``), and a
      row with that turn's own prompt's text counts once for that turn.

    *found*: ``own`` (the messages that started it), ``waiting`` (those not
    seen taken before it began: they may still come into it) and ``peers``
    (``joined_peers`` entries likewise), ``start`` (the first of its rows),
    ``reports_from`` (just after the turn before ended) and ``typed_before``
    (a person typed the prompt the snapshot was written for, and nothing in
    its turn or since came from outside the session)."""
    records = queued_records(snap)
    start = snap.get("turn_start_size")
    if (records is None or not path or not isinstance(start, int)
            or isinstance(start, bool) or start < 0):
        return None, True
    call = (tool_use_id.encode("utf-8", "replace")
            if isinstance(tool_use_id, str) and tool_use_id else None)
    known: dict = {}
    for r in records:
        if isinstance(r.get("sha"), str):
            known.setdefault(r["sha"], []).append(r)
    own: list[str] = []      # the prompts that started this turn, newest first
    first = None             # where the oldest of them begins
    after_end = 0            # where the turn before them had ended
    ended = written = False
    before: list[str] = []   # prompts of the turns before, newest first
    typed_first = 0          # where the oldest of them ends, if a person sent it
    outside = False          # anything from outside the session came with them
    ops: list[dict] = []
    peer_rows: list = []
    try:
        size = os.stat(path).st_size
        if size < start:
            return None, True
        for at, end, what, entry, raw in _turn_rows(path, start, size):
            if what == "unreadable":
                return None, True   # cannot be told: nothing is proven
            if call is not None and what in ("assistant", "tool_result") and call in raw:
                if first is not None:
                    return None, True  # a call of a turn before
                written = True
            if ended:
                if what == "queue":
                    ops.append(entry)
                elif what == "user":
                    kind, origin = _origin_kind(entry)
                    if kind == "peer" and not _own_agent(origin):
                        peer_rows.append(_peer_sha(origin))
                    elif _is_notice_row(entry) or _scheduled_fire(entry):
                        outside = True
                    elif not _is_injected(entry):
                        sha, person = _own_prompt_sha(entry)
                        if sha is not None:
                            before.append(sha)
                            typed_first = end if person else 0
                        elif (kind != "task-notification"
                                or _foreign_notification(origin)):
                            outside = True
                continue
            if what == "turn_end":
                if first is None:
                    return None, written  # its prompt is not written yet
                ended, after_end = True, end + 1
            elif what == "tool_result" or what == "assistant":
                if first is not None and (what == "tool_result" or _is_main_reply(raw)):
                    return None, written  # may be taken into a running turn
            elif what == "user":
                kind, origin = _origin_kind(entry)
                if kind in _LOCAL_KINDS and _is_injected(entry) \
                        and not _scheduled_fire(entry):
                    continue  # Claude Code's own note, of whatever turn
                sha, person = _own_prompt_sha(entry)
                match = [r for r in known.get(sha, ())
                         if person or r.get("typed") is not True]
                if not match:
                    return None, written
                own.append(sha)
                first = at
    except (OSError, ValueError):
        return None, True
    if not ended or first is None:
        return None, written
    base = snap.get("prompt_sha")
    typed_before = False
    if isinstance(base, str) and before and before[-1] == base:
        before.pop()  # the turn before's own prompt, no message's
        typed_before = (typed_first > 0 and not outside and not peer_rows
                        and not _outside_absorbed(ops)
                        and _typed_by_a_person(path, end=typed_first))
    elif isinstance(base, str) and base in own:
        return None, written  # maybe that prompt itself, written late
    ops.reverse()
    found = _taken_before(records, snap, own, before, ops, peer_rows)
    return {**found, "start": first, "reports_from": after_end,
            "typed_before": typed_before}, written


def _taken_before(records: list[dict], snap: dict, own: list[str], before: list[str],
                  ops: list[dict], peer_rows: list) -> dict:
    """:func:`_queued_turn`'s answer: what of *records* and of the messages
    from other sessions was already taken before this turn (as a prompt of
    its own, or into a turn: Claude Code wrote either down), and so no
    longer narrows it. Counted per text, oldest first, as its queue is."""
    attached: dict = {}
    removed: dict = {}
    for op in ops:
        if op.get("type") == "attachment":
            att = op.get("attachment")
            if (isinstance(att, dict) and att.get("type") == "queued_command"
                    and _origin_kind(att)[0] in _LOCAL_KINDS):
                sha = prompt_sha(att.get("prompt"))
                attached[sha] = attached.get(sha, 0) + 1
        elif op.get("operation") == "remove" and op.get("reason") == _ABSORBED:
            sha = prompt_sha(op.get("content"))
            removed[sha] = removed.get(sha, 0) + 1
    gone: dict = {}
    for sha in {*attached, *removed, *before}:
        gone[sha] = (before.count(sha)
                     + max(attached.get(sha, 0), removed.get(sha, 0)))
    left = []
    for r in records:
        if gone.get(r.get("sha"), 0) > 0:
            gone[r["sha"]] -= 1
        else:
            left.append(r)
    # The same text sent twice, by people with different rights: which of
    # them this is cannot be told, so every one left counts for the turn.
    mine = [r for r in left if r.get("sha") in own]
    counts = {sha: own.count(sha) for sha in own}
    waiting = []
    for r in left:
        if counts.get(r.get("sha"), 0) > 0:
            counts[r["sha"]] -= 1
        else:
            waiting.append(r)
    _shas, _queued, absorbed = _taken_peers(ops)
    peers_gone = {sha: peer_rows.count(sha) for sha in peer_rows}
    for sha, seen in absorbed.items():
        peers_gone[sha] = peers_gone.get(sha, 0) + seen["count"]
    peers = []
    base = snap.get("peer")
    if isinstance(base, dict) and peers_gone.get(base.get("body_sha256"), 0) > 0:
        peers_gone[base["body_sha256"]] -= 1  # the turn before's own message
    for j in snap.get("joined_peers") or ():
        if not isinstance(j, dict):
            continue
        if peers_gone.get(j.get("body_sha256"), 0) > 0:
            peers_gone[j["body_sha256"]] -= 1
        else:
            peers.append(j)
    return {"own": mine, "waiting": waiting, "peers": peers}


def _queued_row_wait() -> None:
    """One step of :func:`_wait_for_own_turn` (a seam for the tests)."""
    time.sleep(SELF_ROW_WAIT_STEP)


def _later_continuations(path, snap: dict) -> list[str]:
    """The texts of the task notifications and background agents' messages
    since the turn before *snap*'s (a queued message's own) ended, as a
    prompt of their own or taken into it (its attachment or its queue line,
    either is enough): an earlier turn's task may be what reports
    (:func:`aipager.policy_snapshot.narrow_for_continuation`)."""
    start = snap.get("reports_from")
    if not path or not isinstance(start, int) or isinstance(start, bool) or start < 0:
        return []
    out = []
    try:
        for _at, _end, what, entry, _raw in _turn_rows(path, start, os.stat(path).st_size):
            text = ""
            if what == "unreadable":
                # It may have been one: a notification that names no task
                # holds the session to every earlier turn's rights.
                out.append(_TASK_NOTIFICATION_PREFIX)
                continue
            if what == "user":
                text = _user_text(entry)
            elif what == "queue" and entry.get("type") == "attachment":
                att = entry.get("attachment")
                if isinstance(att, dict) and att.get("type") == "queued_command":
                    text = att.get("prompt")
            elif (what == "queue" and entry.get("operation") == "remove"
                    and entry.get("reason") == _ABSORBED):
                text = entry.get("content")
            if isinstance(text, str) and (
                    text.lstrip().startswith(_TASK_NOTIFICATION_PREFIX)
                    or agent_message_sender(text) is not None):
                out.append(text)
    except (OSError, ValueError):
        return []
    return out


def _with_own_turn(session: str, early, data: dict):
    """*early*, or the snapshot of this turn's own message, written, when
    the transcript proves that a message queued behind the turn before
    started this turn (:func:`_queued_turn`). Main thread only: a background
    agent keeps to its own pin and the snapshot as it stands. Never
    read-only (:func:`_read_only`), never for a snapshot that has the
    owner's rights already (nothing could be given back). When this call's
    own row is not written yet, it says so (``own_turn_unwritten``): refused,
    the call waits for it (:func:`_wait_for_own_turn`)."""
    if not isinstance(early, dict) or data.get("agent_id") or _read_only():
        return early
    path = data.get("transcript_path")
    if (queued_records(early) is not None
            and not (early.get("bypass_safety") is True and early.get("root") is None)):
        early = _own_turn_begun(session, early, path, data.get("tool_use_id"))
    if isinstance(early, dict) and isinstance(early.get("earlier_turns"), dict):
        reports = _later_continuations(path, early)
        for text in reports:
            narrow_for_continuation(session, text, path)
        if reports:
            early = _readable_snapshot(session)
    return early


def _own_turn_begun(session: str, early: dict, path, tool_use_id):
    found, written = _queued_turn(path, early, tool_use_id)
    if found is None and not written and isinstance(tool_use_id, str):
        _cur["info"]["own_turn_unwritten"] = {"decided_from": early.get("turn_start_size")}
    if found is None or not found["own"]:
        return early
    with snapshot_lock(session, timeout=5.0) as held:
        if not held:
            return early
        cur = read_snapshot(session)
        if not isinstance(cur, dict):
            return early
        if queued_records(cur) is None:
            return cur  # another call did it, or a reload took it away
        found, _written = _queued_turn(path, cur, tool_use_id)
        if found is None or not found["own"]:
            return cur
        # The next message's row can only come after this one's.
        new = own_turn_snapshot(cur, found["own"], found["waiting"],
                                found["peers"], found["start"] + 1,
                                found["reports_from"],
                                typed_before=found["typed_before"])
        write_merged_snapshot(session, new)
        record_own_turn(session, found["own"], found["waiting"])
        return new


def _wait_for_own_turn(data: dict, decided_from) -> bool:
    """A call was refused, and its own row is not in the transcript yet:
    Claude Code writes its rows around a turn's first tool call. Wait for
    them a moment. True once they show that a queued message's own turn
    began, or once another call of that turn, made in parallel, has found so
    (the snapshot is no longer for the turn that began at *decided_from*):
    the call is then decided again."""
    session = data.get("session", "")
    waited = 0.0
    while waited < QUEUED_ROW_WAIT_SECONDS:
        _queued_row_wait()
        waited += SELF_ROW_WAIT_STEP
        snap = _readable_snapshot(session)
        if isinstance(snap, dict) and snap.get("turn_start_size") != decided_from:
            return True
        if queued_records(snap) is None:
            return False
        found, written = _queued_turn(data.get("transcript_path"), snap,
                                      data.get("tool_use_id"))
        if found is not None:
            return bool(found["own"])
        if written:
            return False
    return False


def _strictest(rules: list[dict]) -> dict:
    return safety_rules(merge_snapshots(
        [{**r, "queued_at": float("-inf")} for r in rules]))


#: The last :func:`_classify_turn` result, keyed by the transcript's path,
#: size, mtime and inode and the bodies asked about: one hook process makes
#: one decision, which reads the origin through :func:`_origin_from_transcript`
#: (the seam tests patch) and the rest from the same scan.
_SCAN_CACHE: dict = {}


def _classify_turn(path: str | None, note_bodies=()) -> dict:
    key = None
    if path:
        try:
            st = os.stat(path)
            bodies = (tuple(b for b in note_bodies if isinstance(b, str))
                      if isinstance(note_bodies, (list, tuple)) else ())
            key = (str(path), st.st_size, st.st_mtime_ns, st.st_ino, bodies)
        except OSError:
            key = None
    if key is not None and key in _SCAN_CACHE:
        return _scan_copy(_SCAN_CACHE[key])
    result = _classify_turn_uncached(path, note_bodies)
    if key is not None:
        _SCAN_CACHE.clear()
        _SCAN_CACHE[key] = result
        return _scan_copy(result)
    return result


def _scan_copy(scan: dict) -> dict:
    return {**scan, "peer_enqueues": list(scan["peer_enqueues"]),
            "peer_queued": list(scan.get("peer_queued") or ()),
            "notices": list(scan["notices"]),
            "peer_absorbed": {k: {"count": v["count"],
                                  "origins": [dict(o) for o in v["origins"]]}
                              for k, v in (scan.get("peer_absorbed") or {}).items()}}


def _fire_origin(out: dict, entry: dict) -> dict:
    """A scheduled prompt of this session firing (``turnOrigin:
    "scheduled"``, computed by Claude Code, or a ``scheduled-trigger``
    notification) governs its own turn: origin ``scheduled``, never the
    turn before it (that one may have been typed in the terminal)."""
    out["origin"], out["entry_origin"] = "scheduled", {"text": _user_text(entry)}
    return out


def _classify_turn_uncached(path: str | None, note_bodies=()) -> dict:
    """One backward pass to the prompt that governs this turn.

    Returns ``{"origin", "entry_origin", "peer_enqueues", "untrusted"}``:

    - ``origin``: ``telegram`` / ``terminal`` as before (marker, slash
      command named by a Telegram body, roadmap 8.74), ``peer`` for a
      message from another session, ``channel`` for an MCP channel push,
      ``foreign`` for any other input from outside the session,
      ``scheduled`` for this session's own scheduled prompt firing
      (``entry_origin["text"]``: its text).
      Fail-closed ``telegram`` when unreadable or when no prompt is found.
    - ``entry_origin``: the governing entry's recorded origin (for a peer:
      its kernel-verified pid, start time and body).
    - ``peer_enqueues``: the body hashes of messages from another session
      queued AFTER the governing prompt and taken out of Claude Code's
      queue since, i.e. joined into this turn (:func:`_taken_peers`; one
      still waiting there is not).
    - ``peer_queued``: the body hashes of those queued after it and still
      waiting there (narrow the turn, claim nothing).
    - ``peer_absorbed``: body hash -> recorded origin of each one Claude
      Code recorded as absorbed into this turn.
    - ``untrusted``: a continuation recorded as text from outside the
      session (a ``task-notification`` with a bridge ``subkind``) came
      after it.
    - ``notices``: the texts of Claude Code's notices about other sessions
      since the last turn that ended, newest first (:func:`_notice_rights`).
    (A turn a scheduled prompt may have started is read from its own bytes
    instead: :func:`_turn_region`.)

    Tool results, compact summaries and other meta entries are passed
    over as before (8.51), and so are the row of an interrupt
    (:func:`_is_interrupt`) and this session's own continuations
    (``<task-notification>``)."""
    ops: list[dict] = []
    out = _classify_back(path, note_bodies, ops)
    out["untrusted"] = out["untrusted"] or _outside_absorbed(ops)
    (out["peer_enqueues"], out["peer_queued"],
     out["peer_absorbed"]) = _taken_peers(ops[::-1])
    return out


def _unreadable_origin(out: dict) -> dict:
    """A line before the turn's prompt could not be read (roadmap 8.175):
    it may have been input from outside the session, so the turn is held to
    what such input gets."""
    out["origin"], out["untrusted"] = "foreign", True
    return out


def _classify_back(path: str | None, note_bodies, ops: list) -> dict:
    """:func:`_classify_turn_uncached`'s backward pass. Collects into *ops*
    (newest first) what the turn's queue did after its governing prompt:
    every ``queue-operation`` line and every message Claude Code recorded
    as absorbed (a ``queued_command`` attachment)."""
    out = {"origin": "telegram", "entry_origin": {}, "peer_enqueues": [],
           "untrusted": False, "notices": []}
    if not path:
        return out
    ended = False  # the turn before the current one was reached
    last = True    # the last line, which may still be being written
    try:
        for raw in _iter_raw_lines_reversed(path):
            first, last = last, False
            if transcript_io.is_unreadable(raw):
                return _unreadable_origin(out)
            ended = ended or _is_turn_end(raw)
            if not _needs_parse(raw, sticky=False):
                continue
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                if first:
                    continue
                return _unreadable_origin(out)
            etype = entry.get("type")
            if etype in ("queue-operation", "attachment"):
                ops.append(entry)
                continue
            if etype != "user":
                continue
            if _is_tool_result(entry):
                continue
            kind, origin = _origin_kind(entry)
            if _own_agent(origin):
                continue  # this session's own background agent: the job's
            if kind == "peer":
                out["origin"], out["entry_origin"] = "peer", origin
                return out
            if kind == "task-notification":
                if _foreign_notification(origin):
                    out["untrusted"] = True
                elif origin.get("subkind") == "scheduled-trigger":
                    return _fire_origin(out, entry)
                continue
            if kind not in _LOCAL_KINDS:
                # An MCP channel push, a remote caller, a plugin's prompt, a
                # kind this code does not know: never the session's own.
                out["origin"] = "channel" if kind == "channel" else "foreign"
                out["entry_origin"] = origin
                return out
            if _scheduled_fire(entry):
                return _fire_origin(out, entry)
            if _is_notice_row(entry):
                if not ended and entry.get("isSidechain") is not True:
                    out["notices"].append(_user_text(entry))
                continue
            if _is_injected(entry):
                continue
            if _is_interrupt(entry):
                ended = True
                continue
            text = _user_text(entry)
            if text.lstrip().startswith(_TASK_NOTIFICATION_PREFIX):
                continue
            if not text:
                out["origin"] = "terminal"
                return out
            for block_line in text.split("\n"):
                if block_line.lstrip().startswith(peer_auth.TELEGRAM_MARKER):
                    out["origin"] = "telegram"
                    return out
            if _command_from_telegram(text, note_bodies):
                out["origin"] = "telegram"
                return out
            out["origin"] = "terminal"
            return out
    except OSError:
        ops.clear()
        return {"origin": "telegram", "entry_origin": {}, "peer_enqueues": [],
                "untrusted": False, "notices": []}
    return out


#: The ``remove`` reason Claude Code writes for a queued message it took
#: into the running turn.
_ABSORBED = "absorbed_mid_turn"


def _outside_absorbed(ops: list[dict]) -> bool:
    """Whether a message Claude Code took into the running turn (its
    ``queued_command`` attachment) is recorded as input from outside this
    session: a channel push, a remote prompt, a relayed notification. The
    prompt hook sees only its text, which reads like something typed in the
    terminal. (One from another session is :func:`_taken_peers`'.)"""
    for entry in ops:
        att = entry.get("attachment") if entry.get("type") == "attachment" else None
        if not (isinstance(att, dict) and att.get("type") == "queued_command"):
            continue
        kind, origin = _origin_kind(att)
        if kind in _LOCAL_KINDS or kind == "peer" or _own_agent(origin):
            continue
        if kind != "task-notification" or _foreign_notification(origin):
            return True
    return False


def _taken_peers(ops: list[dict]) -> tuple[list[str], list[str], dict]:
    """What the queue lines and attachments *ops* (in file order) of a turn
    say about messages from another session: ``(peer_enqueues,
    peer_queued, peer_absorbed)``.

    ``peer_enqueues``: the body hashes of those Claude Code took out of its
    queue, in the order queued, read as
    :func:`aipager.transcript.read_still_queued` reads the queue (a
    ``remove`` naming one takes it; a ``dequeue``, a bare ``remove``,
    ``popAll`` or an operation not known takes every one before it), plus
    any recorded as absorbed: they joined the turn, and their receipts are
    claimed for it.

    ``peer_queued``: the body hashes of those still waiting in the queue
    (no fate written yet). Claude may not have seen one yet, or may be
    running it as the next turn whose lines are not written yet: the turn
    is narrowed by its rights all the same, but its receipt stays for the
    turn that takes it in (it may be its own).

    ``peer_absorbed``: body hash -> ``{"count", "origins"}`` for those
    positively absorbed into this turn: how many times a message of that
    body was (a ``queued_command`` attachment with a peer origin and its
    ``remove`` with reason ``absorbed_mid_turn`` are one absorption, so the
    larger of the two counts), and the origins the attachments recorded
    (each with its verified sender pid)."""
    queued: list[str] = []
    shas: list[str] = []
    attached: dict = {}
    removed: dict = {}

    def sha_of(content) -> str | None:
        env = peer_auth.parse_envelope(content)
        if env is None:
            return None
        body = env.get("body")
        return peer_auth.body_sha256(body) if isinstance(body, str) else ""

    def take(content) -> str | None:
        sha = sha_of(content)
        if sha is not None:
            shas.append(sha)
        return sha

    for entry in ops:
        if entry.get("type") == "attachment":
            att = entry.get("attachment")
            if not (isinstance(att, dict) and att.get("type") == "queued_command"):
                continue
            origin = att.get("origin")
            if not (isinstance(origin, dict) and origin.get("kind") == "peer"):
                continue
            if _own_agent(origin):
                continue  # this session's own background agent
            body = origin.get("body")
            sha = (peer_auth.body_sha256(body) if isinstance(body, str)
                   else sha_of(att.get("prompt")))
            sha = sha or ""
            shas.append(sha)
            if sha:
                attached.setdefault(sha, []).append(dict(origin))
            continue
        operation = entry.get("operation")
        content = entry.get("content")
        if operation == "enqueue":
            queued.append(content if isinstance(content, str) else "")
        elif operation == "remove" and isinstance(content, str) and content:
            if content in queued:
                queued.remove(content)
                sha = take(content)
                if sha and entry.get("reason") == _ABSORBED:
                    removed[sha] = removed.get(sha, 0) + 1
        else:
            for content in queued:
                take(content)
            queued.clear()
    waiting = [sha for sha in (sha_of(c) for c in queued) if sha is not None]
    absorbed = {sha: {"count": max(len(attached.get(sha, ())), removed.get(sha, 0)),
                      "origins": attached.get(sha, [])}
                for sha in {*attached, *removed}}
    return shas, waiting, absorbed


def _origin_from_transcript(path: str | None, note_bodies=()) -> str:
    """`"telegram"` if the governing user prompt carries the marker on
    ANY line of its (possibly multi-block) text, else `"terminal"`.
    Fail-closed to `"telegram"` when unreadable.

    Streams the transcript from EOF backwards and short-circuits on the
    last genuine user *prompt* — tool-result entries (also
    ``type:"user"``) are skipped. Without that skip, every tool call
    after the first in a turn would see a marker-less tool_result as the
    "last user message" and be misread as terminal → a safety bypass.

    Checking every line (not just the first) matters once Claude can
    batch several queued Telegram messages into one prompt (design.md
    "queue handoff"): the marker line ``_inject_prompt`` prepends is only
    guaranteed to be the first line of THAT message's own text, which
    can land anywhere in the concatenated ``_user_text`` once several
    messages' bodies are joined — checking only line 1 would misread a
    Telegram-originated batch as terminal (a safety bypass) whenever the
    marker isn't in the very first block.

    A governing prompt with no marker that is a Claude Code slash-command
    record (``<command-name>/x</command-name>``) is Telegram when
    ``note_bodies`` (the canonical snapshot's ``note_bodies``: the
    Telegram messages its UserPromptSubmit consumed) holds a body whose
    first token is ``/x`` (roadmap 8.74; prompt-type commands fire that
    hook, 8.37). A slash command is typed raw, so before this a
    restricted member's ``/deliver …`` ran as an unrestricted terminal
    prompt. Any other markerless prompt stays terminal. Pure: the caller
    reads the snapshot. A message from another session or an MCP channel
    push reads as ``peer`` / ``channel`` (:func:`_classify_turn`), never
    terminal.
    """
    return _classify_turn(path, note_bodies)["origin"]


def _command_from_telegram(text: str, note_bodies) -> bool:
    """True when ``text`` is a markerless prompt one of ``note_bodies``
    sent: a slash-command record (``<command-name>/x``) and a body whose
    first whitespace token is exactly ``/x``, a plain prompt equal to a
    body (slash text Claude Code took as a plain prompt, e.g. a path), or a
    prompt that holds a whole marked body anywhere: aipager typed the
    message onto text that was already in Claude Code's input box, so its
    marker opens no line (a draft at the terminal lifted a member's limits
    this way, 2026-12-29).
    Malformed bodies (not a list of strings) are ignored; a match makes
    the prompt Telegram, which can only add rules, never remove them."""
    if not isinstance(note_bodies, (list, tuple)):
        return False
    bodies = [b for b in note_bodies if isinstance(b, str) and b.strip()]
    if not bodies:
        return False
    names = {m.group(1) for m in _COMMAND_NAME.finditer(text)}
    whole = text.strip()
    plain = invisible.without_context_dependent(text)
    for body in bodies:
        if body.strip() == whole:
            return True
        if (peer_auth.TELEGRAM_MARKER in body
                and invisible.without_context_dependent(body).strip() in plain):
            return True
        first = body.split(None, 1)
        if first and first[0] in names:
            return True
    return False


def _turn_already_blocked(path: str | None, own_peer_sha: str | None = None, *,
                          held: tuple = ()) -> bool:
    """True if a tool call in the **current turn** was already blocked by
    the safety policy.

    Streams from EOF backwards: returns True the moment we encounter a
    tool_result carrying the deny marker, and returns False the moment
    we cross the governing user prompt (anything before it belongs to a
    prior turn and doesn't count). This makes a block *sticky* for the
    rest of the turn — once one tool is denied, every later tool call
    is denied too — so an agent can't dodge a pattern with a reworded
    command (e.g. a glob). Per-turn only: a fresh user prompt clears it.

    Input from outside the session is not a boundary ("peer message
    authority"): another session's message absorbed into the turn must not
    clear its block. Only the message that started this very turn
    (*own_peer_sha*, the snapshot's own peer check) is.

    A wake-up of the job (a task notification, a background agent's message
    to the main thread) goes on the turn before it, so a block before it
    holds, except one in the turn of a wake-up a report held to stricter
    rules than the job's (*held*: :func:`aipager.policy_snapshot.held_wake_mark`
    of each): that refusal ends with its turn. A block in the current turn
    always holds. (Claude Code writes such a row only where a wake-up starts
    a turn, never inside one.)
    """
    if not path:
        return False
    current = True      # still reading the current turn's own rows
    seen = False        # a block since the last wake-up row passed
    last = True         # the last line, which may still be being written
    try:
        for raw in _iter_raw_lines_reversed(path):
            first, last = last, False
            if transcript_io.is_unreadable(raw):
                return True     # it may have been a block: the stricter answer
            if not _needs_parse(raw, sticky=True):
                continue
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                if first:
                    continue
                return True
            if _is_block(entry):
                if current or not held:
                    return True
                seen = True
                continue
            if entry.get("type") == "user" and not _is_tool_result(entry):
                kind, origin = _origin_kind(entry)
                wake = None
                if kind == "peer":
                    if own_peer_sha is not None and _peer_sha(origin) == own_peer_sha:
                        return seen  # the message that started this turn
                    if not (held and _own_agent(origin)):
                        continue  # joined the turn: its block stays
                    wake = "agent:" + origin["senderTaskId"]
                elif kind == "task-notification" or (
                        kind in _LOCAL_KINDS and _user_text(entry).lstrip().startswith(
                            _TASK_NOTIFICATION_PREFIX)):
                    # A continuation entry is not the prior-turn boundary —
                    # the sticky block (if any) survives across it, exactly
                    # as it survives a PreToolUse/PostToolUse pair within
                    # the same turn. Keep scanning backward.
                    if not held:
                        continue
                    wake = _wake_fingerprint(_user_text(entry))
                elif kind not in _LOCAL_KINDS:
                    continue  # outside input never ends the block
                elif _is_injected(entry):
                    continue  # not a turn boundary (8.51)
                if wake is not None:
                    # The rows read since belong to this wake-up's turn.
                    if seen and wake not in held:
                        return True
                    current, seen = False, False
                    continue
                return seen  # crossed into the prior turn; stop scanning
    except OSError:
        return seen
    return seen


_TELEGRAM_MARKER_BYTES = peer_auth.TELEGRAM_MARKER.encode()


def telegram_in_turn(path: str | None) -> bool:
    """Whether the current turn of the transcript at *path* carries
    aipager's Telegram marker: its governing prompt, or a message queued
    into it (a Telegram message joining a running turn). For a session
    with no aipager name, whose tool calls aipager otherwise leaves alone
    (``notify_hook``): only aipager types that marker, so a session of
    aipager's own that lost its name is still checked.

    Streams back from the end to the turn's start: a prompt from this
    session (typed or Telegram's), a scheduled fire, or input from outside
    (another session, a channel push). Compact summaries, meta entries and
    the session's own continuations and agents are passed over, as the
    turn's own scan does. True when the transcript is missing or cannot
    be read, or no turn start is found in it (the turn's own scan reads
    such a turn as Telegram's): checked as before, never left alone on a
    guess."""
    if not isinstance(path, str) or not path:
        return True
    last = True         # the last line, which may still be being written
    try:
        for raw in _iter_raw_lines_reversed(path):
            first, last = last, False
            if transcript_io.is_unreadable(raw):
                return True     # cannot be told: checked
            if not (_needs_parse(raw, sticky=False) or _TELEGRAM_MARKER_BYTES in raw):
                continue
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                if first:
                    continue
                return True
            if not isinstance(entry, dict):
                continue
            etype = entry.get("type")
            if etype == "queue-operation":
                content = entry.get("content")
                if (entry.get("operation") == "enqueue" and isinstance(content, str)
                        and _has_marker_line(content)):
                    return True
                continue
            if etype != "user" or _is_tool_result(entry):
                continue
            text = _user_text(entry)
            if _has_marker_line(text):
                return True
            kind, origin = _origin_kind(entry)
            if _own_agent(origin) or (kind == "task-notification"
                                      and origin.get("subkind") != "scheduled-trigger"):
                continue  # the job's own, or a relayed continuation
            if kind not in _LOCAL_KINDS or _scheduled_fire(entry):
                return False  # the turn started with outside input or a fire
            if (_is_injected(entry) or _is_interrupt(entry)
                    or text.lstrip().startswith(_TASK_NOTIFICATION_PREFIX)):
                continue
            return False  # a prompt with no marker started the turn
    except OSError:
        return True
    return True  # no turn start found


def _has_marker_line(text: str) -> bool:
    return any(ln.lstrip().startswith(peer_auth.TELEGRAM_MARKER)
               for ln in text.split("\n"))


def _user_text(entry: dict) -> str:
    """Extract the user message text from a transcript entry.

    Concatenates EVERY text block, not just the first. When Claude
    batches several queued messages into one prompt (design.md "queue
    handoff" — the actual batching format is a confirmed unknown, see
    intent.md), the resulting ``content`` can carry multiple text blocks
    — one per original message — rather than a single one. Returning
    only the first would silently drop the marker line whenever it
    isn't in that first block, misreading a Telegram-originated turn as
    terminal (a safety bypass). Blocks are joined with ``"\\n"`` so
    ``_origin_from_transcript``'s per-line scan still finds a marker
    that started a block, wherever in the batch it landed.
    """
    msg = entry.get("message", entry)
    content = msg.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


# Claude Code's per-uid temp root, where every session gets
# ``<root>/<encoded project dir>/<session id>/scratchpad``.
_ENCODED_DIR_MAX = 200  # Claude Code hashes longer names; not derivable


def _claude_temp_root() -> str:
    """``<temp dir>/claude-<uid>`` as Claude Code 2.1.283 builds it: the
    temp dir is ``$CLAUDE_CODE_TMPDIR``, else Node's ``os.tmpdir()``
    (``$TMPDIR``, else ``/tmp`` — on macOS ``$TMPDIR`` is under
    ``/var/folders``). The hook inherits Claude Code's environment."""
    base = (os.environ.get("CLAUDE_CODE_TMPDIR")
            or os.environ.get("TMPDIR") or "/tmp").rstrip("/") or "/"
    return os.path.join(base, f"claude-{os.getuid()}")


def _scratch_root(cwd: str | None, session_id) -> str:
    """The session's own Claude Code temp directory when it can be
    derived from the payload (project dir encoded as Claude Code does:
    every non-alphanumeric character becomes ``-``), else the per-uid
    root that holds it."""
    root = _claude_temp_root()
    if cwd and isinstance(session_id, str) and re.fullmatch(
        r"[A-Za-z0-9-]+", session_id,
    ):
        enc = re.sub(r"[^A-Za-z0-9]", "-", cwd)
        if len(enc) <= _ENCODED_DIR_MAX:
            return f"{root}/{enc}/{session_id}"
    return root


def _cwd_is_wide(cwd: str | None) -> bool:
    """The session runs in ``/``, the home folder or a folder above it
    (roadmap 8.79): its folder is then no project a confined turn may
    write or search in."""
    return bool(cwd) and os.path.isabs(cwd) and safety.is_wide_folder(cwd)


def _write_roots(cwd: str | None, session_id,
                 wide: bool | None = None) -> tuple[str, ...]:
    """Where a confined turn may write (and search): the session's cwd
    (when the payload carries one — none means scratchpad only, fail
    closed) and its scratchpad. A cwd that is ``/``, the home folder or
    an ancestor of it is left out (roadmap 8.79): with it, "the project"
    would be the whole home folder, shell startup files and
    ``~/.ssh/authorized_keys`` included. The scratchpad stays. ``wide``:
    :func:`_cwd_is_wide` already worked out by the caller."""
    if wide is None:
        wide = _cwd_is_wide(cwd)
    roots = [cwd] if cwd and os.path.isabs(cwd) and not wide else []
    roots.append(_scratch_root(cwd, session_id))
    return tuple(roots)


def _root_bounds(cwd: str | None, session_id, root: str, confined: bool,
                 wide_cwd: bool, readable: tuple[str, ...] = (),
                 ) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """A turn held to a members' root folder (*root*: a path, or
    ``safety.ROOT_SENTINEL`` when two roots that do not nest were merged):
    ``(write_roots, home_read_roots, root_cwd)``.

    - The session folder counts only when it is absolute, not wide and
      inside the root (any such folder under the sentinel).
    - Confined: writes in that folder and the scratchpad, as before.
      Unconfined (a custom role with ``bypass_role_denies`` but no
      ``can_manage``): writes and searches anywhere in the root (the
      session folder under the sentinel) and the scratchpad.
    - Reads under the home folder: the root (the session folder under
      the sentinel), the scratchpad and *readable* (the reply file).
    - ``root_cwd``: a confined turn whose session folder is outside the
      root, so its deny reasons say why."""
    scratch = _scratch_root(cwd, session_id)
    wide = wide_cwd if confined else _cwd_is_wide(cwd)
    usable = bool(cwd) and os.path.isabs(cwd) and not wide
    sentinel = root == safety.ROOT_SENTINEL
    allow = _send_root(cwd, root, confined, wide_cwd)
    cwd_ok = usable and (sentinel or safety.under_root(cwd, root))
    if confined:
        write_roots = ((cwd,) if cwd_ok else ()) + (scratch,)
    else:
        write_roots = ((allow,) if allow else ()) + (scratch,)
    home_read_roots = ((allow,) if allow else ()) + (scratch,) + tuple(readable)
    root_cwd = confined and usable and not cwd_ok
    return write_roots, home_read_roots, root_cwd


def _send_root(cwd: str | None, root: str, confined: bool,
               wide_cwd: bool) -> str | None:
    """The one folder a turn held to a members' root may send files from:
    the root with symlinks resolved, or under the sentinel (two roots that
    do not nest) the session folder when it is usable, else None (nothing
    may be sent). Unlike the read bound it has no scratchpad and no
    exception for paths outside the home folder."""
    wide = wide_cwd if confined else _cwd_is_wide(cwd)
    usable = bool(cwd) and os.path.isabs(cwd) and not wide
    if root == safety.ROOT_SENTINEL:
        return cwd if usable else None
    return safety._realpath(root)


def _send_refusal_list(refusals) -> list[dict]:
    """Each refused file as the hook reports it to the daemon (for the
    audit): the path as given, the code and the English why."""
    return [{"path": r.shown, "code": r.code, "reason": r.why}
            for r in refusals]


def _send_root_block(data: dict, root: str, confined: bool,
                     wide_cwd: bool) -> dict | None:
    """A member's SendUserFile of a file outside its root: the soft
    refusal naming each such file, else None."""
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    refusals = send_check.root_refusals(
        data.get("tool_input") or {}, cwd,
        _send_root(cwd, root, confined, wide_cwd))
    if not refusals:
        return None
    return {"tool": send_check.SEND_TOOL,
            "reason": send_check.refusal_reason(refusals), "soft": True,
            "send_refusals": _send_refusal_list(refusals)}


def _sticky_halt(data: dict, scan: dict, info: dict,
                 tool_name: str) -> dict | None:
    """Sticky turn-block: if any tool was already blocked this turn, deny
    everything else until the next user prompt — no pattern-dodging
    workarounds (the agent will otherwise reword the command to evade
    the specific matcher). ``None`` when the turn was not blocked."""
    own = info.get("snapshot")
    own_peer = own.get("peer") if isinstance(own, dict) else None
    own_sha = (own_peer.get("body_sha256")
               if isinstance(own_peer, dict) else None)
    # One argument unless this turn is another session's message or one a
    # report held: the scan's seam keeps its one-argument form (tests swap
    # in an oracle).
    held = tuple(held_wakes(own))
    if (scan["blocked"] if "blocked" in scan
            else _turn_already_blocked(data.get("transcript_path"), own_sha, held=held)
            if held
            else _turn_already_blocked(data.get("transcript_path"), own_sha)
            if isinstance(own_sha, str)
            else _turn_already_blocked(data.get("transcript_path"))):
        if info.get("peer_waiting") or info.get("loop_waiting"):
            # The message that started this turn is not in the transcript
            # yet, so the scan may be reading the previous turn's block.
            return {"tool": tool_name, "reason": peer_auth.SOFT_DENY_REASON,
                    "soft": True}
        return {
            "tool": tool_name,
            "reason": ("session halted - a prior tool call this turn was "
                       "blocked by safety policy; start a new request"),
        }
    return None


def _bypass_root_violation(rules: dict, data: dict, session) -> str | None:
    """A ``bypass_safety`` turn held to a members' root folder (``root``
    in *rules*: a custom role with ``bypass_safety`` but no
    ``can_manage``): its file tools write and search only in the root and
    the scratchpad, read in the home folder only there (and the session's
    own reply file), and never touch a no-access path of its snapshot
    (the floor and every other scope's root). ``None`` with no root: the
    owner's bypass, unchanged."""
    root = rules.get("root")
    if root is None:
        return None
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    readable = (str(reply_context_path(session)),) if session else ()
    # A session whose folder is outside the root is not this role's: as
    # for a built-in ``user``, it writes and searches only in the
    # scratchpad there, and its deny reasons say so.
    elsewhere = (bool(cwd) and os.path.isabs(cwd) and not _cwd_is_wide(cwd)
                 and root != safety.ROOT_SENTINEL
                 and not safety.under_root(cwd, root))
    write_roots, home_read_roots, root_cwd = _root_bounds(
        cwd, data.get("session_id"), root, elsewhere, False, readable)
    return safety.path_violation(
        data.get("tool_name", ""), data.get("tool_input", {}) or {},
        tuple(rules.get("deny_paths_no_access", ())),
        tuple(rules.get("deny_paths_no_write", ())),
        cwd=cwd, write_roots=write_roots, readable=readable,
        home_read_roots=home_read_roots, root_cwd=root_cwd)


def _bypass_send_root_block(rules: dict, data: dict) -> dict | None:
    """A root-bound ``bypass_safety`` turn's SendUserFile outside its
    root (the strict send bound :func:`_send_root_block`), worked out with
    the same folder rules as :func:`_bypass_root_violation`."""
    root = rules.get("root")
    if root is None:
        return None
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    elsewhere = (bool(cwd) and os.path.isabs(cwd) and not _cwd_is_wide(cwd)
                 and root != safety.ROOT_SENTINEL
                 and not safety.under_root(cwd, root))
    return _send_root_block(data, root, elsewhere, False)


_FAIL_CLOSED_REASON = "this tool call could not be checked, so it was denied"


def fail_closed(data: dict) -> dict | None:
    """The answer when the decision itself failed (an exception — e.g. a
    NUL byte in a path makes ``expanduser`` raise). Deny, unless the
    session's snapshot can be read and grants the owner's bypass: an
    owner's turn keeps working, anyone else's is refused rather than
    let through unchecked (it used to be allowed).

    A SendUserFile is refused (softly, so the turn goes on) for everyone,
    the owner included: its send floor holds for every turn, and a file
    that could not be checked may be one of Claude's credentials.

    The bypass is NOT honoured on a snapshot whose origin must still be
    checked ("peer message authority": a message from another session, a
    pending check, a turn no Telegram message accounts for) nor for a
    background agent pinned to rights without it: those are exactly the
    turns the failed check was about."""
    if data.get("tool_name") == send_check.SEND_TOOL:
        return {"tool": send_check.SEND_TOOL,
                "reason": send_check.SEND_UNCHECKED_REASON, "soft": True}
    try:
        snap = read_snapshot(str(data.get("session") or ""))
    except Exception:
        snap = None
    if (isinstance(snap, dict) and snap.get("bypass_safety") is True
            and snap.get("root") is None   # a root-bound bypass fails closed
            and not marked_for_verification(snap)
            and not verify_origin_flagged(str(data.get("session") or ""))):
        pin = None
        agent_id = data.get("agent_id")
        if agent_id:
            try:
                session = str(data.get("session") or "")
                pin = read_pin(session, agent_id)
                if ((pin is None or (isinstance(pin, dict) and pin.get("pending")))
                        and install_has_members()):
                    pin = {"rules": {}}  # its rights were never settled
                elif agent_message_pins(session, agent_message_keys(
                        session, agent_id, data.get("transcript_path"),
                        launch=pin.get("launch") if isinstance(pin, dict) else None)):
                    pin = {"rules": {}}  # someone sent it a message
            except Exception:
                pin = {"rules": {}}
        if pin is None or (isinstance(pin.get("rules"), dict)
                           and pin["rules"].get("bypass_safety") is True
                           # a root-bound pin fails closed too
                           and pin["rules"].get("root") is None):
            return None
    return {"tool": str(data.get("tool_name") or ""),
            "reason": _FAIL_CLOSED_REASON}


def _readable_snapshot(session) -> dict | None:
    """The session's snapshot when it can be read and is a dict, else
    None. Never raises: it only decides whether the owner short-circuit
    applies, and every failure must leave the old path to fail exactly as
    it did. Looks ``read_snapshot`` up in this module at call time, so a
    test's patch of ``enforce.read_snapshot`` applies here too."""
    try:
        snap = read_snapshot(session)
    except Exception:
        return None
    return snap if isinstance(snap, dict) else None


def decide(data: dict, *, read_only: bool = False) -> dict | None:
    """Return a block descriptor `{tool, reason}` if the PreToolUse call
    must be denied, else None (allow). Pure aside from file reads. Any
    exception while deciding is a deny (:func:`fail_closed`). The rules it
    allowed under and what the hook reports (:func:`decide_full`) are kept
    for :func:`take_decide_extra`.

    *read_only* (a Claude Code background worker that counts for no
    session, ``notify_hook._run_foreign``): take no lock, write nothing
    (snapshot, loop counter, peer receipts) and deny every call the
    writing path denies (:func:`_read_only`)."""
    global _decide_extra
    block, rules, info = decide_full(data, read_only=read_only)
    _decide_extra = (rules, info)
    return block


def decide_nested(data: dict, transcript: str) -> dict | None:
    """:func:`decide`, read-only, for a tool call of a Claude Code that was
    started inside the session (:mod:`aipager.dtach.nested`): held to what
    the session's own running turn may do, since that turn wrote its prompt.
    Its own transcript would read as text typed in the terminal, which has
    no limits: a way around an admin's command rules.

    *transcript* is the session's own; ``""`` when it is not known: then
    the session's snapshot alone decides, as for any turn whose transcript
    cannot be read, except that a turn typed in the terminal stays free.

    The turn that runs NOW decides, not the one that started that Claude:
    one left running into a later turn follows the later one."""
    if data.get("tool_name") == send_check.SEND_TOOL:
        # Nothing it does reaches the daemon: the file would never arrive
        # while that Claude says it was sent.
        return {"tool": send_check.SEND_TOOL, "reason": safety.NESTED_SEND_REASON, "soft": True}
    call = dict(data)
    if transcript:
        call["transcript_path"] = transcript
    else:
        snap = _readable_snapshot(data.get("session", ""))
        if snap is None or not _pure_terminal(snap):
            call["transcript_path"] = ""
    return decide(call, read_only=True)


#: What the last :func:`decide` allowed under and reports, taken once by
#: the hook (:func:`take_decide_extra`).
_decide_extra: tuple = (None, {})


def take_decide_extra() -> tuple:
    """``(rules, info)`` of the last :func:`decide`, once; ``(None, {})``
    when there is none (it raised, or was replaced in a test)."""
    global _decide_extra
    extra, _decide_extra = _decide_extra, (None, {})
    return extra


def decide_full(data: dict, *, read_only: bool = False) -> tuple[dict | None, dict | None, dict]:
    """:func:`decide`, plus what the hook needs besides the answer:
    ``(block, rules, info)``.

    - ``rules``: the rules the call was allowed under (``None`` when
      denied). For a turn typed in the terminal they are
      :data:`aipager.peer_auth.UNRESTRICTED_RULES`. The sender's hook
      writes them into a SendMessage receipt.
    - ``info``: what the hook reports. ``origin`` (the turn's),
      ``context`` (a line for Claude, after a peer check),
      ``peer_resolved`` (for the daemon), and ``snapshot`` (the one
      decided under).

    Never raises: any exception is a :func:`fail_closed` answer."""
    global _decide_error, _cur
    _decide_error = None  # only this call's error, never an earlier one's
    _cur = {"rules": None, "info": {}, "read_only": bool(read_only)}
    if data.get("hook_event_name") != "PreToolUse":
        return None, None, {}
    if data.get("tool_name") == send_check.SEND_TOOL:
        # The send floor and the file checks, before anything that lets
        # an owner's or a terminal turn through unchecked.
        try:
            block = _send_pre_gate(data)
        except Exception as exc:
            _decide_error = exc
            block = fail_closed(data)
        if block is not None:
            return _send_block(data, block), None, _cur["info"]
    try:
        block = _decide(data)
        info = _cur["info"]
        maybe = info.get("own_turn_unwritten")
        if (block is not None and not block.get("soft") and maybe
                and _wait_for_own_turn(data, maybe["decided_from"])):
            # Decided again, for the turn it is really in. What the first
            # decision said to Claude about another session's message
            # (``context``) was about the turn before; the daemon still
            # hears of a check it settled.
            _cur = {**_cur, "rules": None,
                    "info": {k: info[k] for k in ("peer_resolved",) if k in info}}
            block = _decide(data)
    except Exception as exc:
        _decide_error = exc  # for the hook's problem report, after its answer
        block = fail_closed(data)
        # An owner allowed by fail_closed: its rules are the owner's.
        if block is not None and data.get("tool_name") == send_check.SEND_TOOL:
            block = _send_block(data, block)
        return block, (None if block else peer_auth.UNRESTRICTED_RULES), _cur["info"]
    if block is not None and data.get("tool_name") == send_check.SEND_TOOL:
        block = _send_block(data, block)
    return block, (None if block else _cur["rules"]), _cur["info"]


#: How long the check of a guess waits for Claude Code to write whose turn
#: it is (:func:`_turn_unknown`).
GUESS_WAIT_SECONDS = 2.0


def guessed_at(data: dict, calls: list[dict]) -> dict | None:
    """The first of *calls* (Edits Claude Code answered without asking any
    hook) that told this turn something about a file it may not read:
    ``{"tool", "reason", "said", "peer"}`` for the stop, else None.
    ``peer``: the turn is, or may be, another session's.

    Judged as a Read of the same file by the same turn would be: that is
    what the answer stands for, and an Edit that merely missed in a file
    the turn may read says nothing new. Every refusal stops the turn, one
    that would refuse only a Read as well: a refused Read tells nothing,
    this answer is out.

    The row that says whose turn it is can come late. The hook waits for it
    a moment, by reading only: a real decision before it would use up one
    of the calls the turn's own checks may wait for (``PEER_WAIT_CALLS``,
    ``wait_for_loop``), and an honest session would run the rest of its
    turn on the peer floor. Then each guess is decided once: for real when
    the row is there, else read-only, and what is not known is refused."""
    unknown = None
    waited = False
    for call in calls:
        given = call.get("tool_input") if isinstance(call.get("tool_input"), dict) else {}
        path = given.get("file_path") or given.get("notebook_path")
        if not isinstance(path, str) or not path:
            continue
        read = {**{k: v for k, v in data.items() if k != "tool_calls"},
                "hook_event_name": "PreToolUse", "tool_name": "Read",
                "tool_input": {"file_path": path}}
        if not waited:
            waited, unknown = True, _wait_whose_turn(data)
        block, _rules, info = decide_full(read, read_only=unknown is not None)
        if block is None:
            continue
        tool = str(call.get("tool_name"))
        soft = info.get("soft_refusal")
        reason = soft["reason"] if isinstance(soft, dict) else None
        if reason is None and block.get("soft"):
            # Refused for who asks, not for the file: what the strictest
            # rules say of it. Nothing: any turn may read it.
            reason = _reason_under(floor_snapshot(), read, data.get("session"))
            if reason is None:
                continue
        reason = reason or block["reason"]
        if reason.split(" ", 1)[0] == "Read":
            reason = tool + reason[4:]
        return {"tool": tool, "reason": reason, "said": f"{_BLOCK_MARKER}: {reason}",
                "peer": bool(unknown == "peer" or info.get("peer_turn")
                             or info.get("notice_unproven"))}
    return None


def _wait_whose_turn(data: dict) -> str | None:
    """:func:`_turn_unknown`, asked again for up to
    :data:`GUESS_WAIT_SECONDS` while it is unknown."""
    left = GUESS_WAIT_SECONDS
    while True:
        unknown = _turn_unknown(data)
        if unknown is None or left <= 0:
            return unknown
        _guess_nap()
        left -= SELF_ROW_WAIT_STEP


def _turn_unknown(data: dict) -> str | None:
    """What of this turn Claude Code has not written yet: ``"peer"`` (the
    message of another session that started it), ``"loop"`` (the entry of a
    possible /loop fire).
    None when a decision can be made. Reads only."""
    session, path = data.get("session", ""), data.get("transcript_path")
    snap = _readable_snapshot(session)
    if (not isinstance(snap, dict)
            or not data.get("agent_id") and _owners_turn(session, snap, path)):
        return None
    peer = snap.get("peer")
    if isinstance(peer, dict) and peer.get("status") == "pending":
        want, scan = peer.get("body_sha256"), _classify_turn(path)
        there = (scan.get("origin") == "peer"
                 and _peer_sha(scan.get("entry_origin") or {}) == want
                 or _this_absorption(snap, (scan.get("peer_absorbed") or {}).get(want)) is not None)
        return None if there else "peer"
    if data.get("agent_id"):
        return None                  # an agent has its own rights
    if "loop_rules" in snap:
        view = _scheduled_view(session, snap, path, (), adopt=False)
        return "loop" if isinstance(view, tuple) and view[2] else None
    return None


def _guess_nap() -> None:
    """One step of :func:`_wait_whose_turn` (a seam for the tests)."""
    time.sleep(SELF_ROW_WAIT_STEP)


def closed_to_edits(data: dict, calls: list[dict]) -> str:
    """What Claude is told when Claude Code refused one of *calls* for one
    of aipager's own deny rules (``hook_guard.no_edit_rules``), by the
    file's place; ``""`` when none is there (a rule of the user's own)."""
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    for call in calls:
        given = call.get("tool_input") if isinstance(call.get("tool_input"), dict) else {}
        path = given.get("file_path") or given.get("notebook_path")
        if isinstance(path, str) and path and safety.is_never_edited(path, cwd):
            return peer_auth.CLOSED_TO_EDITS_NOTE
    return ""


def _send_pre_gate(data: dict) -> dict | None:
    """SendUserFile's send floor and file checks, for every turn: the
    soft refusal naming each file that may not be sent, else None."""
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    refusals = send_check.check_files(data.get("tool_input") or {}, cwd)
    if not refusals:
        return None
    return {"tool": send_check.SEND_TOOL,
            "reason": send_check.refusal_reason(refusals), "soft": True,
            "send_refusals": _send_refusal_list(refusals)}


def _send_block(data: dict, block: dict) -> dict:
    """A SendUserFile refusal as the hook prints it: soft (Claude reads the
    reason and tells the person; the turn is never halted), with each
    refused file in ``info["send_refusals"]`` for the daemon's audit. The
    one exception is a turn already halted by an earlier block, which
    stays a hard deny like any tool's. A soft answer that is not about the
    files (a peer check still running) is passed on as it is."""
    info = _cur["info"]
    reason = str(block.get("reason") or "")
    if "send_refusals" in block:
        info["send_refusals"] = block["send_refusals"]
        return {k: v for k, v in block.items() if k != "send_refusals"}
    if block.get("soft"):
        if reason == send_check.SEND_UNCHECKED_REASON:
            info["send_refusals"] = _send_file_codes(
                data, send_check.CODE_UNCHECKED, reason)
        return block
    if re.match(safety._SHAPE_HALTED, reason):
        return block
    info["send_refusals"] = _send_file_codes(data, send_check.CODE_TURN_RULES,
                                             reason)
    return {"tool": send_check.SEND_TOOL,
            "reason": send_check.turn_rule_reason(reason), "soft": True}


def _send_file_codes(data: dict, code: str, reason: str) -> list[dict]:
    """Every file of the call, refused for one reason that is not about a
    file of its own (the turn's rules, a check that failed)."""
    try:
        entries = safety.path_targets(send_check.SEND_TOOL,
                                      data.get("tool_input") or {})
    except Exception:
        entries = None
    return [{"path": e if isinstance(e, str) else "", "code": code,
             "reason": reason} for e in (entries or [""])]


#: Filled by :func:`_decide` for the call in progress: the rules it
#: allowed under and what the hook reports. ``_decide`` keeps its old
#: contract (the verdict only), which tests rely on. ``read_only`` is
#: :func:`decide`'s keyword, for the helpers (:func:`_read_only`).
_cur: dict = {"rules": None, "info": {}, "read_only": False}


def _read_only() -> bool:
    """The call in progress may take no lock and write nothing.

    Each writer then answers from what it would have written, never
    looser than the writing path:

    - the bare /loop adoption (:func:`_scheduled_view`, ``adopt=False``)
      decides under the same rights, without writing them;
    - the wait for a /loop's entry (``wait_for_loop``) is skipped: the
      same rules, a refusal hard instead of soft;
    - the pending peer check (:func:`_resolve_pending_peer`) answers None,
      which the caller turns into a soft deny of this call;
    - a guard's narrowing (:func:`_narrow_to`) returns exactly the
      snapshot the locked path would write;
    - unaccounted messages joined from another session
      (:func:`_missed_joins`) deny this call softly, claiming nothing."""
    return _cur.get("read_only") is True


#: :func:`_missed_joins`' answer in read-only mode when messages joined
#: the turn that no check accounted for: their receipts may give less
#: than the peer floor, and claiming one is a write, so the call is
#: refused softly.
_MISSED_READ_ONLY = {"read_only_missed": True}


#: The error the last :func:`decide` failed on (it answers with
#: :func:`fail_closed` and never raises), taken by the hook to report it.
#: Its traceback holds the frames' locals (the tool input): fine in the
#: one-shot hook process; the daemon must never call :func:`decide`.
_decide_error: Exception | None = None


def take_decide_error() -> Exception | None:
    """The error the last :func:`decide` swallowed, once; None if none."""
    global _decide_error
    error, _decide_error = _decide_error, None
    return error


# ---- Messages between sessions ("peer message authority") -----------------

def _peer_sha(origin: dict) -> str | None:
    body = origin.get("body") if isinstance(origin, dict) else None
    return peer_auth.body_sha256(body) if isinstance(body, str) else None


def _as_int(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.isdigit():
        return int(v)
    return None


def _with_floor(rules: dict) -> dict:
    """*rules* with the effective path and command floor added back for a
    turn without the owner's bypass (a receipt's lists are the sender's;
    this machine's policy.yaml additions always apply)."""
    if rules.get("bypass_safety") is True:
        return rules
    floor = safety_floor_lists()
    out = dict(rules)
    for f in ("deny_paths_no_access", "deny_paths_no_write",
              "deny_bash_patterns"):
        out[f] = sorted(set(out.get(f) or []) | set(floor[f]))
    return out


def _driver_of(receipts: list[dict]) -> dict:
    if not receipts:
        return {"class": "unknown", "labels": []}
    d = receipts[0].get("driver")
    return d if isinstance(d, dict) else {"class": "unknown", "labels": []}


def _people_behind(receipts: list[dict], joins: list) -> list[dict]:
    """Whose rights a turn that a message from another session started runs
    with: whoever drove the turns that sent it (a scheduled prompt set up
    here is theirs). Somebody unknown when a receipt names nobody and was
    not typed in a terminal, when there is none, or when a message joined
    whose author is not kept here."""
    ids: list = [None] if joins or not receipts else []
    for r in receipts:
        authors = [a for a in r.get("authors") or ()
                   if isinstance(a, int) and not isinstance(a, bool)]
        if not authors and _driver_of([r]).get("class") != "terminal":
            authors = [None]
        ids += [a for a in authors if a not in ids]
    return [{"user_id": a, "label": "", "role": ""} for a in ids]


#: Tool calls step 0 waits for Claude Code to write the message that
#: started the turn (its transcript is written lazily) before it settles
#: on "not verified".
PEER_WAIT_CALLS = 8


def _resolve_pending_peer(session: str, scan: dict, info: dict, *,
                          at_stop: bool = False) -> dict | None:
    """Step 0: verify the sender of the message that started this turn and
    give the turn exactly its rights. Under the session's snapshot lock,
    so a message joining meanwhile is either already kept apart in
    ``pending_joins`` (merged in below) or joins the result. Returns the
    snapshot to decide under, or None when the lock could not be taken
    (the caller denies this one call softly).

    The transcript may not show the message yet (Claude Code writes it
    lazily): then this call is decided under the peer floor, a refusal is
    soft (``info["peer_waiting"]``), and the check waits, for at most
    :data:`PEER_WAIT_CALLS` calls. *at_stop* (the turn's Stop): no wait, the
    transcript is all there is.

    It may never show it as a turn's prompt: Claude Code absorbed it into
    a turn it was running with no UserPromptSubmit (a /goal continuation),
    while no turn was marked open, so the pick-up took it for a fresh
    turn. When the transcript shows it absorbed into the current turn, it
    joined that turn: resolved at once as a join (:func:`_absorbed_join`).

    A receipt a join of this same message claimed earlier (it was queued
    behind a turn, then ran as its own) still verifies it, by the sender
    process the join recorded (:func:`joined_record_for`).

    Read-only (:func:`_read_only`): None at once, nothing claimed or
    written; the caller denies this call softly."""
    if _read_only():
        return None
    with snapshot_lock(session, timeout=5.0) as held:
        if not held:
            return None
        cur = read_snapshot(session)
        if not isinstance(cur, dict):
            return None
        peer = cur.get("peer")
        if not (isinstance(peer, dict) and peer.get("status") == "pending"):
            return cur  # another tool call resolved it meanwhile
        want_sha = peer.get("body_sha256")
        if (scan.get("origin") != "peer"
                or _peer_sha(scan.get("entry_origin") or {}) != want_sha):
            origin = _this_absorption(cur, (scan.get("peer_absorbed") or {}).get(want_sha))
            if origin is not None:
                return _absorbed_join(session, cur, origin, info)
            # Not written yet: the scan still finds the turn before (a
            # previous message from another session, in a hand-off back
            # and forth, included).
            waited = peer.get("waited") if isinstance(peer.get("waited"), int) else 0
            if not at_stop and waited + 1 < PEER_WAIT_CALLS:
                new = dict(cur)
                new["peer"] = {**peer, "waited": waited + 1}
                write_merged_snapshot(session, new)
                joins = (cur.get("pending_joins")
                         if isinstance(cur.get("pending_joins"), list) else [])
                info["peer_waiting"] = True
                return {**new, **_with_floor(safety_rules(merge_snapshots(
                    [peer_floor_snapshot(), *(j for j in joins if isinstance(j, dict))])))}
        origin = scan.get("entry_origin") if scan.get("origin") == "peer" else {}
        receipts: list[dict] = []
        want = peer.get("body_sha256")
        pid = _as_int(origin.get("verifiedPeerPid")) if origin else None
        start = _as_int(origin.get("verifiedPeerProcStart")) if origin else None
        record = None
        if (origin and isinstance(want, str) and _peer_sha(origin) == want
                and pid is not None):
            receipts = peer_auth.claim_receipts(
                want, pid=pid, start=start, exclude_session=session,
                msg_id=origin.get("msg_id"))
            if not receipts:
                record = joined_record_for(cur, want, pid, start)
        if record is not None:
            rules, status = safety_rules(record["rules"]), record.get("status")
            status = status if status in ("verified", "unverified") else "unverified"
            sender = record.get("sender_session") if status == "verified" else None
            driver = (record.get("driver") if status == "verified"
                      and isinstance(record.get("driver"), dict)
                      else {"class": "unknown", "labels": []})
            via = record.get("via")
        else:
            rules, status = receipt_rules(session, receipts)
            sender = (receipts[0].get("sender_session")
                      if receipts and status == "verified" else None)
            driver = (_driver_of(receipts) if status == "verified"
                      else {"class": "unknown", "labels": []})
            via = receipts[0].get("via") if receipts else None
        joins = cur.get("pending_joins") if isinstance(cur.get("pending_joins"), list) else []
        final = _with_floor(safety_rules(merge_snapshots(
            [rules, *(j for j in joins if isinstance(j, dict))])))
        new = dict(cur)
        new.update(final)
        new["peer"] = {**peer, "status": status, "sender_session": sender,
                       "driver": driver, "via": via}
        new["drivers"] = _people_behind(receipts, joins)
        new["pending_joins"] = []
        new.pop(PRIOR_TURN, None)
        if status == "verified":
            notice = peer_auth.notice_verified(peer_auth.short_session(sender), driver)
        else:
            notice = peer_auth.NOTICE_UNVERIFIED
        new["peer_notice"] = notice
        write_merged_snapshot(session, new)
        info["context"] = notice
        info["peer_resolved"] = {"status": status, "sender_session": sender,
                                 "driver": driver,
                                 "bypass": final.get("bypass_safety") is True}
        return new


def _this_absorption(cur: dict, absorbed) -> dict | None:
    """The recorded origin of the pending message's own absorption into the
    current turn (``{}`` when Claude Code recorded only its ``remove``),
    or None when the transcript cannot show it is this message's: the turn
    the scan reads may be the one before (this message's own entry not
    written yet), and that turn may have taken in an earlier message of the
    same text, from the same or another sender.

    So it counts only when the turn shows more absorptions of the body
    than the replaced turn had accounted for: its own check of the same
    text and its joins, not counting a record of a message still waiting in
    the queue, whose absorption is this one (a waiting message taken in is
    settled at its pick-up, by the next tool call's check, or at the turn's
    end), and, when the attachments name verified senders, one of them is
    the process the message names as its sender."""
    if not isinstance(absorbed, dict):
        return None
    peer = cur.get("peer") if isinstance(cur.get("peer"), dict) else {}
    sha = peer.get("body_sha256")
    prior = cur.get(PRIOR_TURN) if isinstance(cur.get(PRIOR_TURN), dict) else {}
    known = sum(1 for j in prior.get("joined_peers") or ()
                if isinstance(j, dict) and j.get("body_sha256") == sha
                and j.get("queued") is not True)
    prior_peer = prior.get("peer")
    if isinstance(prior_peer, dict) and prior_peer.get("body_sha256") == sha:
        # The replaced turn was this text's own check (resolved or still
        # pending): its absorption is that message's, not this one's.
        known += 1
    if not isinstance(absorbed.get("count"), int) or absorbed["count"] <= known:
        return None
    named = [o for o in absorbed.get("origins") or ()
             if isinstance(o, dict) and _as_int(o.get("verifiedPeerPid")) is not None]
    if not named:
        return {}
    claimed = peer.get("claimed_pid")
    for o in reversed(named):
        if _as_int(o.get("verifiedPeerPid")) == claimed:
            return o
    return None


def _absorbed_join(session: str, cur: dict, origin: dict, info: dict) -> dict:
    """:func:`_resolve_pending_peer` for a message the transcript shows
    absorbed into the current turn (*origin*: what Claude Code recorded for
    it; its verified sender pid when the ``queued_command`` attachment was
    read, else nothing). Called under the session's snapshot lock.

    Its receipts are claimed as a join claims them: from the recorded
    sender process when there is one, else by body hash (a join can only
    narrow), and the snapshot becomes the running turn's joined by the
    message (:func:`aipager.policy_snapshot.join_absorbed_peer`): never
    wider than that turn, nor than the message's proven rights."""
    peer = cur.get("peer") if isinstance(cur.get("peer"), dict) else {}
    sha = peer.get("body_sha256")
    pid = _as_int(origin.get("verifiedPeerPid")) if isinstance(origin, dict) else None
    start = (_as_int(origin.get("verifiedPeerProcStart"))
             if isinstance(origin, dict) else None)
    receipts = peer_auth.claim_receipts(
        sha, pid=pid, start=start, exclude_session=session,
        msg_id=origin.get("msg_id") if isinstance(origin, dict) else None)
    new, rec = join_absorbed_peer(session, cur, receipts)
    write_merged_snapshot(session, new)
    status = rec.get("status")
    driver = (rec.get("driver") if status == "verified"
              and isinstance(rec.get("driver"), dict)
              else {"class": "unknown", "labels": []})
    sender = rec.get("sender_session") if status == "verified" else None
    if status == "verified":
        info["context"] = peer_auth.notice_verified(peer_auth.short_session(sender), driver)
    else:
        info["context"] = peer_auth.NOTICE_UNVERIFIED
    info["peer_resolved"] = {"status": status, "sender_session": sender,
                             "driver": driver,
                             "bypass": new.get("bypass_safety") is True}
    return new


def _peer_accounted(snap: dict, scan: dict) -> bool:
    """True when *snap* already holds the rights of the peer prompt that
    governs this turn: its own resolved check, or a join of the same body
    (a message queued behind a turn, then run as its own turn without a
    UserPromptSubmit)."""
    sha = _peer_sha(scan.get("entry_origin") or {})
    joined = [j for j in snap.get("joined_peers") or () if isinstance(j, dict)]
    if sha is None:
        # No body recorded: nothing ties it to any check. Only the guard's
        # own floor (a record with no body) accounts for it.
        return any(j.get("guard") is True and j.get("body_sha256") is None
                   for j in joined)
    peer = snap.get("peer")
    if (isinstance(peer, dict) and peer.get("status") in ("verified", "unverified")
            and peer.get("body_sha256") == sha):
        return True
    # A record made while the message waited in the queue read its
    # receipts without claiming them: its own turn claims them
    # (:func:`_guard_peer_origin`).
    return any(j.get("body_sha256") == sha and j.get("queued") is not True
               for j in joined)


def _accounted_shas(snap) -> set:
    out: set = set()
    if not isinstance(snap, dict):
        return out
    peer = snap.get("peer")
    if isinstance(peer, dict) and isinstance(peer.get("body_sha256"), str):
        out.add(peer["body_sha256"])
    for j in snap.get("joined_peers") or ():
        if isinstance(j, dict) and isinstance(j.get("body_sha256"), str):
            out.add(j["body_sha256"])
    return out


def _narrow_to(session: str, rules_list: list[dict], record: list[dict] | None,
               *, mark_peer: bool) -> dict:
    """Narrow the session's snapshot with *rules_list* (strictest wins,
    never wider), under its lock, record *record* in ``joined_peers`` and
    write it. Returns the snapshot to decide under. Without the lock it
    writes nothing (the call is decided under the narrowed rules, and the
    next call tries again).

    Read-only (:func:`_read_only`): no lock and no write, and exactly the
    snapshot the locked path would write (``joined_from_peer`` included,
    which keeps a turn read as the terminal's from deciding unrestricted)."""
    if _read_only():
        return _narrowed(read_snapshot(session), rules_list, record,
                         mark_peer=mark_peer)
    with snapshot_lock(session, timeout=5.0) as held:
        cur = read_snapshot(session)
        if not held:
            new = narrowed_snapshot(cur, rules_list)
            new["verify_origin"] = True
            return new
        new = _narrowed(cur, rules_list, record, mark_peer=mark_peer)
        if new != cur:
            write_merged_snapshot(session, new)
        return new


def _narrowed(cur, rules_list: list[dict], record: list[dict] | None,
              *, mark_peer: bool) -> dict:
    """What :func:`_narrow_to` writes under the lock: *cur* narrowed, its
    origin to be checked, *record* added to ``joined_peers``."""
    new = narrowed_snapshot(cur, rules_list)
    new["verify_origin"] = True
    if mark_peer:
        new["joined_from_peer"] = True
    if record:
        prev = new.get("joined_peers") if isinstance(new.get("joined_peers"), list) else []
        new["joined_peers"] = [*prev, *record][-JOINED_PEERS_MAX:]
    return new


#: Governing prompts from outside the session that no receipt can vouch for.
_OUTSIDE_ORIGINS = ("channel", "foreign")


def _guard_peer_origin(session: str, snap, scan: dict) -> dict | None:
    """The turn's governing prompt is not this session's own human prompt,
    and the snapshot does not hold its proven rights: hold it to the peer
    floor. Returns the narrowed snapshot, or None when nothing applies."""
    origin = scan.get("origin")
    if origin in _OUTSIDE_ORIGINS or scan.get("untrusted"):
        return _narrow_to(session, [peer_floor_snapshot()], None, mark_peer=True)
    if origin == "peer" and not (isinstance(snap, dict) and _peer_accounted(snap, scan)):
        sha = _peer_sha(scan.get("entry_origin") or {})
        if sha is not None and sha in _waiting_shas(snap):
            return _own_turn_of_a_waiting_message(session, sha, scan)
        return _narrow_to(session, [peer_floor_snapshot()],
                          [{"body_sha256": sha, "status": "unverified",
                            "sender_session": None, "guard": True}],
                          mark_peer=True)
    return None


def _named_sender(absorbed) -> tuple[int | None, int | None, str | None]:
    """The verified sender process of a message taken into the turn, when
    Claude Code recorded exactly one for its body (its ``queued_command``
    attachments), and the message's id when only one message had that body;
    else ``None`` for each: its receipts are claimed by body hash, as a
    join claims them."""
    origins = (absorbed.get("origins") if isinstance(absorbed, dict) else None) or ()
    pids = {(_as_int(o.get("verifiedPeerPid")), _as_int(o.get("verifiedPeerProcStart")))
            for o in origins if isinstance(o, dict)
            and _as_int(o.get("verifiedPeerPid")) is not None}
    if len(pids) == 1:
        ids = {o.get("msg_id") for o in origins if isinstance(o, dict)}
        return (*next(iter(pids)), next(iter(ids)) if len(ids) == 1 else None)
    return None, None, None


def _waiting_shas(snap) -> set:
    """Body hashes of messages that narrowed the turn while they waited in
    Claude Code's queue (their receipts read, not claimed)."""
    if not isinstance(snap, dict):
        return set()
    return {j["body_sha256"] for j in snap.get("joined_peers") or ()
            if isinstance(j, dict) and j.get("queued") is True
            and isinstance(j.get("body_sha256"), str)}


def _own_turn_of_a_waiting_message(session: str, sha: str, scan: dict) -> dict:
    """The governing prompt is a message from another session that narrowed
    the turn before it while it waited in Claude Code's queue, run now as
    a turn of its own with no UserPromptSubmit: the turn keeps that
    narrowing, the message's receipts are claimed now from its verified
    sender process (and narrow it too: the peer floor without one), and
    its record is settled. Under the session's snapshot lock; without it,
    or read-only, this call is decided on the peer floor and nothing is
    claimed or written."""
    entry = scan.get("entry_origin") or {}
    pid = _as_int(entry.get("verifiedPeerPid"))
    start = _as_int(entry.get("verifiedPeerProcStart"))
    if _read_only():
        new = narrowed_snapshot(read_snapshot(session), [peer_floor_snapshot()])
        new["joined_from_peer"] = True
        return new
    with snapshot_lock(session, timeout=5.0) as held:
        cur = read_snapshot(session)
        if not held:
            new = narrowed_snapshot(cur, [peer_floor_snapshot()])
            new["verify_origin"] = True
            return new
        if sha not in _waiting_shas(cur):
            return cur  # another call settled it meanwhile
        receipts = (peer_auth.claim_receipts(sha, pid=pid, start=start,
                                             exclude_session=session,
                                             msg_id=entry.get("msg_id"))
                    if pid is not None else [])
        rules, status = receipt_rules(session, receipts)
        new = narrowed_snapshot(cur, [rules])
        new["verify_origin"] = True
        new["joined_from_peer"] = True
        new["joined_peers"] = [
            ({**{k: v for k, v in j.items() if k != "queued"},
              **({} if status == "verified" else {"status": status})}
             if isinstance(j, dict) and j.get("body_sha256") == sha else j)
            for j in new.get("joined_peers") or ()]
        write_merged_snapshot(session, new)
        return new


def _missed_joins(session: str, snap, scan: dict) -> dict | None:
    """Messages from another session queued into this turn that no
    UserPromptSubmit accounted for: narrow to their proven rights (by body
    hash; joining can only narrow) or the peer floor.

    One Claude Code took in (``peer_enqueues``) has its receipts claimed.
    One still waiting in its queue (``peer_queued``) narrows the turn as
    much, from receipts read and left in the store: the turn that takes it
    in claims them (its own turn, if it becomes one, by its sender
    process), and once this turn takes it, its receipts are claimed then.
    A turn typed in the terminal holds no rules of its own, so it narrows
    to the messages' rules, as a join at its pick-up does."""
    seen = _accounted_shas(snap)
    waiting = _waiting_shas(snap)
    taken = [s for s in scan.get("peer_enqueues") or () if s not in seen or s in waiting]
    queued = [s for s in scan.get("peer_queued") or () if s not in seen]
    if not taken and not queued:
        return None
    if _read_only():
        return _MISSED_READ_ONLY
    with snapshot_lock(session, timeout=5.0) as held:
        if not held:
            # A receipt is claimed only when its result can be written:
            # this call runs on the peer floor, the next one tries again.
            new = narrowed_snapshot(read_snapshot(session), [peer_floor_snapshot()])
            new["verify_origin"] = True
            return new
        cur = read_snapshot(session)
        seen = _accounted_shas(cur)
        waiting = _waiting_shas(cur)
        taken = [s for s in taken if s not in seen or s in waiting]
        queued = [s for s in queued if s not in seen]
        if not taken and not queued:
            return cur
        rules_list: list[dict] = []
        record: list[dict] = []
        retired: set = set()
        absorbed = scan.get("peer_absorbed") or {}
        for sha in dict.fromkeys(taken):
            pid, start, msg_id = _named_sender(absorbed.get(sha))
            receipts = (peer_auth.claim_receipts(sha, pid=pid, start=start,
                                                 exclude_session=session,
                                                 msg_id=msg_id)
                        if sha else [])
            if sha in waiting:
                # Narrowed while it waited; taken in now: its receipts are
                # claimed, and any more of them can still narrow it.
                retired.add(sha)
                if receipts:
                    rules_list.append(receipt_rules(session, receipts)[0])
                continue
            rules, status = receipt_rules(session, receipts)
            rules_list.append(rules)
            record.append(joined_record(sha or None, status, receipts, rules,
                                        missed=True))
        for sha in dict.fromkeys(queued):
            receipts = (peer_auth.peek_receipts(sha, exclude_session=session)
                        if sha else [])
            rules, status = receipt_rules(session, receipts)
            rules_list.append(rules)
            record.append(joined_record(sha or None, status, receipts, rules,
                                        missed=True, queued=True))
        if scan.get("origin") == "terminal":
            # A turn typed in the terminal: its snapshot holds no rules of
            # its own (the turn ran with none), so the messages' rules are
            # what it narrows to, as at a pick-up's join.
            new = narrowed_for_join(cur, rules_list)
        else:
            new = narrowed_snapshot(cur, rules_list)
        new["verify_origin"] = True
        new["joined_from_peer"] = True
        prev = new.get("joined_peers") if isinstance(new.get("joined_peers"), list) else []
        prev = [({k: v for k, v in j.items() if k != "queued"}
                 if isinstance(j, dict) and j.get("body_sha256") in retired else j)
                for j in prev]
        new["joined_peers"] = [*prev, *record][-JOINED_PEERS_MAX:]
        write_merged_snapshot(session, new)
        return new


def _target_is_aipager_session(to) -> bool:
    """True when a SendMessage target names a Claude session aipager runs
    (its process carries ``CLAUDE_DTACH_SESSION``). Only the ``uds:`` form
    names a process; any other form cannot be checked."""
    if not isinstance(to, str) or not to.startswith("uds:"):
        return False
    m = re.search(r"(?:^|/)(\d{1,10})\.sock$", to)
    if not m:
        return False
    try:
        env = Path(f"/proc/{int(m.group(1))}/environ").read_bytes()
    except (OSError, ValueError):
        return False
    return any(part.startswith(b"CLAUDE_DTACH_SESSION=") and len(part) > 21
               for part in env.split(b"\0"))


def _agent_pin(session: str, agent_id: str, path) -> dict | None:
    """The pin a call of agent *agent_id* is held to, settled from its launch
    (:func:`aipager.policy_snapshot.agent_rights`). An agent with no rights
    saved for it gets the strictest (``{}``, the peer floor) in an install
    with members, never the session's current ones; in one with the owner
    alone, None (the current turn's) as before. The same for an agent whose
    launch cannot be told (``unknown``): its refusals are soft
    (:data:`peer_auth.AGENT_UNKNOWN_REASON`)."""
    pin = agent_rights(session, agent_id, path, write=not _read_only())
    unknown = pin is None or (isinstance(pin, dict) and pin.get("unknown") is True)
    if unknown and install_has_members():
        # The strictest, and never less than anything known about it (its
        # stand-in, every message sent into it).
        parts = [safety_rules(peer_floor_snapshot())]
        if isinstance(pin, dict) and peer_auth.well_formed_rules(pin.get("rules")):
            parts.append(safety_rules(pin["rules"]))
        return {"rules": _strictest(parts), "unknown": True}
    if isinstance(pin, dict) and "unknown" in pin:
        pin = {k: v for k, v in pin.items() if k != "unknown"}
    return pin


def _pin_keeps_owner(pin) -> bool:
    """No pin, or a readable pin of the owner's own rights: the owner
    short-circuit may still apply (the strictest of two bypasses is a
    bypass)."""
    if pin is None:
        return True
    rules = pin.get("rules") if isinstance(pin, dict) else None
    return (peer_auth.well_formed_rules(rules)
            and rules.get("bypass_safety") is True
            # a pin of a role held to its root is no owner's bypass
            and safety.normalise_root(rules.get("root")) is None)


def _pin_rules(pin) -> dict | None:
    if not isinstance(pin, dict):
        return None
    rules = pin.get("rules")
    if not peer_auth.well_formed_rules(rules):
        return safety_rules(peer_floor_snapshot())  # unreadable pin: fail closed
    return safety_rules(rules)


def turn_rules(data: dict) -> dict:
    """The rules the session's CURRENT turn runs under, as a background
    agent launched now must be pinned to (phase C): the snapshot's, or
    unrestricted for a turn typed in the terminal, never more than a notice
    about another session that started it gives (:func:`_notice_rights`).
    Fails closed to the peer floor."""
    try:
        session, path = data.get("session", "") or "", data.get("transcript_path")
        snap = _readable_snapshot(session)
        if _owners_turn(session, snap, path):
            return {**safety_rules(snap), "bypass_safety": True}
        rules = _turn_rules(data)
        held = _notice_rights(session, path, _classify_turn(path)["notices"])
        if held is not None:
            rules = _strictest([rules, unproven_rules()
                                if held is _NOTICE_UNPROVEN else held])
        return rules
    except Exception:
        return safety_rules(peer_floor_snapshot())


def _turn_rules(data: dict) -> dict:
    """:func:`turn_rules`, before any notice about another session."""
    try:
        session = data.get("session", "") or ""
        snap = _readable_snapshot(session)
        bodies = (snap.get("note_bodies")
                  if snap is not None and snap.get("scope_mode") is True else None)
        view = _scheduled_view(session, snap, data.get("transcript_path"),
                               bodies or (), adopt=False)
        if view is None:
            view = _self_view(snap, data.get("transcript_path"), bodies or ())
        unreadable = view is _UNREADABLE
        if view is not None and not unreadable:
            # A scheduled prompt's turn: its own rights (the floor while a
            # bare /loop's fire is unconfirmed), narrowed by what came from
            # outside in it.
            vscan, vsnap, _waiting = view
            seen = _accounted_shas(vsnap)
            if vscan["untrusted"] or any(
                    s not in seen
                    for s in [*vscan["peer_enqueues"], *vscan["peer_queued"]]):
                return safety_rules(merge_snapshots([vsnap, peer_floor_snapshot()]))
            return safety_rules(vsnap)
        scan = _classify_turn(data.get("transcript_path"), bodies or ())
        if scan["origin"] == "scheduled":
            scan, snap = _fire_view(session, snap, scan, data.get("transcript_path"))
        peerish = marked_for_verification(snap) and (
            (snap or {}).get("turn_origin") == "peer" or (snap or {}).get("peer")
            or (snap or {}).get("joined_from_peer") or (snap or {}).get("joined_peers"))
        joined = snap is not None and (snap.get("joined_from_telegram") is True
                                       or snap.get("scheduled") is True
                                       or (unreadable and "loop_rules" in snap))
        if scan["origin"] == "terminal" and not joined and not peerish:
            return dict(peer_auth.UNRESTRICTED_RULES)
        if snap is None or (isinstance(snap.get("peer"), dict)
                            and snap["peer"].get("status") == "pending"):
            return safety_rules(peer_floor_snapshot() if snap else floor_snapshot())
        if scan["origin"] in _OUTSIDE_ORIGINS or scan["untrusted"]:
            return safety_rules(peer_floor_snapshot())
        return safety_rules(snap)
    except Exception:
        return safety_rules(peer_floor_snapshot())


def _pure_terminal(snap) -> bool:
    """A turn typed in the terminal (or no prompt anyone accounts for) that
    nothing joined: its snapshot is only a placeholder (the hook runs a
    typed turn with no rules)."""
    return (isinstance(snap, dict) and snap.get("turn_origin") == "terminal"
            and snap.get("joined_from_telegram") is not True
            and not (snap.get("peer") or snap.get("joined_from_peer")
                     or snap.get("joined_peers")))


def _fire_view(session: str, early, scan: dict, path):
    """A scheduled prompt's fire the ordinary scan found governing the turn:
    ``(scan, snapshot)``.

    It governs only inside the snapshot's own turn (the bytes since its
    pick-up recorded where the turn began): a fire from an earlier turn is
    still the newest prompt only because this turn's own is not written
    yet, and the snapshot decides alone. Inside, the fire's rights are
    those recorded for its text (else the floor), never wider than the
    snapshot (which carries what joined or narrowed the turn); a pure
    terminal turn's placeholder counts as no limit. What came into the
    turn from outside still narrows it (the scan's joins and untrusted
    input). With no start recorded, the strictest of the two. The
    snapshot's own state (a check still pending) is kept."""
    scan = {**scan, "origin": "telegram"}
    base = early if isinstance(early, dict) else floor_snapshot()
    region = _turn_region(path, base.get("turn_start_size"))
    if region is not None and not region["fire"]:
        return scan, base
    texts = (region["fires"] if region is not None
             else [(scan.get("entry_origin") or {}).get("text")])
    fired = [_fire_rights(session, text) for text in texts]
    fires = [rules for rules, _who in fired]
    if region is not None:
        # What came into the turn from outside narrows the fire as any turn
        # (the guards below).
        scan["untrusted"] = scan.get("untrusted") or region["outside"] or region["untrusted"]
        scan["peer_enqueues"] = list(dict.fromkeys(
            [*(scan.get("peer_enqueues") or ()), *region["peer_enqueues"]]))
        scan["peer_queued"] = list(dict.fromkeys(
            [*(scan.get("peer_queued") or ()), *region["peer_queued"]]))
    own = (dict(peer_auth.UNRESTRICTED_RULES)
           if region is not None and _pure_terminal(base) else safety_rules(base))
    return scan, {**base, **_strictest([own, *fires]), "drivers": _with_drivers(base, fired)}


def _with_drivers(snap: dict, fired: list[tuple[dict, list[dict]]]) -> list[dict]:
    """The people behind *snap* and the prompts that *fired* into it."""
    out = [d for d in snap.get("drivers") or () if isinstance(d, dict)]
    for _rules, who in fired:
        out += [d for d in who if d not in out]
    return out


def _owners_turn(session: str, snap, path) -> bool:
    """The turn is the owner's whatever its transcript says further back
    (:func:`_decide`'s short-circuit): the snapshot has the owner's rights,
    nothing asks for a check of where the turn came from, and the
    transcript's end shows no input from outside the session."""
    return (snap is not None and bool(snap.get("bypass_safety"))
            and snap.get("root") is None
            and not marked_for_verification(snap) and not verify_origin_flagged(session)
            and not holds(read_mark(session))
            and not _foreign_input_near_end(path))


def _reason_under(snap: dict, data: dict, session) -> str | None:
    """Why the rules *snap* refuse this call (paths, commands, tools, the
    artifacts connector, SendMessage to a session aipager does not run), or
    None. :func:`_decide`'s last step, and for an agent whose rights are
    unknown, whether its turn alone would refuse it too."""
    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input", {}) or {}
    no_access = tuple(snap.get("deny_paths_no_access", ()))
    no_write = tuple(snap.get("deny_paths_no_write", ()))
    bash_pats = tuple(snap.get("deny_bash_patterns", ()))
    deny_tools = tuple(snap.get("deny_tools", ()))
    allow_tools = tuple(snap.get("allow_tools", ()))

    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    # Roles without the owner's bypass or an admin's role-deny bypass
    # write only inside the session's folder and scratchpad (roadmap
    # 8.50). The folder is the hook payload's cwd — Claude Code's, never
    # the tool input's. A snapshot that predates the field is confined.
    confined = snap.get("confine_writes") is not False
    wide_cwd = confined and _cwd_is_wide(cwd)
    write_roots = (
        _write_roots(cwd, data.get("session_id"), wide_cwd)
        if confined else None
    )
    # The one control file a turn may read: its own session's reply
    # context, which the prompt tells Claude to Read (session_ops).
    readable = (str(reply_context_path(session)),) if session else ()
    # A role without can_manage is held to its members' root folder: no
    # write outside it, no read in the home folder outside it.
    home_read_roots = None
    root_cwd = False
    root = snap.get("root")
    if root is not None:
        write_roots, home_read_roots, root_cwd = _root_bounds(
            cwd, data.get("session_id"), root, confined, wide_cwd, readable)

    reason = (
        safety.path_violation(tool_name, tool_input, no_access, no_write,
                              cwd=cwd, write_roots=write_roots,
                              readable=readable,
                              wide_cwd=wide_cwd,
                              home_read_roots=home_read_roots,
                              root_cwd=root_cwd)
        or (timed_check.bash_violation(tool_input.get("command", ""), bash_pats)
            if tool_name in safety.SHELL_COMMAND_TOOLS else None)
        or safety.tool_violation(tool_name, deny_tools, allow_tools)
        # The claude.ai artifacts connector reads the owner's whole account:
        # only the owner's rights (the bypass above) may use it.
        or safety.artifacts_violation(tool_name, tool_input)
    )
    if (not reason and tool_name == "SendMessage" and confined
            and not _target_is_aipager_session(tool_input.get("to"))):
        # A confined role a policy gave SendMessage may only write to a
        # session aipager runs, where its message is held to its own
        # rights. A Claude session aipager does not manage would run the
        # text with no rules at all.
        reason = safety.SEND_UNMANAGED_REASON
    return reason


def _decide(data: dict):
    info = _cur["info"]
    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input", {}) or {}
    session = data.get("session", "")
    path = data.get("transcript_path")
    agent_id = data.get("agent_id") or ""

    if (tool_name in SCHEDULING_TOOLS and isinstance(tool_input, dict)
            and not trigger_slot_free(session, tool_input.get("prompt"))):
        # Its rights could not be recorded: it would fire with none known.
        return {"tool": tool_name, "reason": peer_auth.SCHEDULE_FULL_REASON,
                "soft": True}

    early = _with_own_turn(session, _readable_snapshot(session), data)
    pin = _agent_pin(session, agent_id, path) if (session and agent_id) else None
    info["agent_pin"] = pin

    # Owner short-circuit: an owner's turn is allowed whatever the origin,
    # so the transcript is not scanned. Not for a turn whose origin must
    # still be checked ("peer message authority": a message from another
    # session, a turn no Telegram message accounts for), nor for an agent
    # pinned to other rights, nor when the transcript's end shows input
    # from outside the session (a message from another session absorbed
    # into this turn or run as the next one with no UserPromptSubmit, which
    # would otherwise ride the owner's rights): those take the full path,
    # which accounts for each such message exactly.
    # Never for a role held to a members' root folder (a custom role with
    # bypass_safety but no can_manage): its turn takes the full path,
    # which holds its file tools to the root.
    if _pin_keeps_owner(pin) and _owners_turn(session, early, path):
        info["origin"] = "telegram"
        info["snapshot"] = early
        owner_rules = safety_rules(early)
        owner_rules["bypass_safety"] = True
        _cur["rules"] = owner_rules
        return None

    # The Telegram messages this turn consumed: they tell a slash command
    # sent from Telegram (typed raw, no marker) from one typed in the
    # terminal (roadmap 8.74). Only a scope-mode snapshot's count: in
    # personal and legacy team mode every Telegram prompt is the
    # operator's and stays unrestricted. An unreadable snapshot names
    # none, which leaves a markerless prompt terminal as before; with no
    # snapshot there is normally no Telegram turn to hold.
    bodies = (early.get("note_bodies")
              if early is not None and early.get("scope_mode") is True
              else None)
    scan = _classify_turn(path, bodies or ())
    scan["origin"] = _origin_from_transcript(path, bodies or ())
    notices = scan["notices"]
    # A turn this session's own scheduled prompt may have started (a /loop,
    # a cron): read from its own bytes, whatever the turns before it were.
    read_only = _read_only()
    view = _scheduled_view(session, early, path, bodies or (), adopt=not read_only)
    if view is None:
        # A turn Claude Code woke itself for with no job running: the
        # session's own rights, read from its own bytes.
        view = _self_view(early, path, bodies or ())
    unreadable = view is _UNREADABLE
    from_view = view is not None and not unreadable
    if from_view:
        scan, early, waiting = view
        # Maybe a bare /loop whose entry is not written yet: the floor for
        # now, refused softly, for a few of the turn's own calls (a
        # background agent of an earlier job spends none of them).
        # Read-only: no wait is counted, so a refusal is hard (never looser).
        if waiting and not read_only and (agent_id or wait_for_loop(session, PEER_WAIT_CALLS)):
            info["loop_waiting"] = True
    elif scan["origin"] == "scheduled":
        scan, early = _fire_view(session, early, scan, path)
        from_view = True
    info["origin"] = scan["origin"]

    snap = early
    # Step 0: a message from another session started this turn and its
    # sender is not verified yet: verify it before anything else.
    if (isinstance(snap, dict) and isinstance(snap.get("peer"), dict)
            and snap["peer"].get("status") == "pending"):
        resolved = _resolve_pending_peer(session, scan, info)
        if resolved is None:
            return {"tool": tool_name, "reason": peer_auth.SOFT_DENY_REASON,
                    "soft": True}
        snap = resolved
    if not info.get("peer_waiting"):
        # (While the check waits, the scan still reads the turn before:
        # its entries say nothing about this one, and a queue line there
        # may be this very message, whose receipt the check needs.)
        guarded = _guard_peer_origin(session, snap, scan)
        if guarded is not None:
            snap = guarded
        missed = _missed_joins(session, snap, scan)
        if missed is _MISSED_READ_ONLY:
            return {"tool": tool_name, "reason": peer_auth.SOFT_DENY_REASON,
                    "soft": True}
        if missed is not None:
            snap = missed

    # A notice about another session started this turn: never more than the
    # turn that asked for it and the session it quotes had. An agent that
    # already runs keeps to its own launch rights.
    rights = (_notice_rights(session, path, notices, bodies or (), wait=not read_only)
              if not agent_id or pin is None else None)
    unproven = rights is _NOTICE_UNPROVEN
    if rights is not None and not unproven:
        held = _hold_to_notice(session, rights)
        if held is not None:
            snap = held

    # A Telegram message joined this turn (roadmap 8.77). Absorbed into a
    # running turn, it is no prompt of its own in the transcript, so a
    # turn typed in the terminal would still read as terminal and run the
    # message's text with no rules. Telegram until the next fresh turn.
    # The same for a message from another session ("peer message
    # authority", C3).
    joined = snap is not None and (snap.get("joined_from_telegram") is True
                                   or snap.get("scheduled") is True
                                   or (unreadable and "loop_rules" in snap))
    peerish = snap is not None and bool(
        snap.get("turn_origin") == "peer" or snap.get("peer")
        or snap.get("joined_from_peer") or snap.get("joined_peers"))
    if scan["origin"] == "terminal" and not joined and not peerish:
        current = dict(peer_auth.UNRESTRICTED_RULES)  # terminal users are unrestricted
        if (not read_only and not agent_id and isinstance(snap, dict)
                and snap.get("turn_origin") == "terminal"
                and _typed_by_a_person(path)):
            # A turn a person typed in the terminal: the rights a turn the
            # session wakes itself for later gets.
            try:
                record_own_terminal(session)
            except Exception:
                pass
    else:
        if snap is early and not from_view:
            # The old second read, kept as it was: a snapshot that cannot
            # be read now, or is not an object, makes the decision fail
            # (fail_closed) exactly as before.
            snap = read_snapshot(session)
            if snap is not None:
                snap.get("bypass_safety")
        if snap is None:
            # Fail-closed: no snapshot → apply the floor, no bypass: the
            # built-in one plus policy.yaml's ``safety:`` section, which the
            # daemon writes for the hook (roadmap 8.96; the built-ins alone
            # when that file cannot be read). The same answer
            # policy_snapshot.merge_snapshots([]) gives for "no outstanding
            # notes". Only this fallback reads that file.
            snap = floor_snapshot()
        current = safety_rules(snap)
        for f in ("deny_paths_no_access", "deny_paths_no_write",
                  "deny_bash_patterns", "deny_tools", "allow_tools"):
            current[f] = list(snap.get(f) or [])
        job = job_rules(snap) if agent_id else None
        if job is not None:
            # A background agent of the job is no part of the turn a report
            # woke (``policy_snapshot.wake_in_job_snapshot``): it is held to
            # the job's own rules, and to its own launch below.
            current = job
    info["snapshot"] = snap

    # Phase C: a background agent is held to the strictest of the rights
    # it was launched with (its pin) and the session's current ones.
    before_pin = current
    pinned = _pin_rules(pin)
    if pinned is not None:
        current = safety_rules(merge_snapshots([current, pinned]))
        if current.get("bypass_safety") is not True:
            current = _with_floor(current)
    if unproven:
        info["notice_unproven"] = True
        current = _with_floor(_strictest([current, unproven_rules()]))
    if current.get("bypass_safety") is True:
        # Owner (or the terminal): no checks, unless the role also lacks
        # can_manage. Only owner and admin are unrestricted, so such a
        # role keeps its bypass for tools and Bash patterns but its file
        # tools stay inside its members' root folder, and a turn of it
        # that was already blocked stays halted like any held turn.
        if current.get("root") is not None:
            halted = _sticky_halt(data, scan, info, tool_name)
            if halted is not None:
                return halted
            if tool_name == send_check.SEND_TOOL:
                sent = _bypass_send_root_block(current, data)
                if sent is not None:
                    return sent
        reason = _bypass_root_violation(current, data, session)
        if reason:
            return {"tool": tool_name, "reason": reason}
        _cur["rules"] = current
        return None
    snap = current

    halted = _sticky_halt(data, scan, info, tool_name)
    if halted is not None:
        return halted

    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    confined = snap.get("confine_writes") is not False
    root = snap.get("root")
    if root is not None and tool_name == send_check.SEND_TOOL:
        # A member sends only files inside its own folder: no scratchpad
        # and no outside-home exception, unlike its reads.
        sent = _send_root_block(data, root, confined, confined and _cwd_is_wide(cwd))
        if sent is not None:
            if info.get("peer_waiting") or info.get("loop_waiting"):
                return {"tool": tool_name,
                        "reason": peer_auth.SOFT_DENY_REASON, "soft": True}
            return sent

    reason = _reason_under(snap, data, session)
    if (reason and isinstance(pin, dict) and pin.get("unknown") is True
            and (before_pin.get("bypass_safety") is True
                 or _reason_under(before_pin, data, session) is None)):
        # Nobody can say whose this agent is, and the turn itself would let
        # the call through: only this call is refused. One the turn forbids
        # anyway is refused as such.
        return {"tool": tool_name, "reason": peer_auth.AGENT_UNKNOWN_REASON, "soft": True}
    if reason and info.get("notice_unproven"):
        return {"tool": tool_name, "reason": peer_auth.NOTICE_UNPROVEN_REASON,
                "soft": True}
    if reason and (info.get("peer_waiting") or info.get("loop_waiting")):
        # Decided under the peer floor only because the sender is not
        # checked yet: a soft refusal, which does not halt the turn.
        return {"tool": tool_name, "reason": peer_auth.SOFT_DENY_REASON,
                "soft": True}
    if reason:
        return {"tool": tool_name, "reason": reason}
    _cur["rules"] = safety_rules(snap)
    return None


def soft_deny_json(reason: str) -> str:
    """A deny that does NOT halt the turn: no "aipager safety policy"
    marker, so the sticky block (:func:`_turn_already_blocked`) does not
    see it. Used while a peer check is still running (C8), and for every
    refused SendUserFile, whose reason Claude reads and tells the person."""
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    })


def deny_decision_json(reason: str) -> str:
    """Claude Code PreToolUse deny payload (stdout)."""
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"aipager safety policy: {reason}",
        }
    })


# ---------------------------------------------------------------------------
# A turn's end (the hook's Stop / StopFailure)
# ---------------------------------------------------------------------------

#: How far back :func:`_typed_by_a_person` reads (a longer turn's prompt is
#: read at its first tool calls, while the turn is still short).
TYPED_TAIL_BYTES = 1024 * 1024


def _typed_by_a_person(path, end: int | None = None) -> bool:
    """The prompt that governs the turn in *path* (or in what it holds up
    to *end*) was typed (in the terminal: ``enforce`` already read it as
    markerless and local), not
    started by Claude Code itself: its row says ``promptSource: "typed"``
    when Claude Code records one, and no ``agents_killed`` line (the kill
    chord, after which Claude Code wakes itself with a plain prompt,
    roadmap 8.121) lies between it and the prompt before it. False when it
    cannot be told (the stricter answer: no terminal rights are
    recorded)."""
    if not path:
        return False
    try:
        seen_prompt = False
        top = None
        for at, raw in _iter_raw_rows_reversed(path, end=end):
            first = top is None     # the last line, which may still be being written
            top = at if top is None else top
            if top - at > TYPED_TAIL_BYTES:
                return False
            if transcript_io.is_unreadable(raw):
                return False    # cannot be told: the stricter answer
            if not raw.strip():
                continue
            if seen_prompt and b'"agents_killed"' in raw:
                try:
                    e = json.loads(raw)
                except (ValueError, RecursionError):
                    if not first:
                        return False
                    e = None
                if (isinstance(e, dict) and e.get("type") == "system"
                        and e.get("subtype") == "agents_killed"):
                    return False
                continue
            if b'"user"' not in raw and b'"assistant"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except (ValueError, RecursionError):
                if first:
                    continue
                return False
            if not isinstance(entry, dict):
                continue
            if seen_prompt:
                if entry.get("type") == "assistant":
                    return True  # the turn before it: no kill chord between
                if (entry.get("type") == "user" and not _is_tool_result(entry)
                        and not _is_injected(entry)):
                    return True
                continue
            if entry.get("type") != "user" or _is_tool_result(entry):
                continue
            kind, origin = _origin_kind(entry)
            if (_own_agent(origin) or kind == "task-notification" or _is_injected(entry)
                    or _is_interrupt(entry)):
                continue
            if _user_text(entry).lstrip().startswith(_TASK_NOTIFICATION_PREFIX):
                continue
            source = entry.get("promptSource")
            if source is not None and source != "typed":
                return False
            seen_prompt = True
        return seen_prompt
    except (OSError, ValueError):
        return False


def settle_pending_peer(data: dict) -> dict | None:
    """At a turn's end: a message from another session started the turn
    and its sender was never checked (the turn ran no tool call, so step 0
    never ran). Check it now, as the first tool call would have, but with
    no wait: the transcript is all there is (Claude Code writes it before
    the Stop hook runs). Not found: unverified. Returns the
    ``peer_resolved`` report for the daemon, or None (nothing pending, no
    lock, an error). Never raises.

    Without this a text-only answer left the check pending in the
    snapshot, and whatever next ran on that snapshot ran the check then,
    after the sender's receipt had expired (2026-12-03)."""
    try:
        session = data.get("session", "") or ""
        snap = _readable_snapshot(session)
        if not (isinstance(snap, dict) and isinstance(snap.get("peer"), dict)
                and snap["peer"].get("status") == "pending"):
            return None
        path = data.get("transcript_path")
        if _still_queued(path, snap["peer"].get("body_sha256")):
            # Still waiting in Claude Code's queue: it runs next, and its
            # own turn checks it (its row is not written yet).
            return None
        scan = _classify_turn(path, ())
        scan["origin"] = _origin_from_transcript(path, ())
        info: dict = {}
        _resolve_pending_peer(session, scan, info, at_stop=True)
        return info.get("peer_resolved")
    except Exception:
        return None


def _still_queued(path, sha) -> bool:
    if not isinstance(sha, str) or not path:
        return False
    from aipager.transcript import read_still_queued
    for content in read_still_queued(path):
        env = peer_auth.parse_envelope(content) if isinstance(content, str) else None
        if env is not None and isinstance(env.get("body"), str) \
                and peer_auth.body_sha256(env["body"]) == sha:
            return True
    return False


def turn_halted(data: dict) -> bool:
    """At a turn's Stop: True when the turn is halted, i.e. its next tool
    call would be refused as :func:`_sticky_halt` refuses it (a tool call
    of this turn was already blocked, and its rights are not the owner's
    bypass). Read only; never raises (False on any error: the turn ends or
    goes on exactly as before)."""
    try:
        session = data.get("session", "") or ""
        snap = _readable_snapshot(session)
        if not isinstance(snap, dict):
            return False
        rules = safety_rules(snap)
        if rules.get("bypass_safety") is True and rules.get("root") is None:
            return False
        path = data.get("transcript_path")
        if (snap.get("turn_origin") == "self" or snap.get("scheduled") is True
                or "loop_rules" in snap):
            region = _turn_region(path, snap.get("turn_start_size"))
            if region is not None:
                return region["blocked"] is True
        bodies = (snap.get("note_bodies")
                  if snap.get("scope_mode") is True else None)
        origin = _origin_from_transcript(path, bodies or ())
        joined = (snap.get("joined_from_telegram") is True
                  or snap.get("scheduled") is True)
        peerish = bool(snap.get("turn_origin") == "peer" or snap.get("peer")
                       or snap.get("joined_from_peer") or snap.get("joined_peers"))
        if origin == "terminal" and not joined and not peerish:
            return False  # a turn typed in the terminal: never halted (decide)
        peer = snap.get("peer")
        sha = peer.get("body_sha256") if isinstance(peer, dict) else None
        held = tuple(held_wakes(snap))
        if held:
            return _turn_already_blocked(path, sha if isinstance(sha, str) else None,
                                         held=held)
        if isinstance(sha, str):
            return _turn_already_blocked(path, sha)
        return _turn_already_blocked(path)
    except Exception:
        return False
