"""The artifacts helper: a headless Claude Code that never takes a turn.

aipager lists and reads the owner's claude.ai artifacts through Claude
Code's own connector, the way :mod:`aipager.usage_refresh` reads plan
limits: it runs the resolved ``claude`` binary as

    claude -p --input-format stream-json --output-format stream-json
           --verbose --no-session-persistence
           --settings {"disableAllHooks":true,"enableArtifact":true}

and writes SDK control requests on its stdin. No prompt is ever sent, so
there is no model turn, no token is spent and no transcript is kept.

- ``initialize``: the answer must name the capability
  ``mcp_call_result_not_for_model_v1`` (an older Claude Code: unsupported).
- ``mcp_status``: until a server whose name holds ``claude-artifacts`` is
  listed (Claude Code fetches its claude.ai connectors after start). Its
  real name gives the tool names (``mcp__<server>__<tool>``).
- ``mcp_call`` with ``result_not_for_model: true``: the tool's raw result,
  whole (no truncation, nothing written to disk).
- A change (deleting an artifact) is an ``mcp_call`` with
  ``check_permissions: true`` (:meth:`Helper.call_checked`): Claude Code
  decides it as it would the model's own call (permission rules, mode,
  managed settings). Its question comes back as a ``can_use_tool`` control
  request (``--permission-prompt-tool stdio``). The question about the
  call aipager made is put to the owner in the Mini App, and their answer
  goes back (no answer within ``ASK_WAIT``: no); any other question is a
  no at once. ``delete_artifact`` is a tool that needs a person for each
  call (``requires_user_interaction``), so Claude Code always asks. It
  needs ``mcp_call_check_permissions_v1`` in the initialize answer (an
  older Claude Code ignores the flag and would run the tool unchecked).
  Read from the real Claude Code 2.1.346 in a sandbox, 2026-12-13/14: a
  question answered seconds later still runs (yes) or stops (no) the call.

The process runs with the sessions' environment and the launch rules
(``usage_refresh._check_env``), from the private folder
``config.ARTIFACT_HELPER_DIR``, only for a claude.ai sign-in (``saved``, or
a ``CLAUDE_CODE_OAUTH_TOKEN`` in the sessions' environment) with
nonessential traffic on: anything else has no artifacts connector.
It starts on first use, serves every call after that, and stops after
``IDLE_STOP`` without a call, when it dies, and at daemon stop
(:func:`stop_all`).

No ``--strict-mcp-config``: Claude Code 2.1.346 does not add its
Artifacts server under it ("not added: managed_or_strict_mcp_config"). In
print mode the Artifacts server is off by default ("artifact_tool_off
(sdk_default_off)"), so the settings turn it on (``enableArtifact``).
Both read from Claude Code's own debug log, 2026-12-12.

Daemon side only: never in the hook's import closure, never imports
``aipager.i18n`` or ``aipager.bot``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import signal
import time
from typing import Any

from aipager._test_guard import check_write

log = logging.getLogger(__name__)

#: Seconds without a call before the helper is stopped.
IDLE_STOP = 600.0
#: How long Claude Code may take to answer initialize / mcp_status.
CONTROL_TIMEOUT = 20.0
#: How long the artifacts server may take to show up in mcp_status.
SERVER_WAIT = 30.0
#: Between two mcp_status asks while waiting for the server.
STATUS_POLL = 1.0
#: How long one tool call may take (a page is read in parts of ~1 MiB).
CALL_TIMEOUT = 60.0
#: After stdin is closed, how long the process may take to exit, then
#: between SIGTERM and SIGKILL.
EXIT_GRACE = 3.0
TERM_GRACE = 1.0
#: The longest stdout line read whole: a part of a page (Claude Code's own
#: cap on a result not for the model is 10,485,760 characters, and JSON
#: escaping can double that).
LINE_LIMIT = 32 * 1024 * 1024
HELPER_DIR_MODE = 0o700

CAPABILITY = "mcp_call_result_not_for_model_v1"
#: The initialize capability that says ``check_permissions`` is honoured.
CHECK_CAPABILITY = "mcp_call_check_permissions_v1"
#: How long a person has to answer Claude Code's question about a change
#: (then it is a no).
ASK_WAIT = 120.0
#: What Claude Code is told when the helper says no to a question (it
#: answers the checked call with "The tool did not run: " and this).
DENY_MESSAGE = "refused-by-aipager:not-the-confirmed-call"
_BASE_ARGS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json",
              "--verbose", "--no-session-persistence",
              # A checked call's question comes to us (can_use_tool); with
              # nobody to ask, Claude Code refuses every checked call.
              "--permission-prompt-tool", "stdio",
              "--settings", '{"disableAllHooks":true,"enableArtifact":true}')
#: mcp_status values that mean the server is there and usable now or on
#: the first call (Claude Code brings a pending server up on demand).
_USABLE = ("connected", "pending")
#: Claude Code's tool name rule: any character outside [a-zA-Z0-9_-] of the
#: server's name becomes "_".
_NAME_UNSAFE = re.compile(r"[^a-zA-Z0-9_-]")
#: For a start failure's log line: what Claude Code wrote on stderr, with
#: anything that could be a key (a long run of key characters) masked.
_ERR_KEYLIKE = re.compile(r"[A-Za-z0-9_\-+/=.]{24,}")
_ERR_UNPRINTABLE = re.compile(r"[^\x20-\x7e]")
ERR_LINES = 3

# -- seams ------------------------------------------------------------------
# Tests replace THESE module attributes, never asyncio, os or time
# themselves (CLAUDE.md).
_create_subprocess_exec = asyncio.create_subprocess_exec
_killpg = os.killpg
_to_thread = asyncio.to_thread
_monotonic = time.monotonic
_sleep = asyncio.sleep
#: Arguments added to the command line (the opt-in integration test points
#: the real Claude Code at a fake connector with ``--mcp-config``).
_EXTRA_ARGS: tuple[str, ...] = ()


class Unavailable(Exception):
    """The helper cannot serve artifacts. ``reason`` is one of:

    - ``no_login``: not a claude.ai sign-in (an API key, a token, a gateway,
      a cloud provider), or nonessential traffic is switched off;
    - ``no_claude``: no claude binary could be started;
    - ``unsupported``: this Claude Code cannot call a tool without a turn
      (or, for :meth:`Helper.call_checked`, cannot check a call's
      permissions);
    - ``not_found``: no artifacts connector showed up;
    - ``needs_auth`` / ``failed``: the connector is listed but not usable;
    - ``timeout``, ``eof``, ``error``: the helper did not answer;
    - ``stopping``: the daemon is stopping."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ToolError(Exception):
    """The artifacts tool itself refused the call (a soft error result or
    an error answer). ``text`` is what it said."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


def _capabilities(init: Any) -> list:
    """The ``capabilities`` list of an initialize answer (only that field:
    the rest holds commands' and agents' own words)."""
    caps = init.get("capabilities") if isinstance(init, dict) else None
    return [c for c in caps if isinstance(c, str)] if isinstance(caps, list) else []


def tool_prefix(server_name: str) -> str:
    """``mcp__<server>__`` for a server name, as Claude Code builds it."""
    return "mcp__" + _NAME_UNSAFE.sub("_", server_name) + "__"


#: An absolute file path in this daemon variable makes the helper write
#: Claude Code's own debug log there (``--debug-file``): for finding out
#: why the artifacts server does not show up. Unset: no debug log.
DEBUG_FILE_ENV = "AIPAGER_ARTIFACTS_DEBUG_FILE"


def _debug_args() -> tuple[str, ...]:
    path = os.environ.get(DEBUG_FILE_ENV, "")
    return ("--debug-file", path) if path.startswith("/") and "\n" not in path else ()


def mask_err(text: str) -> str:
    """A stderr line for the log: printable ASCII, key-like runs masked,
    at most 200 characters."""
    text = _ERR_KEYLIKE.sub("<masked>", _ERR_UNPRINTABLE.sub(" ", text)).strip()
    return text[:200]


def server_names(status_body: Any) -> str:
    """An ``mcp_status`` answer's servers for the log: each name (unsafe
    characters as "_", cut) with its status, at most 20."""
    rows = status_body.get("mcpServers") if isinstance(status_body, dict) else None
    if not isinstance(rows, list):
        return "-"
    out = []
    for row in rows[:20]:
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            status = row.get("status")
            out.append(_NAME_UNSAFE.sub("_", row["name"])[:40] + ":"
                       + (_NAME_UNSAFE.sub("_", status)[:20] if isinstance(status, str) else "?"))
    return ",".join(out) or "none"


def _find_server(status_body: Any) -> dict | None:
    """The artifacts server's row of an ``mcp_status`` answer (a name
    ``safety.is_artifacts_server`` knows: only the connector names Claude
    Code itself gives that server, never a user's own server with a
    similar name), a connected one first; None when there is none."""
    from aipager import safety
    rows = status_body.get("mcpServers") if isinstance(status_body, dict) else None
    if not isinstance(rows, list):
        return None
    found = [row for row in rows if isinstance(row, dict)
             and safety.is_artifacts_server(row.get("name"))]
    for row in found:
        if row.get("status") == "connected":
            return row
    return found[0] if found else None


def result_text(body: Any) -> str:
    """The text of an ``mcp_call`` answer's CallToolResult (its text
    blocks joined). Raises :class:`ToolError` for an error result."""
    if not isinstance(body, dict):
        raise ToolError("no_result")
    content = body.get("content")
    parts = [b.get("text") for b in content
             if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
             ] if isinstance(content, list) else []
    text = "".join(parts)
    if body.get("isError") is True:
        raise ToolError(text or "error")
    return text


def result_blocks(body: Any) -> tuple[str, list[dict]]:
    """An ``mcp_call`` answer's text (as :func:`result_text`) and its other
    content blocks as they came (a file read with ``paths`` answers one
    ``resource`` block per file). Raises :class:`ToolError` for an error
    result."""
    text = result_text(body)
    content = body.get("content")
    blocks = [b for b in content if isinstance(b, dict) and b.get("type") != "text"] \
        if isinstance(content, list) else []
    return text, blocks


class Helper:
    """One headless Claude Code serving ``mcp_call`` requests. Every
    public method is a coroutine on the daemon's loop; none blocks it."""

    def __init__(self) -> None:
        self._proc: Any = None
        self._reader: asyncio.Task | None = None
        self._idle_task: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._start_lock: asyncio.Lock | None = None
        self._prefix: str = ""
        self._last_used = 0.0
        self._stopping = False
        self._reapers: set[asyncio.Task] = set()
        self._err_lines: list[str] = []
        self._last_servers = "-"
        #: Whether the running Claude Code checks a call's permissions.
        self._can_check = False
        #: The one checked call whose question may be put to a person: (full
        #: tool name, arguments, the function that asks them), while that
        #: call is waiting; None otherwise. Used up by the first question.
        self._armed: tuple[str, dict, Any] | None = None
        self._checked_lock: asyncio.Lock | None = None
        #: Questions being put to a person (each answers when they do).
        self._asking: set[asyncio.Task] = set()

    # -- lifecycle -----------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None and bool(self._prefix)

    def _lock(self) -> asyncio.Lock:
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        return self._start_lock

    async def ensure(self) -> str:
        """Start the helper when it is not running; its tool prefix.
        Raises :class:`Unavailable`."""
        if self._stopping:
            raise Unavailable("stopping")
        if self.running:
            return self._prefix
        async with self._lock():
            if self.running:
                return self._prefix
            env = await _to_thread(_launch_env)
            return await self._start(env)

    async def _start(self, env: dict[str, str]) -> str:
        from aipager import config
        from aipager.usage_refresh import _binary
        folder = config.ARTIFACT_HELPER_DIR
        binary = await _to_thread(_binary)
        _prepare_dir(folder)
        if self._stopping:
            raise Unavailable("stopping")
        args = _BASE_ARGS + _EXTRA_ARGS + _debug_args()
        try:
            proc = await _create_subprocess_exec(
                binary, *args, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=str(folder), env=env, start_new_session=True, limit=LINE_LIMIT)
        except (FileNotFoundError, PermissionError):
            raise Unavailable("no_claude") from None
        self._proc = proc
        self._prefix = ""
        self._reader = asyncio.get_running_loop().create_task(self._read(proc))
        self._err_lines = []
        err_task = asyncio.get_running_loop().create_task(self._drain_err(proc))
        self._reapers.add(err_task)
        err_task.add_done_callback(self._reapers.discard)
        if self._stopping:
            self._kill(proc)
            raise Unavailable("stopping")
        try:
            init = await self._control({"subtype": "initialize"}, CONTROL_TIMEOUT)
            caps = _capabilities(init)
            if CAPABILITY not in caps:
                raise Unavailable("unsupported")
            self._can_check = CHECK_CAPABILITY in caps
            row = await self._wait_for_server()
            name = row["name"]
            status = row.get("status")
            if status not in _USABLE:
                raise Unavailable("needs_auth" if status == "needs-auth" else "failed")
        except Unavailable as e:
            await self._log_start_failure(proc, e.reason)
            self._kill(proc)
            raise
        except Exception:  # noqa: BLE001 - any start failure is an Unavailable
            log.debug("artifacts helper: start failed", exc_info=True)
            self._kill(proc)
            raise Unavailable("error") from None
        self._prefix = tool_prefix(name)
        self._touch()
        log.info("artifacts helper: started")
        return self._prefix

    async def _drain_err(self, proc: Any) -> None:
        """Keep the last ``ERR_LINES`` lines Claude Code writes on stderr
        (masked, cut), for a start failure's log line. Never raises."""
        stream = getattr(proc, "stderr", None)
        if stream is None:
            return
        try:
            while True:
                try:
                    raw = await stream.readline()
                except ValueError:
                    continue
                if not raw:
                    return
                line = mask_err(raw.decode("utf-8", "replace"))
                if line:
                    self._err_lines = (self._err_lines + [line])[-ERR_LINES:]
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a log aid never raises
            return

    async def _log_start_failure(self, proc: Any, reason: str) -> None:
        """One INFO line on why a start failed: the reason, the exit code
        (waited for briefly) and stderr's last lines, masked. Never raises."""
        try:
            if reason == "eof" and proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 2.0)
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                    pass
            await asyncio.sleep(0)
            log.info("artifacts helper: start failed (%s) exit=%s servers=[%s] stderr=%s",
                     reason, proc.returncode, self._last_servers,
                     " | ".join(self._err_lines) or "-")
        except Exception:  # noqa: BLE001 - a log aid never raises
            pass

    async def _wait_for_server(self) -> dict:
        """The artifacts server's ``mcp_status`` row, asked again every
        ``STATUS_POLL`` while it is not listed (Claude Code is still
        fetching its claude.ai connectors), for at most ``SERVER_WAIT``.
        A ``pending`` row is enough: the first call brings it up."""
        deadline = _monotonic() + SERVER_WAIT
        while True:
            body = await self._control({"subtype": "mcp_status"}, CONTROL_TIMEOUT)
            self._last_servers = server_names(body)
            row = _find_server(body)
            if row is not None:
                return row
            if _monotonic() >= deadline:
                raise Unavailable("not_found")
            await _sleep(STATUS_POLL)

    async def _read(self, proc: Any) -> None:
        """Hand each control_response to the request waiting for it; at
        EOF fail every waiting request. Never raises."""
        try:
            while True:
                try:
                    raw = await proc.stdout.readline()
                except ValueError:
                    continue          # a line past LINE_LIMIT: dropped
                if not raw:
                    break
                try:
                    message = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if isinstance(message, dict) and message.get("type") == "control_request":
                    await self._answer(proc, message)
                    continue
                if not isinstance(message, dict) or message.get("type") != "control_response":
                    continue
                response = message.get("response")
                if not isinstance(response, dict):
                    continue
                fut = self._pending.pop(str(response.get("request_id")), None)
                if fut is not None and not fut.done():
                    fut.set_result(response)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the reader never raises
            log.debug("artifacts helper: reader failed", exc_info=True)
        finally:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(Unavailable("eof"))
            self._pending.clear()
            if self._proc is proc:
                # Claude Code exited or closed its output: let it go, and
                # the next call starts a new one.
                self._proc = None
                self._prefix = ""
                self._release(proc)

    async def _control(self, request: dict, timeout: float) -> Any:
        """Send one control request; the ``response`` body of its success
        answer. Raises :class:`Unavailable` (no answer) or
        :class:`ToolError` (an error answer)."""
        proc = self._proc
        if proc is None or proc.returncode is not None:
            raise Unavailable("eof")
        request_id = "aipager-art-" + secrets.token_hex(8)
        fut = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        line = json.dumps({"type": "control_request", "request_id": request_id,
                           "request": request})
        try:
            proc.stdin.write((line + "\n").encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, AttributeError):
            self._pending.pop(request_id, None)
            raise Unavailable("eof") from None
        try:
            response = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            raise Unavailable("timeout") from None
        if response.get("subtype") == "error":
            raise ToolError(str(response.get("error") or "error"))
        return response.get("response")

    async def call(self, tool: str, arguments: dict) -> str:
        """Call the artifacts tool *tool* (``list_artifacts``,
        ``get_artifact``, ``read_artifact``) with *arguments*; its text.
        Raises :class:`Unavailable` or :class:`ToolError`."""
        return result_text(await self._call(tool, arguments))

    async def call_blocks(self, tool: str, arguments: dict) -> tuple[str, list[dict]]:
        """As :meth:`call`, with the answer's other content blocks too
        (:func:`result_blocks`): ``list_files``, ``read_file``,
        ``read_asset`` for a deck."""
        return result_blocks(await self._call(tool, arguments))

    async def call_checked(self, tool: str, arguments: dict, ask: Any = None) -> str:
        """Call the artifacts tool *tool* as a change (``delete_artifact``):
        Claude Code checks its permissions, and its question about this
        call is put to a person: ``await ask(question)`` is their answer
        (True: yes; anything else, an error or no answer within
        ``ASK_WAIT``: no; no *ask*: no). One at a time. Raises
        :class:`Unavailable` (``unsupported``: this Claude Code cannot
        check) or :class:`ToolError` (refused, by the person, the tool or
        Claude Code's permission check)."""
        if self._checked_lock is None:
            self._checked_lock = asyncio.Lock()
        async with self._checked_lock:
            prefix = await self.ensure()
            # (_call refuses to send it unless this Claude Code can check.)
            self._armed = (prefix + tool, dict(arguments), ask)
            try:
                return result_text(await self._call(tool, arguments, checked=True))
            finally:
                self._armed = None

    async def _call(self, tool: str, arguments: dict, *, checked: bool = False) -> Any:
        prefix = await self.ensure()
        self._touch()
        request = {"subtype": "mcp_call", "tool": prefix + tool, "arguments": arguments,
                   "result_not_for_model": True}
        if checked:
            if not self._can_check:
                raise Unavailable("unsupported")
            request["check_permissions"] = True
        try:
            # A checked call may wait for a person.
            return await self._control(request, CALL_TIMEOUT + (ASK_WAIT if checked else 0))
        finally:
            self._touch()

    def _match(self, request: Any) -> Any:
        """The function that asks a person about Claude Code's question
        *request* (a ``can_use_tool`` body), when it is about the armed call
        (the same full tool name and the very same arguments) and is its
        first question; None otherwise (the question is a no)."""
        armed = self._armed
        if armed is None or not isinstance(request, dict):
            return None
        if request.get("subtype") != "can_use_tool":
            return None
        tool, arguments, ask = armed
        if request.get("tool_name") != tool or request.get("input") != arguments:
            return None
        self._armed = None
        return ask

    def _refusal_note(self, request: dict) -> str:
        """Why :meth:`_match` said no, for the log: which check failed and
        the question's field names and flags, never a value (a title, a
        slug)."""
        armed = self._armed
        given = request.get("input")
        keys = sorted(given) if isinstance(given, dict) else type(given).__name__
        flags = {k: request.get(k) for k in ("checked_call_ask_only", "server_policy_ask_only")
                 if isinstance(request.get(k), bool) or request.get(k) is None}
        if armed is None:
            why = "no_call_waiting"
        elif request.get("tool_name") != armed[0]:
            why = "other_tool"
        elif given != armed[1]:
            same = {k: isinstance(given, dict) and given.get(k) == v for k, v in armed[1].items()}
            why = "other_input;same=" + ",".join(f"{k}:{int(v)}" for k, v in sorted(same.items()))
        else:
            why = "other"
        fields = sorted(k for k in request if isinstance(k, str))
        return f"why={why};flags={flags};input_keys={keys};fields={fields}".replace(", ", ",")

    async def _answer(self, proc: Any, message: dict) -> None:
        """Answer a control request from Claude Code: a ``can_use_tool``
        about the armed call is put to a person (in its own task: the
        reader never waits for them), any other with no; anything else with
        an error. Never raises."""
        request_id = message.get("request_id")
        if not isinstance(request_id, str):
            return
        request = message.get("request")
        if isinstance(request, dict) and request.get("subtype") == "can_use_tool":
            note = self._refusal_note(request)
            ask = self._match(request)
            if ask is not None:
                task = asyncio.get_running_loop().create_task(
                    self._ask_person(proc, request_id, request, ask))
                self._asking.add(task)
                task.add_done_callback(self._asking.discard)
                return
            log.info("artifacts helper: refused a permission question for %s (%s)",
                     request.get("tool_name"), note)
            await self._send_answer(proc, request_id, False, request)
            return
        await self._send(proc, {"subtype": "error", "request_id": request_id,
                                "error": "unsupported"})

    async def _ask_person(self, proc: Any, request_id: str, request: dict, ask: Any) -> None:
        """Put Claude Code's question to a person and send their answer:
        yes only when *ask* returns True within ``ASK_WAIT``. Never
        raises."""
        yes = False
        if ask is not None:
            try:
                yes = await asyncio.wait_for(ask(request), ASK_WAIT) is True
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - no answer is a no
                yes = False
        log.info("artifacts helper: the person said %s to %s", "yes" if yes else "no",
                 request.get("tool_name"))
        await self._send_answer(proc, request_id, yes, request)

    async def _send_answer(self, proc: Any, request_id: str, yes: bool, request: dict) -> None:
        body = ({"behavior": "allow", "updatedInput": request.get("input")} if yes
                else {"behavior": "deny", "message": DENY_MESSAGE})
        await self._send(proc, {"subtype": "success", "request_id": request_id,
                                "response": body})

    async def _send(self, proc: Any, answer: dict) -> None:
        """Write one control response. Never raises."""
        try:
            proc.stdin.write((json.dumps({"type": "control_response",
                                          "response": answer}) + "\n").encode("utf-8"))
            await proc.stdin.drain()
        except Exception:  # noqa: BLE001 - the reader never raises
            log.debug("artifacts helper: answer not sent", exc_info=True)

    def _touch(self) -> None:
        self._last_used = _monotonic()
        if self._idle_task is None or self._idle_task.done():
            self._idle_task = asyncio.get_running_loop().create_task(self._idle_watch())

    async def _idle_watch(self) -> None:
        while self._proc is not None:
            left = self._last_used + IDLE_STOP - _monotonic()
            if left <= 0:
                if not self._pending:
                    log.info("artifacts helper: stopped after %ds idle", int(IDLE_STOP))
                    self.stop()
                    return
                left = STATUS_POLL
            await _sleep(left)

    def stop(self) -> None:
        """Let the helper go (in the background). Never raises."""
        proc, self._proc = self._proc, None
        self._prefix = ""
        self._can_check = False
        if proc is not None:
            self._release(proc)

    def _kill(self, proc: Any) -> None:
        if self._proc is proc:
            self._proc = None
            self._prefix = ""
        _signal_group(proc, signal.SIGKILL)
        self._release(proc, kill_now=True)

    def _release(self, proc: Any, *, kill_now: bool = False) -> None:
        try:
            task = asyncio.get_running_loop().create_task(_reap(proc, kill_now=kill_now))
        except RuntimeError:          # no loop (daemon gone): signal only
            _signal_group(proc, signal.SIGKILL)
            return
        self._reapers.add(task)
        task.add_done_callback(self._reapers.discard)

    def stop_all(self) -> None:
        """Daemon stop: SIGKILL the helper's process group; nothing starts
        after this. Never raises."""
        self._stopping = True
        proc, self._proc = self._proc, None
        self._prefix = ""
        if proc is not None:
            _signal_group(proc, signal.SIGKILL)


