"""Read Claude Code transcript JSONL to extract the last assistant response.

Claude Code writes a JSONL transcript where each line is a JSON object.
Assistant messages have type="assistant" with message.content containing
text blocks. We read only the tail of the file for efficiency.

This module never discovers transcript paths. Callers pass the path stamped
per-session from the hook payload (``TrackedSession.transcript_path``), which
is the only signal that actually ties a file to a session. An earlier
``find_transcript`` helper guessed by scanning ~/.claude/projects for the
most-recently-modified JSONL across every project on the machine; with
concurrent sessions that regularly resolved to somebody else's transcript,
which then reached Telegram. When no stamped path exists, callers fail closed.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
from datetime import datetime, timezone
import logging
import re
import time

from aipager import transcript_io

log = logging.getLogger(__name__)


def _last_lines(path, count: int) -> list[str]:
    """The last *count* complete lines of *path*, decoded (undecodable bytes
    replaced: the line then fails to parse and is skipped like a torn one),
    read from the end in bounded pieces (:mod:`aipager.transcript_io`).
    Raises OSError like ``open``."""
    return [raw.decode("utf-8", errors="replace")
            for raw in transcript_io.last_lines(path, count,
                                                max_bytes=transcript_io.LOOP_READ_BYTES)]


def _open_path(path, mode: str = "rb", **kwargs):
    """``open(path, mode)`` for a file *path* only. A number (``bool``
    included) is refused with ``OSError(EINVAL)`` before ``open``, which
    would take it as a file descriptor the process already owns and close
    it on exit; every reader here treats OSError as an unreadable file."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), repr(path))
    return open(path, mode, **kwargs)


SYNTHETIC_MODEL = "<synthetic>"

# The text Claude Code records when a turn produced no assistant output.
# The hook payload carries no model field, so hook_receiver can only
# recognise the placeholder by this exact string.
NO_RESPONSE_TEXT = "No response requested."


#: The ``thinkingDisplay`` Claude Code records on a row whose request asked
#: the API for thinking "updates" (Claude Code 2.1.355+, Opus 5.6: request
#: ``thinking.display = "updates"`` with the beta
#: ``thinking-display-updates-2026-08-18``). Such a thinking block with text
#: is a short comment written for the person; the terminal shows it as
#: "· summary" among the tool calls (roadmap 8.177). The value only says
#: what was ASKED for: a gateway or another provider can answer with real
#: thinking under it. So a comment also needs ``staysIfReplyIsCut: true``
#: on its row, which Claude Code writes for these comments and never for
#: ordinary thinking (990 real blocks: all 90 with text carry it, none of
#: the 900 others). A person who turned thinking text on
#: (``showThinkingSummaries``) gets ``"summarized"``; older models and other
#: setups no display or another one: their thinking never leaves the machine.
UPDATES_DISPLAY = "updates"


def summary_comment_text(entry: dict, block) -> str:
    """The comment a thinking block of *entry* carries, or ``""``.

    Only a ``thinking`` block with text, on a row whose ``thinkingDisplay``
    is exactly :data:`UPDATES_DISPLAY` AND whose ``staysIfReplyIsCut`` is
    ``True``. Every other thinking block (empty, ``"summarized"``, no
    display recorded, a display this reader does not know, the field
    missing or not ``True``) gives ``""``: when it cannot be told apart
    from real thinking, it is not shown. The block's signature is never
    read. For the busy card's comments only; the answer, the
    previews and every check that asks whether a turn said something read
    ``text`` blocks alone."""
    if not isinstance(block, dict) or block.get("type") != "thinking":
        return ""
    if entry.get("isSidechain") is True:    # an agent's row, not the parent's
        return ""
    if entry.get("thinkingDisplay") != UPDATES_DISPLAY:
        return ""
    if entry.get("staysIfReplyIsCut") is not True:
        return ""
    text = block.get("thinking")
    if not isinstance(text, str) or not text.strip():
        return ""
    return _strip_leaked_tool_xml(text)


def is_no_response_entry(entry: dict) -> bool:
    """True if *entry* is Claude Code's "this turn produced no text" marker.

    Claude Code writes assistant entries with ``message.model ==
    "<synthetic>"`` that no model produced, and they split into two groups
    that must be treated oppositely:

    ``isApiErrorMessage`` true
        Rate limits, expired auth, "Prompt is too long", 5xx. These must
        keep flowing through to the notify path — the turn's error check
        (``transport._turn_api_error``, roadmap 8.145) turns them into the
        error card and the retry button. Filtering
        them would silence every API-failure notification.
    ``isApiErrorMessage`` false
        Only ever ``NO_RESPONSE_TEXT``, recorded when a turn ended without
        the model emitting any text — typically the continuation prompt
        after an auto-compact.

    Only the second group is a placeholder. Discriminating on the flag
    rather than on the English text keeps error reporting intact and
    survives Anthropic rewording the placeholder.
    """
    if entry.get("isApiErrorMessage"):
        return False
    message = entry.get("message")
    return isinstance(message, dict) and message.get("model") == SYNTHETIC_MODEL


# Long-context degradation on newer Claude models occasionally causes
# the assistant to type its tool-invocation markup as plain-text content
# instead of using structured tool_use blocks. When that happens the
# raw XML rides along in the transcript's `text` block and — without
# scrubbing — lands verbatim in the Telegram summary. These regexes
# catch the leak patterns we've observed in the wild (Anthropic-style
# tool-use XML: `<invoke ...>...</invoke>`, standalone `<parameter>`
# blocks, `<function_calls>` wrappers) plus orphan opening/closing
# tags left behind by truncated emissions. Real structured tool_use
# lives in its own content block and never comes through this path,
# so no legitimate tool call is at risk.
_INVOKE_BLOCK_RE = re.compile(r"<invoke\b[^>]*>.*?</invoke>", re.DOTALL)
_PARAMETER_BLOCK_RE = re.compile(
    r"<parameter\b[^>]*>.*?</parameter>", re.DOTALL,
)
_FUNCTION_CALLS_BLOCK_RE = re.compile(
    r"<function_calls\b[^>]*>.*?</function_calls>", re.DOTALL,
)
_ORPHAN_TAG_RE = re.compile(
    r"</?(?:invoke|parameter|function_calls)\b[^>]*>",
)
_TRIPLE_BLANK_RE = re.compile(r"\n{3,}")


def _strip_prose_tool_xml(segment: str) -> str:
    """Apply the leak-strip regex chain to a single prose segment."""
    cleaned = _FUNCTION_CALLS_BLOCK_RE.sub("", segment)
    cleaned = _INVOKE_BLOCK_RE.sub("", cleaned)
    cleaned = _PARAMETER_BLOCK_RE.sub("", cleaned)
    return _ORPHAN_TAG_RE.sub("", cleaned)


