"""Asyncio Unix datagram socket listener — receives hook events from notify_hook.py.

Parses JSON datagrams, maps notification_type to state transitions,
and triggers Telegram notifications when state actually changes.

Handles both INTERACTIVE (permission prompts) and IDLE (task complete)
notifications. IDLE uses transcript-based rich summaries when available.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from aipager import (
    agent_tree, bg_shells, bidi_guard, perm_modes, prompt_stack, rm_countdown, safety,
    send_check, statusline_file, transcript_io, usage_store,
)
from aipager.dtach import hook_spill, socket_watch
from aipager.dtach.socket_watch import SocketTakenError
from aipager.config import (
    HOOK_DEDUP_WINDOW_SECONDS,
    RICH_SUMMARIES,
    SOCKET_PATH,
)
from aipager.md_to_tg import markdown_to_telegram_html
from aipager.policy_snapshot import (
    _TELEGRAM_MARKER,
    expire_notes_after_turn_end,
    list_outstanding_notes,
    notes_at_turn_end,
    note_driver_id,
)
from aipager.report import relay as report_relay
from aipager.report import schema as report_schema
from aipager.report import store as report_store
from aipager.state import (
    ACTIVE_SUBAGENTS_CAP,
    JOB_CONTINUATION_GRACE_SECONDS,
    TURN_STATE_HOLD_SECONDS,
    SessionRegistry,
    Status,
    turn_authors_from_report,
    turn_sender_from_report,
)
from aipager.transcript import (
    _strip_leaked_tool_xml,
    agents_killed_since,
    extract_last_response_entry,
    extract_last_response_flagged,
    NO_RESPONSE_TEXT,
    tool_call_result,
)

log = logging.getLogger(__name__)

#: The ``hook_event_name`` values aipager's own hook sends for its own
#: datagrams (not Claude Code events); kept equal to the hook's by a test.
_INTERNAL_HOOK_EVENTS = frozenset({"queue_pickup", "safety_blocked", "permission_reply_timeout",
                                   "peer_resolved", "send_files_refused",
                                   "batch_unreadable"})

#: Where a hook's memory-cap hit is recorded (problem reports, 8.112): the
#: hook's own main, by the hook name its cap datagram carries.
_CAP_SITES = {
    "aipager-hook": {"file": "aipager/dtach/notify_hook.py", "line": 0, "fn": "main",
                     "where": "hook"},
    "aipager-statusline": {"file": "aipager/dtach/statusline_notify.py", "line": 0,
                           "fn": "main", "where": "statusline"},
}

# Hook events that mark a turn boundary. Each arrival is logged at INFO
# with the session's status before handling (see _on_datagram) — the
# per-tool events (PreToolUse/PostToolUse/MessageDisplay) are not, they
# would flood the journal.
_BOUNDARY_EVENTS = frozenset({
    "UserPromptSubmit", "Stop", "StopFailure", "SubagentStop", "queue_pickup",
})
# Logged the same way: Claude Code's own permission dialog is up (its
# Notification, ``notification_type`` permission_prompt, fired a few
# seconds after the dialog shows and not yet answered) and a
# PermissionRequest hook stopped waiting for the daemon's verdict. The
# journal otherwise has no trace of either; at most one line each per
# dialog.
_DIALOG_EVENTS = frozenset({"permission_prompt", "permission_reply_timeout"})

# Claude Code's own wording of a failed API request, at the very start of the
# message it records for it: "API Error: 529 Overloaded. ..." (2.1.311). One
# of the three signals of a turn that ended in an API error (roadmap 8.145);
# the error words anywhere else in an answer are not one. (\x20 is the
# space: Claude Code's wording, never aipager's text to translate.)
_API_ERROR_START = re.compile(r"\s*API\x20Error:\x20\d{3}\b")

# Datagrams that tell of a dialog Claude Code is drawing, per session, from
# their arrival until they have been handled (roadmap 8.143): one can wait
# behind an older turn's finish (`_hold_for_turn_state`) while its dialog
# is already on screen, and no prompt may be typed into that.
_DIALOG_DATAGRAMS: dict[str, int] = {}
_DIALOG_DATAGRAM_HINTS = (b"PermissionRequest", b"permission_prompt",
                          b"Elicitation", b"AskUserQuestion")


def _dialog_datagram_session(data: bytes) -> str:
    """The session a datagram tells of a drawn dialog for, else ``""``."""
    if not any(hint in data for hint in _DIALOG_DATAGRAM_HINTS):
        return ""
    try:
        msg = json.loads(data)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return ""
    if not isinstance(msg, dict):
        return ""
    event = msg.get("notification_type") or msg.get("hook_event_name") or ""
    opens = (event in ("PermissionRequest", "permission_prompt", "Elicitation")
             or (event == "PreToolUse" and msg.get("tool_name") == "AskUserQuestion"))
    session = msg.get("session")
    return session if opens and isinstance(session, str) else ""


def dialog_datagram_pending(session: str) -> bool:
    """Whether a datagram telling of a dialog in *session* has arrived and
    is not handled yet."""
    return _DIALOG_DATAGRAMS.get(session, 0) > 0


# Big events (roadmap 8.138). asyncio reads a datagram with this many
# bytes at most: one that fills it was probably cut short.
_RECV_MAX_BYTES = 256 * 1024
# macOS refuses (ENOBUFS) any datagram that does not fit the free part of
# the receiver's buffer, 4 KiB by default (net.local.dgram.recvspace); the
# kernel clamps a raise to kern.ipc.maxsockbuf. On Linux the receive
# buffer plays no part in a Unix datagram's admission.
_RAISE_RCVBUF = not sys.platform.startswith("linux")
_RCVBUF_BYTES = 4 * 1024 * 1024


async def _dropped() -> None:
    """What a refused spill pointer is handled as: nothing."""
    return None


#: The watch's pause (a seam: never ``asyncio.sleep`` through a module path).
_watch_sleep = asyncio.sleep


def _spill_base() -> str:
    """The folder the spill folder sits in: the control socket's."""
    return os.path.dirname(SOCKET_PATH) or "/tmp"


def _raise_rcvbuf(transport) -> None:
    """Ask for a bigger receive buffer where the OS needs one."""
    if not _RAISE_RCVBUF:
        return
    try:
        transport.get_extra_info("socket").setsockopt(
            socket.SOL_SOCKET, socket.SO_RCVBUF, _RCVBUF_BYTES)
    except (OSError, AttributeError):
        log.debug("hook receiver: SO_RCVBUF not raised", exc_info=True)

# A Stop hook landing on an already-IDLE session within this many seconds
# of an explicit /stop (or safety halt) is Claude finalising the turn the
# operator just interrupted — its partial answer must not be delivered
# under a card that already says Stopped (review rev-iter1-003).
_STOP_SUPPRESS_SECONDS = 60.0


_CTX_WINDOW_SIZE = 200_000  # all current Claude models use 200k context

# A self-triggered continuation turn (design.md "model Claude Code
# background-agent jobs") — Claude Code wakes a session back up when a
# background agent it launched finishes, with a synthetic UserPromptSubmit
# whose prompt carries this prefix instead of any human-typed text. It must
# attach to the SAME job (same attribution, same safety policy, same card)
# rather than be treated as a fresh, unrestricted turn. Deliberately a
# private module constant, not shared via import with
# aipager.dtach.notify_hook / aipager.dtach.enforce's own copies — see
# entrypoints.md's "NOT exported" note (notify_hook.py in particular must
# not pull in anything beyond stdlib to stay under its 5ms budget).
#
# Scope (review-1#rev-iter1-002): a raw prefix match, not a signed check.
# Scoped/team mode is spoof-safe (`session_ops._inject_prompt` always
# prepends the Telegram marker first, so it always wins this check);
# personal mode (no team configured) cannot distinguish a user-typed
# message starting with this string from a real continuation — accepted,
# since personal mode has no role/snapshot separation to leak. See
# enforce.py's own copy of this note for the full reasoning.
_TASK_NOTIFICATION_PREFIX = "<task-notification>"
# Roadmap 8.41: the task notification's "still running" note is read by
# aipager.agent_tree.still_running_task_ids (shared with the card's
# mid-turn queue scan).
# A tool event fired inside an agent that says the agent works again: a
# waiting agent resuming (its own resume SubagentStart may be lost, or
# dropped as a repeat). Not MessageDisplay: Claude Code sends a message's
# display at its end, so an agent's last message can land after its pause.
_AGENT_RESUME_EVENTS = frozenset({
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest",
    "Notification",
})
# Of those, the ones only a running agent fires: a tool call or a dialog
# starting. The others can be the late end of what it did before a pause.
_AGENT_NEW_WORK_EVENTS = frozenset({"PreToolUse", "PermissionRequest"})


# The tools Claude stops a background task with. TaskStop takes `task_id`
# (and a `shell_id` alias); KillShell is its older name.
_SHELL_STOP_TOOLS = ("TaskStop", "KillShell")


def _background_shell_id(tool_name: str, msg: dict) -> str:
    """The task id of the background shell this PostToolUse launched, or
    ``""``. Keyed on ``tool_response.backgroundTaskId`` of a ``Bash`` call,
    never on ``run_in_background``: Ctrl+B and a timeout move a shell to the
    background with that flag false, and a Monitor's launch reports
    ``taskId`` instead."""
    if tool_name != "Bash":
        return ""
    response = msg.get("tool_response")
    if not isinstance(response, dict):
        return ""
    task_id = response.get("backgroundTaskId")
    return task_id if isinstance(task_id, str) else ""


def _read_statusline(session_name: str) -> dict | None:
    """Read real-time token data from the statusLine JSON file.

    Claude Code's statusLine hook pipes JSON to its command on every update.
    We modified the command to also write this JSON to a per-session file.
    This gives us accurate cumulative token counts — same source the terminal uses.
    """
    sl = statusline_file.read_status_line(session_name)
    if sl is None:
        return None
    return {
        "context_pct": sl.context_pct,
        "total_input": sl.total_input,
        "total_output": sl.total_output,
        "total_tokens": sl.total_input + sl.total_output,
    }


def _last_lines(transcript_path: str, count: int) -> list[str]:
    """The transcript's last *count* complete lines, read from its end in
    bounded pieces (roadmap 8.175: reading it whole to keep 20 lines grew
    the daemon to four times a 1.35 GB file, and the kernel killed it).
    Raises OSError like ``open``."""
    return [raw.decode("utf-8", errors="replace")
            for raw in transcript_io.last_lines(transcript_path, count)]


def _extract_token_usage(transcript_path: str) -> dict | None:
    """Fallback: read context usage from transcript JSONL.

    Only used when statusLine file isn't available. Output tokens from
    the transcript are unreliable (placeholder values in many versions).
    """
    try:
        lines = _last_lines(transcript_path, 20)
    except OSError:
        return None

    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        message = _assistant_message(entry)
        usage = message.get("usage") if message is not None else None
        if usage and isinstance(usage, dict):
            def _count(key: str) -> int:
                value = usage.get(key, 0)
                return value if type(value) is int else 0
            total_ctx = (_count("input_tokens") + _count("cache_read_input_tokens")
                         + _count("cache_creation_input_tokens"))
            pct = round(total_ctx / _CTX_WINDOW_SIZE * 100) if total_ctx else 0
            return {"context_pct": pct, "total_input": total_ctx,
                    "total_output": 0, "total_tokens": total_ctx}
    return None


def artifact_list_may_change(tool_name) -> bool:
    """Whether a finished call of *tool_name* may have changed the owner's
    artifacts (a publish, an edit, a delete of the claude.ai connector)."""
    if tool_name in ("Artifact", "ArtifactData"):
        return True                     # the built-in tools that publish
    if not safety.is_artifacts_tool(tool_name) or "__" not in tool_name:
        return False
    return tool_name.rsplit("__", 1)[-1] in safety.ARTIFACTS_WRITE_TOOLS


def _payload_tool_use_id(msg: dict) -> str:
    """The hook payload's ``tool_use_id`` when it is a non-empty string,
    else ``""`` (roadmap 8.102)."""
    tuid = msg.get("tool_use_id")
    return tuid if isinstance(tuid, str) and tuid else ""


def _permission_tool_use_id(msg: dict, tool_name: str, sess) -> str:
    """The id of the tool call a PermissionRequest asks about (roadmap
    8.102): the payload's own, else the parent's latest PreToolUse's when
    it named the same tool and the request is the parent's (no
    ``agent_id``), an agent's one unfinished call with the same tool and
    whole input (8.120), else ``""``. Only a supplement to the prompt's time in
    the restart's transcript check: a wrong id (parallel calls of one
    tool) can only miss a restore, never make a wrong one."""
    own = _payload_tool_use_id(msg)
    if own:
        return own
    agent_id = msg.get("agent_id") or ""
    if agent_id and isinstance(agent_id, str):
        # An agent's (roadmap 8.120): its one unfinished call with this
        # tool and this whole input, so that call's end closes the prompt.
        # Two such parallel calls give none, never a guess.
        if sess is None:
            return ""
        return sess.agent_tool_call_for(
            agent_id, tool_name, _input_digest(msg.get("tool_input", {})))
    last = sess.last_parent_tool_use if sess is not None else None
    if not (msg.get("agent_id") or "") and last and last[0] == tool_name:
        return last[1]
    return ""