def _launch_env() -> dict[str, str]:
    """The sessions' environment with the launch rules applied, when it
    is a claude.ai sign-in with nonessential traffic on. Raises
    :class:`Unavailable` (``no_login``). Blocking reads: run in a
    thread."""
    from aipager import claude_bootstrap, config, usage_refresh
    try:
        env = usage_refresh._session_env()
        if usage_refresh._no_traffic(env):
            raise Unavailable("no_login")
        login = claude_bootstrap.session_login(env, folder=str(config.ARTIFACT_HELPER_DIR))
    except Unavailable:
        raise
    except Exception:  # noqa: BLE001 - no sign-in worked out is no sign-in
        log.debug("artifacts helper: sign-in not worked out", exc_info=True)
        raise Unavailable("no_login") from None
    if not (login.kind == "saved" or (login.kind == "token" and _claude_ai_token(env))):
        raise Unavailable("no_login")
    out = usage_refresh._check_env(env, config.ARTIFACT_HELPER_DIR)
    # Print mode leaves the Artifacts server off ("sdk_default_off" in
    # Claude Code 2.1.346's debug log, the enableArtifact setting alone
    # did not turn it on): ask for it the way a host does.
    out.pop("CLAUDE_CODE_DISABLE_ARTIFACT", None)
    out.update(_ARTIFACT_ENV)
    return out


