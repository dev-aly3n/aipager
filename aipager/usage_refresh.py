"""Fresh plan limits for ``/usage`` and the Mini App's Usage page.

Claude Code hands its status line the plan limits only when a session
answers, so an idle session leaves the numbers ``aipager.usage_store``
keeps going stale. Here aipager asks Claude Code itself: a short headless
run of the resolved ``claude`` binary

    claude -p --input-format stream-json --output-format stream-json
           --verbose --no-session-persistence --strict-mcp-config
           --settings {"disableAllHooks":true}

receives one SDK control request on stdin,
``{"type":"control_request","request_id":...,"request":{"subtype":
"get_usage","skip_behaviors":true}}``, and answers it on stdout with
``rate_limits`` (``five_hour``, ``seven_day``: ``utilization`` percent,
``resets_at`` ISO 8601). Claude Code reads ``/api/oauth/usage`` with its
own sign-in and caches the answer for 60 s in its config home; aipager
reads no credential and makes no Anthropic or claude.ai request. No
``/v1/messages`` request is made (measured, 2.1.325 to 2.1.336). Hooks
are off (``disableAllHooks``), MCP servers stay down (``--strict-mcp-
config``) and no transcript is kept.

Which sign-in (option (a) of the design): the one the sessions'
environment (``daemon_secrets.build_session_env``) gives when run from
the private check folder ``config.USAGE_CHECK_DIR``, only when it is a
``saved`` claude.ai sign-in whose key aipager already knows (a stored
reading, or the default sign-in of new sessions). Nothing in the
environment is added or moved (``CLAUDE_CONFIG_DIR`` passes through as
is), so the check reads exactly the config a session does; a sign-in that
depends on a session's folder gives another key and is not checked. The
launch rules apply: ``CLAUDECODE`` and ``CLAUDE_DTACH_SESSION`` are
removed, ``CLAUDE_CODE_OAUTH_TOKEN`` only when the credentials file is
fresh (``inject.launch_session``). A token, gateway, cloud or unknown
sign-in, or ``CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`` switched on, is
never checked.

One check per sign-in at a time (callers join it) and none within
``MIN_CHECK_INTERVAL`` of the last one. The answer is awaited at most
``CHECK_ANSWER_TIMEOUT``; the process is then reaped in the background
(stdin closed, ``EXIT_GRACE``, then SIGTERM and SIGKILL to its process
group). :func:`stop_all` kills every live check at daemon stop, and no
check starts after it.

Daemon side only: never in the hook's import closure, never imports
``aipager.i18n`` or ``aipager.bot``. Nothing here raises into a caller.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import os
import secrets
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aipager import usage_store
from aipager._test_guard import check_write
from aipager.claude_bootstrap import SessionLogin
from aipager.statusline_file import Window

log = logging.getLogger(__name__)

#: How long the answer is waited for (Claude Code itself gives up on a
#: usage server slower than about 5 s and answers without windows).
CHECK_ANSWER_TIMEOUT = 12.0
#: After the answer, how long the process may take to exit once its stdin
#: is closed (measured: about half a second) ...
EXIT_GRACE = 3.0
#: ... and how long after SIGTERM before SIGKILL.
TERM_GRACE = 1.0
#: A finished check is reused this long (Claude Code caches its answer
#: for 60 s anyway) ...
MIN_CHECK_INTERVAL = 60.0
#: ... and one that Claude Code did not understand (too old to know
#: ``get_usage``) this long.
UNSUPPORTED_RETRY = 3600.0
#: The longest stdout line read whole (the answer is about 1 KB).
LINE_LIMIT = 4 * 1024 * 1024
CHECK_DIR_MODE = 0o700

#: Only these of Claude Code's windows have a place in aipager's view.
_WINDOWS = ("five_hour", "seven_day")
_ARGS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json",
         "--verbose", "--no-session-persistence", "--strict-mcp-config",
         "--settings", '{"disableAllHooks":true}')
_STRIPPED_ENV = ("CLAUDECODE", "CLAUDE_DTACH_SESSION")
_NO_TRAFFIC = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"
_TS_MIN, _TS_MAX = usage_store.TS_MIN, usage_store.TS_MAX

# -- seams ------------------------------------------------------------------
# Tests replace THESE module attributes, never asyncio, os or time
# themselves (CLAUDE.md).
_create_subprocess_exec = asyncio.create_subprocess_exec
_killpg = os.killpg
_to_thread = asyncio.to_thread
_monotonic = time.monotonic

#: The sign-in kinds a skipped check names (``claude_bootstrap.SessionLogin``);
#: any other value is logged as ``unknown``.
_LOGIN_KINDS = ("token", "gateway", "cloud", "unknown")

STATUSES = ("ok", "failed", "unavailable", "unsupported", "skipped")


@dataclass(frozen=True)
class CheckResult:
    """What a check gave: ``ok`` (``windows`` set), ``failed`` (``reason``:
    ``timeout``, ``eof``, ``no_windows``, ``bad_answer``, ``no_claude``,
    ``error``, ``stopping``: the daemon is stopping), ``unavailable`` (the sign-in has no plan limits: an API key,
    a token), ``unsupported`` (Claude Code does not know the request) or
    ``skipped`` (no sign-in to check). ``key`` is the sign-in's
    ``usage_store.plan_key`` (``""`` when skipped)."""

    status: str
    key: str = ""
    windows: dict[str, Window] | None = None
    reason: str = ""


_inflight: dict[str, asyncio.Task] = {}
_recent: dict[str, tuple[float, CheckResult]] = {}
_children: dict[int, Any] = {}
_reapers: set[asyncio.Task] = set()
#: Set by :func:`stop_all`: the daemon is stopping, so no check starts.
_stopping = False


# -- the answer ---------------------------------------------------------------

def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)   # NaN and infinity fail the 0..1000 range


def _reset_time(value: Any) -> int | None:
    """Unix seconds of an ISO 8601 ``resets_at`` (``Z`` or an offset; a
    naive one is UTC), within the store's bounds, or None."""
    if not isinstance(value, str):
        return None
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    ts = int(parsed.timestamp())
    return ts if _TS_MIN <= ts <= _TS_MAX else None