def _input_digest(tool_input) -> str:
    """The sha256 hex digest of the canonical JSON of a hook's whole
    ``tool_input`` (sorted keys, no spaces), or ``""`` when it cannot be
    serialised (roadmap 8.102). Tells two calls of one tool apart where
    :func:`_summarize_tool` cannot (a Bash summary is its description
    only, an MCP tool's just its name)."""
    try:
        canon = json.dumps(tool_input, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        return ""
    return hashlib.sha256(canon.encode()).hexdigest()


def _open_prompt_owner(sess) -> str | None:
    """Whose dialog the session's open prompt is: the asking agent's id,
    ``""`` for the session's own (Claude's, not a subagent's), or None
    when no prompt is on record. The inline prompt's context first, then a
    separate-message prompt's (8.99) when it was shown during this wait
    (its record outlives its answer). A prompt whose tool is not known (no
    ``tool_info``) has no known owner either."""
    separate = (sess.pending_prompt_msg or {}).get("perm")
    if not (isinstance(separate, dict)
            and (separate.get("wait_started_at") or 0)
            >= (getattr(sess, "interactive_entered_at", 0) or 0)):
        separate = None
    for pending in (sess.pending_permission, separate):
        if isinstance(pending, dict):
            info = pending.get("tool_info")
            if not isinstance(info, dict):
                return None
            return str(info.get("agent_id") or "")
    return None


def _perm_owner(perm) -> str | None:
    """Whose dialog one open prompt is: the asking agent's id, ``""`` for
    Claude's own, None when its tool is not known (roadmap 8.120)."""
    info = perm.get("tool_info") if isinstance(perm, dict) else None
    if not isinstance(info, dict):
        return None
    return str(info.get("agent_id") or "")


def _drop_rm_clock(perm) -> bool:
    """A prompt whose tool call failed (PostToolUseFailure) while its
    record stays open was answered, in the terminal if not from the chat,
    and its call ran: Claude Code's own refusal when nobody answers
    fires neither hook (roadmap 8.128, live check Q3). Its risky-removal
    clock goes, so nothing later closes it as refused by Claude Code.
    True when it had one."""
    info = perm.get("tool_info") if isinstance(perm, dict) else None
    return isinstance(info, dict) and info.pop("rm_clock", None) is not None


def _refused_in_transcript(sess, perm, now: float) -> bool:
    """Whether risky-removal prompt *perm* was refused by Claude Code
    after all, read from the transcript (roadmap 8.152: the closers' only
    way to see a refusal that came after its clock was disproven): its
    result window is open and the transcript holds its call's error
    result. False for a prompt with no clock and when the transcript does
    not say so."""
    if not rm_countdown.result_check_open(perm, now):
        return False
    info = perm.get("tool_info") or {}
    clock = rm_countdown.clock_of(info)
    tuid = info.get("tool_use_id")
    if clock is None or not isinstance(tuid, str) or not tuid:
        return False
    return tool_call_result(sess.transcript_path or "", tuid,
                            str(info.get("name") or ""), clock["command_sha"]) == "error"


def _clock_records(sess, perms) -> list[dict]:
    """The records of the prompt messages among *perms* (open prompts)
    that were sent with a clock line (roadmap 8.151): the bot takes the
    line off once they close other than by Claude Code's own refusal."""
    return [rec for _where, p, rec in sess.open_prompt_records()
            if isinstance(rec, dict) and rec.get("text_unclocked")
            and any(p is e for e in perms)]


def _owned_by(*owners: str):
    """A :meth:`TrackedSession.close_prompts` predicate: the prompts of
    *owners*, and any whose owner is not known (as before 8.120, a tool
    call ends the wait on such a prompt)."""
    def pred(perm) -> bool:
        owner = _perm_owner(perm)
        return owner is None or owner in owners
    return pred


def _agent_running(sess, agent_id: str) -> bool:
    return bool(agent_id) and (agent_id in sess.active_subagents
                               or agent_id in sess.bg_agents)


def _prompt_waits_on(sess) -> bool:
    """Whether an open prompt is still waiting for an answer: Claude's
    own, or a running agent's (one that has ended asks nothing any more).
    Every open prompt counts (roadmap 8.120), not only the first."""
    prompts = (sess.open_prompts() if hasattr(sess, "open_prompts")
               else [p for p in (sess.pending_permission,) if p])
    for perm in prompts:
        owner = _perm_owner(perm)
        if owner == "" or (owner and owner in sess.active_subagents):
            return True
    return False


def _finishes_open_prompt(msg: dict, tool_name: str, tool_input,
                          sess) -> bool:
    """Whether this PostToolUse / PostToolUseFailure is the end of the very
    tool call the busy card's open prompt asks about (roadmap 8.102): the
    tool ran or failed, so its dialog is closed, however it was answered.

    Proof only on a full match: the prompt's own non-empty tool_use_id,
    the same tool, the same agent (none for the parent's), and, for a
    tool permission, the same whole input: the ending call's
    :func:`_input_digest` equals the one the PermissionRequest stored in
    ``tool_info["input_digest"]``. A PermissionRequest that carries no id
    takes the parent's latest PreToolUse's, which can be a parallel call
    of the same tool, even one with the same summary: its end must not
    close a dialog still up. A tool permission with no stored digest (its
    input could not be serialised, or it was restored from a record that
    carried none) is never closed here; a tap, its turn's end or the
    restart's transcript check still close it."""
    perm = sess.pending_permission if sess is not None else None
    return _finishes_prompt(msg, tool_name, tool_input, perm)


def _finishes_prompt(msg: dict, tool_name: str, tool_input, perm) -> bool:
    """:func:`_finishes_open_prompt` for any one open prompt's context
    (roadmap 8.120: the card's, a separate message's, or one of several)."""
    if not isinstance(perm, dict):
        return False
    info = perm.get("tool_info")
    if not isinstance(info, dict):
        return False
    want = info.get("tool_use_id")
    if not (isinstance(want, str) and want):
        return False
    if _payload_tool_use_id(msg) != want or info.get("name") != tool_name:
        return False
    if (msg.get("agent_id") or "") != (info.get("agent_id") or ""):
        return False
    if tool_name == "AskUserQuestion":
        return True  # its id is always its own PreToolUse's
    digest = info.get("input_digest")
    if not (isinstance(digest, str) and digest):
        return False
    return digest == _input_digest(tool_input)


def _assistant_message(entry) -> dict | None:
    """The ``message`` of an assistant transcript entry, or None for any
    other line (another type, or not the shape Claude Code writes)."""
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return None
    message = entry.get("message")
    return message if isinstance(message, dict) else None


def _result_ids(entry) -> set[str]:
    """The ``tool_use_id`` of every ``tool_result`` block of a ``user``
    transcript entry (empty for any other line)."""
    if not isinstance(entry, dict) or entry.get("type") != "user":
        return set()
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return set()
    return {block["tool_use_id"] for block in content
            if isinstance(block, dict) and block.get("type") == "tool_result"
            and isinstance(block.get("tool_use_id"), str) and block["tool_use_id"]}


def _extract_pending_tool(transcript_path: str) -> dict | None:
    """Read the last lines of the transcript to find the pending tool_use:
    the newest one whose result is not there yet. A call's result is
    always written after it, so one whose result is in a later line of
    the same window has finished and is no prompt's."""
    try:
        lines = _last_lines(transcript_path, 10)
    except OSError:
        return None

    finished: set[str] = set()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        finished |= _result_ids(entry)
        message = _assistant_message(entry)
        content = message.get("content") if message is not None else None
        if not isinstance(content, list):
            continue
        for block in reversed(content):
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if isinstance(block.get("id"), str) and block["id"] in finished:
                continue
            name = block.get("name", "")
            inp = block.get("input", {})
            return {"name": name, "input": inp, "summary": _summarize_tool(name, inp)}
    return None


def _extract_specific_tool(transcript_path: str, target_name: str) -> dict | None:
    """Search transcript for a specific tool_use by name (handles parallel tools)."""
    try:
        lines = _last_lines(transcript_path, 20)
    except OSError:
        return None

    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or too deep to read
            continue
        message = _assistant_message(entry)
        content = message.get("content") if message is not None else None
        if not isinstance(content, list):
            continue
        for block in reversed(content):
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if block.get("name") == target_name:
                inp = block.get("input", {})
                return {"name": target_name, "input": inp,
                        "summary": _summarize_tool(target_name, inp)}
    return None


def _summarize_tool(name: str, inp: dict) -> str:
    """The one-line summary of a tool call shown on the card, the permission
    prompt, the audit line and the Mini App, with any direction control
    shown as a visible marker (:mod:`aipager.bidi_guard`): text a person
    approves must read in the order it runs."""
    return bidi_guard.reveal(_summary_text(name, inp))


def _summary_text(name: str, inp: dict) -> str:
    if name == "Bash":
        return f"Bash: {inp.get('description') or inp.get('command', '')[:80]}"
    if name == "AskUserQuestion":
        questions = inp.get("questions", [])
        return questions[0].get("question", "")[:120] if questions else "AskUserQuestion"
    if name in ("Read", "Write", "Edit"):
        return f"{name}: {inp.get('file_path', '')}"
    if name in ("Agent", "Task"):
        # Claude's own short description and the agent's type, never the
        # prompt (it can carry the person's own text). A malformed input
        # (not a dict) gives the bare name.
        fields = inp if isinstance(inp, dict) else {}
        desc = _one_line(fields.get("description"), 80)
        kind = _one_line(fields.get("subagent_type"), 40)
        if desc and kind:
            return f"{name}: {desc} ({kind})"
        return f"{name}: {desc or kind}" if desc or kind else name
    if name == "Skill":
        # The skill's name as given ("design", "plugin:skill"), never its
        # args: they can hold the person's own text.
        skill = _one_line(inp.get("skill") if isinstance(inp, dict) else None, 80)
        return f"{name}: {skill}" if skill else name
    if name == "Glob":
        pattern = inp.get("pattern", "")
        path = inp.get("path", "")
        return f"Glob: {pattern}" if not path else f"Glob: {pattern} in {path}"
    if name == "Grep":
        pattern = inp.get("pattern", "")
        path = inp.get("path", "")
        return f"Grep: {pattern}" if not path else f"Grep: {pattern} in {path}"
    if name == "WebFetch":
        return f"WebFetch: {inp.get('url', '')[:80]}"
    if name == "WebSearch":
        return f"WebSearch: {inp.get('query', '')[:80]}"
    if name == "NotebookEdit":
        return f"NotebookEdit: {inp.get('notebook_path', '')}"
    if name == send_check.SEND_TOOL:
        files = _send_files(inp)
        return send_check.sending_row(len(files)) if files else name
    return _short_row(name, inp if isinstance(inp, dict) else {})


def _short_row(name: str, inp: dict) -> str:
    """The row of a built-in tool that names a short field of its input
    (Claude Code 2.1.312's schemas), or the bare name when the field is
    missing or not text. Never a message body, prompt, script, plan or
    file contents: those can hold the person's own words or a secret."""
    def field(key: str) -> str:
        return _one_line(inp.get(key), 80)

    def row(*parts: str) -> str:
        detail = " ".join(part for part in parts if part)
        return f"{name}: {detail}" if detail else name

    if name == "SendMessage":
        # Whom Claude wrote to, never `message` or `summary`.
        to = field("to")
        return f"{name}: to {to}" if to else name
    if name == "ToolSearch":
        return row(field("query"))
    if name == "Monitor":
        return row(field("description") or field("command"))
    if name in ("TaskStop", "KillShell", "KillBash"):
        # The id of the task it stops (`shell_id` is the older alias).
        return row(field("task_id") or field("shell_id"))
    if name in ("GetTask", "TaskGet"):
        return row(field("taskId"))
    if name == "TaskCreate":
        # Claude's brief title for the task, never its description.
        return row(field("subject"))
    if name == "TaskUpdate":
        task, status = field("taskId"), field("status")
        if task and status:
            return f"{name}: {task} ({status})"
        return row(task)
    if name == "ScheduleWakeup":
        # The one-sentence reason Claude Code shows the user, never the prompt.
        return row(field("reason"))
    if name == "CronCreate":
        # The schedule, never the prompt it fires.
        return row(field("cron"))
    if name == "CronDelete":
        return row(field("id"))
    if name == "EnterWorktree":
        return row(field("name") or field("path"))
    if name == "ExitWorktree":
        return row(field("action"))
    if name == "Workflow":
        # A predefined workflow's name, never the script.
        return row(field("name"))
    if name == "TodoWrite":
        # How many items are done, of how many: never their text.
        todos = inp.get("todos")
        items = ([t for t in todos if isinstance(t, dict)]
                 if isinstance(todos, list) else [])
        if not items:
            return name
        done = sum(1 for t in items if t.get("status") == "completed")
        return f"{name}: {done}/{len(items)}"
    if name == "LSP":
        return row(field("operation"), field("filePath"))
    if name == "PowerShell":
        return row(field("description") or field("command"))
    if name == "ListMcpResourcesTool":
        return row(field("server"))
    if name == "ReadMcpResourceTool":
        return row(field("server"), field("uri"))
    return name


def _one_line(value, limit: int) -> str:
    """*value* as one short line for a summary: a string only, whitespace
    collapsed, at most *limit* characters ("" for anything else). Direction
    controls are revealed by :func:`_summarize_tool` afterwards."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


_SEND_PAYLOAD_LOGGED = False


def _log_send_payload_once(msg: dict) -> None:
    """The first SendUserFile PostToolUse of this daemon run, logged once
    (cut to 4 KB): Claude Code's payload for it was read from its binary,
    never seen, and the real-Claude test run records it from here."""
    global _SEND_PAYLOAD_LOGGED
    if _SEND_PAYLOAD_LOGGED:
        return
    _SEND_PAYLOAD_LOGGED = True
    try:
        shown = {k: msg.get(k) for k in ("tool_name", "tool_input", "tool_response",
                                         "tool_use_id", "cwd", "agent_id")}
        log.info("send_files_ran payload: %s",
                 json.dumps(shown, ensure_ascii=False, default=str)[:4096])
    except Exception:  # pragma: no cover - defensive
        pass


def _send_files(inp) -> list[str]:
    """SendUserFile's file list as strings (a bare string is one file);
    [] when it cannot be read."""
    files = inp.get("files") if isinstance(inp, dict) else None
    if isinstance(files, str):
        files = [files]
    if not isinstance(files, list):
        return []
    return [f for f in files if isinstance(f, str)]


def _clean_text(value, limit: int) -> str:
    """*value* as one short line: a string only, direction controls shown
    as visible markers, whitespace collapsed, at most *limit* characters."""
    if not isinstance(value, str):
        return ""
    return " ".join(bidi_guard.reveal(value).split())[:limit]


def _activity_arg(name: str, inp) -> str:
    """The short argument of a subagent's tool call that the status block
    under an answer names: a file's base name, a search pattern, a web
    query, a site's host, or a Bash, Agent or Task call's own description
    (Claude's words for it). Never a command. "" for anything else."""
    if not isinstance(inp, dict):
        return ""
    if name in ("Bash", "Agent", "Task"):
        return _clean_text(inp.get("description", ""), 120)
    value = ""
    if name in ("Read", "Write", "Edit", "MultiEdit"):
        value = inp.get("file_path", "")
    elif name == "NotebookEdit":
        value = inp.get("notebook_path", "")
    elif name in ("Grep", "Glob"):
        return _clean_text(inp.get("pattern", ""), 80)
    elif name == "WebSearch":
        return _clean_text(inp.get("query", ""), 80)
    elif name == send_check.SEND_TOOL:
        files = _send_files(inp)
        value = files[0] if files else ""
    elif name == "WebFetch":
        url = inp.get("url", "")
        if not isinstance(url, str):
            return ""
        try:
            host = urlsplit(url.strip()).hostname or ""
        except ValueError:
            host = ""
        return _clean_text(host, 80)
    if not isinstance(value, str):
        return ""
    return _clean_text(value.rstrip("/").rsplit("/", 1)[-1], 80)


# Tools that can draw Claude Code 2.1.259's one-time "block reads outside
# the working directories?" dialog → the input field carrying the path.
# Verified in the binary (reviews rev-iter3-001 / rev-iter4-001): the
# dialog's gate is the set ``{Read, Grep, Glob}`` checked in the one place
# that ever sets ``offersBlockOutsideReads`` — the LSP tool reaches the
# same path check but is excluded from that gate, and the settings
# schema's wider "(Read, Grep, Glob, LSP)" wording describes the
# enforcement scope of the setting once active, not dialog eligibility.
# For Grep/Glob an absent path means the working directory itself, i.e.
# inside; for Read an absent path is malformed → outside.
_OUTSIDE_READ_TOOLS: dict[str, tuple[str, bool]] = {
    "Read": ("file_path", True),
    "Grep": ("path", False),
    "Glob": ("path", False),
}

# permission_suggestions entry types that describe a standing rule Claude
# Code would remember for future prompts — the only kind "Allow always"
# may ever answer. Captured live from the 2.1.259 hook payload (dump
# 2026-09-03): a Bash command with a derivable rule sends
# ``{"type": "addRules", "rules": [...], "behavior": "allow", ...}``; a
# Write/Edit prompt with no derivable rule instead sends
# ``{"type": "setMode", "mode": "acceptEdits", "destination": "session"}``
# — a session-wide permission-MODE switch, not a rule about this file.
# Selecting it via the Allow-always keystrokes silently auto-accepts every
# future edit for the rest of the session, so ``setMode`` (and anything
# else not in this set) must never make ``always_available`` True.
_STANDING_RULE_SUGGESTION_TYPES = frozenset({"addRules", "addDirectories"})


def _standing_rule_suggestion(suggestions: object) -> dict | None:
    """First entry of *suggestions* whose ``type`` is a standing-rule
    type (:data:`_STANDING_RULE_SUGGESTION_TYPES`), or ``None`` — same
    gate as the ``always_available`` boolean below, but RETAINS the
    entry instead of reducing it to a bool, so "Allow always" can later
    echo it verbatim as a hook decision's ``updatedPermissions``
    (design.md "answer PermissionRequest hooks with a decision instead
    of keystrokes")."""
    if not isinstance(suggestions, list):
        return None
    for s in suggestions:
        if isinstance(s, dict) and s.get("type") in _STANDING_RULE_SUGGESTION_TYPES:
            return s
    return None


def _read_outside_working_dir(tool_name: str, tool_input: object, cwd: str) -> bool:
    """True when ``tool_name`` is one of :data:`_OUTSIDE_READ_TOOLS` and its
    path lies outside ``cwd`` (see :func:`_outside_working_dir`).

    SendUserFile runs each of its files through Claude Code's Read check,
    so it may draw the same dialog: it counts as outside when ANY file (or
    a file list that cannot be read) lies outside ``cwd``. Whether it
    really draws that dialog is not known (it was not seen in the binary
    strings), so this answers on the safe side: an "Allow always" for it
    is gated like a Read's."""
    if tool_name == send_check.SEND_TOOL:
        files = (tool_input.get("files") if isinstance(tool_input, dict)
                 else None)
        if isinstance(files, str):
            files = [files]
        if not isinstance(files, list) or not files:
            return True
        return any(_outside_working_dir(
            safety._expand_tool_home(safety._js_trim(f)) if isinstance(f, str) else f,
            cwd) for f in files)
    spec = _OUTSIDE_READ_TOOLS.get(tool_name)
    if spec is None:
        return False
    key, missing_is_outside = spec
    path = tool_input.get(key) if isinstance(tool_input, dict) else None
    if not path and not missing_is_outside:
        return False
    return _outside_working_dir(path, cwd)


def _may_be_outside_reads_question(tool_name: str, tool_input: object, cwd: str,
                                   mode: object) -> bool:
    """Whether a prompt for this call may be Claude Code's Auto-mode question
    before the first read outside the working directories, whose first row
    keeps allowing every such read: a typed Allow (Enter) must not answer
    it (roadmap 8.142). Only Ask mode is known to draw the ordinary dialog
    there (Full access draws none); any other or unknown mode counts as
    Auto. A read whose input is not known (the Notification fallback) may
    be outside."""
    if perm_modes.from_claude(mode) in (perm_modes.ASK, perm_modes.FULL):
        return False
    if not tool_input and (tool_name in _OUTSIDE_READ_TOOLS
                           or tool_name == send_check.SEND_TOOL):
        return True
    return _read_outside_working_dir(tool_name, tool_input, cwd)


def _outside_working_dir(path: object, cwd: str) -> bool:
    """True when a file ``path`` is NOT under the session's working
    directory — lexically (no symlink resolution: Claude compares the
    path it was given), a relative path counting as inside, and an
    unknown cwd or path counting as outside (the conservative answer for
    what this gates).

    Why it matters: in auto mode Claude Code asks a question on the FIRST
    read-only file access outside the working directories (and again
    after "ask again next time"). Its rows on 2.1.310 (2.1.259 had the
    first three): ``Yes, and keep allowing any reads outside the working
    directories / No, and block reads outside the working directories
    from now on / No, and ask again next time / Yes, but ask again next
    time``. Slot 2 is a persistent, every-project setting change, so an
    Allow-always (one Down) must never be typed into it, and the last row
    is an allow, so a Deny is an Escape (callbacks._type_refusal). The hook
    payload does not say which dialog was drawn, but the trigger is
    computable here.
    """
    if not isinstance(path, str) or not path or not cwd:
        return True
    if not os.path.isabs(path):
        return False
    cwd_n = os.path.normpath(cwd)
    path_n = os.path.normpath(path)
    try:
        return os.path.commonpath([cwd_n, path_n]) != cwd_n
    except ValueError:  # different drives / mixed absolute-relative
        return True


def _tool_detail(name: str, inp: dict) -> str:
    """The thing the user is actually approving — the real shell command
    or file path — for the permission card ONLY (the timeline rows keep
    :func:`_summarize_tool`, which prefers Claude's own description).
    Empty when the tool has no single such fact. A direction control in
    it is shown as a visible marker (:mod:`aipager.bidi_guard`).
    """
    return bidi_guard.reveal(_detail_text(name, inp))


def _detail_text(name: str, inp: dict) -> str:
    if name == "Bash":
        cmd = inp.get("command", "")
        return cmd.strip() if isinstance(cmd, str) else ""
    if name in ("Read", "Write", "Edit"):
        path = inp.get("file_path", "")
        return path if isinstance(path, str) else ""
    if name == "NotebookEdit":
        path = inp.get("notebook_path", "")
        return path if isinstance(path, str) else ""
    if name == send_check.SEND_TOOL:
        return "\n".join(_send_files(inp))
    if name in ("Monitor", "PowerShell"):
        # Their row shows Claude's description: the prompt shows what runs
        # (a Monitor's command, else the url of the socket it watches).
        fields = inp if isinstance(inp, dict) else {}
        cmd = fields.get("command")
        if isinstance(cmd, str) and cmd.strip():
            return cmd.strip()
        ws = fields.get("ws") if name == "Monitor" else None
        url = ws.get("url") if isinstance(ws, dict) else None
        return url.strip() if isinstance(url, str) else ""
    return ""


# Datagrams that do NOT prove a turn started, so they must not clear the
# "prompt not taken" watchdog (roadmap 8.11): ``statusline`` is the
# aipager-statusline repaint, which Claude Code emits whenever its status
# line redraws — including right after it rejects an input; the phantom
# ``SubagentStop`` (empty type, 0.0 s) lands 2–5 s after every Stop as
# post-turn housekeeping, so a prompt sent right after an answer would be
# "confirmed" by the previous turn's tail.
_NOT_TURN_EVIDENCE = frozenset({"statusline", "SubagentStop"})
# The SessionStart sources whose time is kept per session (roadmap 8.127,
# ``TrackedSession.session_start_at``).
_SESSION_START_SOURCES = frozenset({"startup", "resume", "clear", "compact"})

# A turn's own activity: the events that write its card state (rows, prose,
# agents, compaction and the SessionStart that ends it, a permission prompt
# and its reply-window timeout) or end the turn. While the running turn waits
# for its card state behind an older turn's finish (roadmap 8.62,
# `TrackedSession.turn_state_held`), these wait too, then run in arrival
# order: none may overtake another (a permission prompt handled before the
# PreToolUse that preceded it would be flipped back to BUSY by it, and a
# reply-window timeout handled before its prompt would leave that prompt's
# closed reply channel in place). A `<task-notification>` wake-up waits as
# well: Claude sends it only after the turn's own Stop, and handled first it
# would decide whether the job continues before that Stop (and the
# background launch before it) were seen. Everything else (a new prompt, a
# queue pick-up, the status line, session end, safety notices) is never
# held.
_TURN_ACTIVITY_EVENTS = frozenset({
    "PermissionRequest", "permission_prompt", "permission_reply_timeout",
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "MessageDisplay",
    "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
    "SessionStart", "StopFailure",
})
_TURN_ENDING_EVENTS = ("idle_prompt", "idle", "stop", "notification")


def _person_text(prompt: str, telegram_text: str) -> str:
    """The person's own words in the *prompt* Claude Code reports: a
    Telegram prompt without aipager's marker line (its raw text, the last
    one injected, when the prompt carries it), a terminal prompt whole."""
    if not prompt.startswith(_TELEGRAM_MARKER):
        return prompt
    if telegram_text and telegram_text in prompt:
        return telegram_text
    return prompt.split("\n", 1)[1] if "\n" in prompt else ""


def _is_turn_activity(event: str, msg: dict | None = None) -> bool:
    """Whether *event* is held while the running turn waits for its card
    state (roadmap 8.62)."""
    if event == "UserPromptSubmit":
        prompt = (msg or {}).get("prompt")
        return isinstance(prompt, str) and prompt.startswith(
            _TASK_NOTIFICATION_PREFIX)
    return event in _TURN_ACTIVITY_EVENTS or event.lower() in _TURN_ENDING_EVENTS


#: How long the turn Claude Code starts after aipager's kill chord waits
#: for that Stop's teardown (``TrackedSession.stop_gate``) before it is
#: handled anyway.
KILL_WAKE_GATE_SECONDS: float = 5.0

#: How long an event of the session's own turn that came after that wake's
#: UserPromptSubmit waits for the wake to be routed (its Stop above all):
#: the wake's own wait for the Stop's teardown, plus room for its routing.
KILL_WAKE_ORDER_SECONDS: float = KILL_WAKE_GATE_SECONDS + 2.0


def _kill_line_floor(sess, ids=None) -> float:
    """The oldest an ``agents_killed`` transcript line may be to be about
    the agents on record (*ids*, all of them when None): the last Stop that
    closed a turn, or the newest of their starts when later (an agent
    started after a kill was not stopped by it). Not the last Stop alone:
    a Stop that leaves the job's agents running does not move it, so a
    line from earlier in the same job would count again, and a kill
    pressed while Claude's own turn ran (its line written before that
    turn's Stop, probe G4) must still count."""
    newest = sess.newest_agent_start_wall(time.monotonic(), time.time(), ids)
    return max(sess.files_turn_closed_wall, newest)


def _note_kill_line(sess, at) -> None:
    """Remember an ``agents_killed`` line handled (S1, S2 or S3), so it
    never counts again for agents started later."""
    if at is not None and at > sess.agents_killed_seen_wall:
        sess.agents_killed_seen_wall = at


def _markerless_prompt(prompt) -> bool:
    """A prompt with none of the structural marks a prompt's origin is told
    by: aipager's Telegram marker, Claude Code's <task-notification> or
    <cross-session-message> wrappers. What Claude Code types after its kill
    chord (a plain sentence) is one; so is a prompt typed at the terminal.
    Never the sentence's words."""
    if not isinstance(prompt, str) or not prompt:
        return False
    head = prompt.lstrip()
    return not (prompt.startswith(_TASK_NOTIFICATION_PREFIX)
                or prompt.startswith(_TELEGRAM_MARKER)
                or head.startswith("<cross-session-message"))


# A longer ``aipager_version`` is not a version: ignored.
_HOOK_VERSION_MAX_CHARS = 40


class HookReceiver:
    """Receives UDP datagrams from notify_hook.py and drives state transitions.

    Handles permission_prompt → INTERACTIVE and idle events → IDLE with
    transcript-based rich summaries.
    """

    def __init__(self, registry: SessionRegistry, notify_fn):
        self.registry = registry
        self.notify_fn = notify_fn
        # Fingerprint → monotonic timestamp. Keyed by
        # session:event:md5(payload). Entries older than
        # 10x HOOK_DEDUP_WINDOW_SECONDS are pruned opportunistically on
        # every datagram, so no background sweeper is needed. Defends
        # against double-wired hooks (settings.json has two entries per
        # event → each event fires the receiver twice) — the second
        # copy is dropped so the user doesn't see duplicate replies.
        self._recent_fingerprints: dict[str, float] = {}
        #: Sessions whose unknown list of finished calls was logged.
        self._batch_unreadable: set[str] = set()
        # How many prompts each session's own hooks opened: the Notification
        # fallback reads the transcript in between and looks here again.
        self._prompts_raised: dict[str, int] = {}
        # Told the ``aipager_version`` a hook or the status line stamped on
        # its datagram (``UpdateManager.note_hook_version``): hooks newer
        # than this daemon mean an update is installed but not running.
        # Never changes how the datagram is handled.
        self.on_hook_version = None
        # Claude Code background jobs: ``SessionMonitor.check_parked``,
        # run once, synchronously, for a datagram of a background worker
        # whose job is not (yet) linked to its session (D2): the hook may
        # have seen the park before the monitor's next tick. Wired by
        # cli/daemon.py; None leaves such datagrams unlinked.
        self.parked_check = None
        # The control socket (roadmap 8.173): the file bound, as
        # ``(device, inode)``, transports a rebind replaced that are still
        # read until they are closed, and the watch's state. Told when the
        # socket is lost and cannot be bound again (``on_socket_trouble``,
        # once per loss, with a reason code) and when it is bound again
        # (``on_socket_back``, with the monotonic time it was lost since).
        self._ident: tuple[int, int] | None = None
        self._retired: list = []
        self._watch_task = None
        self._last_ok = time.monotonic()
        self._lost_since: float | None = None
        self._failures = 0
        self.on_socket_trouble = None
        self.on_socket_back = None

    async def _bind(self):
        """Bind the control socket at SOCKET_PATH (its folder made as at the
        start, 0700, when it is gone); ``(transport, ident)``."""
        folder = os.path.dirname(SOCKET_PATH)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder, 0o700, exist_ok=True)
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self._on_datagram_counted),
            local_addr=SOCKET_PATH,
            family=socket.AF_UNIX,
        )
        _raise_rcvbuf(transport)
        os.chmod(SOCKET_PATH, 0o666)
        return transport, socket_watch.ident(SOCKET_PATH)

    @staticmethod
    def _clear_the_path() -> None:
        """Remove what lies at SOCKET_PATH so it can be bound: a socket
        nobody answers on, or a file left there. Never one somebody answers
        on (another daemon): :class:`SocketTakenError`."""
        if not os.path.lexists(SOCKET_PATH):
            return
        if socket_watch.ident(SOCKET_PATH) is not None and socket_watch.answers(SOCKET_PATH):
            raise SocketTakenError(SOCKET_PATH)
        try:
            os.unlink(SOCKET_PATH)
        except FileNotFoundError:
            pass

    async def start(self) -> None:
        # Hook events too big for one datagram come through files in this
        # folder (hook_spill). A folder that is not ours is never used:
        # big events are then lost, as they were before, and said so.
        base = _spill_base()
        why = hook_spill.ensure_dir(base)
        if why:
            log.warning("hook spill folder %s is not usable (%s): hook events too big "
                        "for one datagram will be lost", hook_spill.spill_dir(base), why)
        else:
            swept = hook_spill.sweep(base)
            if swept:
                log.info("removed %d stale hook spill file(s)", swept)
        # Never a socket another daemon answers on (roadmap 8.173): the
        # command line's check comes first, but a race or a direct call
        # must not get past it.
        self._clear_the_path()
        self._transport, self._ident = await self._bind()
        self._last_ok = time.monotonic()
        log.info("Hook receiver listening on %s", SOCKET_PATH)
        self._watch_task = asyncio.ensure_future(self._watch())

    async def _watch(self) -> None:
        """Look at the socket every WATCH_SECONDS, longer while binding it
        again fails (:meth:`check_socket`). Never raises."""
        pause = socket_watch.WATCH_SECONDS
        while True:
            await _watch_sleep(pause)
            try:
                pause = await self.check_socket()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("the control socket check failed", exc_info=True)
                pause = socket_watch.WATCH_SECONDS

    async def check_socket(self) -> float:
        """Is SOCKET_PATH still the socket this receiver bound? Gone, or
        another file there: bind a new one at once, keep reading the old
        until then (nothing sent meanwhile to it is lost), log one WARNING
        and count it. When that fails (no right, another daemon answers
        there, the folder cannot be made), say so once in the log and once
        in the chat, and try again after growing pauses. Also makes the
        hook spill folder again when the runtime folder was emptied.
        Returns the seconds until the next look."""
        self._ensure_spill_dir()
        now = time.monotonic()
        for old, until in list(self._retired):
            if now >= until:
                old.close()
                self._retired.remove((old, until))
        if self._ident is not None and socket_watch.ident(SOCKET_PATH) == self._ident:
            self._last_ok = now
            return socket_watch.WATCH_SECONDS
        if self._lost_since is None:
            self._lost_since = self._last_ok
            socket_watch.note_lost(self._last_ok)
            report_store.record_counter("control_socket_lost")
        try:
            self._clear_the_path()
            transport, ident = await self._bind()
        except (OSError, SocketTakenError) as e:
            self._failures += 1
            if self._failures == 1:
                code = ("taken" if isinstance(e, SocketTakenError)
                        else "no_right" if isinstance(e, PermissionError) else "error")
                log.warning("the control socket %s is gone and could not be bound again "
                            "(%s): no hook reaches this daemon; trying again", SOCKET_PATH, e)
                if self.on_socket_trouble is not None:
                    try:
                        await self.on_socket_trouble(code)
                    except Exception:
                        log.debug("control socket notice failed", exc_info=True)
            return min(socket_watch.WATCH_SECONDS * 2 ** self._failures,
                       socket_watch.RETRY_MAX_SECONDS)
        old, self._transport, self._ident = getattr(self, "_transport", None), transport, ident
        if old is not None:
            # Read on until the next look: what was already in it is handled.
            self._retired.append((old, now + socket_watch.WATCH_SECONDS))
        since, self._lost_since, self._failures = self._lost_since, None, 0
        self._last_ok = time.monotonic()
        socket_watch.note_back(self._last_ok)
        report_store.record_counter("control_socket_rebound")
        log.warning("the control socket %s was gone (seen whole %.0f s ago): bound "
                    "again; hook events sent meanwhile are lost, the sessions are "
                    "looked at again", SOCKET_PATH, self._last_ok - since)
        try:
            await self._look_again(since)
        except Exception:
            log.warning("looking at the sessions after the rebind failed", exc_info=True)
        if self.on_socket_back is not None:
            try:
                await self.on_socket_back(since)
            except Exception:
                log.debug("control socket back notice failed", exc_info=True)
        return socket_watch.WATCH_SECONDS

    async def _look_again(self, since: float) -> None:
        """After a rebind: every live session whose transcript was written
        while the socket was gone is looked at once, from its transcript.
        A turn that ended gets Claude Code's own idle notification, handled
        as the real one is (a session still BUSY finishes with its answer;
        an IDLE one gets an answer that never arrived through the late path,
        once: delivered digests and ``answer_delivered_wall``). A turn that
        still runs keeps (or gets) its card: a BUSY session counts as taken
        (its prompt's hook was lost), an IDLE one is moved to BUSY as for a
        prompt typed at the terminal."""
        from aipager.transcript import turn_appears_complete
        since_wall = time.time() - (time.monotonic() - since) - 1.0
        for name, sess in list(self.registry.all_sessions().items()):
            tp = sess.transcript_path
            if not tp or sess.status in (Status.GONE, Status.INTERACTIVE) or sess.parked_job:
                continue
            try:
                if os.path.getmtime(tp) < since_wall:
                    continue
            except OSError:
                continue
            if turn_appears_complete(tp):
                log.info("[%s] its turn ended while the control socket was gone: "
                         "finishing it from the transcript", sess.label)
                await self._on_datagram(json.dumps({
                    "hook_event_name": "Notification", "notification_type": "idle_prompt",
                    "session": name, "session_id": sess.claude_session_id or "",
                    "transcript_path": tp}).encode())
            elif sess.status == Status.BUSY:
                sess.turn_hook_at = time.monotonic()      # taken: its hook was lost
            elif sess.status == Status.IDLE:
                log.info("[%s] a turn started while the control socket was gone: "
                         "following it", sess.label)
                moved = self.registry.transition(name, Status.BUSY)
                if moved is not None:
                    moved.turn_hook_at = time.monotonic()
                    await self.notify_fn(moved, "user_prompt_submit", {})

    def _ensure_spill_dir(self) -> None:
        """The hook spill folder, made again when the runtime folder was
        emptied under the daemon (only the daemon makes it)."""
        base = _spill_base()
        if os.path.isdir(hook_spill.spill_dir(base)) or not os.path.isdir(base):
            return
        why = hook_spill.ensure_dir(base)
        if why:
            log.debug("hook spill folder not made again: %s", why)
        else:
            log.info("hook spill folder %s made again", hook_spill.spill_dir(base))

    async def _hold_for_turn_state(self, sess, event: str, msg: dict) -> None:
        """Wait while the running turn's card state still belongs to an
        older turn whose finish is out (roadmap 8.62): handled now, this
        event would land on that turn's card and then be wiped by this
        turn's reset. Bounded by ``TURN_STATE_HOLD_SECONDS``. A permission
        request waits like the rest: its hook's reply window may close
        meanwhile, and then the prompt is answered by keystrokes, as it is
        for any answer that comes after the window."""
        hold = sess.turn_state_hold
        if hold is None or not sess.turn_state_held():
            return
        if event == "MessageDisplay":
            # The latest finished turn's own answer, reaching the daemon
            # after its Stop: that turn's, handled now as it always was.
            delta = str(msg.get("delta") or "").strip()
            if delta and delta in sess.finishing_answer:
                return
        held_turn = sess.turn_state_hold_for
        try:
            await asyncio.wait_for(hold.wait(), timeout=TURN_STATE_HOLD_SECONDS)
        except asyncio.TimeoutError:
            log.warning("[%s] turn %s still has no card state after %.0fs "
                        "- handling its %s anyway", sess.label, held_turn,
                        TURN_STATE_HOLD_SECONDS, event)
            # Only this turn's hold (never a newer one's) is given up.
            sess.release_turn_state(held_turn)

    async def _is_peer_hold(self, sess, message, transcript_path) -> bool:
        """Whether a ``permission_prompt`` Notification is Claude Code's held
        message from another session: its exact text
        (:func:`aipager.peer_hold.is_peer_notice`), or, should Claude Code
        reword it, an open opening of a permission dialog no hook told of
        (``term_dialog.PERMISSION_UNKNOWN``) whose time matches a held line
        in the transcript. What a covered held message left
        (``term_dialog.carried_peer``) never counts: a tool's prompt seen
        without its PermissionRequest ("Claude needs your permission to
        use Bash") would get Deliver, whose Down, Enter picks its second
        row. Never raises."""
        from aipager import claude_jobs, peer_hold, term_dialog  # daemon side

        if peer_hold.is_peer_notice(message):
            return True
        try:
            cur = sess.term_dialog
            if (cur is None or cur.get("kind") != term_dialog.PERMISSION_UNKNOWN
                    or not transcript_path):
                return False
            found = await claude_jobs.off_loop(
                peer_hold.find_held, transcript_path, cur.get("status_at"))
            return found is not None and sess.term_dialog is cur
        except Exception:  # noqa: BLE001 - the generic prompt then
            log.debug("[%s] held message check failed", sess.label, exc_info=True)
            return False

    async def _raise_prompt(self, session_name: str, tool_info: dict | None,
                            context: dict, *, source: str,
                            own_tool_use_id: str = "",
                            permission_mode: str = "") -> None:
        """A prompt Claude Code is showing (roadmap 8.120): the first of a
        wait moves the session INTERACTIVE and is drawn as before; one that
        opens while another is open is drawn as its own message
        (``extra_prompt``), unless it is the same dialog seen again.

        *source*: ``"permission_request"``, ``"notification"`` (the
        ``permission_prompt`` fallback) or ``"question"`` (AskUserQuestion
        at PreToolUse). The duplicate rules no longer lean on
        ``transition()``'s same-state no-op:

        - the Notification fallback never adds a prompt while one is open
          (the PermissionRequest for the same dialog came first);
        - a PermissionRequest for AskUserQuestion never adds one (its
          PreToolUse drew the question); its hook's request id is kept on
          that question, for the dialog order;
        - any other PermissionRequest whose prompt key (owner, tool, its
          own call id, else its input's digest) matches an open prompt's
          is the same dialog.

        *permission_mode*: the payload's mode, kept on the order with the
        tool's name: a main-loop Bash prompt in Full access or Auto may be
        Claude Code's risky-rm ask, which opens on top (roadmap 8.128,
        ``prompt_stack.countdown_candidate``)."""
        from aipager import term_dialog  # daemon side
        if source != "notification":
            self._prompts_raised[session_name] = (
                self._prompts_raised.get(session_name, 0) + 1)
        sess = self.registry.get_or_create(session_name)
        # The permission dialog on record (if aipager saw it before this
        # hook) is this prompt's: never a covered held message back.
        term_dialog.note_prompt_hook(sess)
        now = time.monotonic()
        order = None
        if isinstance(tool_info, dict):
            owner = str(tool_info.get("agent_id") or "")
            reply = context.get("hook_reply")
            request_id = reply.get("request_id") if isinstance(reply, dict) else ""
            order = {
                "owner": owner,
                "launch": (prompt_stack.OWN if not owner
                           else sess.agent_launch(owner)),
                "arrived": now,
                "request_id": request_id if isinstance(request_id, str) else "",
                "timed_out_at": 0.0,
                "owner_hook_at": now,
                "key": prompt_stack.prompt_key(
                    owner, tool_info.get("name"), own_tool_use_id,
                    tool_info.get("input_digest"), tool_info.get("summary")),
                "tool": (tool_info.get("name")
                         if isinstance(tool_info.get("name"), str) else ""),
                "mode": permission_mode if isinstance(permission_mode, str) else "",
            }
            tool_info["order"] = order
        # Claude's own prompt (its hook payload names no agent; the
        # Notification's never does, so it proves nothing): its turn runs,
        # as its own tool call proves (the parent PreToolUse). Its question
        # comes at PreToolUse, before that code, so a wait it opens while
        # aipager shows IDLE (a Stop hook carrying the turn on, a false
        # idle) is not a wait after the turn: its close goes BUSY.
        claudes_own = (source in ("permission_request", "question")
                       and isinstance(tool_info, dict)
                       and not tool_info.get("agent_id"))
        # A prompt that names no agent (the Notification, or no tool known)
        # may be an agent's only while one runs: with none running, only
        # Claude's own turn can have opened it, so it is Claude's own too.
        unnamed_no_agents = (
            not (isinstance(tool_info, dict) and tool_info.get("agent_id"))
            and not (sess.active_subagents or sess.bg_agents))
        if sess.status != Status.INTERACTIVE and not sess.prompt_wait_carry:
            # During the carry (Claude's Stop with an agent's prompt still
            # open) the session is already waiting: a prompt then is one
            # more, never the start of a new wait that would drop the
            # carried ones.
            moved = self.registry.transition(session_name, Status.INTERACTIVE)
            if moved:
                if source == "permission_request":
                    log.info("[%s] PermissionRequest: %s", moved.label,
                             (tool_info or {}).get("summary", ""))
                # Opened while idle: a card kept from then is out of view
                # above the answer, whoever asks (notify draws the prompt
                # as its own message).
                context["from_idle"] = moved.wait_from_idle
                if claudes_own or unnamed_no_agents:
                    moved.wait_from_idle = False
                await self.notify_fn(moved, "permission_prompt", context)
            return
        if claudes_own:
            sess.wait_from_idle = False
        summary = (tool_info or {}).get("summary", "") if isinstance(tool_info, dict) else ""
        if source == "notification" or order is None:
            log.info("[%s] prompt already open, not shown again: %s",
                     sess.label, summary)
            return
        if source == "permission_request" and tool_info.get("name") == "AskUserQuestion":
            for perm in sess.open_prompts():
                info = perm.get("tool_info")
                other = info.get("order") if isinstance(info, dict) else None
                if (isinstance(other, dict) and info.get("name") == "AskUserQuestion"
                        and other.get("owner") == order["owner"]
                        and not other.get("request_id") and order["request_id"]):
                    other["request_id"] = order["request_id"]
                    break
            log.info("[%s] prompt already open, not shown again: %s",
                     sess.label, summary)
            return
        for perm in sess.open_prompts():
            info = perm.get("tool_info")
            other = info.get("order") if isinstance(info, dict) else None
            if isinstance(other, dict) and other.get("key") == order["key"]:
                log.info("[%s] prompt already open, not shown again: %s",
                         sess.label, summary)
                return
        log.info("[%s] another open prompt: %s (agent %s)", sess.label,
                 summary, order["owner"] or "-")
        await self.notify_fn(sess, "extra_prompt", context)

    async def _agent_finished(self, sess, agent_id: str, agent_type: str,
                              info: dict | None, elapsed: float, *,
                              stopped: bool = False) -> None:
        """Tell the bot an agent ended (its card row settles): what
        SubagentStop sends, and a kill (:meth:`_agents_killed`) too.
        *stopped*: a kill ended it, so its row reads stopped, never done."""
        await self.notify_fn(sess, "subagent_stop", {
            "stopped": stopped,
            "agent_id": agent_id,
            "agent_type": agent_type,
            "elapsed": elapsed,
            "history_idx": info["history_idx"] if info else None,
            "tool_count": info.get("tool_count", 0) if info else 0,
            # Its card row's name, as its start drew it.
            "card_label": (info.get("card_label") or "") if info else "",
        })

    def _kill_wake_source(self, sess, prompt, transcript_path: str) -> str:
        """Whether a parent UserPromptSubmit carrying *prompt* is the turn
        Claude Code starts by itself after its kill chord stopped the
        background agents (roadmap 8.121 F5), and how that is known:
        ``"aipager"`` inside the window aipager's own chord armed (one-shot,
        consumed here), ``"transcript"`` when the session has agents and
        the transcript's ``agents_killed`` line is newer than any handled
        before and than :func:`_kill_line_floor`; ``""`` otherwise.
        Structural signals only, never the sentence's words. The line a
        match is about is remembered (``agents_killed_seen_wall``), so it
        never counts again for agents started later."""
        if not _markerless_prompt(prompt):
            return ""
        path = transcript_path or sess.transcript_path
        if sess.kill_expected_until and time.monotonic() < sess.kill_expected_until:
            sess.kill_expected_until = 0.0
            _note_kill_line(sess, agents_killed_since(
                path, max(sess.files_turn_closed_wall, sess.agents_killed_seen_wall)))
            return "aipager"
        if not (sess.active_subagents or sess.bg_agents):
            return ""
        at = agents_killed_since(path, _kill_line_floor(sess))
        if at is not None and at > sess.agents_killed_seen_wall:
            sess.agents_killed_seen_wall = at
            return "transcript"
        return ""

    async def _await_stop_gate(self, sess) -> None:
        """Wait (at most :data:`KILL_WAKE_GATE_SECONDS`) for the Stop that
        pressed the kill chord to finish its teardown, so this wake is
        routed against the state it leaves and its card edit does not
        overwrite this turn's."""
        gate = sess.stop_gate
        if gate is None or gate.is_set():
            return
        try:
            await asyncio.wait_for(gate.wait(), timeout=KILL_WAKE_GATE_SECONDS)
        except asyncio.TimeoutError:
            log.warning("[%s] the Stop that stopped the agents is still not done "
                        "after %.0fs - handling its wake anyway", sess.label,
                        KILL_WAKE_GATE_SECONDS)

    async def _await_wake_routed(self, sess, routed: asyncio.Event,
                                 event: str) -> None:
        """Wait (at most :data:`KILL_WAKE_ORDER_SECONDS`) until the wake of
        aipager's kill chord that arrived before this event is routed, so
        the wake turn's events are handled in the order they came."""
        try:
            await asyncio.wait_for(routed.wait(), timeout=KILL_WAKE_ORDER_SECONDS)
        except asyncio.TimeoutError:
            log.warning("[%s] the turn after the background agents were stopped is "
                        "still not routed after %.0fs - handling its %s anyway",
                        sess.label, KILL_WAKE_ORDER_SECONDS, event)

    async def _agents_killed(self, sess, ids, *, source: str) -> None:
        """Background agents Claude Code's kill chord stopped (roadmap
        8.121 F5), which fire no SubagentStop: end them as SubagentStop
        would, close their prompts (their dialogs went with them), and arm
        the job's grace window as the last agent's end does. *ids* None:
        every agent of the session (the chord stops them all). *source*:
        ``"aipager"``, ``"transcript"`` or ``"stop-tasks"`` (a Stop no
        longer listing them)."""
        now = time.monotonic()
        own_over = sess.own_turn_over()
        targets = (set(sess.active_subagents) | set(sess.bg_agents)
                   if ids is None else {i for i in ids if isinstance(i, str) and i})

        def theirs(perm) -> bool:
            owner = _perm_owner(perm)
            return bool(owner) and owner in targets

        records = [rec for _where, perm, rec in sess.open_prompt_records()
                   if isinstance(rec, dict) and theirs(perm)]
        outcome = "stopped"
        if source == "stop-tasks":
            at = agents_killed_since(sess.transcript_path,
                                     _kill_line_floor(sess, targets))
            if at is None:
                # Gone from the list with no kill on record after they
                # started: a lost SubagentStop, not a person's Stop.
                outcome = "done"
            else:
                _note_kill_line(sess, at)
        closed, inline_closed = sess.close_prompts(theirs)
        ended = sess.end_killed_agents(now, ids, outcome=outcome)
        for agent_id, info in ended:
            if info is not None:
                elapsed = max(0.0, now - (info.get("started_at") or now))
                await self._agent_finished(sess, agent_id,
                                           str(info.get("type") or "unknown"),
                                           info, elapsed,
                                           stopped=outcome == "stopped")
        if (ended and not sess.job_work_running() and sess.job_interim_seen):
            # As the last agent's SubagentStop: Claude's own wake-up turn
            # comes next, and the job stays open across the gap.
            sess.job_grace_until = now + JOB_CONTINUATION_GRACE_SECONDS
        if closed:
            await self.notify_fn(sess, "agent_prompts_stopped", {"records": records})
            if not sess.open_prompts() and own_over:
                # The kill answers nothing, and Claude's turn is over:
                # never BUSY here.
                self.registry.transition(sess.name, Status.IDLE)
            else:
                await self._prompts_closed(sess, closed, inline_closed,
                                           "agents-killed",
                                           preserve_job_state=bool(sess.active_subagents))
        self.registry.mark_dirty()
        log.info("[%s] background agents ended by a kill (%s): %d", sess.label,
                 source, len(ended))

    async def _ended_unlisted_agents(self, sess, tasks) -> None:
        """At a parent Stop: the agents Claude Code listed in an earlier
        Stop's ``background_tasks`` and lists no longer, still running in
        aipager's tables, are ended (:meth:`_agents_killed`); then what it
        lists now is remembered. Only ids it listed before: an agent it
        never listed (nested, a teammate) is left to its own SubagentStop.
        An agent paused for agents of its own, or waiting on background
        work of its own (Claude Code lists only running runs, and its run
        ended at that pause), is not ended."""
        if not isinstance(tasks, list):
            return
        listed = [t["id"] for t in tasks
                  if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"]]
        listed_set = set(listed)
        gone = []
        for agent_id in sess.bg_task_ids_seen:
            if agent_id in listed_set:
                continue
            if agent_id not in sess.active_subagents and agent_id not in sess.bg_agents:
                continue
            info = sess.bg_agents.get(agent_id)
            if isinstance(info, dict) and info.get("waiting"):
                continue
            if sess.agent_waits_on_own_work(agent_id):
                continue
            gone.append(agent_id)
        if gone:
            await self._agents_killed(sess, gone, source="stop-tasks")
        sess.note_bg_task_ids(listed)

    async def _prompts_closed(self, sess, closed: int, inline_closed: bool,
                              reason: str, *,
                              preserve_job_state: bool = False) -> bool:
        """After a hook closed *closed* of the open prompts: BUSY when none
        is left (True; IDLE when the wait had no turn of Claude's behind
        it), else the bot repaints what changed (False)."""
        left = len(sess.open_prompts())
        if closed:
            log.info("[%s] prompt closed (%s), %d still open", sess.label,
                     reason, left)
        if sess.status != Status.INTERACTIVE:
            return False
        if not left:
            if sess.wait_after_turn():
                # Carried over Claude's Stop (8.120), or opened while idle
                # (an agent asking after the turn ended): no turn of
                # Claude's runs, and an agent's work never makes the
                # session BUSY. BUSY here took the next Telegram message
                # for a queued one: no card, no queued line.
                self.registry.transition(sess.name, Status.IDLE)
                return True
            self.registry.transition(sess.name, Status.BUSY,
                                     preserve_job_state=preserve_job_state)
            return True
        if closed:
            self.registry.mark_dirty()
            await self.notify_fn(sess, "prompt_closed",
                                 {"inline_closed": inline_closed})
        return False

    @staticmethod
    def _refusals_due(sess) -> dict | None:
        """Claude's own open prompts that Claude Code may already have
        refused by itself (roadmap 8.128: a risky-removal prompt whose
        refusal window is open), with where each is shown, read before a
        closer closes them; None when there is none. Claude Code fires no
        hook at that refusal, so the next closer says it. A prompt whose
        clock was disproven (roadmap 8.152) counts only when the transcript
        holds the error result of its call: a refusal after a longer
        server-set countdown, not yet read by the monitor's scan."""
        if sess is None:
            return None
        now = rm_countdown._now_wall()
        perms, records = [], []
        for where, perm, rec in sess.open_prompt_records():
            if _perm_owner(perm) != "":
                continue
            if rm_countdown.refusal_window_open(perm, now) or _refused_in_transcript(
                    sess, perm, now):
                perms.append(perm)
                records.append((where, rec))
        if not perms:
            return None
        return {"perms": perms, "records": records, "outcome": "refused",
                "close": False}

    async def _report_refusals(self, sess, due: dict | None) -> None:
        """Tell the bot the prompts in *due* (:meth:`_refusals_due`) closed
        as refused by Claude Code. Never raises: a closer always goes on."""
        if not due or sess is None:
            return
        log.info("[%s] %d risky-removal prompts closed as refused by Claude "
                 "Code", sess.label, len(due["perms"]))
        try:
            await self.notify_fn(sess, "rm_refused", due)
        except Exception:  # noqa: BLE001 - the closer must finish
            log.warning("[%s] recording a prompt refused by Claude Code failed",
                        sess.label, exc_info=True)

    def _carry_agent_prompts(self, session_name: str) -> bool:
        """Claude's Stop while it waits on prompts (roadmap 8.120): its own
        and those of agents no longer running are closed, and if a running
        agent's prompt is still open the turn ends with it carried over
        (``prompt_wait_carry``). True when one is carried."""
        sess = self.registry.get(session_name)
        if sess is None or sess.status != Status.INTERACTIVE:
            return False

        def gone(perm) -> bool:
            owner = _perm_owner(perm)
            return not (owner and _agent_running(sess, owner))

        if not any(not gone(p) for p in sess.open_prompts()):
            return False
        sess.close_prompts(gone)
        sess.prompt_wait_carry = True
        log.info("[%s] turn ended with %d agent prompts open - still waiting",
                 sess.label, len(sess.open_prompts()))
        return True

    async def _end_carry(self, session_name: str) -> None:
        """The carried turn is finished: wait on its prompts again."""
        sess = self.registry.get(session_name)
        if sess is None:
            return
        try:
            await self.notify_fn(sess, "prompts_carried", {})
        finally:
            sess.prompt_wait_carry = False

    async def _finalize_failed_turn(self, session_name: str, transcript_path: str,
                                    sess_ref, *, failure: dict | None = None) -> None:
        """End the turn that is running, with no Stop to say how: a
        StopFailure (*failure*, its payload: the turn ended in an API
        error), or the SessionEnd of the linked background job that ran it
        (D3; an API error only when the transcript's last record is
        Claude Code's own error record). Always finalizes (see below)."""
        refused = self._refusals_due(self.registry.get(session_name))
        carry = self._carry_agent_prompts(session_name)
        # Before the IDLE transition: the row is on the finished card.
        await self._report_refusals(self.registry.get(session_name), refused)
        try:
            # The turn is over, whatever step it was in (see the Stop branch).
            sess_ref.parent_tool_started_at = None
            # A turn ended in failure — no Stop is emitted, so we must
            # finalize here or the session strands in BUSY. The debounce
            # bypass the Stop handler has cannot fire here. We always
            # finalize: call transition() and fall back to get() if the
            # session was already IDLE (race or duplicate). This is the
            # exact stranding bug being fixed — do not gate on debounce.
            #
            # Snapshot outstanding notes BEFORE anything below (notably
            # notify_fn's queue drain) can write a new one — see
            # expire_notes_after_turn_end's docstring for why the
            # ordering matters (a note absorbed mid-turn must be swept;
            # a note some LATER turn writes must never be touched by
            # this one's sweep).
            pre_notes = notes_at_turn_end(session_name)
            _sf = self.registry.get(session_name)
            if _sf is not None:
                _sf.last_prompt_origin = "telegram"  # fail-closed
                _sf.pending_tool_started_at = None
                _sf.compact_started_at = None
            sess = self.registry.transition(session_name, Status.IDLE)
            # The newest end of Claude's own turn: a turn it starts
            # with no hook must come after it (files Claude sends).
            _ended = self.registry.get(session_name)
            if _ended is not None:
                _ended.files_turn_stopped(time.time())
            if sess is None:
                # Already IDLE (or debounce blocked) — get the session so
                # we can still notify. Finalizing must not be skipped.
                log.info("[%s] Stop while already IDLE (debounced or "
                         "repeated) — finalizing anyway", session_name)
                sess = self.registry.get(session_name)
            if sess is None:
                return

            # The summary: StopFailure's own message when it carries one
            # (Claude Code 2.1.311: "API Error: 529 Overloaded. ..."), else
            # the transcript's last record. An empty summary is acceptable.
            notify_ctx: dict = {"summary": ""}
            api_error = "stop_failure" if failure is not None else ""
            md = None
            if failure is not None:
                own = failure.get("last_assistant_message")
                if isinstance(own, str) and own.strip():
                    md = _strip_leaked_tool_xml(own)
            tracked = self.registry.get(session_name)
            tp = transcript_path or (tracked.transcript_path if tracked else "")
            if md is None and tp:
                try:
                    md, flagged = extract_last_response_flagged(
                        tp, since=sess.turn_entered_wall or None,
                    )
                    if flagged and not api_error:
                        api_error = "transcript"
                except Exception:
                    log.info("[%s] StopFailure: transcript summary failed",
                             session_name)
            if md and RICH_SUMMARIES and "```" in md:
                try:
                    notify_ctx = {
                        "summary": markdown_to_telegram_html(md),
                        "html_summary": True,
                        "raw_md": md,
                    }
                except Exception:
                    # The turn must still end: plain text, as the Stop path.
                    log.info("[%s] StopFailure: rich summary failed", session_name)
                    notify_ctx = {"summary": md}
            elif md:
                notify_ctx = {"summary": md}
            elif md == "":
                notify_ctx["no_response"] = True
            if api_error:
                # Claude Code said so (roadmap 8.145): notify may put an
                # error notice in the answer's place.
                notify_ctx["api_error"] = api_error
            log.info("[%s] StopFailure: transitioned to IDLE", sess.label)
            await self.notify_fn(sess, "idle_prompt", notify_ctx)
            await expire_notes_after_turn_end(session_name, pre_notes)
        finally:
            if carry:
                await self._end_carry(session_name)

    async def _bg_job_linked(self, session_name: str, bg_job) -> bool:
        """Whether *bg_job* is the job the known session *session_name*
        is parked on. When it is not, the park is looked for once more
        (``parked_check``, synchronous): a worker's first hook can come
        before the monitor's tick has seen the park (D2)."""
        if not isinstance(bg_job, str):
            return False
        sess = self.registry.get(session_name)
        if sess is None:
            return False
        if sess.parked_job == bg_job:
            return True
        check = getattr(self, "parked_check", None)
        if check is None:
            return False
        try:
            result = check(sess)
            if inspect.isawaitable(result):
                await result            # the daemon's: its reads off the loop
        except Exception:
            log.warning("[%s] parked check failed", sess.label, exc_info=True)
            return False
        return sess.parked_job == bg_job

    def _mark_link_ended(self, job: str) -> None:
        """Mark *job*'s link file ``"ended": true`` (its worker's
        SessionEnd arrived); the link itself stays until the session is
        brought back or ends. Best effort."""
        from aipager.dtach import bg_jobs
        try:
            path = bg_jobs.link_path(job)
            data = bg_jobs.read_own_json(path)
            if data is not None and data.get("job") == job and not data.get("ended"):
                data["ended"] = True
                bg_jobs.write_own_json(path, data)
        except Exception:
            log.debug("link of background job %s not marked ended", job,
                      exc_info=True)

    def _note_claude_pid(self, sess, raw) -> None:
        """D1: the pid of the session's own claude, from its own hooks
        (``CLAUDE_PID``). Kept only when that process runs with the
        session's own tag (another session's claude does not), and read
        again only when it changes."""
        if type(raw) is not int or not 0 < raw < 2 ** 31 or raw == sess.claude_pid:
            return
        from aipager import claude_jobs
        try:
            if not claude_jobs._pid_tagged(raw, sess.name):
                log.debug("[%s] claude_pid %d is not this session's claude",
                          sess.label, raw)
                return
            start = claude_jobs._proc_start(raw)
        except Exception:
            log.debug("[%s] claude_pid %d not checked", sess.label, raw,
                      exc_info=True)
            return
        sess.claude_pid = raw
        sess.claude_pid_start = start or 0

    def _on_datagram_counted(self, data: bytes):
        """:meth:`_on_datagram`, counting a dialog's datagram as pending
        from the moment it arrives (synchronously, in ``datagram_received``)
        until it is handled (:func:`dialog_datagram_pending`).

        A spill pointer (an event too big for one datagram, roadmap 8.138)
        is resolved here first, in its arrival position: from then on the
        event is the file's bytes, counted, deduplicated and handled as if
        it had come inline. A refused one is handled as nothing."""
        spilled = 0
        name = hook_spill.parse_pointer(data)
        if name is not None:
            # Runs inside datagram_received. asyncio would keep the socket
            # open on an exception here, but the event would be lost all the
            # same with only an "Exception in callback" traceback for it, and
            # any local user can send pointers. Caught, a failed read is one
            # refusal line naming its cause, like every other refused pointer.
            try:
                body, why = hook_spill.read_spill(_spill_base(), name)
            except Exception as e:
                body, why = None, f"error:{type(e).__name__}"
            if body is None:
                shown = name[:80] if isinstance(name, str) else type(name).__name__
                log.warning("hook spill file refused (%s): %r", why, shown)
                return _dropped()
            data = body
            spilled = len(body)
        elif len(data) >= _RECV_MAX_BYTES:
            log.warning("hook datagram of %d bytes reached the receive size and "
                        "may be cut short", len(data))
        session = _dialog_datagram_session(data)
        if session:
            _DIALOG_DATAGRAMS[session] = _DIALOG_DATAGRAMS.get(session, 0) + 1
        return self._handle_counted(data, session, spilled=spilled)

    async def _handle_counted(self, data: bytes, session: str, *,
                              spilled: int = 0) -> None:
        try:
            if spilled:
                await self._on_datagram(data, spilled=spilled)
            else:
                await self._on_datagram(data)
        finally:
            if session:
                left = _DIALOG_DATAGRAMS.get(session, 0) - 1
                if left > 0:
                    _DIALOG_DATAGRAMS[session] = left
                else:
                    _DIALOG_DATAGRAMS.pop(session, None)

    @staticmethod
    def _note_plan_usage(sess) -> None:
        """Keep the plan usage (``rate_limits``) of the payload this
        ``statusline`` datagram announced (roadmap 8.131). The hook wrote
        the raw payload to the status file before it sent the datagram,
        so the file holds this payload or a newer one; the datagram itself
        does not carry ``rate_limits`` (the hook stays as it is). A payload
        without them (the first of every session, an API key, a gateway
        without a spend limit) changes nothing. A bad file never breaks
        the branch.

        It also stamps the session's sign-in key (``usage_plan_key``): the
        busy card's near-limit note shows only the reading of the sign-in
        the session runs under, never another's ("" when it is unknown)."""
        try:
            windows = statusline_file.parse_rate_limits(statusline_file.read_raw(sess.name))
            if windows:
                login = usage_store.login_for(sess)
                fresh = usage_store.fresh_reading(
                    getattr(sess, "usage_last_reading", None), windows)
                sess.usage_last_reading = usage_store.reading_signature(windows)
                # The session's chat goes with it: its name is shown only
                # to who may see that chat (usage_cmd).
                usage_store.note_plan(sess.label, windows, login,
                                      scope=getattr(sess, "scope_chat_id", 0), fresh=fresh)
                key = usage_store.plan_key(login)
                sess.usage_plan_key = "" if key == "unknown" else key
        except Exception:
            log.debug("[%s] plan usage not read", getattr(sess, "label", "?"), exc_info=True)

    async def _on_datagram(self, data: bytes, *, spilled: int = 0) -> None:
        """Handle one hook datagram (:meth:`_handle_datagram`). A wake of
        aipager's kill chord it routed is marked routed when it is done,
        however it ends, so the events held behind it go on."""
        wake_routing: list = []
        try:
            await self._handle_datagram(data, spilled=spilled,
                                        wake_routing=wake_routing)
        finally:
            for sess, routed in wake_routing:
                routed.set()
                if sess.kill_wake_routing is routed:
                    sess.kill_wake_routing = None

    async def _handle_datagram(self, data: bytes, *, spilled: int,
                               wake_routing: list) -> None:
        try:
            msg = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return
        if not isinstance(msg, dict):
            return  # any local process can write here: not ours, not a crash
        if msg.get("type") == report_relay.TYPE:
            # An error another aipager process hit (problem reports, roadmap
            # 8.112): its shape only, checked whole, never tied to a session.
            # Before the dedup below on purpose: a double-wired hook then
            # counts its crash twice, which only raises a count.
            relayed = report_relay.read_error_datagram(msg)
            if relayed is not None:
                report_store.record_relayed(relayed)
            return

        event = msg.get("notification_type") or msg.get("hook_event_name") or msg.get("type", "")
        session_name = msg.get("session", "")
        transcript_path = msg.get("transcript_path", "")
        if not isinstance(transcript_path, str):
            transcript_path = ""    # a number would open as one of our fds

        if not session_name or not event:
            return
        if spilled:
            tracked = self.registry.get(session_name)
            log.info("[%s] %s arrived through a spill file (%d bytes)",
                     tracked.label if tracked else session_name, event, spilled)

        hook_version = msg.get("aipager_version")
        on_hook_version = getattr(self, "on_hook_version", None)
        if (on_hook_version is not None and isinstance(hook_version, str)
                and 0 < len(hook_version) <= _HOOK_VERSION_MAX_CHARS):
            try:
                on_hook_version(hook_version)
            except Exception:
                log.debug("hook version callback failed", exc_info=True)

        # Dedup: drop identical (session, event, payload) within the
        # HOOK_DEDUP_WINDOW_SECONDS window. Belt-and-braces against
        # double-wired hook entries in settings.json.
        now_mono = time.monotonic()
        prune_before = now_mono - HOOK_DEDUP_WINDOW_SECONDS * 10
        if self._recent_fingerprints:
            self._recent_fingerprints = {
                k: v for k, v in self._recent_fingerprints.items()
                if v > prune_before
            }
        payload_hash = hashlib.md5(
            json.dumps(msg, sort_keys=True, default=str).encode(),
        ).hexdigest()
        fp = f"{session_name}:{event}:{payload_hash}"
        seen_at = self._recent_fingerprints.get(fp)
        if seen_at is not None and (now_mono - seen_at) < HOOK_DEDUP_WINDOW_SECONDS:
            log.info(
                "dropping duplicate hook event (fp=%s age=%.2fs)",
                fp[:16], now_mono - seen_at,
            )
            return
        self._recent_fingerprints[fp] = now_mono

        # Claude Code background jobs (D2): a datagram from a background
        # worker counts only for the session parked on that worker's job.
        # Any other one changes nothing: no session is created, stamped or
        # moved, and its ids are never adopted.
        #
        # The check of a job not linked yet awaits a registry read in a
        # worker thread, so two datagrams from a job's first moment (both
        # before the park was noticed) can be handled in another order than
        # they came. The window is one registry read long, and accepted (fix
        # iteration 2): the session's liveness and the job's ids come out
        # the same either way. Once the park is known a datagram awaits
        # nothing here, so the job's later datagrams keep their order.
        bg_job = msg.get("bg_job") or ""
        if bg_job and not await self._bg_job_linked(session_name, bg_job):
            log.debug("dropping %s from an unlinked background job (session %s)",
                      event, session_name)
            report_store.record_counter("bg_job_unlinked")
            return

        if event == "send_files_refused":
            # The PreToolUse hook refused files Claude asked to send (it
            # already told Claude why). For the audit only, and only for a
            # session the daemon already knows: any local process can
            # write here, so this never creates one.
            sess = self.registry.get(session_name)
            files = msg.get("files")
            if sess is not None and isinstance(files, list):
                await self.notify_fn(sess, "send_files_refused", {
                    "tool_use_id": msg.get("tool_use_id", ""),
                    "files": [f for f in files[:100] if isinstance(f, dict)],
                })
            return

        if event == "batch_unreadable":
            # aipager's look for guesses could not read Claude Code's list of
            # answered calls: said once per session, for the journal.
            if session_name not in self._batch_unreadable:
                self._batch_unreadable.add(session_name)
                log.warning("[%s] Claude Code's list of finished tool calls has a form aipager "
                            "does not know: edits it answers itself are not checked",
                            session_name)
            return

        # Problem reports (8.112): a hook event aipager never installed is
        # Claude Code drift, counted (its name never kept).
        hook_event = msg.get("hook_event_name")
        if (isinstance(hook_event, str) and hook_event
                and hook_event not in report_schema.HOOK_EVENTS
                and hook_event not in _INTERNAL_HOOK_EVENTS):
            report_store.record_counter("unknown_hook_event")

        if event in _BOUNDARY_EVENTS or event in _DIALOG_EVENTS:
            # One line per turn-boundary (or dialog) hook, with the session's status
            # BEFORE handling: the only way to see from the journal that
            # a next turn's prompt hooks overtook the previous Stop, or
            # that a Stop landed on an already-IDLE session (the log level
            # is fixed at INFO in production).
            tracked = self.registry.get(session_name)
            log.info(
                "[%s] hook %s (agent_id=%s, status=%s)",
                tracked.label if tracked else session_name, event,
                msg.get("agent_id") or "-",
                tracked.status.name if tracked else "untracked",
            )

        # Update last activity timestamp (stale detection) + store transcript path
        sess_ref = self.registry.get_or_create(session_name)
        sess_ref.last_hook_at = now_mono
        if not bg_job:
            self._note_claude_pid(sess_ref, msg.get("claude_pid"))
        # Per-agent liveness (roadmap 8.22). `last_hook_at` above says the
        # SESSION is alive; it says nothing about WHICH of several running
        # agents is. Every hook event fired inside a subagent carries that
        # agent's id, so stamping the matching row here — once, before the
        # per-event handling below, so no branch can forget it — turns the
        # traffic the daemon already receives into the heartbeat
        # session_monitor's sweep judges the agent by. Unknown ids (the
        # constant phantom SubagentStops) match nothing and are ignored:
        # touch_subagent never creates a row.
        hook_agent_id = msg.get("agent_id") or ""
        if hook_agent_id:
            sess_ref.touch_subagent(hook_agent_id, now_mono)
            sess_ref.bg_agent_touch(hook_agent_id, now_mono)
            # A waiting agent's own tool activity: it resumed. Not the
            # PostToolUse of the Agent call that started its child: that is
            # the link (below), which can land after the pause.
            if (msg.get("hook_event_name") in _AGENT_RESUME_EVENTS
                    and not agent_tree.launched_child(msg)
                    and sess_ref.agent_resumed(
                        hook_agent_id,
                        new_work=msg.get("hook_event_name") in _AGENT_NEW_WORK_EVENTS)):
                log.info("[%s] agent %s works again", sess_ref.label,
                         hook_agent_id)
                self.registry.mark_dirty()
        # Evidence that a turn is alive, for the "prompt not taken"
        # watchdog (session_monitor.prompt_not_taken): every datagram
        # counts except the two that arrive without any turn behind them.
        if event not in _NOT_TURN_EVIDENCE:
            sess_ref.turn_hook_at = now_mono
        # The INTERACTIVE watchdog's quiet time (roadmap 8.120): Claude's
        # own hooks, and the hooks of an agent that owns an open prompt;
        # another agent working says nothing about a dialog.
        if hook_agent_id:
            for perm in sess_ref.open_prompts():
                info = perm.get("tool_info")
                order = info.get("order") if isinstance(info, dict) else None
                if (isinstance(order, dict)
                        and info.get("agent_id") == hook_agent_id):
                    order["owner_hook_at"] = now_mono
        elif event not in _NOT_TURN_EVIDENCE and event not in _INTERNAL_HOOK_EVENTS:
            sess_ref.parent_hook_at = now_mono
        # Ids and folder (D4): from the session's own claude while it is
        # not parked, and from the linked job's worker (only linked ones
        # get here). A parked client's own hooks still name the old copy
        # of the conversation, which moved into the job.
        adopt_ids = bool(bg_job) or not sess_ref.parked_job
        if transcript_path and adopt_ids:
            sess_ref.transcript_path = transcript_path
            # The transcript filename IS Claude Code's session id —
            # exactly what `claude --resume <id>` consumes. Cheap to
            # derive, costs ~80 bytes on disk, makes /resume robust
            # against later transcript-path moves.
            stem = Path(transcript_path).stem
            if stem and stem != sess_ref.claude_session_id:
                sess_ref.claude_session_id = stem
            self.registry.mark_dirty()
            log.debug("[%s] Stored transcript_path: %s", session_name, transcript_path)
        # The session's folder: the one its claude was started in, where a
        # restart, a resume or a mode switch starts it again (its project:
        # CLAUDE.md, .claude settings, memory, transcripts). Every event
        # carries a cwd, but it is Claude's CURRENT folder, which follows
        # a `cd` in a Bash call; taking it from any event moved a session
        # into whatever folder Claude last went to (once its own memory
        # folder under ~/.claude). So it is taken only when none is known
        # yet (a session aipager did not start, an old registry), or from
        # the SessionStart of a new process, before anything moved it: the
        # session's own claude ("startup") or a linked job's worker
        # ("fork", D4). A launch from aipager records its folder itself;
        # "resume", "clear" and "compact" can fire inside a running
        # process, after a `cd`.
        cwd = msg.get("cwd", "")
        new_process = (event == "SessionStart" and not hook_agent_id
                       and msg.get("source") == ("fork" if bg_job else "startup"))
        if new_process:
            # Its status line carries no plan usage before the first API
            # answer: the first reading with some is fresh. aipager's own
            # relaunch (`claude --resume`) fires SessionStart "resume", not
            # this: its first reading counts as fresh only when it differs
            # from the session's last one (usage_store.fresh_reading).
            sess_ref.usage_last_reading = usage_store.USAGE_NEW_PROCESS
        if (cwd and isinstance(cwd, str) and cwd != sess_ref.cwd and adopt_ids
                and (not sess_ref.cwd or new_process)):
            sess_ref.cwd = cwd
            self.registry.mark_dirty()

        # Roadmap 8.121 F5: the turn Claude Code starts by itself after its
        # kill chord stopped the background agents (a plain sentence, no
        # wrapper) is the job's own wake, never a person's terminal turn.
        # Told here, in the step the datagram arrives in (no await before
        # it), so the events that come after it know it is ahead of them.
        kill_wake = ""
        wake_ahead = None
        if event == "UserPromptSubmit" and not hook_agent_id:
            kill_wake = self._kill_wake_source(sess_ref, msg.get("prompt"),
                                               transcript_path)
        if kill_wake == "aipager":
            # Held below until that Stop's teardown is done. Every later
            # event of the session's own turn (its Stop above all) waits
            # until this prompt is routed: handled first, a Stop would find
            # the session IDLE already, and this prompt would then leave it
            # BUSY with no Stop to come (live round 2, H3).
            routed = asyncio.Event()
            sess_ref.kill_wake_routing = routed
            wake_routing.append((sess_ref, routed))
        elif (not hook_agent_id and event not in _INTERNAL_HOOK_EVENTS
                and event not in _NOT_TURN_EVIDENCE):
            ahead = sess_ref.kill_wake_routing
            if ahead is not None and not ahead.is_set():
                wake_ahead = ahead

        # The permission mode Claude Code is in, from every event that
        # carries it (aipager/perm_modes.py). The parent's own events only:
        # a subagent's or the prompt-suggestion helper's mode is not the
        # session's, and aipager's own datagrams carry none. Display only:
        # `perm_mode` (the flag a restart passes) is never widened from
        # here, since any local process can write to this socket.
        raw_mode = msg.get("permission_mode")
        if (isinstance(raw_mode, str) and raw_mode and not hook_agent_id
                and event not in _INTERNAL_HOOK_EVENTS):
            was_full = perm_modes.from_claude(sess_ref.reported_mode) == perm_modes.FULL
            verdict = sess_ref.note_reported_mode(raw_mode, now_mono)
            if verdict == "recorded":
                # Logged when the session turns to bypass, not on every
                # hook after it (a CLI session started with the bypass
                # flag reports it on each event).
                if (perm_modes.from_claude(raw_mode) == perm_modes.FULL
                        and sess_ref.perm_mode != perm_modes.FULL and not was_full):
                    log.warning("[%s] Claude Code reports %s; aipager launched it in %s",
                                sess_ref.label, raw_mode, sess_ref.perm_mode)
                if sess_ref.mode_switch is not None:
                    dialog = (event == "PermissionRequest" or event in _DIALOG_EVENTS
                              or event == "Elicitation"
                              or (event == "PreToolUse"
                                  and msg.get("tool_name") == "AskUserQuestion"))
                    await self.notify_fn(sess_ref, "mode_reported", {"dialog": dialog})

        log.debug("Hook event: %s from %s", event, session_name)

        if _is_turn_activity(event, msg) or kill_wake:
            await self._hold_for_turn_state(sess_ref, event, msg)
        if kill_wake == "aipager":
            await self._await_stop_gate(sess_ref)
        elif wake_ahead is not None:
            await self._await_wake_routed(sess_ref, wake_ahead, event)

        if event == "PermissionRequest":
            # Primary path: structured tool data directly from hook payload
            tool_name = msg.get("tool_name", "")
            tool_input = msg.get("tool_input", {})
            if tool_name:
                # Claude Code's dialog carries a "Yes, and don't ask again
                # for …" row when it could derive a standing rule, and the
                # hook mirrors that as ``permission_suggestions``. Since
                # 2.1.259 a Bash prompt WITHOUT one puts "Yes, and switch
                # to auto mode" in that slot instead, so this flag decides
                # whether Allow-always may exist at all
                # (keyboards._build_permission_keyboard) and whether the
                # callback may ever press Down (callbacks allow_always).
                #
                # A non-empty suggestions list is NOT enough on its own: a
                # Write/Edit prompt with no derivable file rule sends
                # ``{"type": "setMode", ...}`` in that same slot — Claude's
                # own "switch to auto mode" row, just for edits instead of
                # Bash. See ``_STANDING_RULE_SUGGESTION_TYPES``.
                #
                # Known limit (review rev-iter1-002, verified in the 2.1.259
                # dialog builder): Claude also suppresses BOTH extra rows —
                # the rule row and the auto-mode row together — for a
                # withheld/non-string command, a classifier-blocked ask, an
                # org ask-cap, or a remote request source. The hook payload
                # exposes only the first of those (the command's type), so
                # in the others the flag can read True while the dialog is
                # Yes/No only; Down+Enter then lands on "No" (a refusal
                # reported as "Allowed always" — wrong in the audit log, but
                # never auto mode). Closing that needs a hook-returned
                # decision instead of keystrokes.
                suggestions = msg.get("permission_suggestions")
                standing_rule_suggestion = _standing_rule_suggestion(suggestions)
                # `always` is DERIVED from the retained suggestion so the
                # two can never diverge (design.md) — a single source of
                # truth instead of two independent computations.
                always = standing_rule_suggestion is not None
                if tool_name == "Bash" and not isinstance(
                        tool_input.get("command") if isinstance(tool_input, dict) else None,
                        str):
                    always = False
                    standing_rule_suggestion = None
                # A read-only file access outside the working directory
                # (Read / Grep / Glob) may be drawing the one-time
                # "block outside reads?" dialog instead of the ordinary
                # one (see _read_outside_working_dir) — its slot 2 is a
                # persistent BLOCK, and the hook cannot tell the two
                # dialogs apart. Never offer Allow-always for it.
                outside_read = _read_outside_working_dir(tool_name, tool_input, sess_ref.cwd)
                if outside_read:
                    always = False
                    standing_rule_suggestion = None
                tool_info = {
                    "name": tool_name, "input": tool_input,
                    "summary": _summarize_tool(tool_name, tool_input),
                    "always_available": always,
                    "standing_rule_suggestion": standing_rule_suggestion,
                    "detail": _tool_detail(tool_name, tool_input),
                    "tool_use_id": _permission_tool_use_id(
                        msg, tool_name, sess_ref),
                }
                if _may_be_outside_reads_question(tool_name, tool_input, sess_ref.cwd,
                                                  msg.get("permission_mode")):
                    tool_info["outside_reads_question"] = True
                # The whole input's digest: only the ending call with the
                # very same input closes this prompt (_finishes_open_prompt).
                digest = _input_digest(tool_input)
                if digest:
                    tool_info["input_digest"] = digest
                # Asked inside a subagent: its answer lands in the
                # subagent's own transcript, so a restart could not tell
                # it was answered; such a prompt is never saved (8.102).
                perm_agent = msg.get("agent_id")
                if perm_agent:
                    tool_info["agent_id"] = perm_agent
                # Claude Code's risky-removal prompt in Full access or Auto
                # carries a 2-minute countdown and is refused by itself
                # when nobody answers, with no hook (roadmap 8.128): when
                # it is that one, the card says about when, and the
                # transcript's result for this command closes it.
                if rm_countdown.clock_eligible(
                        tool_name=tool_name, mode=msg.get("permission_mode"),
                        suggestions=suggestions, agent_id=perm_agent,
                        tool_input=tool_input):
                    # In Auto (2.1.358, no suggestions field) the dialog and
                    # its countdown start only once this hook is done, which
                    # is its whole wait when nobody answers (roadmap 8.156).
                    waits = (prompt_stack.REPLY_DEADLINE
                             if suggestions is None and msg.get("aipager_reply_addr")
                             else 0.0)
                    clock = rm_countdown.make_clock(tool_input.get("command"),
                                                    rm_countdown._now_wall() + waits)
                    if clock is not None:
                        tool_info["rm_clock"] = clock
                        called = sess_ref.removal_calls.get(clock["command_sha"])
                        if called is not None:
                            tool_info["rm_called"] = called
                # design.md "answer PermissionRequest hooks with a
                # decision instead of keystrokes": the hook offers a
                # reply channel by embedding these two keys on the
                # forward datagram; both present and non-empty is the
                # only signal that a hook is actually parked waiting.
                reply_addr = msg.get("aipager_reply_addr")
                reply_request_id = msg.get("aipager_request_id")
                if (isinstance(reply_addr, str) and reply_addr
                        and isinstance(reply_request_id, str) and reply_request_id):
                    # The session: an answer sent through it is stamped
                    # (hook_reply.last_answer_at, roadmap 8.142).
                    hook_reply_ctx = {"addr": reply_addr, "request_id": reply_request_id,
                                      "session": session_name}
                else:
                    hook_reply_ctx = None
                context = {
                    "tool_info": tool_info, "transcript_path": transcript_path,
                    "hook_reply": hook_reply_ctx,
                }
                payload_mode = msg.get("permission_mode")
                await self._raise_prompt(
                    session_name, tool_info, context, source="permission_request",
                    own_tool_use_id=_payload_tool_use_id(msg),
                    permission_mode=(payload_mode if isinstance(payload_mode, str)
                                     else ""))
            return

        elif event == "permission_reply_timeout":
            # The hook's own internal wait deadline elapsed with no
            # reply — it is unlinking its reply socket and exiting right
            # now (design.md). Clear ONLY the hook_reply key so a stale
            # Telegram tap fails safe (falls through to keystrokes)
            # instead of sendto()-ing into a channel the hook already
            # abandoned. `pending_permission` itself is left intact: the
            # keyboard and its tool_info are still valid, and Claude
            # Code's own dialog is what appears next.
            #
            # registry.get() — NEVER get_or_create() — a stale timeout
            # notice for a session that's already gone must not
            # resurrect a fresh, empty TrackedSession.
            sess = self.registry.get(session_name)
            # The inline prompt's context, a separate-message prompt's
            # (roadmap 8.99: ``pending_prompt_msg["perm"]``) and every
            # other open prompt's (8.120), alike. For a background agent's
            # prompt this is also when its dialog enters the terminal, under
            # every dialog already there (aipager/prompt_stack.py).
            separate = (sess.pending_prompt_msg or {}) if sess else {}
            pendings = [(sess.pending_permission if sess else None),
                        separate.get("perm")]
            if sess is not None:
                pendings += [rec.get("perm") for rec in sess.extra_prompts
                             if isinstance(rec, dict)]
                pendings.append(sess.carried_inline_prompt)
            request_id = msg.get("aipager_request_id")
            for pending in pendings:
                if not isinstance(pending, dict):
                    continue
                hr = pending.get("hook_reply")
                info = pending.get("tool_info")
                order = info.get("order") if isinstance(info, dict) else None
                hit = (isinstance(hr, dict) and request_id
                       and hr.get("request_id") == request_id)
                if hit:
                    pending["hook_reply"] = None
                if (isinstance(order, dict) and request_id
                        and (hit or order.get("request_id") == request_id)
                        and not order.get("timed_out_at")):
                    order["timed_out_at"] = now_mono
            if sess is not None and any(
                    isinstance(rec, dict) and rec.get("auto_deny_due")
                    for rec in sess.extra_prompts):
                # A refusal waiting for its dialog to be on top may type now.
                await self.notify_fn(sess, "prompt_closed", {"inline_closed": False})
            return

        elif event == "permission_prompt" and await self._is_peer_hold(
                sess_ref, msg.get("message", ""), transcript_path):
            # Claude Code's held message from another session (its own
            # Notification text, compared never shown; or, for an opening
            # no hook told of, its transcript line): a dialog no hook drew,
            # answered from its own card (bot/peer_hold_card.py). Never the
            # generic prompt: no transcript tool, no INTERACTIVE, so no turn
            # rule can answer it and no Allow (whose Enter declines it).
            log.info("[%s] held message from another session", sess_ref.label)
            await self.notify_fn(sess_ref, "peer_hold",
                                 {"transcript_path": transcript_path})

        elif event == "permission_prompt":
            # Fallback: Notification hook — only fires if PermissionRequest
            # didn't already transition to INTERACTIVE (state machine dedup)
            # In a thread: a transcript can be gigabytes, and taps are
            # handled on this loop meanwhile (roadmap 8.175). Never with a
            # prompt open: `_raise_prompt` drops this Notification then, and
            # a tap during the read would have let it open a second card for
            # the question just answered.
            from aipager import claude_jobs  # daemon side
            already_open = (sess_ref.status == Status.INTERACTIVE
                            or bool(sess_ref.prompt_wait_carry))
            raised_before = self._prompts_raised.get(session_name, 0)
            tool_info = (await claude_jobs.off_loop(_extract_pending_tool, transcript_path)
                         if transcript_path and not already_open else None)
            hook_message = msg.get("message", "")

            hook_tool_name = ""
            _prefix = "permission to use "
            if _prefix in hook_message:
                hook_tool_name = hook_message.split(_prefix, 1)[1].strip()

            if (hook_tool_name and not already_open
                    and (not tool_info or tool_info["name"] != hook_tool_name)):
                log.info("[%s] Fallback tool mismatch: transcript=%s, hook=%s",
                         session_name, tool_info["name"] if tool_info else "None",
                         hook_tool_name)
                targeted = (await claude_jobs.off_loop(
                    _extract_specific_tool, transcript_path, hook_tool_name)
                    if transcript_path else None)
                if targeted:
                    tool_info = targeted
                else:
                    tool_info = {"name": hook_tool_name, "input": {},
                                 "summary": hook_tool_name}

            # This path never sees permission_suggestions, so tool_info
            # carries no "always_available" key: unknown. The keyboard then
            # offers no Allow-always and the callback never navigates.
            # Nor a tool_use_id (roadmap 8.102): a restart's check of the
            # transcript goes by the prompt's time alone.
            if tool_info:
                tool_info["tool_use_id"] = ""
                if _may_be_outside_reads_question(
                        tool_info.get("name", ""), tool_info.get("input"),
                        sess_ref.cwd, msg.get("permission_mode")):
                    tool_info["outside_reads_question"] = True
                # Whose dialog it is, so another agent's tool call does
                # not close it (an agent's own prompt: its id).
                if msg.get("agent_id"):
                    tool_info["agent_id"] = msg["agent_id"]
            context = {"tool_info": tool_info, "transcript_path": transcript_path}
            # Only when no prompt is open (roadmap 8.120): with one open,
            # this is the dialog its PermissionRequest already drew.
            # Read from the transcript, not the PermissionRequest: a mode
            # the payload does not carry is not known (roadmap 8.128).
            notified_mode = msg.get("permission_mode")
            # A prompt its own hook opened while this one read is the same
            # dialog, also when it is answered by now.
            if self._prompts_raised.get(session_name, 0) == raised_before:
                await self._raise_prompt(session_name, tool_info, context,
                                         source="notification",
                                         permission_mode=(
                                             notified_mode
                                             if isinstance(notified_mode, str) and notified_mode
                                             else prompt_stack.MODE_UNKNOWN))

        elif event == "UserPromptSubmit":
            prompt = msg.get("prompt", "")
            if not hook_agent_id:
                # Prompt evidence of a turn (or a job's continuation): the
                # turn files Claude sends may come from (state.py
                # files_turn_opened). A tool call's hook never opens one.
                sess_ref.files_turn_opened(time.time())
                if transcript_path:
                    # The transcript this prompt went into. A turn opened
                    # earlier (a slash command typed from Telegram, a
                    # message the running turn absorbs) follows it; its
                    # start stays.
                    sess_ref.files_transcript = transcript_path
            # NOT a place to clear the parent's step: Claude Code fires this
            # the moment a message is QUEUED behind a running step, and
            # clearing there erased the very step the Send now line reads
            # (live test 2026-09-27 23:56: the line came at 10 s instead of
            # at once). A genuinely new turn clears it in transition(), an
            # interrupted step through PostToolUseFailure (is_interrupt),
            # a finished turn at Stop.
            if prompt.startswith(_TASK_NOTIFICATION_PREFIX) or kill_wake:
                if kill_wake:
                    # Claude Code fires no SubagentStop for the agents its
                    # kill chord stopped: they end here (after aipager's own
                    # Stop they already have).
                    killed_sess = self.registry.get_or_create(session_name)
                    if killed_sess.active_subagents or killed_sess.bg_agents:
                        await self._agents_killed(killed_sess, None, source=kill_wake)
                # Roadmap 8.41: an agent that stopped with background work
                # of its own still running resumes later — its SubagentStop
                # (a moment ago) did not end it. Claude Code says so in this
                # notification's <note>, the one exact signal for it.
                # One of the job's agents is the job's again: the job waits
                # on it until it resumes (bg_agent_still_running).
                note_sess = self.registry.get_or_create(session_name)
                # Only its agent's latest stop counts: a later notification
                # of it in this prompt, or a start since its queue line,
                # makes a note old.
                for still_running, note in agent_tree.still_running_notes(prompt):
                    was_in_job = still_running in note_sess.active_subagents
                    if (note_sess.bg_agent_still_running(still_running, now_mono,
                                                         note=note)
                            and not was_in_job
                            and still_running in note_sess.active_subagents):
                        log.info("[%s] agent %s stopped with background work of "
                                 "its own still running - counted as the job's "
                                 "again", note_sess.label, still_running)
                # Continuation turn: the SAME job waking itself up, not a
                # new human prompt. Origin-tagging is skipped entirely — the
                # ORIGINAL prompt's origin (read from the transcript by
                # enforce.py, the sole source of truth for that decision)
                # still governs, and flipping last_prompt_origin here would
                # be the exact safety leak spec.md documents. The re-entry
                # into BUSY can be a same-state no-op (the parent's own
                # tool call may have re-entered BUSY first; a background
                # agent's own PreToolUse no longer does, roadmap 8.58), so
                # the notify fires unconditionally rather than
                # being gated on transition() reporting a real change; the
                # card still needs to know a continuation happened even
                # when status itself didn't move.
                cont_sess = self.registry.get_or_create(session_name)
                # The background shells this notification reports as ended
                # are taken off BEFORE deciding whether it continues a job,
                # the order an agent's end has (its SubagentStop lands
                # before its wake-up). Once the job's Stop was taken as an
                # interim, the end arms the grace window (end_bg_shell), so
                # the job stays open for this wake-up either way. Before
                # that decision (the Stop's finish still waits on an
                # earlier one) no grace is armed: the job closes here, the
                # pending finish settles the card as Done, and this wake-up
                # starts its own card below. Deciding first would continue
                # a job that pending finish then closes, leaving this turn
                # with no card at all.
                for task_id, status, exit_code in \
                        bg_shells.parse_shell_ends(prompt):
                    cont_sess.end_bg_shell(task_id, status, now_mono,
                                           exit_code)
                continuing = (
                    cont_sess.status in (Status.BUSY, Status.INTERACTIVE)
                    or cont_sess.job_background_open())
                if continuing:
                    # The continuation turn takes over from the grace
                    # window: from here the job closes only at THIS turn's
                    # own Stop (notify.py's idle branch, "close the
                    # background-job endgame" requirement 2).
                    cont_sess.job_continuation_active = True
                    cont_sess.job_grace_until = 0.0
                    # Claude's turn runs again (8.120).
                    cont_sess.resumed_after_stop = False
                    cont_sess.wait_from_idle = False
                    if not (cont_sess.status == Status.INTERACTIVE
                            and _prompt_waits_on(cont_sess)):
                        # An open prompt stays open: an agent finishing
                        # does not answer it (its own tool's end, or the
                        # next tool call, ends the wait).
                        self.registry.transition(
                            session_name, Status.BUSY, preserve_job_state=True,
                        )
                    if kill_wake:
                        # Its hook wrote a "terminal" origin for this
                        # markerless prompt: not a person's terminal turn.
                        cont_sess.kill_wake_turn = True
                    await self.notify_fn(cont_sess, "job_continuation", {})
                    return
                # Nothing to continue. The daemon has no turn or job open
                # for this session — the job state (active_subagents, the
                # waiting card's animator) did not survive a restart, or the
                # job already closed (grace expiry, agents lost). The
                # continuation path assumes a live card to re-render and
                # deliberately never sends one, so taking it here produced
                # card-less turns whose answers arrived as a bare header
                # plus a body, with no elapsed time. Treat the prompt as
                # the fresh turn it is from the daemon's point of view: a
                # genuine BUSY entry (turn-start stamps, per-turn resets)
                # and the ordinary card send, which also settles any stale
                # card restored from disk. Origin tagging is still skipped
                # — this is not a human prompt.
                #
                # Nor is its card owed up front (roadmap 8.32): most such
                # wake-ups are a few tool-less seconds of "nothing new", and
                # a card for them was three calls for one line. The card
                # waits for the turn's first tool use or
                # SELF_WOKEN_CARD_DELAY, whichever comes first.
                if kill_wake:
                    log.info("[%s] the turn after the background agents were "
                             "stopped (%s) - starting a fresh self-woken turn",
                             cont_sess.label, kill_wake)
                else:
                    log.info(
                        "[%s] <task-notification> with no open job — starting "
                        "a fresh turn", cont_sess.label,
                    )
                fresh = self.registry.transition(session_name, Status.BUSY)
                if kill_wake:
                    # Its hook wrote a "terminal" origin for this markerless
                    # prompt: not a person's terminal turn (the per-member
                    # tool denies, ``_turn_is_pure_terminal``).
                    cont_sess.kill_wake_turn = True
                if fresh:
                    await self.notify_fn(fresh, "user_prompt_submit",
                                         {"self_woken": True})
                return
            waiting = self.registry.get(session_name)
            transitioned = None
            new_turn_while_waiting = False
            if (waiting is not None and waiting.status == Status.INTERACTIVE
                    and waiting.wait_after_turn()):
                # Claude's turn ended at a Stop that carried an agent's
                # prompt over (8.120), or before an agent asked: this is a
                # new turn, not a message into a running one. It gets its
                # card; the agents' prompts stay open beside it.
                waiting.close_prompts(_owned_by(""))
                if waiting.open_prompts():
                    waiting.prompt_wait_carry = True
                    transitioned = self.registry.begin_turn_while_waiting(
                        session_name)
                    new_turn_while_waiting = transitioned is not None
                    if not new_turn_while_waiting:
                        waiting.prompt_wait_carry = False
                else:
                    transitioned = self.registry.transition(session_name,
                                                            Status.BUSY)
            elif (waiting is not None and waiting.status == Status.INTERACTIVE
                    and any(_perm_owner(p) for p in waiting.open_prompts())):
                # A prompt typed at the terminal answers Claude's own
                # dialogs, never an agent's (roadmap 8.120): with one of
                # those still open the session keeps waiting on it, as a
                # message sent into a running turn does.
                # A turn of Claude's runs now (8.121 F5): Stop interrupts
                # it with the Escapes, never the kill chord.
                waiting.wait_from_idle = False
                closed, inline_closed = waiting.close_prompts(_owned_by(""))
                await self._prompts_closed(waiting, closed, inline_closed,
                                           "typed-prompt")
            else:
                transitioned = self.registry.transition(session_name, Status.BUSY)
            # Origin tagging (Phase D): the daemon prefixes Telegram prompts
            # with "[via Telegram …]" on line 1. A markerless prompt was
            # typed into the terminal directly. Empty payload → leave
            # unchanged (the fail-closed "telegram" default holds).
            tag_sess = transitioned or self.registry.get(session_name)
            if tag_sess is not None:
                first = prompt.split("\n", 1)[0] if prompt else ""
                if first.startswith("[via Telegram"):
                    tag_sess.last_prompt_origin = "telegram"
                elif prompt.lstrip().startswith("<cross-session-message"):
                    tag_sess.last_prompt_origin = "peer"
                elif prompt:
                    tag_sess.last_prompt_origin = "terminal"
                turn = msg.get("aipager_turn")
                if isinstance(turn, dict) and turn.get("beside") is True:
                    log.info("[%s] text that was already in Claude Code's input box went out "
                             "with this message: the turn runs with the strictest rights of "
                             "everyone whose text is in it", tag_sess.label)
                if isinstance(turn, dict) and turn.get("fresh") is True:
                    # This prompt started the turn (the hook found none
                    # running): record whose it is (roadmap 8.77, D-H). A
                    # message queued behind a running turn changes nothing.
                    tag_sess.turn_sender_id = turn_sender_from_report(turn)
                    tag_sess.turn_mixed_authors = turn_authors_from_report(
                        turn)
                    tag_sess.peer_from = ({"status": "pending"}
                                          if turn.get("origin") == "peer" else None)
                    tag_sess.peer_narrowed = False
                if isinstance(turn, dict) and turn.get("peer_join") is True:
                    tag_sess.peer_narrowed = True
            if transitioned:
                if prompt:
                    transitioned.turn_prompt = _person_text(
                        prompt, transitioned.last_prompt)
                try:
                    await self.notify_fn(transitioned, "user_prompt_submit", {})
                finally:
                    if new_turn_while_waiting:
                        # The card is out: wait on the agents' prompts
                        # again, now inside this running turn.
                        transitioned.prompt_wait_carry = False
                        self.registry.resume_wait(session_name,
                                                  after_stop=False)

        elif event == "queue_pickup":
            # The UserPromptSubmit hook matched (or fell back on) some of
            # this session's outstanding per-message notes (design.md
            # "queue handoff"). Attribute the turn to the LAST consumed
            # message — mirrors how a single immediate-inject already
            # sets trigger_msg_id/last_prompt — and mark every consumed
            # message routable via track_message, so a reply to any of
            # them resolves back to this session. Reactions and any
            # best-effort expiry notice are chat-surface concerns, left
            # to notify.py.
            consumed = msg.get("consumed") or []
            expired = msg.get("expired") or []
            if not consumed and not expired:
                return
            sess = self.registry.get_or_create(session_name)
            # Only a pick-up that STARTS a turn moves the reply target
            # here. Claude Code fires this hook at submit time for a
            # message typed while a turn runs, before that message's fate
            # (absorbed into this turn, or popped as the next one) is
            # known — notify's queue_pickup handler records those as
            # queued targets instead ("anchor-on-transcript-consumption").
            if consumed and sess.status != Status.BUSY:
                last = consumed[-1]
                last_trigger = last.get("msg_id")
                if last_trigger is not None:
                    sess.trigger_msg_id = last_trigger
                last_text = last.get("raw_text")
                if last_text:
                    sess.last_prompt = last_text
                    sess.turn_prompt = last_text
                    sess.last_prompt_driver_user_id = note_driver_id(last)
                self.registry.mark_dirty()
            await self.notify_fn(sess, "queue_pickup", {
                "consumed": consumed, "expired": expired,
            })

        elif event == "PreToolUse":
            tool_name = msg.get("tool_name", "")
            tool_input = msg.get("tool_input", {})

            if tool_name == send_check.SEND_TOOL:
                # Files Claude asks to send: what the hook checks is the
                # authority for what the daemon copies at PostToolUse.
                sender = self.registry.get(session_name)
                if sender is not None:
                    await self.notify_fn(sender, "send_files_requested", {
                        "tool_use_id": _payload_tool_use_id(msg),
                        "tool_input": tool_input,
                        "cwd": msg.get("cwd") or "",
                        "agent_id": msg.get("agent_id", "") or "",
                    })

            # AskUserQuestion blocks execution — handle as INTERACTIVE
            # (detected here because PreToolUse provides full tool_input
            #  with questions/options, unlike the Notification hook)
            if tool_name == "AskUserQuestion":
                ask_agent = msg.get("agent_id", "") or ""
                asker = self.registry.get(session_name)
                questions = (tool_input.get("questions")
                             if isinstance(tool_input, dict) else None) or []
                first_q = str(questions[0].get("question", "")
                              if questions and isinstance(questions[0], dict)
                              else "")
                label = asker.label if asker else session_name
                if (ask_agent
                        and (asker is None
                             or (asker.status is not Status.BUSY
                                 and ask_agent not in asker.bg_agents
                                 and ask_agent not in asker.bg_agents_recent))):
                    # Not Claude asking the user: a Claude Code helper
                    # (a forked run after the turn, e.g. prompt
                    # suggestions) while no turn runs. Live 2026-09-30:
                    # its "What would you like to do next?" became buttons
                    # that answered nothing and typed Enter into an idle
                    # prompt.
                    log.info("[%s] AskUserQuestion from helper agent %s "
                             "while %s, not shown: %s", label, ask_agent,
                             asker.status.name if asker else "untracked",
                             first_q[:80])
                    return
                log.info("[%s] AskUserQuestion (agent %s): %s", label,
                         ask_agent or "-", first_q[:80])
                tool_info = {"name": "AskUserQuestion",
                             # A display copy: answers go by position.
                             "input": bidi_guard.reveal_questions(tool_input),
                             "summary": _summarize_tool("AskUserQuestion", tool_input),
                             # Its own call's id (roadmap 8.102).
                             "tool_use_id": _payload_tool_use_id(msg)}
                if ask_agent:
                    # A subagent's question: never saved (see the
                    # PermissionRequest branch).
                    tool_info["agent_id"] = ask_agent
                ask_mode = msg.get("permission_mode")
                await self._raise_prompt(session_name, tool_info, {
                    "tool_info": tool_info,
                    "transcript_path": transcript_path,
                }, source="question", own_tool_use_id=_payload_tool_use_id(msg),
                    permission_mode=ask_mode if isinstance(ask_mode, str) else "")
                return

            if tool_name:
                summary = _summarize_tool(tool_name, tool_input)
                sess = self.registry.get_or_create(session_name)
                agent_id = msg.get("agent_id", "") or ""
                if agent_id:
                    # A tool call made INSIDE a subagent (roadmap 8.58): it
                    # is never the parent's turn starting or resuming. A
                    # background agent keeps working while Claude's own
                    # loop sits idle, and entering BUSY for its tool call
                    # made the next Telegram prompt — which Claude runs at
                    # once, as a new turn — look "queued while busy": it
                    # kept its 👀, got no card of its own, and every later
                    # Stop then opened a card for it as a phantom next
                    # turn (2026-09-27, 09:24-09:27). The parent's own
                    # tool calls carry no agent_id and still enter BUSY
                    # below. (The parent's statusline tokens ride its own
                    # PreToolUse; an agent's are not the turn's.)
                    # Its call in flight, for its PermissionRequest that
                    # carries no id (roadmap 8.120).
                    sess.agent_tool_started(
                        agent_id, _payload_tool_use_id(msg), tool_name,
                        _input_digest(tool_input))
                    if agent_id in sess.active_subagents:
                        # A running agent of this turn's: its long tool
                        # keeps the stale-busy warning quiet, as the
                        # parent's own would.
                        sess.pending_tool_started_at = time.monotonic()
                    if sess.dialog_is_open():
                        # (INTERACTIVE, or the Stop carrying an agent's
                        # prompt over: a close then must be seen, 8.120.)
                        # Its tool running means the permission prompt
                        # it waited on was answered (in the terminal):
                        # the session is working again, as before 8.58.
                        # Only IDLE -> BUSY is what an agent never causes.
                        # Only ITS prompt, though: a question of Claude's
                        # own, or another agent's, is still open while a
                        # background agent works (live 2026-10-15: every
                        # tool call of a running reviewer closed Claude's
                        # question within a second, and the card's next
                        # frame drew over it). With no prompt on record
                        # the owner is not known, and this stays as it was.
                        # Every open prompt counts (roadmap 8.120): BUSY only
                        # once none is left.
                        closed, inline_closed = sess.close_prompts(
                            _owned_by(agent_id))
                        await self._prompts_closed(
                            sess, closed, inline_closed,
                            "agent-tool-call",
                            preserve_job_state=bool(sess.active_subagents))
                    # Its latest tool, for the status block under an
                    # answer (any agent, attached to a card or not).
                    sess.bg_agent_tool(agent_id, tool_name,
                                       _activity_arg(tool_name, tool_input),
                                       now_mono)
                    if tool_name in ("Agent", "Task") and isinstance(
                            tool_input, dict):
                        # The agent launching an agent of its own: with
                        # its launcher, so the SubagentStart that follows
                        # can sit under it at once (and never take a
                        # description of the session's own call).
                        sess.agent_call_launched(
                            _clean_text(tool_input.get("subagent_type"), 80),
                            _clean_text(tool_input.get("description"), 200),
                            now_mono, launcher=agent_id,
                            background=tool_input.get("run_in_background") is True)
                    await self.notify_fn(sess, "tool_use", {
                        "tool_name": tool_name,
                        "tool_summary": summary,
                        "tool_input_full": (
                            tool_input if tool_name in ("Write", "Edit")
                            else None),
                        "agent_id": agent_id,
                    })
                    return
                if tool_name in ("Agent", "Task") and isinstance(tool_input, dict):
                    # The parent launching an agent: its type and
                    # description, for the SubagentStart that follows.
                    sess.agent_call_launched(
                        _clean_text(tool_input.get("subagent_type"), 80),
                        _clean_text(tool_input.get("description"), 200),
                        now_mono, launcher="",
                        background=tool_input.get("run_in_background") is True)
                # Mark tool-in-flight so session_monitor's stale-busy
                # warning stands down for the duration — no hooks fire
                # between PreToolUse and PostToolUse, so a long tool
                # otherwise looks like a wedged session.
                sess.pending_tool_started_at = time.monotonic()
                # The parent's own step (the "⏳ Queued" line's clock).
                sess.parent_tool_started_at = sess.pending_tool_started_at
                # Its call's id, for a PermissionRequest that carries none
                # (roadmap 8.102). Replaced, never kept from an older call.
                tuid = _payload_tool_use_id(msg)
                sess.last_parent_tool_use = (tool_name, tuid) if tuid else None
                command = tool_input.get("command") if isinstance(tool_input, dict) else None
                if rm_countdown.runs_removal(command):
                    # When it was called, for the dialog it may open
                    # (bot/risky_allow.py, roadmap 8.156).
                    sess.note_removal_call(rm_countdown.command_sha(command),
                                           sess.pending_tool_started_at)
                # Ensure we're in BUSY state. A PreToolUse arriving while
                # NOT already BUSY is background activity ONLY when there
                # is actual evidence of an open background job —
                # sess.active_subagents non-empty (design.md "model Claude
                # Code background-agent jobs"). `status != Status.BUSY`
                # alone is not sufficient: the transport is a fire-and-
                # forget Unix datagram socket (notify_hook.py's own `_udp`
                # tolerates send failures — "daemon not running —
                # session_monitor catches it"), so a genuinely fresh
                # terminal turn's UserPromptSubmit datagram can be lost
                # (lossy UDP, daemon restart) and its first PreToolUse can
                # arrive while sess.status is still stale-IDLE. Preserving
                # busy_started_wall in THAT case would defeat
                # session_monitor.py's idle-recovery `written_this_turn`
                # guard, whose whole purpose is telling apart a turn that
                # never reached claude from one that finished and went
                # quiet (review-1#rev-iter1-001). With real background
                # evidence, the re-entry preserves the job's original
                # anchor instead of restamping it; without it, this is a
                # genuine new turn and restamps exactly as before this
                # feature existed.
                # Claude's own step: its turn runs (8.120).
                sess.resumed_after_stop = False
                sess.wait_from_idle = False
                if sess.status == Status.INTERACTIVE:
                    # Claude working again proves its own dialogs closed,
                    # never an agent's (roadmap 8.120): a background
                    # agent's prompt stays open while Claude goes on.
                    # A risky-removal prompt past its refusal window was
                    # refused by Claude Code itself (roadmap 8.128).
                    refused = self._refusals_due(sess)
                    closed, inline_closed = sess.close_prompts(_owned_by(""))
                    await self._prompts_closed(
                        sess, closed, inline_closed, "claude-tool-call",
                        preserve_job_state=sess.job_work_running())
                    await self._report_refusals(sess, refused)
                elif sess.status != Status.BUSY:
                    self.registry.transition(
                        session_name, Status.BUSY,
                        preserve_job_state=sess.job_work_running(),
                    )
                # Item 4.4: forward the raw tool_input for Write/Edit so
                # the bot can render a diff. We don't forward EVERY
                # tool_input because they can be huge (Read content,
                # WebFetch results, etc.).
                forward_input = (
                    tool_input if tool_name in ("Write", "Edit") else None
                )
                # Token data piggybacked from statusLine file (read by notify_hook.py)
                sl_tokens = msg.get("sl_tokens")
                if sl_tokens:
                    sess.last_token_pct = sl_tokens.get("context_pct", 0)
                    total_out = sl_tokens.get("total_output", 0)
                    if sess.output_baseline is None:
                        sess.output_baseline = total_out
                    elif total_out < sess.output_baseline:
                        sess.output_baseline = total_out
                    sess.last_output_tokens = max(0, total_out - sess.output_baseline)
                    # Lines baselines from PreToolUse (before edits happen)
                    if sess.lines_added_baseline is None:
                        sess.lines_added_baseline = sl_tokens.get("lines_added", 0)
                        sess.lines_removed_baseline = sl_tokens.get("lines_removed", 0)
                    log.debug("[%s] PreToolUse tokens: %d%% ctx, ↓%d",
                              sess.label, sess.last_token_pct, sess.last_output_tokens)
                await self.notify_fn(sess, "tool_use", {
                    "tool_name": tool_name,
                    "tool_summary": summary,
                    "tool_input_full": forward_input,
                    "agent_id": msg.get("agent_id", ""),
                })

        elif event == "PostToolUse":
            tool_name = msg.get("tool_name", "")
            if tool_name:
                tool_input = msg.get("tool_input", {})
                summary = _summarize_tool(tool_name, tool_input)
                sess = self.registry.get_or_create(session_name)
                ended = [p for p in sess.open_prompts()
                         if _finishes_prompt(msg, tool_name, tool_input, p)]
                sess.agent_tool_ended(msg.get("agent_id") or "",
                                      _payload_tool_use_id(msg))
                for perm in ended:
                    perm["ran"] = True  # its call was allowed (roadmap 8.156)
                clocked = _clock_records(sess, ended)
                if ended:
                    # Answered (in the terminal, if not by a tap): an old
                    # answer button on its message types nothing now
                    # (8.102), whichever of the open prompts it was (8.120).
                    closed, inline_closed = sess.close_prompts(
                        lambda p: any(p is e for e in ended))
                    # And the session works again from here, not from its
                    # next tool call: a message held behind the dialog goes
                    # out now (the bot's dialog-hold release). Only once no
                    # other prompt is open.
                    await self._prompts_closed(sess, closed, inline_closed,
                                               "tool-ran")
                elif _finishes_open_prompt(msg, tool_name, tool_input, sess):
                    # The card's prompt outside a wait (a late end).
                    sess.mark_prompt_closed(sess.busy_msg_id)
                if clocked:
                    await self.notify_fn(sess, "clock_lines_drop",
                                         {"records": clocked})
                async_child = agent_tree.async_launched(msg)
                if async_child:
                    # Runs on in the background (8.120): a foreground agent
                    # moved there mid-run asks "under" from now on.
                    sess.bg_agent_went_async(async_child)
                if (not msg.get("agent_id")
                        or msg.get("agent_id") in sess.active_subagents):
                    # A detached background agent's tool ending says
                    # nothing about the parent's own tool in flight.
                    sess.pending_tool_started_at = None
                if not msg.get("agent_id"):
                    sess.parent_tool_started_at = None
                child = agent_tree.launched_child(msg)
                if child:
                    # An agent started an agent of its own: the link that
                    # tells its later pause from its finish.
                    if sess.agent_launched_child(msg["agent_id"], child,
                                                 now_mono):
                        log.info("[%s] agent %s waits for %s - back on the "
                                 "agents line", sess.label,
                                 msg["agent_id"], child)
                    self.registry.mark_dirty()
                if tool_name == send_check.SEND_TOOL:
                    _log_send_payload_once(msg)
                    await self.notify_fn(sess, "send_files_ran", {
                        "tool_use_id": _payload_tool_use_id(msg),
                        "tool_input": tool_input,
                        "tool_response": msg.get("tool_response"),
                        "cwd": msg.get("cwd") or "",
                        "agent_id": msg.get("agent_id", "") or "",
                    })
                if artifact_list_may_change(tool_name):
                    # A session published or edited an artifact: only a
                    # hint (anything can write this socket), so the list is
                    # read again from the connector, never from this event.
                    from aipager.artifacts import service as artifact_service
                    artifact_service.SERVICE.mark_stale()
                done_ctx = {
                    "tool_name": tool_name,
                    "tool_summary": summary,
                    "agent_id": msg.get("agent_id", ""),
                }
                if not msg.get("agent_id"):
                    # Background shells of the main loop only: a
                    # subagent's shells notify that agent, not the parent.
                    shell_id = _background_shell_id(tool_name, msg)
                    shell = sess.bg_shell_started(
                        shell_id, bg_shells.shell_label(tool_input),
                        summary, now_mono)
                    if shell is not None and "row" in shell:
                        # Its end was handled first (this launch was held
                        # behind an earlier turn's finish, the wake-up was
                        # not): the launch row goes up already settled.
                        done_ctx["bg_shell_row"] = shell["row"]
                    elif shell is not None:
                        done_ctx["bg_shell_id"] = shell_id
                    elif (tool_name in _SHELL_STOP_TOOLS
                          and isinstance(tool_input, dict)):
                        # Claude stopped a task; for a shell this is its
                        # only end signal (no notification follows).
                        stopped = (tool_input.get("task_id")
                                   or tool_input.get("shell_id") or "")
                        if isinstance(stopped, str):
                            sess.end_bg_shell(stopped, "stopped", now_mono)
                await self.notify_fn(sess, "tool_done", done_ctx)

        elif event == "PostToolUseFailure":
            tool_name = msg.get("tool_name", "")
            if tool_name:
                summary = _summarize_tool(tool_name, msg.get("tool_input", {}))
                sess = self.registry.get_or_create(session_name)
                f_input = msg.get("tool_input", {})
                ended = [p for p in sess.open_prompts()
                         if _finishes_prompt(msg, tool_name, f_input, p)]
                sess.agent_tool_ended(msg.get("agent_id") or "",
                                      _payload_tool_use_id(msg))
                for perm in ended:
                    perm["ran"] = True  # its call was allowed (roadmap 8.156)
                clocked = _clock_records(sess, ended)
                if ended and msg.get("agent_id"):
                    # An agent's, refused in the terminal: the agent goes on
                    # (or stops), and the session with it once no other
                    # prompt is open (8.120).
                    closed, inline_closed = sess.close_prompts(
                        lambda p: any(p is e for e in ended))
                    await self._prompts_closed(
                        sess, closed, inline_closed, "tool-refused",
                        preserve_job_state=bool(sess.active_subagents))
                elif ended and any(not any(p is e for e in ended)
                                   for p in sess.open_prompts()):
                    # Claude's own, refused in the terminal while another
                    # prompt is still open (8.120): its record goes, or the
                    # gone dialog would still count as the one on top and
                    # the others' keystroke taps would be refused.
                    closed, inline_closed = sess.close_prompts(
                        lambda p: any(p is e for e in ended))
                    await self._prompts_closed(
                        sess, closed, inline_closed, "tool-refused")
                elif ended and msg.get("is_interrupt") is not True:
                    # (No is_interrupt at all reads as a plain failure: the
                    # prompt closes, the fail-closed side for taps; an
                    # Escape then ends the turn as for any other tool.)
                    # Claude's own, answered (in the terminal, if not by a
                    # tap) and its call ran and failed (roadmap 8.151): its
                    # dialog is gone and the turn goes on, exactly as after
                    # a PostToolUse. Every surface of it refuses a later tap
                    # (a typed Enter would land in Claude's input, or allow
                    # whatever dialog is up then), the session works again
                    # and a message held behind the dialog goes out.
                    closed, inline_closed = sess.close_prompts(
                        lambda p: any(p is e for e in ended))
                    await self._prompts_closed(sess, closed, inline_closed,
                                               "tool-failed")
                elif ended or _finishes_open_prompt(msg, tool_name, f_input, sess):
                    # Escape while the call ran (is_interrupt): the turn
                    # ends with no Stop, and only the transcript's marker
                    # tells (the session monitor's dialog_ended_in_terminal,
                    # roadmap 8.113), so the record stays for that. A
                    # terminal "No" or an Escape in the dialog fires no
                    # PostToolUseFailure at all (Claude Code 2.1.311 runs
                    # it only when the allowed call threw). The dialog is
                    # gone all the same: no surface of it types any more
                    # (8.102, 8.151), and the call ran (8.128): never
                    # closed later as refused by Claude Code.
                    for perm in ended:
                        # Only ever Claude's lone prompt here (others open:
                        # the branch above), so it is the primary that
                        # open_prompt_tokens reads the flag on.
                        sess.mark_prompt_closed(sess.prompt_surface(perm))
                        perm["dialog_gone"] = True
                        if _drop_rm_clock(perm):
                            self.registry.mark_dirty()  # a restart reads it so
                    if not ended:
                        sess.mark_prompt_closed(sess.busy_msg_id)
                if clocked:
                    await self.notify_fn(sess, "clock_lines_drop",
                                         {"records": clocked})
                if (not msg.get("agent_id")
                        or msg.get("agent_id") in sess.active_subagents):
                    # A detached background agent's tool ending says
                    # nothing about the parent's own tool in flight.
                    sess.pending_tool_started_at = None
                if not msg.get("agent_id"):
                    sess.parent_tool_started_at = None
                await self.notify_fn(sess, "tool_failed", {
                    "tool_name": tool_name,
                    "tool_summary": summary,
                    "agent_id": msg.get("agent_id", ""),
                })

        elif event == "MessageDisplay":
            # Claude's prose as it reaches the screen, in paragraph-sized
            # chunks. This is the only source that is current: the transcript
            # is not written until the message's tool-result round finishes,
            # which is seconds after the tools it introduced have run.
            delta = msg.get("delta", "")
            if delta:
                sess = self.registry.get_or_create(session_name)
                agent_id = msg.get("agent_id", "") or ""
                if agent_id:
                    # A subagent's own prose, whichever agent and whatever
                    # the card knows of it: the parent's own hook events
                    # carry no agent_id. Never the parent's commentary (a
                    # background agent a new card, /stop or the silence
                    # sweep took off `active_subagents` used to land
                    # there); it is that agent's latest activity, for the
                    # status block under an answer.
                    sess.bg_agent_prose(agent_id, msg.get("message_id", ""),
                                        delta, now_mono)
                    return
                await self.notify_fn(sess, "assistant_text", {
                    "delta": delta,
                    "message_id": msg.get("message_id", ""),
                    "index": msg.get("index", 0),
                    "final": bool(msg.get("final")),
                })

        elif event == "SubagentStart":
            agent_id = msg.get("agent_id", "")
            agent_type = msg.get("agent_type", "unknown")
            if agent_id:
                sess = self.registry.get_or_create(session_name)
                # Already in the job's table: a waiting agent resuming (its
                # pause kept it there). It keeps its row, its count and its
                # clock; only its liveness is refreshed. One that waited on
                # work of its own was taken off at its stop: its entry is a
                # count only, and its resume starts a fresh row.
                if sess.agent_waits_on_own_work(agent_id):
                    sess.active_subagents.pop(agent_id, None)
                resumed = agent_id in sess.active_subagents
                # Roadmap 8.41's running set. The type is normalised the
                # way the Agent call's is (PreToolUse above), so the two
                # always match; a start with none (the phantom shape)
                # adds nothing there.
                sess.bg_agent_started(agent_id,
                                      _clean_text(msg.get("agent_type"), 80),
                                      now_mono)
                if resumed:
                    sess.active_subagents[agent_id]["last_seen"] = now_mono
                    self.registry.mark_dirty()
                    log.info("[%s] SubagentStart: %s (%s) - resumed",
                             sess.label, agent_type, agent_id)
                    await self.notify_fn(sess, "subagent_start", {
                        "agent_id": agent_id,
                        "agent_type": agent_type,
                        "resumed": True,
                    })
                    return
                # The cap lives inside add_subagent (state.py), enforced
                # by the data structure itself so a future second caller
                # cannot bypass it. Eviction keeps the newest agents; the
                # busy message's "(N agents)" reads
                # `subagent_count_this_turn`, not this dict, so the count
                # stays truthful. A late SubagentStop for an evicted id is
                # a safe no-op at this layer (`pop(agent_id, None)` below);
                # one layer up, notify's "no matching start" branch then
                # records the stop as a fresh done row in tool_history.
                for evicted_id, dropped in sess.add_subagent(agent_id, {
                    "type": agent_type,
                    "started_at": time.monotonic(),
                    "history_idx": None,  # set by telegram_bot notify
                    # Attribution bookkeeping ("agent activity rows on the
                    # busy card") — updated by record_agent_tool as this
                    # agent's own tool calls are attributed to it.
                    "activity": "",
                    "tool_count": 0,
                    "last_tool_at": 0.0,
                    "tools": [],
                }):
                    log.info(
                        "[%s] active_subagents at cap (%d); evicted oldest "
                        "%s (%s)", sess.label, ACTIVE_SUBAGENTS_CAP,
                        evicted_id, dropped.get("type", "unknown"),
                    )
                log.info("[%s] SubagentStart: %s (%s)", sess.label, agent_type, agent_id)
                await self.notify_fn(sess, "subagent_start", {
                    "agent_id": agent_id,
                    "agent_type": agent_type,
                })

        elif event == "SubagentStop":
            agent_id = msg.get("agent_id", "")
            agent_type = msg.get("agent_type", "unknown")
            if agent_id:
                sess = self.registry.get_or_create(session_name)
                recent = sess.bg_agents_recent.get(agent_id)
                if (isinstance(recent, dict) and recent.get("ended_by") == "killed"
                        and agent_id not in sess.active_subagents
                        and agent_id not in sess.bg_agents):
                    # Roadmap 8.121 F5: ended already by a kill (its card
                    # row settled); a late stop would add a second row.
                    log.info("[%s] SubagentStop: %s (%s) - already ended by a "
                             "kill, ignored", sess.label, agent_type, agent_id)
                    return
                if sess.dialog_is_open():
                    # (Also during the Stop that carries its prompt over:
                    # that prompt must not be waited on again, 8.120.)
                    # The asking agent's turn ended (a finish or a pause):
                    # the dialogs it asked in are gone, however it ended.
                    # By exact id: a phantom stop closes nothing (8.120).
                    closed, inline_closed = sess.close_prompts(
                        lambda p: _perm_owner(p) == agent_id)
                    if closed:
                        await self._prompts_closed(
                            sess, closed, inline_closed,
                            "agent-stopped",
                            preserve_job_state=bool(sess.active_subagents))
                # Its turn ended: no call of its own is in flight now.
                sess.agent_tool_calls.pop(agent_id, None)
                # Compute elapsed time if we have a matching start
                elapsed = 0.0
                waiting_for = sess.bg_agent_pause(agent_id, now_mono)
                if waiting_for:
                    # It ended its turn while an agent it started still
                    # runs: a pause, not a finish. It stays running on the
                    # line, the pin, the job and the card; no grace, no
                    # settled row. Its resume is a SubagentStart of the
                    # same id, its finish a stop with none of its own
                    # agents running.
                    self.registry.mark_dirty()
                    info = sess.active_subagents.get(agent_id)
                    if info:
                        elapsed = time.monotonic() - info["started_at"]
                    tasks = msg.get("background_tasks")
                    bg_tasks = (str(sum(
                        1 for t in tasks if isinstance(t, dict)
                        and t.get("type") in ("subagent", "local_agent")))
                        if isinstance(tasks, list) else "-")
                    log.info("[%s] SubagentStop: %s (%s, %.1fs) - waiting for "
                             "%d agent(s) of its own (bg_tasks=%s)",
                             sess.label, agent_type, agent_id, elapsed,
                             len(waiting_for), bg_tasks)
                    return
                # A job's agent: a note saying it only paused for work of its
                # own puts it back in the job (bg_agent_still_running).
                sess.bg_agent_stopped(agent_id, now_mono,
                                      in_job=agent_id in sess.active_subagents)
                info = sess.active_subagents.pop(agent_id, None)
                if info:
                    elapsed = time.monotonic() - info["started_at"]
                    sess.archive_finished_subagent(agent_type, info, elapsed)
                    if not sess.job_work_running() and sess.job_interim_seen:
                        # The last real background agent just stopped after
                        # an interim idle — Claude will enqueue the
                        # <task-notification> continuation next (observed
                        # within ~1s live). Keep the job open across the
                        # gap so a stray idle event cannot close it
                        # prematurely ("close the background-job endgame"
                        # requirement 2). A blocking agent stopping
                        # mid-turn never reaches here with
                        # job_interim_seen set, so ordinary turns are
                        # untouched.
                        sess.job_grace_until = (
                            time.monotonic() + JOB_CONTINUATION_GRACE_SECONDS
                        )
                log.info("[%s] SubagentStop: %s (%s, %.1fs)", sess.label, agent_type, agent_id, elapsed)
                await self._agent_finished(sess, agent_id, agent_type, info, elapsed)

        elif event == "safety_blocked":
            # The PreToolUse hook denied a Telegram-driven tool call.
            # Surface it in the session's chat + audit it.
            sess = self.registry.get(session_name)
            if sess is not None:
                mark = msg.get("turn_mark")
                await self.notify_fn(sess, "safety_blocked", {
                    "tool": msg.get("tool", "?"),
                    "reason": msg.get("reason", ""),
                    "schedule_lost": msg.get("schedule_lost") is True,
                    # Which turn the refused call was in: the hook's mark,
                    # and the turn the daemon knew when the refusal came
                    # (read here, before any await; roadmap 8.158).
                    "turn_mark": mark[:64] if isinstance(mark, str) and mark else None,
                    "turn_entries": sess.turn_entries,
                })

        elif event == "peer_resolved":
            # The hook verified (or could not verify) who sent the message
            # that started this turn: show it on the card. Display only.
            sess = self.registry.get(session_name)
            if sess is not None:
                driver = msg.get("driver")
                sess.peer_from = {
                    "status": "verified" if msg.get("status") == "verified" else "unverified",
                    "sender_session": str(msg.get("sender_session") or "")[:200],
                    "driver": driver if isinstance(driver, dict) else {},
                }
                await self.notify_fn(sess, "peer_resolved", dict(sess.peer_from))

        elif event == "hook_memory_cap_hit":
            # A hook subprocess tripped its RLIMIT_AS cap and died with
            # MemoryError. On a PreToolUse it exits 2, which Claude Code
            # reads as a refusal of that tool call; on any other event
            # it exits 1 and only that event is skipped (roadmap 8.109:
            # the notice used to say the call "proceeded"). Surface so
            # the user knows something abnormal happened. ``tool`` is present when the hook had already
            # parsed stdin before the balloon (best-effort — empty
            # otherwise).
            hook_name = msg.get("hook", "aipager-hook")
            tool_name = msg.get("tool", "")
            log.warning(
                "hook memory cap hit for session=%s hook=%s tool=%s",
                session_name, hook_name, tool_name or "?",
            )
            # Problem reports (8.112): a cap hit is a bug at once.
            site = _CAP_SITES.get(hook_name) if isinstance(hook_name, str) else None
            if site is not None:
                report_store.record_counter("hook_cap_hit")
                report_store.record_site("hook_cap", **site, trigger="hook_cap", tier="bug")
            sess = self.registry.get(session_name)
            if sess is not None:
                await self.notify_fn(sess, "hook_memory_cap_hit", {
                    "hook": hook_name,
                    "tool": tool_name,
                })

        elif event == "SessionEnd" and bg_job:
            # D3: the linked job's worker ended (``claude stop``, or the
            # job finished): the session's own claude is still parked in
            # its terminal, so the session is not GONE. A turn the job was
            # running is over.
            if sess_ref.status in (Status.BUSY, Status.INTERACTIVE):
                await self._finalize_failed_turn(session_name, transcript_path,
                                                 sess_ref)
            self._mark_link_ended(bg_job)
            log.info("[%s] background job %s ended (reason %s)", sess_ref.label,
                     bg_job, msg.get("reason") or "unknown")

        elif event == "SessionEnd":
            sess = self.registry.get_or_create(session_name)
            sess.parent_tool_started_at = None
            # Claude Code's SessionEnd carries `reason` (clear, resume,
            # logout, prompt_input_exit, other — its hook schema in
            # 2.1.272 and 2.1.281); `source` is SessionStart's field and is
            # kept only as a fallback for a hand-built datagram.
            source = msg.get("reason") or msg.get("source") or "unknown"
            # The GONE transition deletes the notes dir: capture what was
            # still outstanding for the not-delivered reaction.
            notes = [{"msg_id": n.get("msg_id"), "chat_id": n.get("chat_id"),
                      "raw_text": n.get("raw_text", "")}
                     for n in list_outstanding_notes(session_name)]
            # Which Claude Code process ended — the /kill notice
            # suppression matches on it (the transcript is named by it too).
            ended_sid = (msg.get("session_id")
                         or (Path(transcript_path).stem if transcript_path
                             else ""))
            self.registry.transition(session_name, Status.GONE)
            sess.last_prompt_origin = "telegram"  # fail-closed between turns
            sess.pending_tool_started_at = None
            sess.compact_started_at = None
            sess.compacted_size_pending = None
            await self.notify_fn(sess, "session_end",
                                 {"source": source, "notes": notes,
                                  "session_id": ended_sid})

        elif event == "PreCompact":
            # Compaction is about to start — save context % for delta display
            sess = self.registry.get_or_create(session_name)
            trigger = msg.get("trigger", "auto")
            # Save pre-compact context % (try cached, then sl_tokens, then file)
            pre_pct = sess.last_token_pct
            if not pre_pct:
                sl_tokens = msg.get("sl_tokens")
                if sl_tokens:
                    pre_pct = sl_tokens.get("context_pct", 0)
            if not pre_pct:
                sl = _read_statusline(session_name)
                if sl:
                    pre_pct = sl.get("context_pct", 0)
            sess.pre_compact_pct = pre_pct
            # A size still owed to an earlier compaction's message is no
            # longer its own: this compaction changes it.
            sess.compacted_size_pending = None
            # Mark compact-in-flight so session_monitor's stale-busy warning
            # stands down while claude is compacting — no hooks fire between
            # PreCompact and the post-compact SessionStart, which can take
            # minutes on a big transcript.
            sess.compact_started_at = time.monotonic()
            log.info("[%s] PreCompact (trigger=%s, pre_pct=%d%%)",
                     sess.label, trigger, pre_pct)
            await self.notify_fn(sess, "compacting", {"trigger": trigger})
            return

        elif event == "PostCompact":
            # Compaction completed — clear the in-flight marker so the
            # stale-busy suppression window closes precisely. Do NOT fire
            # compact_done here: this event carries no before/after context
            # delta. The delta-carrying notification is emitted by the
            # SessionStart(source=compact) path or the statusLine fallback.
            sess = self.registry.get_or_create(session_name)
            sess.compact_started_at = None
            log.info("[%s] PostCompact: compaction window closed", sess.label)
            return

        elif event == "SessionStart":
            # SessionStart with source=compact fires after compaction completes
            source = msg.get("source", "")
            if (not bg_job and not hook_agent_id and isinstance(source, str)
                    and source in _SESSION_START_SOURCES):
                # Roadmap 8.127: when the session's own claude last started
                # a conversation, by how (a ``--resume`` start can draw a
                # resume question with no hook, aipager/term_dialog.py).
                # Never a background job's or an agent's.
                sess_ref.session_start_at[source] = time.time()
            if bg_job and source == "fork":
                # The linked job's first hook (``←`` forked the
                # conversation into it): liveness and ids only, recorded
                # above. A turn that was running goes on in the job.
                return
            if source != "compact":
                # A new or resumed conversation: no turn of it runs yet, so
                # none that files Claude sends may come from (a /clear typed
                # from Telegram opened one for the conversation it ended).
                started_conv = self.registry.get_or_create(session_name)
                started_conv.files_turn_closed()
                # Nor is a size owed to a compaction of the one before.
                started_conv.compacted_size_pending = None
                # A process (re)starting under this id — `--resume` of a
                # conversation /kill just ended keeps its id — is not the
                # killed one: its exit must be announced again.
                started_sid = msg.get("session_id") or ""
                if started_sid:
                    self.registry.killed_sessions.pop(started_sid, None)
                started = self.registry.get(session_name)
                if (not bg_job and source != "fork" and started is not None
                        and started.bg_release_pending):
                    # The session's own claude, relaunched by a bring-back
                    # from Claude Code's background, is up: the messages
                    # held for the park may go out. The release was armed
                    # before the launch, so this is the new claude (its id
                    # is not compared: a resume may be given a new one).
                    if started.parked_job or started.relaunch_in_flight:
                        # The bring-back is still finishing: it releases
                        # them itself when it is done.
                        started.bg_start_seen = True
                    else:
                        await self.notify_fn(started, "bg_release", {})
                return
            sess = self.registry.get_or_create(session_name)
            # Compaction finished — clear the in-flight marker regardless
            # of whether we manage to compute a delta below.
            sess.compact_started_at = None
            # Read post-compact context % from piggybacked sl_tokens or file
            sl_tokens = msg.get("sl_tokens")
            post_pct = 0
            if sl_tokens:
                post_pct = sl_tokens.get("context_pct", 0)
            if not post_pct:
                sl = _read_statusline(session_name)
                if sl:
                    post_pct = sl.get("context_pct", 0)
            # Reset pre_compact_pct SYNCHRONOUSLY before await (race prevention)
            before_pct = sess.pre_compact_pct
            sess.pre_compact_pct = 0
            # If post_pct is still high (stale file), defer to statusLine
            # fallback — but only when there was actually a nonzero
            # pre-compact reading to compare against. At before_pct == 0
            # there is nothing to record (PreCompact saw 0% context), so
            # deferring would mean this confirming hook — Claude Code's own
            # positive signal that its compaction cycle closed — never
            # resolves the card at all (design.md "Chosen approach": the
            # second, independent half of the observed wedge bug). Always
            # fire compact_done in that case; reporting before_pct=0 is
            # truthful, not a fabricated success claim, precisely because
            # SessionStart(source="compact") is hook-confirmed evidence.
            if before_pct > 0 and post_pct >= before_pct:
                sess.pre_compact_pct = before_pct
                log.info("[%s] SessionStart compact: post_pct=%d%% >= before=%d%%, deferring",
                         sess.label, post_pct, before_pct)
            else:
                log.info("[%s] Compacted: %d%% → %d%%", sess.label, before_pct, post_pct)
                await self.notify_fn(sess, "compact_done", {
                    "before_pct": before_pct,
                    "after_pct": post_pct,
                })
            return

        elif event == "statusline":
            # Real-time token data from statusLine hook (fires after each response)
            sess = self.registry.get_or_create(session_name)
            # The statusLine JSON occasionally has explicit null values for
            # context_pct / total_output during early ticks (before claude
            # has rendered tokens). ``dict.get(key, 0)`` only uses the default
            # when the key is missing, so an explicit ``null`` falls through
            # and crashes ``round(None)`` / arithmetic. Coerce here.
            ctx_pct = int(round(msg.get("context_pct") or 0))
            total_out = msg.get("total_output") or 0
            sess.last_token_pct = ctx_pct
            sess.statusline_ctx_pct = ctx_pct
            sess.statusline_at = time.time()
            model = msg.get("model_name", "")
            changed = bool(model and model != sess.model_name)
            if changed:
                sess.model_name = model
            model_id = msg.get("model_id")
            if isinstance(model_id, str) and model_id:
                sess.model_id = model_id
            # Effort (Claude Code's ``effort.level``): only a datagram that
            # carries the key says anything; an older hook binary's leaves
            # the stored value as it is. "" = the model has no effort.
            if "effort_level" in msg:
                level = msg.get("effort_level")
                level = level if isinstance(level, str) else ""
                if level != sess.effort_level:
                    changed = True
                sess.effort_level = level
                sess.effort_reported_at = time.monotonic()
            if changed:
                await self.notify_fn(sess, "pinned_update", {})
            # Lazy baseline: set on first statusline event this BUSY cycle
            if sess.output_baseline is None:
                sess.output_baseline = total_out
            elif total_out < sess.output_baseline:
                sess.output_baseline = total_out  # session restarted
            sess.last_output_tokens = max(0, total_out - sess.output_baseline)
            # Cost (item 4.6): cumulative session-level cost from claude's
            # statusLine. Same null-coalesce guard as ctx_pct.
            cost_usd = float(msg.get("cost_usd") or 0)
            sess.last_cost_usd = cost_usd
            if sess.cost_baseline is None:
                sess.cost_baseline = cost_usd
            elif cost_usd < sess.cost_baseline:
                sess.cost_baseline = cost_usd  # session restarted
            # Lines changed (lazy baseline, same pattern). Same null-coalesce
            # guard as ctx_pct above.
            lines_add = msg.get("lines_added") or 0
            lines_rm = msg.get("lines_removed") or 0
            if sess.lines_added_baseline is None:
                sess.lines_added_baseline = lines_add
                sess.lines_removed_baseline = lines_rm
            sess.last_lines_added = max(0, lines_add - (sess.lines_added_baseline or 0))
            sess.last_lines_removed = max(0, lines_rm - (sess.lines_removed_baseline or 0))
            # The first real reading after a compaction between turns gives
            # its "Compacted from N%" message the size after it. Taken off
            # the session before any await, so one reading does it.
            size_pending = None
            if ctx_pct > 0 and not sess.pre_compact_pct and sess.compacted_size_pending:
                size_pending, sess.compacted_size_pending = sess.compacted_size_pending, None
            # Compact-done fallback: if SessionStart hook didn't fire (or had stale data),
            # detect compaction completion from the first low statusLine reading.
            # Below the pre-compact value too: a reading sent just before
            # PreCompact (each datagram is its own task) still carries it,
            # and at 10-29% it would end the compaction before it is done.
            if ctx_pct < 30 and ctx_pct < sess.pre_compact_pct:
                before_pct = sess.pre_compact_pct
                sess.pre_compact_pct = 0  # reset SYNCHRONOUSLY before await
                sess.compact_started_at = None  # belt-and-braces if SessionStart missed
                log.info("[%s] Compacted (statusLine fallback): %d%% → %d%%",
                         sess.label, before_pct, ctx_pct)
                await self.notify_fn(sess, "compact_done", {
                    "before_pct": before_pct,
                    "after_pct": ctx_pct,
                })
            # Context warning: a one-time heads-up per Claude conversation.
            # Compaction keeps the conversation id, so a compaction never
            # re-arms it (a 1M-context session compacts about hourly and is
            # back above 80% minutes later); /clear or another conversation
            # gets one heads-up again.
            elif ctx_pct >= 80:
                conversation = str(msg.get("session_id") or sess.claude_session_id
                                   or sess.name)
                if sess.context_warned_conversation != conversation:
                    sess.context_warned_conversation = conversation
                    self.registry.mark_dirty()
                    await self.notify_fn(sess, "context_warning", {"context_pct": ctx_pct})
            if size_pending is not None:
                await self.notify_fn(sess, "compact_size", {
                    "pending": size_pending, "after_pct": ctx_pct,
                    "session_id": msg.get("session_id") or "",
                })
            log.debug("[%s] statusline: %d%% ctx, ↓%d out (base=%d, total=%d)",
                      sess.label, ctx_pct, sess.last_output_tokens,
                      sess.output_baseline or 0, total_out)
            self._note_plan_usage(sess)
            return  # no further notification — animation reads cached values

        elif event == "StopFailure":
            await self._finalize_failed_turn(session_name, transcript_path, sess_ref,
                                             failure=msg)

        elif event.lower() in ("idle_prompt", "idle", "stop", "notification"):
            if event.lower() == "stop":
                # The turn is over, whatever step it was in. A queued
                # message Claude now takes as the next turn fires no
                # prompt hook to clear this, so without it the next turn
                # would look like it sits behind an old step and flash an
                # early Send now line.
                sess_ref.parent_tool_started_at = None
            # A Notification-class idle event (Claude Code's "waiting for
            # your input" nudge, `notification_type` set) for a session
            # that is INTERACTIVE is not a turn end: the session is blocked
            # on a permission prompt or an AskUserQuestion that the
            # operator has not answered. Turning it into "idle" told them
            # the turn was over while the prompt above still waited
            # (roadmap 8.4). Keep the state and remind once per wait. A
            # real Stop/StopFailure carries no notification_type and still
            # ends the turn below — the operator may have answered in the
            # terminal.
            waiting = self.registry.get(session_name)
            if (msg.get("notification_type") and waiting is not None
                    and waiting.status == Status.INTERACTIVE):
                if not waiting.waiting_reminder_sent:
                    waiting.waiting_reminder_sent = True
                    kind, summary = waiting.waiting_on_human()
                    log.info("[%s] idle notification while waiting on a human "
                             "— reminding, not idling", waiting.label)
                    await self.notify_fn(waiting, "waiting_reminder",
                                         {"kind": kind, "summary": summary})
                else:
                    log.debug("[%s] idle notification while waiting — already "
                              "reminded this wait", waiting.label)
                return
            if (event.lower() == "stop" and waiting is not None
                    and not msg.get("agent_id")):
                # Roadmap 8.121 F5: agents Claude Code listed at an earlier
                # Stop and no longer lists ended with no SubagentStop (its
                # kill chord, pressed at the terminal): ended before the
                # finish, so it settles as Finished, not another interim.
                # Claude's own Stop only: an agent's lists its own tasks.
                await self._ended_unlisted_agents(waiting, msg.get("background_tasks"))
            # A risky-removal prompt past its refusal window was refused by
            # Claude Code itself (roadmap 8.128): said before the IDLE
            # transition, so its row is on the finished card.
            refused = (self._refusals_due(waiting) if event.lower() == "stop"
                       else None)
            carry = self._carry_agent_prompts(session_name)
            await self._report_refusals(waiting, refused)
            try:
                # Turn finished — reset origin fail-closed (Phase D §3.7a) so the
                # window before the next prompt is treated as restricted.
                #
                # Same pre-notify snapshot as the StopFailure branch above —
                # see expire_notes_after_turn_end's docstring.
                pre_notes = notes_at_turn_end(session_name)
                _idle = self.registry.get(session_name)
                if _idle is not None:
                    _idle.last_prompt_origin = "telegram"
                    _idle.pending_tool_started_at = None
                    _idle.compact_started_at = None
                sess = self.registry.transition(session_name, Status.IDLE)
                # The newest end of Claude's own turn: a turn it starts
                # with no hook must come after it (files Claude sends).
                _ended = self.registry.get(session_name)
                if _ended is not None:
                    _ended.files_turn_stopped(time.time())
                if sess is None:
                    # Force notification if there's an undelivered response
                    # (user sent a prompt via Telegram but debounce suppressed IDLE)
                    log.info("[%s] Stop while already IDLE (debounced or "
                             "repeated) — finalizing anyway", session_name)
                    tracked = self.registry.get(session_name)
                    # An undelivered answer must reach the finish path whether
                    # or not a reply target is still set: a queued message
                    # Claude popped as the next turn fires no hook, so that
                    # turn's Stop lands on an already-IDLE session whose
                    # previous finish cleared the target — requiring it here
                    # silently dropped the answer (2026-09-05,
                    # "anchor-on-transcript-consumption"). The delivered-digest
                    # ring keeps a repeated Stop from re-sending.
                    late_msg = _strip_leaked_tool_xml(
                        msg.get("last_assistant_message", "") or ""
                    )
                    # When the text had to come from the transcript: the
                    # timestamp of the entry it was read from (roadmap 8.39).
                    late_written_at: float | None = None
                    if not late_msg and tracked:
                        # Some hook variants omit last_assistant_message; the
                        # normal Stop path below falls back to the transcript,
                        # and so must this one (review rev-iter1-004). Claude
                        # Code's idle Notification (`idle_prompt`, 60 s after
                        # a Stop) is one of them — the event behind the
                        # 2026-09-24 re-send after a restart.
                        late_tp = transcript_path or tracked.transcript_path
                        if late_tp:
                            try:
                                late_msg, late_written_at = (
                                    extract_last_response_entry(
                                        late_tp,
                                        since=tracked.turn_entered_wall or None,
                                    )
                                )
                                late_msg = late_msg or ""
                            except Exception:
                                late_msg = ""
                    # Written before the last confirmed delivery was selected:
                    # that text already existed when an answer went out, so it
                    # IS that answer or something older — never an undelivered
                    # one. Survives a restart where a digest mismatch (the
                    # transcript's text vs the hook's) would not.
                    predates_delivery = bool(
                        tracked and late_written_at is not None
                        and tracked.answer_delivered_wall
                        and late_written_at < tracked.answer_delivered_wall
                    )
                    if predates_delivery:
                        # INFO only when the stamp is what refused it (the ring
                        # did not): that is the case worth seeing in the journal.
                        log.log(
                            logging.DEBUG if tracked.was_delivered(
                                hashlib.md5(late_msg.encode("utf-8")).hexdigest()
                            ) else logging.INFO,
                            "[%s] the transcript's newest answer predates the "
                            "last delivered one — not re-sending", tracked.label,
                        )
                    late_digest = (
                        hashlib.md5(late_msg.encode("utf-8")).hexdigest()
                        if late_msg else ""
                    )
                    just_stopped = bool(
                        tracked and tracked.user_stopped_at
                        and (time.monotonic() - tracked.user_stopped_at)
                        < _STOP_SUPPRESS_SECONDS
                    )
                    if (tracked and late_msg and not just_stopped
                            and not predates_delivery
                            and late_msg.strip() != NO_RESPONSE_TEXT
                            and not tracked.was_delivered(late_digest)):
                        sess = tracked  # bypass debounce — an answer is waiting
                    else:
                        return

                notify_ctx: dict = {"summary": ""}

                # Primary: last_assistant_message from hook JSON (always current)
                # Scrub any leaked tool-invocation XML the assistant may have
                # typed as plain text (long-context degradation on newer
                # models). extract_last_response scrubs the fallback path.
                last_msg = _strip_leaked_tool_xml(
                    msg.get("last_assistant_message", "")
                )

                # The hook payload has no model field, so the no-response
                # placeholder can only be recognised by its text. Exact match on
                # the stripped string, never a substring: a real answer is free
                # to quote the phrase.
                no_response = last_msg.strip() == NO_RESPONSE_TEXT
                if no_response:
                    last_msg = ""
                # Claude Code's own error wording at the start, never error
                # words elsewhere in an answer (roadmap 8.145).
                api_error = "message_start" if _API_ERROR_START.match(last_msg) else ""

                if last_msg and RICH_SUMMARIES and "```" in last_msg:
                    # Rich HTML formatting for code-heavy responses
                    try:
                        html_summary = markdown_to_telegram_html(last_msg)
                        notify_ctx = {
                            "summary": html_summary,
                            "html_summary": True,
                            "raw_md": last_msg,
                        }
                        log.info("[%s] Rich summary from hook (%d chars)", session_name, len(html_summary))
                    except Exception:
                        notify_ctx = {"summary": last_msg}
                elif last_msg:
                    notify_ctx = {"summary": last_msg}
                else:
                    # Fallback: transcript (for hooks that don't include last_assistant_message)
                    tracked = self.registry.get(session_name)
                    tp = transcript_path or (tracked.transcript_path if tracked else "")
                    if tp:
                        try:
                            # The turn-start guard: a turn that ended on tool
                            # calls has no text of its own, and the newest
                            # text in the file is then the previous answer.
                            md, flagged = extract_last_response_flagged(
                                tp, since=sess.turn_entered_wall or None,
                            )
                            if flagged:
                                api_error = "transcript"
                            if md and RICH_SUMMARIES and "```" in md:
                                html_summary = markdown_to_telegram_html(md)
                                notify_ctx = {
                                    "summary": html_summary,
                                    "html_summary": True,
                                    "raw_md": md,
                                }
                            elif md:
                                notify_ctx = {"summary": md}
                            elif md == "":
                                no_response = True
                        except Exception:
                            log.info("[%s] Transcript summary failed", session_name)

                if no_response:
                    notify_ctx["no_response"] = True
                if api_error:
                    # Claude Code said so (roadmap 8.145): notify may put an
                    # error notice in the answer's place.
                    notify_ctx["api_error"] = api_error

                await self.notify_fn(sess, "idle_prompt", notify_ctx)
                await expire_notes_after_turn_end(session_name, pre_notes)
            finally:
                if carry:
                    await self._end_carry(session_name)

        else:
            # auth_success, etc. — just ensure session is tracked
            self.registry.get_or_create(session_name)

    def stop(self) -> None:
        if self._watch_task is not None:
            self._watch_task.cancel()
            self._watch_task = None
        if hasattr(self, "_transport"):
            self._transport.close()
        for old, _until in self._retired:
            old.close()
        self._retired.clear()
        # Only its own socket (roadmap 8.173): the file may be another
        # daemon's by now, or not a socket at all.
        if self._ident is not None and socket_watch.ident(SOCKET_PATH) == self._ident:
            try:
                os.unlink(SOCKET_PATH)
            except FileNotFoundError:
                pass
        self._ident = None


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, handler):
        self._handler = handler

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.ensure_future(self._handler(data))