def _strip_leaked_tool_xml(text: str) -> str:
    """Remove leaked tool-invocation XML from assistant text, fence-aware.

    Walks the text in triple-backtick-fence-aware chunks so that
    legitimate `<invoke>` / `<parameter>` / `<function_calls>` examples
    inside fenced code blocks (e.g. ```xml … ```) survive intact,
    while degraded-model leaks in prose are stripped. Empirically zero
    real leaks in production have appeared inside fences, so this loses
    nothing on the strip side.

    Splitting rule: `text.split("```")` produces alternating segments —
    index 0 is prose, index 1 is a code-fence body, index 2 is prose,
    and so on. Even indices are sanitized; odd indices are left
    verbatim. If the number of fences is odd (unbalanced / unclosed
    fence at end of text), the trailing "code" segment is
    conservatively preserved as if it were a still-open fence — the
    rare fail-open case, which prefers letting real content through
    over accidentally clipping it.

    Empty / whitespace-only input is returned unchanged. See the
    module-level regex block for the patterns handled.
    """
    if not text or ("<invoke" not in text
                    and "<parameter" not in text
                    and "<function_calls" not in text):
        return text
    parts = text.split("```")
    for i in range(0, len(parts), 2):
        parts[i] = _strip_prose_tool_xml(parts[i])
    cleaned = "```".join(parts)
    cleaned = _TRIPLE_BLANK_RE.sub("\n\n", cleaned)
    return cleaned.strip()


# Transcript timestamps are millisecond ISO-8601 (``2026-09-03T10:59:17.897Z``);
# the turn-start stamp is ``time.time()`` taken when the hook datagram
# landed. Same machine, same clock — the slack only absorbs the hook's own
# delivery latency, so text written the instant a turn began is never
# mistaken for the previous turn's.
TIMESTAMP_SLACK_SECONDS: float = 2.0


def _entry_timestamp(entry: dict) -> float | None:
    """Epoch seconds of a transcript entry's ``timestamp``, or None when
    the field is absent or unparseable."""
    raw = entry.get("timestamp")
    if not isinstance(raw, str) or not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"  # fromisoformat accepts "Z" only on 3.11+
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _entry_predates(entry: dict, since: float) -> bool:
    """True when the entry carries a timestamp older than ``since`` (less
    the slack). An entry with no usable timestamp is NOT treated as old:
    the file-level mtime guard in session_monitor already stands in front
    of this one, and refusing every timestamp-less transcript would blind
    the recovery path on any format change."""
    ts = _entry_timestamp(entry)
    return ts is not None and ts < since - TIMESTAMP_SLACK_SECONDS


def extract_last_response(
    transcript_path: str, *, since: float | None = None,
) -> str | None:
    """Return the raw markdown of the last assistant text response.

    Reads only the last 20 lines of the JSONL file (efficient for large
    transcripts), finds the last assistant message, and joins all text
    content blocks.

    Returns ``""`` when the newest assistant entry is Claude Code's
    no-response placeholder — the turn is over and produced nothing.
    Returns None on any error or if no assistant text is found.

    ``since`` (wall-clock epoch seconds) is the current turn's start. When
    given, the text found is accepted only if its own entry is not older
    than that; otherwise ``""`` is returned, exactly as for the
    placeholder. The scan skips assistant entries with no text (a turn
    that ended on tool calls, a background-job re-entry that produced
    nothing), so without this guard the newest text in the file is the
    PREVIOUS turn's answer — and the caller would publish it as the reply
    to the current prompt.

    The placeholder deliberately STOPS the scan rather than being skipped
    over. Continuing would find the newest *real* assistant text, which by
    definition belongs to an earlier turn, and the caller would publish it
    as the answer to the current prompt. A stale-but-plausible answer is
    much harder for a remote operator to catch than an empty one, so the
    empty result is the safe direction. Callers distinguish it from None
    to suppress their own cached-summary fallbacks.
    """
    return extract_last_response_entry(transcript_path, since=since)[0]


def extract_last_response_entry(
    transcript_path: str, *, since: float | None = None,
) -> tuple[str | None, float | None]:
    """``extract_last_response`` plus the wall-clock timestamp of the
    entry the text came from (None when there is no such text, or the
    entry carries no usable timestamp). The already-IDLE late-answer path
    needs it to tell an answer written before the last confirmed delivery
    from a genuinely undelivered one (roadmap 8.39)."""
    text, stamp, _api_error = _last_response(transcript_path, since)
    return text, stamp


def extract_last_response_flagged(
    transcript_path: str, *, since: float | None = None,
) -> tuple[str | None, bool]:
    """``extract_last_response`` plus whether the text is Claude Code's own
    API error record (``isApiErrorMessage``): the one transcript signal
    that a turn ended in an API error (roadmap 8.145). An answer that
    only mentions an error is not one."""
    text, _stamp, api_error = _last_response(transcript_path, since)
    return text, api_error


def _last_response(
    transcript_path: str, since: float | None,
) -> tuple[str | None, float | None, bool]:
    try:
        tail = _last_lines(transcript_path, 20)
    except (FileNotFoundError, PermissionError, OSError) as e:
        log.debug("Cannot read transcript %s: %s", transcript_path, e)
        return None, None, False

    for line in reversed(tail):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue

        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue

        if is_no_response_entry(entry):
            return "", None, False

        message = entry.get("message")
        content = message.get("content", []) if isinstance(message, dict) else []
        if isinstance(content, str):
            content = [content]     # one text block, not a run of characters
        elif not isinstance(content, list):
            continue
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text", "")
                if isinstance(text, str):
                    texts.append(text)
            elif isinstance(block, str):
                texts.append(block)

        if texts:
            if since is not None and _entry_predates(entry, since):
                log.info(
                    "transcript's newest text (%s) predates the current "
                    "turn — treating the turn as having produced none",
                    entry.get("timestamp"),
                )
                return "", None, False
            return (_strip_leaked_tool_xml("\n\n".join(texts)),
                    _entry_timestamp(entry), entry.get("isApiErrorMessage") is True)

    return None, None, False