def _window(raw: Any) -> Window | None:
    if not isinstance(raw, dict):
        return None
    pct = _number(raw.get("utilization"))
    resets = _reset_time(raw.get("resets_at"))
    if pct is None or not 0 <= pct <= 1000 or resets is None:
        return None
    return Window(pct=pct, resets_at=resets)


def parse_usage_answer(message: Any, request_id: str) -> CheckResult | None:
    """What a stdout *message* (parsed JSON) says, when it is the
    ``control_response`` to *request_id*; None for any other message. The
    result's ``key`` is ``""`` (:func:`refresh` fills it)."""
    if not isinstance(message, dict) or message.get("type") != "control_response":
        return None
    response = message.get("response")
    if not isinstance(response, dict) or response.get("request_id") != request_id:
        return None
    subtype = response.get("subtype")
    if subtype == "error":
        # A Claude Code that does not know get_usage (older than 2.1.325).
        return CheckResult("unsupported", reason="error_reply")
    body = response.get("response")
    if subtype != "success" or not isinstance(body, dict):
        return CheckResult("failed", reason="bad_answer")
    if body.get("rate_limits_available") is False:
        return CheckResult("unavailable", reason="no_rate_limits")
    limits = body.get("rate_limits")
    if not isinstance(limits, dict):
        # The usage server failed or was slow: Claude Code answers anyway.
        return CheckResult("failed", reason="no_windows")
    windows = {}
    for name in _WINDOWS:
        window = _window(limits.get(name))
        if window is not None:
            windows[name] = window
    if not windows:
        return CheckResult("failed", reason="no_windows")
    return CheckResult("ok", windows=windows)


# -- which sign-in --------------------------------------------------------------