_ARTIFACT_ENV = {"CLAUDE_CODE_ARTIFACT": "1", "CLAUDE_CODE_ARTIFACT_MCP": "1"}


def _claude_ai_token(env: dict[str, str]) -> bool:
    """:func:`aipager.usage_refresh.claude_ai_token`: the same rule."""
    from aipager import usage_refresh
    return usage_refresh.claude_ai_token(env)


def _prepare_dir(folder) -> None:
    check_write(folder)
    folder.mkdir(mode=HELPER_DIR_MODE, parents=True, exist_ok=True)
    os.chmod(folder, HELPER_DIR_MODE)


def _signal_group(proc: Any, sig: int) -> None:
    try:
        _killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


async def _reap(proc: Any, *, kill_now: bool) -> None:
    """stdin closed, exit awaited for EXIT_GRACE (not when *kill_now*),
    then SIGTERM and SIGKILL to the process group. Never raises."""
    try:
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001 - already closed
            pass
        if not kill_now:
            try:
                await asyncio.wait_for(proc.wait(), EXIT_GRACE)
                return
            except asyncio.TimeoutError:
                pass
        if proc.returncode is not None:
            return
        _signal_group(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), TERM_GRACE)
            return
        except asyncio.TimeoutError:
            pass
        _signal_group(proc, signal.SIGKILL)
        try:
            await asyncio.wait_for(proc.wait(), TERM_GRACE)
        except asyncio.TimeoutError:
            log.warning("artifacts helper: claude did not exit after SIGKILL")
    except Exception:  # noqa: BLE001 - a reaper never raises
        log.debug("artifacts helper: reaping failed", exc_info=True)


#: The daemon's one helper.
HELPER = Helper()


def stop_all() -> None:
    """Daemon stop (see :meth:`Helper.stop_all`)."""
    HELPER.stop_all()