def _content_text(content) -> str:
    """Flatten a transcript entry's message.content into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text", "")
                if isinstance(text, str):  # a hostile line's never joins
                    parts.append(text)
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def turn_appears_complete(transcript_path: str) -> bool:
    """Best-effort: does the transcript tail show the agent finished its turn?

    This is a fallback idle detector for the session monitor. The normal
    BUSY→IDLE transition comes from Claude's Stop hook; if that hook is
    missed (e.g. the user interrupts a pending permission then immediately
    sends a new prompt), the session would otherwise animate "Thinking…"
    forever. This lets the monitor recover.

    Conservative by design: returns True ONLY when the last meaningful entry
    clearly marks turn-end — an assistant message that stopped for a reason
    other than ``tool_use``, or a user interrupt marker. A still-thinking
    turn (last entry is the user prompt, no assistant reply yet) or a
    mid-tool turn (assistant ``tool_use`` / a ``tool_result``) returns False,
    so a turn in progress is never cut short.
    """
    if not transcript_path:
        return False
    try:
        tail = _last_lines(transcript_path, 40)
    except (FileNotFoundError, PermissionError, OSError):
        return False

    for line in reversed(tail):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            # A torn line, one nested past the parser's depth, or an
            # integer too long to read.
            continue
        if not isinstance(entry, dict):
            continue  # a bare number, string or null is no entry at all

        etype = entry.get("type")
        # Hook/bookkeeping records carry no turn signal — skip past them.
        if etype in ("system", "file-history-snapshot", "summary"):
            continue
        # Newer claude-code appends sidecar records after the final
        # assistant message (last-prompt, ai-title, mode, permission-mode,
        # …). They never carry a "message" field, while real turn entries
        # (assistant/user) always do — skip anything message-less so new
        # sidecar types can't strand a finished turn in BUSY.
        if "message" not in entry:
            continue

        msg = entry.get("message") or {}
        if not isinstance(msg, dict):
            # A turn entry of an unknown shape: don't risk a premature idle.
            return False
        if etype == "assistant":
            # tool_use → paused to call a tool, still mid-turn.
            # end_turn / stop_sequence / max_tokens / None → turn finished.
            return msg.get("stop_reason") != "tool_use"
        if etype == "user":
            if "Request interrupted" in _content_text(msg.get("content")):
                return True  # user aborted; agent is idle, awaiting input
            # A tool_result (agent will continue) or a fresh prompt (agent
            # hasn't answered yet) both mean the turn is still in progress.
            return False
        # Unknown tail entry — don't risk a premature idle.
        return False

    return False


#: The start of Claude Code's interrupt marker ("[Request interrupted by
#: user ...]"): Claude Code's own text, compared, never shown.
_MARKER_HEAD = " ".join(("Request", "interrupted"))
#: Slack for :func:`turn_tail_since`: its ``since`` is taken before the
#: keys that answer the dialog are typed, so what Claude writes in reply is
#: never older; this only absorbs the millisecond timestamps.
INTERRUPT_SLACK_SECONDS: float = 0.5

#: How much of the transcript's end :func:`turn_tail_since` reads: it is
#: polled on the daemon's one event loop, and a long session's transcript
#: is tens of MB. Its newest turn entries are always within this.
TAIL_READ_BYTES: int = 256 * 1024


def _tail_bytes(path: str, max_bytes: int = TAIL_READ_BYTES) -> tuple[bytes, int]:
    """The last *max_bytes* of *path* and the offset they start at. Raises
    OSError like ``open``."""
    with _open_path(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - max_bytes)
        f.seek(start)
        return f.read(max_bytes), start


def _split_tail(data: bytes, start: int) -> list[str]:
    lines = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]
    return lines


def _tail_lines(path: str, max_bytes: int = TAIL_READ_BYTES) -> list[str]:
    """The complete lines in the last *max_bytes* of *path* (a first line
    cut by the seek is dropped). Raises OSError like ``open``."""
    data, start = _tail_bytes(path, max_bytes)
    return _split_tail(data, start)


_AGENTS_KILLED = b'"agents_killed"'


def agents_killed_since(path: str, since_wall: float) -> float | None:
    """When (epoch seconds) Claude Code last wrote its ``agents_killed``
    line in *path* (a ``system`` line written the moment its kill chord
    stopped the background agents, 2.1.312), if at or after *since_wall*;
    None when there is none that new, or no file. Reads only the file's
    last :data:`TAIL_READ_BYTES`, and parses lines only when those bytes
    hold the subtype at all. A line with no usable timestamp is not
    counted. Never raises."""
    if not path:
        return None
    try:
        data, start = _tail_bytes(path)
    except (OSError, ValueError):
        return None
    if _AGENTS_KILLED not in data:
        return None
    for line in reversed(_split_tail(data, start)):
        if '"agents_killed"' not in line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (not isinstance(entry, dict) or entry.get("type") != "system"
                or entry.get("subtype") != "agents_killed"):
            continue
        at = _entry_timestamp(entry)
        if at is not None and at >= since_wall:
            return at
        if at is not None:
            # The newest one is older: so is every line before it.
            return None
    return None


def last_exchange_at(path: str) -> float | None:
    """When the conversation in *path* last had a user or assistant entry
    (epoch seconds), from the last :data:`TAIL_READ_BYTES` of the file; None
    when none is there or the file cannot be read. How old the
    conversation is to Claude Code's resume questions (roadmap 8.127).
    Never raises."""
    if not path:
        return None
    try:
        lines = _tail_lines(path)
    except (OSError, ValueError):
        return None
    for line in reversed(lines):
        if '"user"' not in line and '"assistant"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant"):
            continue
        at = _entry_timestamp(entry)
        if at is not None:
            return at
    return None


def turn_tail_since(transcript_path: str, since: float) -> str | None:
    """What the transcript's newest turn entry says about a turn whose
    permission prompt was answered by typing into Claude Code's dialog at
    *since* (epoch seconds, taken before the keys):

    - ``"marker"``: Claude Code's interrupt marker (a user record reading
      "[Request interrupted by user ...]") written since then: the turn
      ended the way an interrupt ends it, and Claude waits for input;
    - ``"other"``: some other turn entry written since then (the rejected
      tool's result with no marker after it yet, a new prompt, Claude's
      own text): something happened that is not that end;
    - ``None``: nothing written since then, or no transcript.

    Pinned Claude Code behaviour (roadmap 8.99, 8.126): Escape in the
    dialog (aipager's typed refusal), like its "No, and tell Claude what to
    do differently (esc)" row, ends the turn and writes ``[Request
    interrupted by user for tool use]``. The live 2.1.291 run (2026-10-07) showed the rest: no
    PostToolUse and no Stop after the typed Deny, and a transcript that
    read as a finished turn while the tool was still counted in flight.

    Bookkeeping and sidecar records are skipped exactly as
    :func:`turn_appears_complete` skips them. An entry with no usable
    timestamp is dated by the file's own time. Reads only the file's last
    :data:`TAIL_READ_BYTES`. Never raises.
    """
    if not transcript_path:
        return None
    try:
        tail = _tail_lines(transcript_path)
        mtime = os.path.getmtime(transcript_path)
    except (FileNotFoundError, PermissionError, OSError):
        return None
    for line in reversed(tail):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") in ("system", "file-history-snapshot", "summary"):
            continue
        if "message" not in entry:
            continue
        ts = _entry_timestamp(entry)
        stamp = ts if ts is not None else mtime
        if stamp < since - INTERRUPT_SLACK_SECONDS:
            return None
        msg = entry.get("message") or {}
        if (entry.get("type") == "user" and isinstance(msg, dict)
                and _MARKER_HEAD in _content_text(msg.get("content"))):
            return "marker"
        return "other"
    return None


#: Claude Code's whole interrupt entry ("[Request interrupted by user]", also
#: "... for tool use]"): a prompt that merely holds the words is none.
_INTERRUPT_ENTRY = re.compile(r"\[" + _MARKER_HEAD + r"[^\]\n]*\]")


def _newest_turn_entry(transcript_path: str) -> tuple[str, str, float | None] | None:
    """The conversation's newest entry, ``(kind, text, time)``: *kind* is
    ``"prompt"``, ``"interrupt"``, or ``"answer"`` (Claude's, or a tool's
    result). None when the last :data:`TAIL_READ_BYTES` hold none. Raises
    OSError like ``open``."""
    for line in reversed(_tail_lines(transcript_path)):
        try:
            entry = json.loads(line) if line.strip() else None
        except (ValueError, RecursionError):
            continue
        if (not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant")
                or entry.get("isMeta") is True or entry.get("isSidechain") is True):
            continue
        msg = entry.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        stamp = _entry_timestamp(entry)
        if entry["type"] == "assistant" or isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return "answer", "", stamp
        text = _content_text(content)
        kind = "interrupt" if _INTERRUPT_ENTRY.fullmatch(text.strip()) else "prompt"
        return kind, text, stamp
    return None


def prompt_unanswered(transcript_path: str, typed_at: float | None = None) -> bool | None:
    """Whether the newest entry of the conversation at *transcript_path* is
    a prompt nothing followed, or is older than *typed_at* (when aipager
    typed its last prompt: interrupted at once, that one is never written).
    After an interrupt that means Claude Code
    (2.1.358, measured) put the prompt back into its input box: an
    interrupt that leaves it in the conversation writes its marker, and an
    answer that had begun its own entry. False when something followed it,
    None when that cannot be told (no transcript, no entry in the last
    :data:`TAIL_READ_BYTES`). Never raises."""
    if not transcript_path:
        return None
    try:
        newest = _newest_turn_entry(transcript_path)
    except FileNotFoundError:
        # A new conversation's first prompt, never written.
        return True if typed_at is not None else None
    except OSError:
        return None
    if newest is None:
        return None
    kind, _text, stamp = newest
    if typed_at is not None and stamp is not None and stamp < typed_at:
        return True
    return kind == "prompt"


def running_prompt_chars(transcript_path: str) -> int:
    """How long the prompt is that nothing has followed yet, 0 when there is
    none (or it cannot be read). Never raises."""
    try:
        newest = _newest_turn_entry(transcript_path) if transcript_path else None
    except OSError:
        newest = None
    return len(newest[1]) if newest is not None and newest[0] == "prompt" else 0


#: ``system`` subtypes Claude Code writes when a turn ends: one dated after
#: a saved prompt was shown means the turn it belonged to is over.
_TURN_END_SUBTYPES = frozenset({"turn_duration", "stop_hook_summary"})


def _only_the_saved_tool_use(msg: dict, tool_use_id: str, tool_name: str) -> bool:
    """True when every content block of the assistant message *msg* is a
    ``tool_use`` of the saved prompt: the same id when one was saved, else
    the same tool name."""
    content = msg.get("content")
    if not isinstance(content, list) or not content:
        return False
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            return False
        if tool_use_id:
            if block.get("id") != tool_use_id:
                return False
        elif not tool_name or block.get("name") != tool_name:
            return False
    return True


def _answers_tool_use(msg: dict, tool_use_id: str) -> bool:
    """True when the user message *msg* carries a ``tool_result`` for
    *tool_use_id*."""
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(block, dict) and block.get("type") == "tool_result"
               and block.get("tool_use_id") == tool_use_id
               for block in content)


def saved_prompt_evidence(transcript_path: str, since_wall: float,
                          tool_use_id: str, tool_name: str) -> str:
    """What the transcript says about a permission prompt shown at
    *since_wall* (epoch seconds) that the state file kept across a daemon
    restart (roadmap 8.102):

    - ``"answered"``: a ``tool_result`` for the saved *tool_use_id* (a
      non-empty one), whatever its date: the tool was answered;
    - ``"moved_on"``: a turn entry dated at or after *since_wall*: a user
      line (a tool result, the interrupt marker, a new prompt), a
      ``system`` ``turn_duration`` / ``stop_hook_summary`` line, or an
      assistant line other than the prompt's own pending ``tool_use``;
    - ``"none"``: nothing contradicts the prompt (also when the file does
      not exist yet: a first turn not flushed);
    - ``"unreadable"``: no path, or the file could not be read.

    Not a positive match, by necessity: Claude Code writes its transcript
    only after a tool-result round, so while its permission dialog waits
    the pending tool_use is normally NOT on disk and the tail can still be
    the previous turn's end (orchestrator evidence, 2026-10-07). So the
    check asks only whether anything contradicts the saved prompt. When the
    prompt's own tool_use does show (same id, or same tool name when no
    id was saved), it is not a contradiction.

    ``queue-operation`` lines, other ``system`` subtypes,
    ``file-history-snapshot``, ``summary`` and message-less sidecar lines
    are skipped. An entry with no usable timestamp is dated by the file's
    own time. Reads only the file's last :data:`TAIL_READ_BYTES`. Never
    raises.
    """
    if not transcript_path:
        return "unreadable"
    try:
        tail = _tail_lines(transcript_path)
        mtime = os.path.getmtime(transcript_path)
    except FileNotFoundError:
        return "none"
    except Exception:  # noqa: BLE001 - never raises, by contract
        return "unreadable"
    try:
        return _saved_prompt_evidence_in(tail, mtime, since_wall,
                                         tool_use_id, tool_name)
    except Exception:  # noqa: BLE001 - never raises, by contract
        return "unreadable"


def _saved_prompt_evidence_in(tail: list[str], mtime: float, since_wall: float,
                              tool_use_id: str, tool_name: str) -> str:
    """:func:`saved_prompt_evidence` over the read *tail*; may raise on a
    line shape nothing here foresaw (the caller turns that into
    ``"unreadable"``)."""
    moved_on = False
    for line in tail:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue  # torn, or nested past the parser's depth
        if not isinstance(entry, dict):
            continue
        etype = entry.get("type")
        msg = entry.get("message")
        if (etype == "user" and tool_use_id and isinstance(msg, dict)
                and _answers_tool_use(msg, tool_use_id)):
            return "answered"
        ts = _entry_timestamp(entry)
        stamp = ts if ts is not None else mtime
        if stamp < since_wall:
            continue
        if etype == "system":
            subtype = entry.get("subtype")
            if isinstance(subtype, str) and subtype in _TURN_END_SUBTYPES:
                moved_on = True
            continue
        if etype not in ("user", "assistant") or "message" not in entry:
            continue
        if etype == "user":
            moved_on = True
        elif not (isinstance(msg, dict)
                  and _only_the_saved_tool_use(msg, tool_use_id, tool_name)):
            moved_on = True
    return "moved_on" if moved_on else "none"


def tool_call_result(path: str, tool_use_id: str, tool_name: str,
                     command_sha: str) -> str:
    """How one Bash tool call came back, from the transcript *path*
    (roadmap 8.128: Claude Code refuses its risky-removal prompt by itself
    with no hook, and only this result tells):

    - ``"error"``: a ``tool_result`` for *tool_use_id* with ``is_error``
      true, and the call's own ``tool_use`` (same id, *tool_name*, a
      ``command`` whose sha256 hex is *command_sha*) is in the tail;
    - ``"ok"``: the same match, and the result is not an error;
    - ``"absent"``: no result for the id (also when the file does not
      exist yet: the transcript is written lazily);
    - ``"mismatch"``: a result for the id, but its ``tool_use`` is not in
      the tail or is another call (the id was borrowed from a parallel
      call of the same tool);
    - ``"unreadable"``: an empty path or id, or the file cannot be read.

    Reads only ``type``, ``tool_use_id``, ``is_error``, ``id``, ``name``
    and ``input.command``: never Claude Code's text. Reads the file's last
    :data:`TAIL_READ_BYTES` only and never moves the card stream's offset.
    Never raises."""
    if not path or not isinstance(tool_use_id, str) or not tool_use_id:
        return "unreadable"
    try:
        tail = _tail_lines(path)
    except FileNotFoundError:
        return "absent"
    except Exception:  # noqa: BLE001 - never raises, by contract
        return "unreadable"
    try:
        return _tool_call_result_in(tail, tool_use_id, tool_name, command_sha)
    except Exception:  # noqa: BLE001 - never raises, by contract
        return "unreadable"


def _tool_call_result_in(tail: list[str], tool_use_id: str, tool_name: str,
                         command_sha: str) -> str:
    """:func:`tool_call_result` over the read *tail*."""
    result = None  # the result's is_error, once seen
    call_matches = False
    for line in tail:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue  # torn, or nested past the parser's depth
        if not isinstance(entry, dict):
            continue
        msg = entry.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        etype = entry.get("type")
        for block in content:
            if not isinstance(block, dict):
                continue
            if (etype == "user" and block.get("type") == "tool_result"
                    and block.get("tool_use_id") == tool_use_id):
                result = block.get("is_error") is True
            elif (etype == "assistant" and block.get("type") == "tool_use"
                    and block.get("id") == tool_use_id):
                inp = block.get("input")
                command = inp.get("command") if isinstance(inp, dict) else None
                call_matches = (
                    block.get("name") == tool_name and isinstance(command, str)
                    and bool(command_sha)
                    and hashlib.sha256(command.encode("utf-8", "surrogatepass"))
                    .hexdigest() == command_sha)
    if result is None:
        return "absent"
    if not call_matches:
        return "mismatch"
    return "error" if result else "ok"


def interrupted_since(transcript_path: str, since: float) -> bool:
    """True when :func:`turn_tail_since` reads Claude Code's interrupt
    marker written at or after *since*."""
    return turn_tail_since(transcript_path, since) == "marker"


#: What :func:`terminal_end_kind` reads from the marker after a terminal
#: answer ended the turn (roadmap 8.152).
END_RAN = "ran"
END_DENIED = "denied"
END_UNKNOWN = "unknown"


def _is_turn_entry(entry) -> bool:
    """A user or assistant line with a message (what
    :func:`turn_tail_since` reads; bookkeeping lines are not)."""
    return (isinstance(entry, dict) and entry.get("type") in ("user", "assistant")
            and isinstance(entry.get("message"), dict))


def _is_marker(entry: dict) -> bool:
    """Claude Code's interrupt marker, read as :func:`turn_tail_since`
    reads it."""
    msg = entry["message"]
    return (entry.get("type") == "user" and isinstance(msg, dict)
            and _MARKER_HEAD in _content_text(msg.get("content")))


def terminal_end_kind(transcript_path: str, tool_use_id: str = "") -> str:
    """How the turn that just ended at Claude Code's interrupt marker
    treated the call its permission dialog asked about (roadmap 8.152),
    from the two newest turn entries of the transcript: the marker, and
    right before it the call's result marked ``toolDenialKind``
    ``"user-rejected"`` (both ends below write that same result):

    - :data:`END_RAN`: the marker names the interrupted message
      (``interruptedMessageId``), and that assistant message holds the
      rejected call's ``tool_use``: the call was allowed and ran, and
      Escape (or ctrl+c) at the terminal stopped it while it ran;
    - :data:`END_DENIED`: the marker names no message: "No" or Escape in
      the dialog itself;
    - :data:`END_UNKNOWN`: anything else (no marker as the newest turn
      entry, no rejected result right before it, a named message that is
      not found or holds no such call, an older Claude Code that writes
      neither field, an unreadable file).

    *tool_use_id*: the prompt's call, when known; the rejected result
    must then be for it. Pinned Claude Code 2.1.312 behaviour (release
    harness, 2026-10-28; D3, D5 and Escape in the dialog): every case
    writes the same result (``toolUseResult`` "User rejected tool use")
    and marker text and fires no hook; only the marker's
    ``interruptedMessageId`` differs. Reads ids and field names only,
    never Claude Code's wording beyond the marker test
    :func:`turn_tail_since` makes. Reads the file's last
    :data:`TAIL_READ_BYTES`. Never raises."""
    if not transcript_path:
        return END_UNKNOWN
    try:
        tail = _tail_lines(transcript_path)
    except Exception:  # noqa: BLE001 - never raises, by contract
        return END_UNKNOWN
    try:
        return _terminal_end_kind_in(tail, tool_use_id if isinstance(tool_use_id, str)
                                     else "")
    except Exception:  # noqa: BLE001 - never raises, by contract
        return END_UNKNOWN


def _terminal_end_kind_in(tail: list[str], tool_use_id: str) -> str:
    """:func:`terminal_end_kind` over the read *tail*."""
    entries = []
    for line in tail:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if _is_turn_entry(entry):
            entries.append(entry)
    if len(entries) < 2 or not _is_marker(entries[-1]):
        return END_UNKNOWN
    marker, before = entries[-1], entries[-2]
    content = before["message"].get("content")
    if (before.get("type") != "user" or before.get("toolDenialKind") != "user-rejected"
            or not isinstance(content, list)):
        return END_UNKNOWN
    ids = {b.get("tool_use_id") for b in content
           if isinstance(b, dict) and b.get("type") == "tool_result"
           and isinstance(b.get("tool_use_id"), str) and b.get("tool_use_id")}
    if not ids or (tool_use_id and tool_use_id not in ids):
        return END_UNKNOWN
    if "interruptedMessageId" not in marker:
        return END_DENIED
    named = marker["interruptedMessageId"]
    if not (isinstance(named, str) and named):
        return END_UNKNOWN
    for entry in entries[:-2]:
        msg = entry["message"]
        if entry.get("type") != "assistant" or msg.get("id") != named:
            continue
        blocks = msg.get("content")
        if isinstance(blocks, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") in ids
                for b in blocks):
            return END_RAN
    return END_UNKNOWN


def read_turn_stream(
    transcript_path: str, offset: int,
) -> tuple[list[tuple[str, str]], int]:
    """Read assistant text and tool calls appended after *offset*, in file order.

    Returns ``(items, new_offset)`` where *items* is a list of
    ``("text", block)`` and ``("tool", tool_name)`` pairs in the order they
    appear in the file. Text blocks are NOT joined or cleaned here — that is
    ``read_turn_text``'s job.

    The interleaving is the point: Claude Code fires its PreToolUse hook
    *before* it flushes the assistant entry, so hook arrival order says
    nothing about whether a piece of prose came before or after a tool call.
    The transcript's own byte order does.

    *new_offset* is the byte offset of the last **complete** line consumed — a
    trailing line that does not end in ``\\n`` (i.e. still being written) is NOT
    consumed, so the next call picks it up once it is complete.

    Returns ``([], offset)`` on any error — the function never raises.

    The same walk as :func:`read_turn_blocks` with the message id dropped —
    kept as its own name so the transcript-fallback path's contract (and
    its tests) are untouched. ``"summary"`` items (a comment filed as a
    thinking update) pass through as ``("summary", text)``: the fallback
    shows them as prose, :func:`read_turn_text` keeps ``"text"`` only.
    ``"queue"`` items (see :func:`read_turn_blocks`)
    are dropped here rather than passed through: this function's callers
    (``_read_stream_text`` via ``read_turn_text``) treat anything that
    isn't ``"tool"`` as prose text to append to the draft, and a 4-tuple
    has no ``.split()`` — passing one through would raise deep inside the
    live card's rendering path instead of here.
    """
    items, new_offset = read_turn_blocks(transcript_path, offset)
    return ([(kind, value) for kind, value, _mid in items
             if kind != "queue"], new_offset)


def read_turn_blocks(
    transcript_path: str, offset: int,
) -> tuple[list[tuple[str, str, str]], int]:
    """:func:`read_turn_stream` plus the assistant message each item came
    from: ``("text", block, message_id)`` / ``("tool", tool_name,
    message_id)``, *message_id* being the entry's ``message.id`` (``""``
    when absent). A ``{"type": "queue-operation", ...}`` line (design.md
    "turn anchor follows consumption") yields
    ``("queue", (operation, reason, content, timestamp), "")`` instead —
    still a 3-tuple, so every ``for kind, value, mid in items:`` unpack
    keeps working; here ``value`` is itself a 4-tuple and ``mid`` is
    always ``""`` (a queue-operation line carries no ``message.id``).

    Claude Code writes one line per content block, every line of one
    message carrying the same id, and flushes a message's lines together
    once its tool-result round ends.

    A thinking block that carries a comment for the person (Claude Code's
    thinking "updates", :func:`summary_comment_text`) yields
    ``("summary", text, message_id)`` (roadmap 8.177); other thinking
    blocks yield nothing. The id is what ties a sentence the
    MessageDisplay hook already delivered (it carries the same
    ``message_id``) to the tool_use blocks of ITS message — the exact
    "which rows did this sentence introduce" the busy card anchors on
    ("transcript-exact-sentence-anchors"). Same offset, partial-line and
    error rules as :func:`read_turn_stream`.
    """
    if not transcript_path:
        return ([], offset)
    # Bounded (roadmap 8.175): complete lines only, at most
    # transcript_io.READ_BUDGET_BYTES a call, base64 runs dropped, an
    # unknown offset in a big file starting near its end. A trailing line
    # with no newline yet is never consumed: counting it advanced the
    # offset past a half-written line, whose rest then failed to parse and
    # was silently skipped (that stalled the streaming draft once).
    try:
        lines, new_offset = _forward_lines(transcript_path, offset)
    except (FileNotFoundError, PermissionError, OSError) as exc:
        log.debug("read_turn_stream: cannot open %s: %s", transcript_path, exc)
        return ([], offset)

    items: list[tuple[str, str, str]] = []
    for line_bytes in lines:
        line = line_bytes.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        if not isinstance(entry, dict):
            continue
        etype = entry.get("type")
        if etype == "queue-operation":
            # design.md "turn anchor follows consumption": Claude Code
            # writes one of these at the moment it enqueues/dequeues/
            # drops/absorbs a piece of queued input. Carried as its own
            # 3-tuple item — `value` is itself a 4-tuple
            # (operation, reason, content, timestamp) — so every
            # existing `for kind, value, mid in items:` unpack keeps
            # working; `mid` is always "" since this line carries no
            # `message.id`. Callers that don't know about "queue" treat
            # it as inert (see read_turn_stream's filter below).
            items.append(("queue", (
                entry.get("operation", ""), entry.get("reason"),
                entry.get("content", ""), entry.get("timestamp"),
            ), ""))
            continue
        if etype != "assistant":
            continue
        # Skip the no-response placeholder but keep the offset advancing —
        # streaming it would push "No response requested." into the draft
        # as though it were the reply taking shape.
        if is_no_response_entry(entry):
            continue
        message = entry.get("message", {})
        if not isinstance(message, dict):
            continue
        mid = message.get("id", "")
        mid = mid if isinstance(mid, str) else ""
        content = message.get("content", [])
        if isinstance(content, str):
            # A bare-string content is one text block, not a run of
            # one-character blocks.
            content = [content]
        elif not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict):
                kind = block.get("type")
                if kind == "text":
                    text = block.get("text", "")
                    t = _strip_leaked_tool_xml(text) if isinstance(text, str) else ""
                    if t:
                        items.append(("text", t, mid))
                elif kind == "tool_use":
                    name = block.get("name", "")
                    items.append(("tool", name if isinstance(name, str) else "", mid))
                elif kind == "thinking":
                    # Roadmap 8.177: a comment Claude Code filed as a
                    # thinking "update" (never real thinking, see
                    # summary_comment_text).
                    t = summary_comment_text(entry, block)
                    if t:
                        items.append(("summary", t, mid))
            elif isinstance(block, str) and block:
                t = _strip_leaked_tool_xml(block)
                if t:
                    items.append(("text", t, mid))

    return (items, new_offset)


_QUEUE_OP_MARK = b'"queue-operation"'

#: Lines :func:`prefetch` read in a thread for ``(path, offset)``:
#: ``(when, lines, new offset)``. :func:`read_turn_blocks` and
#: :func:`read_queue_events` take them from here when they are asked for
#: that offset, so the busy card's tick never reads the file on the event
#: loop (roadmap 8.175). Append-only files: what lies past an offset never
#: changes, so an entry stays right; it is only dropped as old.
_PREFETCHED: dict[tuple[str, int], tuple[float, list[bytes], int]] = {}
_PREFETCH_TTL_SECONDS = 10.0
_PREFETCH_MAX = 16


def prefetch(path: str, offsets) -> None:
    """Read *path* from each of *offsets* (bounded, as the readers would)
    and keep the lines for the next :func:`read_turn_blocks` /
    :func:`read_queue_events` call at that offset. Blocking: run it in a
    thread. Never raises."""
    now = time.monotonic()
    for key in [k for k, v in _PREFETCHED.items() if now - v[0] > _PREFETCH_TTL_SECONDS]:
        _PREFETCHED.pop(key, None)
    for offset in dict.fromkeys(offsets):
        try:
            lines, new_offset = transcript_io.read_forward(path, offset)
        except (OSError, ValueError):
            continue
        while len(_PREFETCHED) >= _PREFETCH_MAX:
            _PREFETCHED.pop(next(iter(_PREFETCHED)), None)
        _PREFETCHED[(path, offset)] = (time.monotonic(), lines, new_offset)


def _forward_lines(path: str, offset: int) -> tuple[list[bytes], int]:
    """The lines from *offset*: prefetched ones when :func:`prefetch` read
    them lately, else read now (bounded). Raises OSError like ``open``."""
    hit = _PREFETCHED.get((path, offset))
    if hit is not None and time.monotonic() - hit[0] <= _PREFETCH_TTL_SECONDS:
        # Not taken out: the other reader at the same offset gets the same
        # lines (both parse the same bytes).
        return list(hit[1]), hit[2]
    # Read here (the event loop): at most LOOP_READ_BYTES; a line that ends
    # further waits for the thread's read.
    return transcript_io.read_forward(path, offset, window=transcript_io.LOOP_READ_BYTES)


def read_queue_events(
    transcript_path: str, offset: int,
) -> tuple[list[tuple[str, str | None, str, object]], int]:
    """Read the ``queue-operation`` lines appended after *offset*, in file
    order, as ``(operation, reason, content, timestamp)`` — the same 4-tuple
    :func:`read_turn_blocks` carries as a ``"queue"`` item's value.

    The queue scan's own reader (roadmap 8.47): it keeps its own offset,
    because :func:`read_turn_stream` — the prose fallback that runs while
    the MessageDisplay hook is not yet known live — shares
    ``stream_offset`` and DROPS queue lines, so an ``absorbed_mid_turn``
    line it read past was lost for good. Lines without the marker are
    skipped by a byte search before any JSON parse.

    Same offset rules as :func:`read_turn_stream`: a trailing partial line
    is not consumed, and any error returns ``([], offset)``.
    """
    if not transcript_path:
        return ([], offset)
    try:
        lines, new_offset = _forward_lines(transcript_path, offset)
    except (FileNotFoundError, PermissionError, OSError) as exc:
        log.debug("read_queue_events: cannot open %s: %s", transcript_path, exc)
        return ([], offset)
    events: list[tuple[str, str | None, str, object]] = []
    for line_bytes in lines:
        if _QUEUE_OP_MARK not in line_bytes:
            continue
        try:
            entry = json.loads(line_bytes.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        if not isinstance(entry, dict) or entry.get("type") != "queue-operation":
            continue
        content = entry.get("content", "")
        events.append((
            entry.get("operation", "") or "", entry.get("reason"),
            content if isinstance(content, str) else "",
            entry.get("timestamp"),
        ))
    return (events, new_offset)


#: How far back :func:`read_still_queued` looks. Claude Code runs its whole
#: queue when a turn ends, so anything still queued was enqueued during the
#: running turn; a message older than this window is simply not evidence.
QUEUE_EVIDENCE_WINDOW_BYTES = 8 * 1024 * 1024


def read_still_queued(
    transcript_path: str, *, window: int = QUEUE_EVIDENCE_WINDOW_BYTES,
) -> list[str]:
    """The ``content`` of every ``enqueue`` line Claude Code has written no
    fate for yet: the exact evidence that it holds a message in its queue
    right now (roadmap 8.37).

    Only positive evidence counts, because a teardown acts on this by
    typing Escape, and an Escape into an empty queue interrupts the running
    turn. So every line that might have taken a message out of the queue
    is read as having taken it:

    - ``remove`` naming a content (``absorbed_mid_turn``,
      ``delivered_to_agent``) takes that one message;
    - ``dequeue`` and a bare ``remove`` carry no content, and ``popAll``
      empties the queue into the input box: each ends the evidence for
      every message enqueued before it. A ``dequeue`` names no message,
      and Claude Code usually writes one per queued message in the same
      instant, but not always (a task notification can stay queued behind
      a single one). Which message it took cannot be known, and the
      oldest-first guess goes wrong once a queue line is missing, so no
      message keeps its evidence past one: a message still queued behind
      it is missed (no keys), never an empty queue reported as full;
    - an operation this reader does not know does the same.

    Reads at most the last *window* bytes; a missing or unreadable file is
    no evidence (``[]``).
    """
    if not transcript_path:
        return []
    try:
        with _open_path(transcript_path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - window)
            fh.seek(start)
            raw = fh.read(window)
    except (OSError, ValueError) as exc:
        log.debug("read_still_queued: cannot read %s: %s", transcript_path, exc)
        return []
    lines = raw.split(b"\n")[:-1]   # the last element is never a whole line
    if start and lines:
        lines = lines[1:]           # the window began mid-line
    queued: list[str] = []
    for line_bytes in lines:
        if _QUEUE_OP_MARK not in line_bytes:
            continue
        try:
            entry = json.loads(line_bytes.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        if not isinstance(entry, dict) or entry.get("type") != "queue-operation":
            continue
        operation = entry.get("operation")
        content = entry.get("content")
        if operation == "enqueue":
            queued.append(content if isinstance(content, str) else "")
        elif (operation == "remove" and isinstance(content, str)
              and content):
            if content in queued:
                queued.remove(content)
        else:
            queued.clear()
    return queued


def read_turn_text(transcript_path: str, offset: int) -> tuple[str, int]:
    """Read assistant text blocks appended to *transcript_path* after *offset*.

    Returns ``(text, new_offset)`` where *text* is all assistant text blocks
    found in the bytes starting at *offset*, joined by blank lines and passed
    through ``_strip_leaked_tool_xml``.  *new_offset* is the byte offset of
    the last **complete** line consumed — a trailing line that does not end in
    ``\\n`` (i.e. still being written) is NOT consumed and the offset is not
    advanced past it, so the next call picks it up once it is complete.

    Returns ``("", offset)`` on any error (file not found, permission denied,
    JSON decode, etc.) — the function never raises.
    """
    items, new_offset = read_turn_stream(transcript_path, offset)
    texts = [t for kind, t in items if kind == "text"]
    if not texts:
        return ("", new_offset)
    return ("\n\n".join(texts), new_offset)


def is_synthetic_entry(entry: dict) -> bool:
    """True for an assistant entry no model produced (``message.model ==
    "<synthetic>"``): an API error (``isApiErrorMessage`` true — expired
    auth, rate limit, 5xx) or the no-response placeholder. Neither is
    something Claude *said*, so a "where did it leave off" preview must
    look past them (roadmap 8.34). The turn-summary path
    (:func:`extract_last_response`) deliberately does NOT use this: there
    an API error is the turn's outcome and raises the error card."""
    message = entry.get("message")
    return isinstance(message, dict) and message.get("model") == SYNTHETIC_MODEL