def _check_dir() -> Path:
    from aipager import config
    return Path(config.USAGE_CHECK_DIR)


def _session_env() -> dict[str, str]:
    from aipager import daemon_secrets
    return dict(daemon_secrets.build_session_env())


def _no_traffic(env: dict[str, str]) -> bool:
    value = env.get(_NO_TRAFFIC)
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")


def _checkable(why: list[str] | None = None) -> tuple[SessionLogin, dict[str, str]] | None:
    """:func:`checkable_login` and the sessions' environment it was worked
    out from (the check then runs with that same reading). When there is
    none, the reason code is appended to *why* (``no_traffic``, the
    sign-in's kind such as ``token``, ``hashed``, ``not_stored`` or
    ``error``): never a credential value. Blocking file reads
    (``.claude.json``, settings): callers on the loop run it in a thread
    (:func:`refresh_for_view`). Never raises."""
    def skip(reason: str) -> None:
        if why is not None:
            why.append(reason)

    try:
        from aipager import claude_bootstrap
        env = _session_env()
        if _no_traffic(env):
            skip("no_traffic")
            return None
        login = claude_bootstrap.session_login(env, folder=str(_check_dir()))
        if not (login.kind == "saved" or (login.kind == "token" and claude_ai_token(env))):
            skip(login.kind if login.kind in _LOGIN_KINDS else "unknown")
            return None
        key = usage_store.plan_key(login)
        if key != usage_store.login_key(login):
            skip("hashed")
            return None   # too long: stored hashed, not a sign-in we can name
        if key in usage_store.plan_keys():
            return login, env
        from aipager.dtach import inject
        default = claude_bootstrap.session_login(env, folder=inject._PROJECT_DIR)
        if usage_store.plan_key(default) == key:
            return login, env
        skip("not_stored")
        return None
    except Exception:  # noqa: BLE001 - no check rather than an error
        log.debug("usage check: sign-in not worked out", exc_info=True)
        skip("error")
        return None