# Backward tail read for :func:`last_real_assistant_text`. A reply can sit
# behind a long run of tool traffic (tool results carry whole files), so
# the reader walks back chunk by chunk, but never past the byte cap — a
# transcript with no real reply in its last few MiB gets the empty state
# rather than a full-file scan.
_TAIL_CHUNK_BYTES = 64 * 1024
_TAIL_MAX_BYTES = transcript_io.LOOP_READ_BYTES     # read on the event loop


def _entry_text(entry: dict) -> str:
    message = entry.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content", [])
    if isinstance(content, str):
        content = [content]
    elif not isinstance(content, list):
        return ""
    texts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text", "")
            if isinstance(text, str):
                texts.append(text)
        elif isinstance(block, str):
            texts.append(block)
    return "\n\n".join(t for t in texts if t)


def last_real_assistant_text(transcript_path: str) -> str | None:
    """Return the newest assistant text a model actually wrote, or None.

    Walks the file backwards from its end in ``_TAIL_CHUNK_BYTES`` steps
    (seek-based: cost is bounded by how far back the reply sits, capped
    at ``_TAIL_MAX_BYTES``, not by the file's size). Synthetic entries
    (:func:`is_synthetic_entry`) and text-less assistant entries are
    skipped, so a trailing API error falls back to the reply before it.
    A trailing line with no newline yet is still being written and is
    ignored. Returns None on any error or when nothing real is found.

    A line longer than a chunk is assembled from its pieces once, when
    its start is found — never re-split per chunk — so a multi-MiB tool
    result in front of the reply costs one pass over its bytes.
    """
    if not transcript_path:
        return None
    try:
        with _open_path(transcript_path, "rb") as fh:
            fh.seek(0, 2)
            end = fh.tell()
            pos = end
            # Pieces of the line being assembled, in reverse file order.
            pending: list[bytes] = []
            tail_dropped = False
            while pos > 0 and end - pos < _TAIL_MAX_BYTES:
                step = min(_TAIL_CHUNK_BYTES, pos)
                pos -= step
                fh.seek(pos)
                parts = fh.read(step).split(b"\n")
                if len(parts) == 1:
                    pending.append(parts[0])
                    continue
                # parts[-1] + pending ends where the previously seen
                # newline was — or, before any newline was seen, it is
                # the half-written last line: never a complete record.
                last = parts[-1] + b"".join(reversed(pending))
                candidates = parts[1:-1]
                if tail_dropped:
                    candidates.append(last)
                tail_dropped = True
                # parts[0] may start mid-line unless this is the file's start.
                if pos > 0:
                    pending = [parts[0]]
                else:
                    pending = []
                    candidates.insert(0, parts[0])
                for raw in reversed(candidates):
                    text = _real_text_of_line(raw)
                    if text:
                        return text
            if pos == 0 and pending and tail_dropped:
                return _real_text_of_line(b"".join(reversed(pending))) or None
    except (FileNotFoundError, PermissionError, OSError) as e:
        log.debug("Cannot read transcript %s: %s", transcript_path, e)
    return None