def claude_ai_token(env: dict[str, str]) -> bool:
    """Whether a token sign-in is a claude.ai one: the sessions' own
    environment carries ``CLAUDE_CODE_OAUTH_TOKEN`` (``claude
    setup-token`` or a copied claude.ai sign-in) and no
    ``ANTHROPIC_AUTH_TOKEN`` (a bearer for an API or a gateway). A token
    set only in a settings file is not taken. Names only, never a value
    beyond "not empty"."""
    return (bool((env.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip())
            and not (env.get("ANTHROPIC_AUTH_TOKEN") or "").strip())


def checkable_login() -> SessionLogin | None:
    """The one sign-in a check may run for, or None: the ``saved`` sign-in
    the sessions' environment gives from the check folder, when its key is
    not hashed, nonessential traffic is not switched off, and the key is
    already stored or is the default sign-in of new sessions. A config home
    the user-level or managed settings move (an absolute
    ``CLAUDE_CONFIG_DIR`` in their ``env``) is the same for every folder,
    so it is checked; one that depends on the folder is not. Blocking
    reads. Never raises."""
    found = _checkable()
    return found[0] if found is not None else None


# -- running the check ------------------------------------------------------------

def _check_env(env: dict[str, str], folder: Path) -> dict[str, str]:
    """The sessions' *env* with the launch rules applied (inject)."""
    from aipager import claude_paths
    from aipager.dtach import inject
    out = dict(env)
    for name in _STRIPPED_ENV:
        out.pop(name, None)
    if "CLAUDE_CODE_OAUTH_TOKEN" in out:
        paths = claude_paths.locate(env, cwd=str(folder))
        if inject.credentials_file_is_fresh(paths.credentials):
            del out["CLAUDE_CODE_OAUTH_TOKEN"]
    return out


def _binary() -> str:
    from aipager import claude_resolve
    resolved = claude_resolve.try_resolve_claude_binary()
    return str(resolved.chosen.path) if resolved else "claude"


def _prepare_dir(folder: Path) -> None:
    check_write(folder)
    folder.mkdir(mode=CHECK_DIR_MODE, parents=True, exist_ok=True)
    os.chmod(folder, CHECK_DIR_MODE)


async def _exchange(proc: Any, request_id: str) -> CheckResult:
    """Send the request, read until its answer (or EOF)."""
    line = json.dumps({"type": "control_request", "request_id": request_id,
                       "request": {"subtype": "get_usage", "skip_behaviors": True}})
    try:
        proc.stdin.write((line + "\n").encode("utf-8"))
        await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        return CheckResult("failed", reason="eof")
    while True:
        try:
            raw = await proc.stdout.readline()
        except ValueError:
            continue   # a line past LINE_LIMIT: dropped, read on
        if not raw:
            return CheckResult("failed", reason="eof")
        try:
            message = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        result = parse_usage_answer(message, request_id)
        if result is not None:
            return result


def _signal_group(proc: Any, sig: int) -> None:
    try:
        _killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


async def _reap(proc: Any, *, kill_now: bool) -> None:
    """Let the process go: stdin closed, stdout drained, exit awaited for
    ``EXIT_GRACE`` (none when *kill_now*); past it SIGTERM, then SIGKILL,
    to its process group. Never raises."""
    try:
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001 - already closed
            pass
        if not kill_now:
            try:
                await asyncio.wait_for(proc.communicate(), EXIT_GRACE)
                return
            except asyncio.TimeoutError:
                pass
            except Exception:  # noqa: BLE001 - kill it below
                log.debug("usage check: exit not awaited", exc_info=True)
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
            log.warning("usage check: claude did not exit after SIGKILL")
    except Exception:  # noqa: BLE001 - a reaper never raises
        log.debug("usage check: reaping failed", exc_info=True)
    finally:
        _children.pop(getattr(proc, "pid", None), None)


def _start_reaper(proc: Any, *, kill_now: bool) -> None:
    task = asyncio.get_running_loop().create_task(_reap(proc, kill_now=kill_now))
    _reapers.add(task)
    task.add_done_callback(_reapers.discard)


async def _run_check(login: SessionLogin, key: str,
                     env: dict[str, str] | None = None) -> CheckResult:
    """One real check. Never raises."""
    started = _monotonic()
    try:
        result = await _run_process(login, env)
    except Exception:  # noqa: BLE001 - a check never raises
        log.debug("usage check failed", exc_info=True)
        result = CheckResult("failed", reason="error")
    result = CheckResult(result.status, key, result.windows, result.reason)
    log.info("usage.check status=%s reason=%s ms=%d", result.status, result.reason or "-",
             int((_monotonic() - started) * 1000))
    if result.status == "ok" and result.windows:
        usage_store.note_check(result.windows, login)
    return result


async def _run_process(login: SessionLogin, env: dict[str, str] | None = None) -> CheckResult:
    """The check's process for *login*, run with *env* (the sessions'
    environment *login* was worked out from; read again when None)."""
    folder = _check_dir()
    env = _check_env(_session_env() if env is None else env, folder)
    binary = await _to_thread(_binary)
    _prepare_dir(folder)
    if _stopping:
        return CheckResult("failed", reason="stopping")
    try:
        proc = await _create_subprocess_exec(
            binary, *_ARGS, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, cwd=str(folder), env=env,
            start_new_session=True, limit=LINE_LIMIT)
    except (FileNotFoundError, PermissionError):
        return CheckResult("failed", reason="no_claude")
    _children[proc.pid] = proc
    if _stopping:
        # stop_all ran while the process was being started: it missed it.
        _signal_group(proc, signal.SIGKILL)
        _start_reaper(proc, kill_now=True)
        return CheckResult("failed", reason="stopping")
    request_id = "aipager-usage-" + secrets.token_hex(8)
    kill_now = True
    try:
        result = await asyncio.wait_for(_exchange(proc, request_id), CHECK_ANSWER_TIMEOUT)
        kill_now = False
        return result
    except asyncio.TimeoutError:
        return CheckResult("failed", reason="timeout")
    finally:
        # Whatever happened (an answer, a timeout, an error, a cancel), the
        # process is let go of in the background and never left behind.
        _start_reaper(proc, kill_now=kill_now)


def _reuse_for(result: CheckResult) -> float:
    # A sign-in Claude Code gives no numbers for (unavailable) stays so:
    # asked again as rarely as an older Claude Code.
    return (UNSUPPORTED_RETRY if result.status in ("unsupported", "unavailable")
            else MIN_CHECK_INTERVAL)


async def _check_and_remember(login: SessionLogin, key: str,
                              env: dict[str, str] | None = None) -> CheckResult:
    result = await _run_check(login, key, env)
    _recent[key] = (_monotonic(), result)
    return result


async def refresh(login: SessionLogin, env: dict[str, str] | None = None) -> CheckResult:
    """A check of *login*'s plan limits: the last one when it is recent
    enough, the one already running for it, or a new one (run with *env*,
    the sessions' environment *login* came from, when given). After
    :func:`stop_all`, ``failed`` (``stopping``) and nothing starts. Never
    raises."""
    key = ""
    try:
        key = usage_store.plan_key(login)
        if _stopping:
            return CheckResult("failed", key, reason="stopping")
        hit = _recent.get(key)
        if hit is not None and 0 <= _monotonic() - hit[0] < _reuse_for(hit[1]):
            return hit[1]
        loop = asyncio.get_running_loop()
        task = _inflight.get(key)
        if task is None or task.done() or task.get_loop() is not loop:
            task = loop.create_task(_check_and_remember(login, key, env))
            _inflight[key] = task

            def _forget(done: asyncio.Task, k: str = key) -> None:
                if _inflight.get(k) is done:
                    del _inflight[k]
            task.add_done_callback(_forget)
        # A caller that goes away (a Mini App client gone) never cancels a
        # check others are waiting on.
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - never raises
        log.debug("usage check: refresh failed", exc_info=True)
        return CheckResult("failed", key, reason="error")


async def refresh_for_view() -> CheckResult:
    """:func:`refresh` of :func:`checkable_login` (worked out in a thread:
    it reads config files), or ``skipped`` when there is none. Never
    raises."""
    try:
        why: list[str] = []
        found = await _to_thread(_checkable, why)
        if found is None:
            # Said every time: a skipped check is otherwise invisible (a
            # token sign-in never gets one, so /usage shows status lines).
            log.info("usage.check skipped reason=%s", why[0] if why else "unknown")
            return CheckResult("skipped")
        login, env = found
        return await refresh(login, env)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - never raises
        log.debug("usage check: refresh for view failed", exc_info=True)
        return CheckResult("failed", reason="error")


def _number_taken(pid: int) -> bool:
    """Whether a process has the number *pid* now. For a check whose end was
    seen that is never its own leader, so its group is not ours any more;
    while the number is nobody's, the group may still run (what the check
    started), and it is ended as before."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, ValueError):
        return True
    except OSError:
        return False
    return True


def stop_all() -> None:
    """SIGKILL the process group of every live check (daemon stop); from
    now on no check starts (the bot and the Mini App still answer for a
    moment). Never raises."""
    global _stopping
    _stopping = True
    for pid, proc in list(_children.items()):
        if getattr(proc, "returncode", None) is not None and _number_taken(pid):
            continue            # its end was seen and the number is another process's now
        try:
            _killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        except Exception:  # noqa: BLE001 - never raises
            log.debug("usage check: kill at stop failed", exc_info=True)


def reset_for_tests() -> None:
    """Forget in-flight checks, reuse times, live-process records and a
    :func:`stop_all`."""
    global _stopping
    _stopping = False
    _inflight.clear()
    _recent.clear()
    _children.clear()
    _reapers.clear()