def _real_text_of_line(raw: bytes) -> str:
    """The model-written text of one JSONL line, or "" — never raises: a
    malformed line must not break the Mini App's poll or the picker."""
    line = raw.strip()
    if not line or b'"assistant"' not in line:
        return ""
    try:
        entry = json.loads(line)
    except (ValueError, RecursionError):  # not JSON, or too deep to read
        return ""
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return ""
    if is_synthetic_entry(entry):
        return ""
    return _strip_leaked_tool_xml(_entry_text(entry)).strip()


def _collapse_preview(raw: str | None, max_chars: int) -> str:
    if not raw:
        return ""
    collapsed = " ".join(raw.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


def last_assistant_preview(transcript_path: str, max_chars: int = 200) -> str:
    """Return a single-line, length-capped preview of the last assistant text.

    Used by the /resume picker, the post-resume confirmation and the GONE
    snapshot to remind the user where they left off. Built on
    :func:`last_real_assistant_text`, so a synthetic API error or
    no-response placeholder is never the preview — the real reply before
    it is. Whitespace is collapsed to single spaces; if the text exceeds
    ``max_chars`` an ellipsis is appended. Returns "" on any error
    (missing transcript, no real assistant text, etc.) so callers can
    render "no preview" unconditionally.
    """
    if not transcript_path:
        return ""
    return _collapse_preview(last_real_assistant_text(transcript_path), max_chars)


# (path, max_chars) → (size, mtime_ns, preview). The Mini App polls a
# session's detail every 2.5 s per open page; one os.stat per poll is the
# whole cost while the transcript is unchanged. Bounded: cleared whole
# when it outgrows the cap (entries are cheap to rebuild).
_PREVIEW_CACHE_MAX = 256
_preview_cache: dict[tuple[str, int], tuple[int, int, str]] = {}


def cached_last_assistant_preview(
    transcript_path: str, max_chars: int = 200,
) -> str:
    """:func:`last_assistant_preview`, re-read only when the transcript's
    (size, mtime) changed since the last call for the same path."""
    if not transcript_path:
        return ""
    try:
        st = os.stat(transcript_path)
    except OSError:
        _preview_cache.pop((transcript_path, max_chars), None)
        return ""
    key = (transcript_path, max_chars)
    hit = _preview_cache.get(key)
    if hit is not None and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
        return hit[2]
    preview = _collapse_preview(last_real_assistant_text(transcript_path), max_chars)
    if len(_preview_cache) >= _PREVIEW_CACHE_MAX and key not in _preview_cache:
        _preview_cache.clear()
    _preview_cache[key] = (st.st_size, st.st_mtime_ns, preview)
    return preview
