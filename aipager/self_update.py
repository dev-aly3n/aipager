"""The UI-free core of aipager's self-update (roadmap 8.36).

Shared by Telegram ``/update``, the Mini App's Updates block and the CLI
``aipager update``. Stdlib only: no aiohttp, no telegram at module level.

Two seams, and nothing in the update code path reaches past them:

* :func:`_run_command` — the ONLY process spawner (installers,
  ``claude update``, ``claude --version``, ``systemctl show``,
  ``systemd-run``, the post-upgrade version probe). Argv lists only,
  never ``shell=True``; the child gets its own process group so a timeout
  kills the whole tree.
* :func:`_http_get` — the ONLY non-Telegram fetch (PyPI, npm,
  downloads.claude.ai). Bounded by a timeout and a byte cap; never raises.

``tests/conftest.py`` replaces both by default, so no test can run a real
installer or reach the network.
"""

from __future__ import annotations

import contextvars
import fcntl
import http.client
import itertools
import json
import logging
import os
import platform
import re
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from aipager import install_source
from aipager._test_guard import check_write

log = logging.getLogger("aipager.self_update")

# ---------------------------------------------------------------------------
# Constants (patchable; paths are read LATE, inside each function)
# ---------------------------------------------------------------------------

PYPI_URL = "https://pypi.org/pypi/aipager/json"
CLAUDE_RELEASES_BASE = "https://downloads.claude.ai/claude-code-releases"
NPM_DIST_TAGS_URL = (
    "https://registry.npmjs.org/-/package/@anthropic-ai/claude-code/dist-tags"
)

HTTP_TIMEOUT_SECONDS = 5.0
PYPI_MAX_BYTES = 4 * 1024 * 1024
SMALL_MAX_BYTES = 4 * 1024

UPGRADE_TIMEOUT_SECONDS = 600
CLAUDE_UPDATE_TIMEOUT_SECONDS = 300
CLAUDE_VERSION_TIMEOUT_SECONDS = 10
PROBE_TIMEOUT_SECONDS = 60
# The probe of what an in-place restart would import (Check for updates and
# the restart job): shorter, it runs on a tap.
RESTART_PROBE_TIMEOUT_SECONDS = 15
SYSTEMCTL_TIMEOUT_SECONDS = 5
# Each question asked during a shutdown (service_restart_running): systemd
# answers in milliseconds, and the stop has TimeoutStopSec to end in.
STOP_KIND_TIMEOUT_SECONDS = 1
SCHEDULE_TIMEOUT_SECONDS = 10
KILL_GRACE_SECONDS = 5

GATE_POLL_SECONDS = 2.0
GATE_SETTLE_POLLS = 2
GATE_MAX_WAIT_SECONDS = 600
GATE_DECISION_MAX_SECONDS = 3600

RESTART_DELAY_SECONDS = 5
PROGRESS_EDIT_MIN_SECONDS = 5
HEARTBEAT_GRANULARITY_SECONDS = 30
STATUS_CACHE_SECONDS = 60
MARKER_SETTLE_SECONDS = 6
MARKER_MAX_AGE_SECONDS = 86400

OUTPUT_TAIL_CHARS = 500

UNIT_NAME = "aipager.service"
MACOS_LABEL = "com.aipager.daemon"

UPDATE_LOCK_PATH = Path.home() / ".local" / "share" / "aipager" / "update.lock"
UPDATE_MARKER_PATH = (
    Path.home() / ".local" / "share" / "aipager" / "update-restart.json"
)
#: The owner's "update is only half done" notices that went out, so the
#: daemon that runs their version can mark them finished.
HOOK_NOTICES_PATH = (
    Path.home() / ".local" / "share" / "aipager" / "update-hook-notices.json"
)
#: At most this many notices are remembered (the newest).
HOOK_NOTICES_MAX = 8

_PROC_SELF_CGROUP = "/proc/self/cgroup"
# Container markers (Docker, podman): seams, so no test sees the host's.
_DOCKERENV_PATH = "/.dockerenv"
_CONTAINERENV_PATH = "/run/.containerenv"
# Docker's default hostname is the container's short id.
_HOSTNAME_RE = re.compile(r"^[0-9a-f]{12}$")
_PROC_ROOT = "/proc"
_CGROUP_ROOT = "/sys/fs/cgroup"

_RELEASE_RE = re.compile(r"^\s*v?(\d+(?:\.\d+){1,3})\s*$")
_CLAUDE_VERSION_RE = re.compile(r"^\s*(\d+\.\d+\.\d+)\s*\(Claude Code\)")
_BARE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_PYPI_VERSION_RE = re.compile(r"^[0-9A-Za-z.+!-]{1,40}$")
_DTACH_SOCK_RE = re.compile(r"claude-dtach-(.+)\.sock$")
_PROBE_LINE_RE = re.compile(r"AIPAGER_VERSION=(\S+)")

# The update job whose work is running in this context. The daemon's job
# task sets it; ``asyncio.to_thread`` copies the context into the worker
# thread, so every spawn/claude/restart log line carries the job id.
CURRENT_JOB_ID: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "aipager_update_job_id", default=None)


def _job_tag() -> str:
    job = CURRENT_JOB_ID.get()
    return f" job={job}" if job is not None else ""


_NPM_TAG = {"latest": "latest", "stable": "stable", "rc": "next"}
_CHANNELS = ("latest", "stable", "rc")

# Bare bot token (the URL form is handled by errors.redact_token) and an
# Anthropic key/OAuth token.
# No leading ``\b``: installer output can glue a token to a word character
# ("p987654321:AA…"), and a missed token is then cut in half by the tail.
_BARE_BOT_TOKEN_RE = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}")
_ANTHROPIC_TOKEN_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]+")

# The post-upgrade probe runs in a FRESH interpreter (``-I``: no cwd on
# sys.path, no PYTHON* env) so it sees what is now on disk, not what this
# process has in memory, and proves the daemon's entry modules import.
_PROBE_SCRIPT = (
    "import importlib.metadata as m\n"
    "import aipager.cli.daemon\n"
    "import aipager.bot\n"
    "print('AIPAGER_VERSION=' + m.version('aipager'))\n"
)


# ---------------------------------------------------------------------------
# Output hygiene
# ---------------------------------------------------------------------------

def redact_output(text: str) -> str:
    """Remove bot tokens, Anthropic tokens and the literal values of the
    secret env vars from ``text``."""
    from aipager.errors import redact_token

    out = redact_token(text or "")
    out = _BARE_BOT_TOKEN_RE.sub("<redacted>", out)
    out = _ANTHROPIC_TOKEN_RE.sub("sk-ant-<redacted>", out)
    for key, value in os.environ.items():
        if install_source._is_secret_key(key) and len(value or "") >= 8:
            out = out.replace(value, "<redacted>")
    return out


def redacted_tail(text, limit: int | None = None) -> str:
    """The last ``limit`` (default ``OUTPUT_TAIL_CHARS``) characters of
    ``text`` AFTER redacting all of it. Redacting first matters: a cut that
    lands inside a token leaves a fragment the patterns no longer match."""
    if not text:
        return ""
    n = OUTPUT_TAIL_CHARS if limit is None else limit
    return redact_output(str(text).strip())[-n:]


def _scrub_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    return install_source.spawn_env(extra)


# ---------------------------------------------------------------------------
# The subprocess seam
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CommandResult:
    returncode: int | None
    output_tail: str
    timed_out: bool
    error: str | None
    duration: float = 0.0

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and self.error is None


def _kill_group(proc: subprocess.Popen, grace: float | None = None) -> None:
    """SIGTERM the child's process group, then SIGKILL after ``grace``
    (default ``KILL_GRACE_SECONDS``)."""
    wait = KILL_GRACE_SECONDS if grace is None else max(0.0, grace)
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=wait)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        pass


# Children the real seam is waiting on right now, so a daemon shutdown can
# take them down instead of leaving an installer orphaned and writing the
# venv while the next daemon starts (see terminate_running_commands).
_LIVE_CHILDREN: set = set()
_LIVE_LOCK = threading.Lock()
# Seam calls in flight, counted on ENTRY to run_command (before any child
# exists), so a shutdown never misses a spawn that is on its way.
_in_flight = 0
# Once the daemon's shutdown has begun the seam spawns nothing new; once the
# kill has begun, a child registered after the kill's snapshot kills itself.
_shutting_down = False
_terminating = False
# time.monotonic() by which a shutdown kill must be over (None: no bound).
_shutdown_deadline: float | None = None


def begin_shutdown(deadline: float | None = None) -> None:
    """The daemon is stopping: from now on :func:`run_command` refuses to
    spawn. ``deadline`` (``time.monotonic()``) bounds a later
    :func:`terminate_running_commands`."""
    global _shutting_down, _shutdown_deadline
    with _LIVE_LOCK:
        _shutting_down = True
        _shutdown_deadline = deadline
    log.info("update.shutdown.begin in_flight=%d", _in_flight)


def shutting_down() -> bool:
    with _LIVE_LOCK:
        return _shutting_down


def _reset_shutdown_state() -> None:
    """For tests: forget a shutdown (the daemon never un-stops)."""
    global _shutting_down, _terminating, _shutdown_deadline
    with _LIVE_LOCK:
        _shutting_down = False
        _terminating = False
        _shutdown_deadline = None


def terminate_running_commands() -> int:
    """Kill the process group of every child the seam is waiting on.

    Blocking: call it from a thread. The per-child grace shrinks to fit the
    deadline given to :func:`begin_shutdown`. A child the seam registers
    after this snapshot kills itself. Returns how many children were
    signalled. Never raises.
    """
    global _terminating
    with _LIVE_LOCK:
        _terminating = True
        procs = list(_LIVE_CHILDREN)
        deadline = _shutdown_deadline
    for proc in procs:
        log.warning("update.shutdown.kill pid=%s argv=%s", getattr(proc, "pid", None),
                    getattr(proc, "args", None))
        grace = None
        if deadline is not None:
            # Two waits per child (after SIGTERM, after SIGKILL).
            grace = min(KILL_GRACE_SECONDS,
                        max(0.05, (deadline - time.monotonic()) / 2))
        try:
            _kill_group(proc, grace=grace)
        except Exception:
            log.warning("could not kill update child", exc_info=True)
    return len(procs)


def running_command_count() -> int:
    """Seam calls in flight: every call entered and not yet returned,
    whether or not its child exists yet (never below the registered
    children)."""
    with _LIVE_LOCK:
        return max(_in_flight, len(_LIVE_CHILDREN))


def _tail(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    return redacted_tail(text)


def _run_command(argv, *, timeout, env=None, capture=True) -> CommandResult:
    """Run ``argv`` (a list, never a shell string). Never raises.

    ``capture=False`` lets the child write straight to the terminal (the
    CLI shows live installer output). On timeout the whole process group
    gets SIGTERM, then SIGKILL.
    """
    started = time.monotonic()
    argv = [str(a) for a in argv]
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    except (OSError, ValueError) as e:
        return CommandResult(None, "", False, f"{type(e).__name__}: {e}",
                             time.monotonic() - started)
    with _LIVE_LOCK:
        _LIVE_CHILDREN.add(proc)
        late = _terminating
    if late:
        # The shutdown kill already took its snapshot: do not outlive it.
        log.warning("update.shutdown.kill pid=%s argv=%s (spawned during the kill)",
                    proc.pid, argv)
        _kill_group(proc, grace=0.5)
    try:
        return _wait_child(proc, started, timeout)
    finally:
        with _LIVE_LOCK:
            _LIVE_CHILDREN.discard(proc)


def _wait_child(proc: subprocess.Popen, started: float, timeout) -> CommandResult:
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        partial = b""
        try:
            partial, _ = proc.communicate(timeout=1)
        except Exception:
            pass
        return CommandResult(None, _tail(partial), True,
                             f"timed out after {timeout}s",
                             time.monotonic() - started)
    except BaseException:
        # KeyboardInterrupt in the CLI: the child is in its own session and
        # would not see the terminal's SIGINT, so take it down with us.
        _kill_group(proc)
        raise
    return CommandResult(proc.returncode, _tail(out), False, None,
                         time.monotonic() - started)


SHUTTING_DOWN_ERROR = "not started: aipager is shutting down"


def run_command(argv, *, timeout, env=None, capture=True,
                during_shutdown: bool = False) -> CommandResult:
    """Public entry to the seam: logs argv (absolute paths, no secrets),
    return code and duration. Counts the call as in flight from entry (see
    :func:`running_command_count`) and spawns nothing once
    :func:`begin_shutdown` has run, unless ``during_shutdown`` (only for
    undoing something, e.g. stopping a restart timer, or for a short
    question, :func:`service_restart_running`)."""
    global _in_flight
    argv = [str(a) for a in argv]
    with _LIVE_LOCK:
        refused = _shutting_down and not during_shutdown
        if not refused:
            _in_flight += 1
    if refused:
        log.info("update.spawn.refused%s argv=%s reason=shutting-down", _job_tag(), argv)
        return CommandResult(None, "", False, SHUTTING_DOWN_ERROR)
    try:
        result = _run_command(argv, timeout=timeout, env=env, capture=capture)
    finally:
        with _LIVE_LOCK:
            _in_flight -= 1
    log.info("update.spawn%s argv=%s rc=%s timed_out=%s duration=%.1fs%s",
             _job_tag(), argv, result.returncode, result.timed_out, result.duration,
             f" error={result.error}" if result.error else "")
    return result


# ---------------------------------------------------------------------------
# The HTTP seam
# ---------------------------------------------------------------------------

def _http_get(url: str, *, timeout: float, max_bytes: int) -> bytes | None:
    """GET ``url``; the body, or None on any failure or oversize body."""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": f"aipager/{running_version()} (self-update check)",
            "Accept": "*/*",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return None
            data = resp.read(max_bytes + 1)
    except (urllib.error.URLError, OSError, TimeoutError,
            http.client.HTTPException, ValueError):
        return None
    except Exception:
        return None
    if len(data) > max_bytes:
        return None
    return data


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------

def running_version() -> str:
    """The version of the code THIS process loaded."""
    from aipager import __version__
    return __version__


def installed_version() -> str | None:
    """The version currently recorded on disk for this interpreter."""
    try:
        from importlib.metadata import version
        return version("aipager")
    except Exception:
        return None


def parse_version(s) -> tuple[int, ...] | None:
    """Numeric release tuple of a plain release, else None (pre-releases,
    dev/post/local versions and garbage all return None)."""
    if not isinstance(s, str):
        return None
    m = _RELEASE_RE.match(s)
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split("."))


def is_newer(latest, current) -> bool:
    """True iff ``latest`` is a strictly newer plain release than
    ``current``. Unparseable or pre-release on either side → False."""
    a, b = parse_version(latest), parse_version(current)
    if a is None or b is None:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def latest_aipager_version() -> str | None:
    body = _http_get(PYPI_URL, timeout=HTTP_TIMEOUT_SECONDS,
                     max_bytes=PYPI_MAX_BYTES)
    if body is None:
        return None
    try:
        data = json.loads(body)
        value = data["info"]["version"]
    except Exception:
        return None
    if not isinstance(value, str) or not _PYPI_VERSION_RE.match(value):
        return None
    return value


def _load_json(path) -> dict:
    try:
        data = json.loads(Path(path).read_text())
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def claude_channel_info(realpath: str | None = None) -> tuple[str, str]:
    """``(method, channel)`` for the Claude Code install.

    ``channel`` is Claude Code's own ``autoUpdatesChannel`` (latest|stable|
    rc; anything else → latest), so the "latest" we show is the version
    ``claude update`` would actually install. ``method`` comes from
    ``installMethod`` in Claude Code's global config (``~/.claude.json``, or
    wherever ``CLAUDE_CONFIG_DIR`` puts it for the sessions), else from
    where the resolved binary lives.
    """
    from aipager import claude_paths

    paths = claude_paths.for_sessions()
    settings = _load_json(paths.user_settings)
    channel = settings.get("autoUpdatesChannel")
    if channel not in _CHANNELS:
        channel = "latest"

    method = "unknown"
    raw = _load_json(paths.global_config).get("installMethod")
    if isinstance(raw, str):
        if raw == "native":
            method = "native"
        elif raw.startswith("npm") or raw in ("global", "local"):
            method = "npm"
    if method == "unknown" and realpath:
        versions_dir = str(Path.home() / ".local" / "share" / "claude" / "versions")
        if realpath.startswith(versions_dir + os.sep):
            method = "native"
        elif "node_modules" in realpath.split(os.sep):
            method = "npm"
    return method, channel


def latest_claude_version(method: str, channel: str) -> str | None:
    if channel not in _CHANNELS:
        return None
    if method == "native":
        body = _http_get(f"{CLAUDE_RELEASES_BASE}/{channel}",
                         timeout=HTTP_TIMEOUT_SECONDS, max_bytes=SMALL_MAX_BYTES)
        if body is None:
            return None
        text = body.decode("utf-8", errors="replace").strip()
        return text if _BARE_VERSION_RE.match(text) else None
    if method == "npm":
        body = _http_get(NPM_DIST_TAGS_URL, timeout=HTTP_TIMEOUT_SECONDS,
                         max_bytes=SMALL_MAX_BYTES)
        if body is None:
            return None
        try:
            value = json.loads(body).get(_NPM_TAG[channel])
        except Exception:
            return None
        if isinstance(value, str) and _BARE_VERSION_RE.match(value):
            return value
        return None
    return None


#: Why ``claude update`` cannot work on an npm install in a folder this
#: user cannot write (Claude Code's own error: "global folder isn't writable").
NPM_NOT_WRITABLE_REASON = ("installed with npm into a folder your user can't write to; "
                           "run \"claude install\" once to switch to Claude Code's own installer, "
                           "then restart aipager")


def claude_update_blocker(realpath: str | None, method: str) -> str | None:
    """Why the Claude Code update would fail here, or None when it can work
    or this cannot tell (the update itself then reports any failure).

    An npm install updates in place: ``claude update`` rewrites the global
    ``node_modules`` folder (and the package's own folder) it was installed
    into. When this user cannot write there (npm run as root, the daemon
    as a user), the update can only fail."""
    if method != "npm" or not realpath:
        return None
    parts = Path(realpath).parts
    if "node_modules" not in parts:
        return None
    i = parts.index("node_modules")
    modules = Path(*parts[: i + 1])
    folders = [modules]
    if len(parts) > i + 1:
        # The package folder: @scope/name or name.
        end = i + 3 if parts[i + 1].startswith("@") and len(parts) > i + 2 else i + 2
        folders.append(Path(*parts[:end]))
    try:
        if all(not f.exists() or os.access(f, os.W_OK) for f in folders):
            return None
    except OSError:
        return None
    return NPM_NOT_WRITABLE_REASON


def _claude_version_at(path: str) -> str | None:
    res = run_command([path, "--version"], timeout=CLAUDE_VERSION_TIMEOUT_SECONDS,
                      env=_scrub_env())
    if res.returncode != 0:
        return None
    m = _CLAUDE_VERSION_RE.match(res.output_tail.splitlines()[0]
                                 if res.output_tail else "")
    return m.group(1) if m else None


def current_claude() -> tuple[str, str] | None:
    """``(path, version)`` of the claude aipager launches, or None.

    The path comes from the resolver (memoised); the version is read
    fresh through the seam, since the memo can be stale after an update.
    """
    from aipager import claude_resolve

    resolved = claude_resolve.try_resolve_claude_binary()
    if resolved is None:
        return None
    path = os.path.abspath(resolved.chosen.path)
    version = _claude_version_at(path) or resolved.chosen.version
    return path, version


def probe_installed_version(python: str) -> tuple[str | None, bool, str | None]:
    """``(version, importable, error)`` from a FRESH interpreter."""
    res = run_command([python, "-I", "-c", _PROBE_SCRIPT],
                      timeout=PROBE_TIMEOUT_SECONDS, env=_scrub_env())
    return _probe_result(res)


def probe_restart_target(target) -> tuple[str | None, bool, str | None]:
    """``(version, importable, error)``: what an in-place restart of
    *target* (an :class:`aipager.self_restart.ExecTarget`) would import.

    Deliberately NOT ``-I``: the exec'd daemon runs the same interpreter
    with the same environment (PYTHONPATH included) in the same folder, so
    that is what is probed. Secret values are not passed on."""
    env = {k: v for k, v in (target.env or {}).items()
           if not install_source._is_secret_key(k)}
    res = run_command([target.executable, "-c", _PROBE_SCRIPT],
                      timeout=RESTART_PROBE_TIMEOUT_SECONDS, env=env)
    return _probe_result(res)


def _probe_result(res: CommandResult) -> tuple[str | None, bool, str | None]:
    version = None
    for line in reversed((res.output_tail or "").splitlines()):
        m = _PROBE_LINE_RE.search(line)
        if m:
            version = m.group(1)
            break
    if res.returncode == 0 and version:
        return version, True, None
    err = res.error or (redacted_tail(res.output_tail, 300) if res.output_tail else
                        f"exit {res.returncode}")
    return version, False, err


@dataclass
class ClaudeUpdateResult:
    before: str | None
    after: str | None
    returncode: int | None
    timed_out: bool
    output_tail: str
    error: str | None = None
    path: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and self.error is None


def run_claude_update() -> ClaudeUpdateResult:
    """``<absolute claude> update`` with a timeout; never restarts a session."""
    from aipager import claude_resolve

    if shutting_down():
        # Not even the resolver's own probes: the daemon is stopping.
        return ClaudeUpdateResult(None, None, None, False, "", error=SHUTTING_DOWN_ERROR)
    cur = current_claude()
    if cur is None:
        log.info("update.claude.failed%s reason=claude-not-found", _job_tag())
        return ClaudeUpdateResult(None, None, None, False, "",
                                  error="Claude Code was not found")
    path, before = cur
    log.info("update.claude.start%s path=%s before=%s", _job_tag(), path, before)
    res = run_command([path, "update"], timeout=CLAUDE_UPDATE_TIMEOUT_SECONDS,
                      env=_scrub_env())
    after = None
    if shutting_down():
        # The daemon is stopping (and may have just killed `claude update`):
        # start no version probe, and no resolver re-probe, that the exit
        # would then have to wait for.
        log.info("update.claude.skip_probe%s reason=shutting-down", _job_tag())
    else:
        after = _claude_version_at(path)
        try:
            # New sessions must launch (and log) the new binary, and the memo
            # is not refreshed by resolve_claude_binary(force=True).
            claude_resolve.refresh_claude_binary()
        except Exception:
            log.debug("claude resolver refresh failed", exc_info=True)
    if res.timed_out:
        log.info("update.claude.timeout%s path=%s", _job_tag(), path)
    elif res.returncode != 0 or res.error:
        log.info("update.claude.failed%s rc=%s error=%s", _job_tag(), res.returncode,
                 res.error)
    else:
        log.info("update.claude.done%s before=%s after=%s", _job_tag(), before, after)
    return ClaudeUpdateResult(before, after, res.returncode, res.timed_out,
                              res.output_tail, res.error, path)


# ---------------------------------------------------------------------------
# The update lock
# ---------------------------------------------------------------------------

class UpdateLock:
    """Cross-process, non-blocking ``flock`` on ``UPDATE_LOCK_PATH``.

    flock conflicts between different open file descriptions — including
    two in the same process — so this one mechanism serialises the CLI
    against the daemon and two daemon jobs against each other. The kernel
    drops it when the holder exits.
    """

    def __init__(self, path: Path | str | None = None):
        self._path = path
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def try_acquire(self) -> bool:
        """Take the lock, or return False. NOT re-entrant: a holder asking
        again is refused, so a second job on the same object cannot slip
        in while the first still owns the lock (e.g. a pending restart)."""
        if self._fd is not None:
            return False
        path = Path(self._path if self._path is not None else UPDATE_LOCK_PATH)
        check_write(path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            log.warning("update lock %s could not be opened", path, exc_info=True)
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode())
        except OSError:
            pass
        self._fd = fd
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# The restart gate
# ---------------------------------------------------------------------------

def restart_blockers(registry, *, now: float | None = None,
                     held_count: int | None = None) -> list[str]:
    """Why a daemon restart would interrupt something, or ``[]``.

    Looks at EVERY session (a restart affects every scope). UNKNOWN and
    GONE sessions never block. Held answers block too: a restart drops
    them.
    """
    from aipager.state import Status

    if now is None:
        now = time.monotonic()
    reasons: list[str] = []
    sessions = registry.all_sessions() if registry is not None else {}
    for name in sorted(sessions):
        sess = sessions[name]
        if sess.status in (Status.GONE, Status.UNKNOWN):
            continue
        why: list[str] = []
        if sess.status == Status.BUSY:
            why.append("running a turn")
        if sess.status == Status.INTERACTIVE:
            why.append("waiting on a question")
        if sess.job_background_open():
            why.append("background agent running")
        if (sess.busy_msg_id or 0) > 0:
            why.append("live busy card")
        if sess.work_in_flight(now):
            why.append("tool call in flight")
        if sess.pending_permission is not None:
            why.append("permission prompt open")
        if why:
            reasons.append(f"{sess.label or sess.name}: {', '.join(why)}")
    if held_count is None:
        try:
            from aipager.bot.held import HELD
            held_count = HELD.count()
        except Exception:
            held_count = 0
    if held_count:
        noun = "answer" if held_count == 1 else "answers"
        reasons.append(f"{held_count} held {noun} not yet delivered")
    return reasons


# ---------------------------------------------------------------------------
# The restart plan
# ---------------------------------------------------------------------------

@dataclass
class RestartPlan:
    mode: str                       # systemd|launchd|foreground|docker
    automatic: bool
    reason: str | None = None
    manual_command: str | None = None
    at_risk: list[str] = field(default_factory=list)
    killmode: str | None = None
    # The daemon can restart itself in place (aipager.self_restart): no
    # service manager restarts it, and there is an interpreter to exec.
    in_place: bool = False
    # Which manual steps fit this setup: terminal|systemd|launchd|docker.
    steps: str = "terminal"
    # Docker: the container's short id, when its hostname is one.
    container: str | None = None

    def to_dict(self) -> dict:
        return {"mode": self.mode, "automatic": self.automatic,
                "reason": self.reason, "manual_command": self.manual_command,
                "in_place": self.in_place, "steps": self.steps,
                "container": self.container}


def _system() -> str:
    """``platform.system()`` behind a module seam, so tests can simulate
    macOS without patching the global ``platform`` module."""
    return platform.system()


def _own_cgroup() -> str | None:
    try:
        lines = [ln for ln in Path(_PROC_SELF_CGROUP).read_text().splitlines()
                 if ln.strip()]
    except OSError:
        return None
    if not lines:
        return None
    return lines[-1].split(":", 2)[-1].strip()


def _under_unit_cgroup() -> bool:
    cg = _own_cgroup()
    return bool(cg) and cg.rstrip("/").endswith("/" + UNIT_NAME)


def _parse_systemctl_show(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def _systemctl_show(*props: str, timeout: float = SYSTEMCTL_TIMEOUT_SECONDS,
                    during_shutdown: bool = False) -> dict[str, str] | None:
    systemctl = install_source.resolve_tool("systemctl")
    if systemctl is None:
        return None
    argv = [systemctl, "--user", "show"]
    for p in props:
        argv += ["-p", p]
    argv.append(UNIT_NAME)
    res = run_command(argv, timeout=timeout, env=_scrub_env(),
                      during_shutdown=during_shutdown)
    if res.returncode != 0:
        return None
    return _parse_systemctl_show(res.output_tail)


def service_restart_running() -> bool:
    """Whether systemd is stopping this daemon in order to start it again
    (``systemctl --user restart``), as opposed to a real stop.

    Both send the same SIGTERM; the unit's job tells them apart. While the
    daemon shuts down it is ``restart`` for restart, try-restart and
    reload-or-restart, ``stop`` for a stop or a logout, and absent for a
    bare ``kill`` (measured live, 2026-12-24). True only for this process
    as the unit's main one with a ``restart`` job; anything unreadable is
    False: a real stop. Blocking (two short ``systemctl`` calls), also
    after :func:`begin_shutdown`; when an installer had to be killed the
    calls are killed too, which reads as a stop. Never raises."""
    try:
        if _system() != "Linux" or not _under_unit_cgroup():
            return False
        show = _systemctl_show("MainPID", timeout=STOP_KIND_TIMEOUT_SECONDS,
                               during_shutdown=True)
        if (show or {}).get("MainPID") != str(os.getpid()):
            return False
        # `_systemctl_show` found it a moment ago.
        systemctl = install_source.resolve_tool("systemctl")
        res = run_command([systemctl, "--user", "list-jobs", "--no-legend", "--plain",
                           UNIT_NAME], timeout=STOP_KIND_TIMEOUT_SECONDS, env=_scrub_env(),
                          during_shutdown=True)
        if res.returncode != 0:
            return False
        # One job per line: its id, unit, type and state.
        return any(fields[1:3] == [UNIT_NAME, "restart"]
                   for fields in map(str.split, res.output_tail.splitlines()))
    except Exception:
        log.warning("could not tell a restart from a stop", exc_info=True)
        return False


def _session_label(registry, name: str) -> str:
    sess = registry.get(name) if registry is not None else None
    if sess is not None and getattr(sess, "label", None):
        return sess.label
    return name.removeprefix("claude-")


def _sessions_in_cgroup(registry, control_group: str | None) -> list[str] | None:
    """Labels of sessions whose dtach master sits in ``control_group``,
    or None when that cannot be read."""
    if not control_group:
        return None
    procs = Path(_CGROUP_ROOT + control_group) / "cgroup.procs"
    try:
        pids = [p.strip() for p in procs.read_text().split() if p.strip()]
    except OSError:
        return None
    names: set[str] = set()
    for pid in pids:
        try:
            raw = (Path(_PROC_ROOT) / pid / "cmdline").read_bytes()
        except OSError:
            continue
        for arg in raw.split(b"\0"):
            m = _DTACH_SOCK_RE.search(arg.decode("utf-8", errors="replace"))
            if m:
                names.add("claude-" + m.group(1))
    return sorted({_session_label(registry, n) for n in names})


def _live_labels(registry) -> list[str]:
    from aipager.state import Status

    if registry is None:
        return []
    return sorted(
        s.label or s.name for s in registry.all_sessions().values()
        if s.status != Status.GONE
    )


def _killmode_is_safe(killmode: str | None) -> bool:
    return killmode in ("process", "none")


def killmode_fix_text() -> str:
    return ("the service unit's KillMode would kill every session the daemon "
            "launched. Run `aipager service install` on the machine first "
            "(it sets KillMode=process), then restart")


def restart_plan(registry=None) -> RestartPlan:
    """How (and whether) this daemon can restart itself. Never raises."""
    try:
        return _restart_plan(registry)
    except Exception:
        log.warning("restart plan detection failed", exc_info=True)
        return RestartPlan("foreground", False,
                           "could not tell how this daemon is run; restart it yourself")


_NO_UNIT_REASON = "no service unit is running this daemon; restart it yourself"


def _in_container() -> bool:
    """Docker's or podman's marker file. Only reads; never raises."""
    for path in (_DOCKERENV_PATH, _CONTAINERENV_PATH):
        try:
            if os.path.exists(path):
                return True
        except Exception:
            continue
    return False


def _can_exec_in_place() -> bool:
    from aipager import self_restart
    return self_restart.exec_target() is not None


def _restart_plan(registry) -> RestartPlan:
    system = _system()
    if system == "Linux" and _under_unit_cgroup():
        show = _systemctl_show("MainPID", "KillMode", "ControlGroup")
        if show is not None and show.get("MainPID") != str(os.getpid()):
            # A unit exists, but this process is not (or cannot be shown
            # to be) its main PID: fail closed, like KillMode, and no
            # restart in place either (systemd may restart it as well).
            return RestartPlan("foreground", False, _NO_UNIT_REASON)
        cmd = f"systemctl --user restart {UNIT_NAME}"
        killmode = (show or {}).get("KillMode") or None
        if show is not None and _killmode_is_safe(killmode):
            return RestartPlan("systemd", True, None, cmd, [], killmode,
                               steps="systemd")
        at_risk = _sessions_in_cgroup(
            registry, (show or {}).get("ControlGroup") or _own_cgroup())
        if at_risk is None:
            live = _live_labels(registry)
            at_risk = [f"may include: {', '.join(live)}"] if live else []
        reason = (f"KillMode={killmode}: " if killmode else
                  "KillMode could not be read: ") + killmode_fix_text()
        return RestartPlan("systemd", False, reason, cmd, at_risk, killmode,
                           steps="systemd")
    if system == "Linux" and _in_container():
        # Docker under tini (or podman): nothing restarts the daemon but
        # the container itself; an exec keeps the container's PID.
        host = os.environ.get("HOSTNAME", "")
        return RestartPlan("docker", False, _NO_UNIT_REASON,
                           in_place=_can_exec_in_place(), steps="docker",
                           container=host if _HOSTNAME_RE.match(host) else None)
    if system == "Darwin" and os.environ.get("XPC_SERVICE_NAME") == MACOS_LABEL:
        # In place too: the exec keeps the PID launchd tracks, so KeepAlive
        # never fires; kickstart stays the shown fallback.
        return RestartPlan(
            "launchd", False,
            "launchd restarts are not automatic; restart it yourself",
            f"launchctl kickstart -k gui/{os.getuid()}/{MACOS_LABEL}",
            in_place=_can_exec_in_place(), steps="launchd")
    return RestartPlan("foreground", False, _NO_UNIT_REASON,
                       in_place=_can_exec_in_place())


_UNIT_SEQ = itertools.count(1)


def schedule_restart(plan: RestartPlan) -> tuple[bool, str]:
    """Schedule ONE detached ``systemctl --user restart aipager.service``
    ``RESTART_DELAY_SECONDS`` from now, in a transient unit outside this
    daemon's cgroup so it survives our exit. Only for an automatic
    systemd plan."""
    if plan is None or plan.mode != "systemd" or not plan.automatic:
        return False, "this daemon cannot restart itself automatically"
    systemd_run = install_source.resolve_tool("systemd-run")
    systemctl = install_source.resolve_tool("systemctl")
    if systemd_run is None or systemctl is None:
        return False, "systemd-run or systemctl not found"
    unit = (f"aipager-update-restart-{int(time.time())}-{os.getpid()}-"
            f"{next(_UNIT_SEQ)}")
    # AccuracySec: a transient timer defaults to 1min, so "--on-active=5s"
    # may fire anywhere in the next minute (44 s late, live, roadmap 8.45).
    argv = [systemd_run, "--user", f"--on-active={RESTART_DELAY_SECONDS}s",
            "--timer-property=AccuracySec=1s",
            f"--unit={unit}", "--collect", "--quiet",
            systemctl, "--user", "restart", UNIT_NAME]
    res = run_command(argv, timeout=SCHEDULE_TIMEOUT_SECONDS, env=_scrub_env())
    if res.ok:
        log.info("update.restart.scheduled%s unit=%s delay=%ss", _job_tag(), unit,
                 RESTART_DELAY_SECONDS)
        return True, unit
    detail = res.error or res.output_tail or f"exit {res.returncode}"
    log.info("update.restart.failed%s detail=%s", _job_tag(), detail)
    return False, detail


def cancel_scheduled_restart(unit: str | None, *, during_shutdown: bool = False) -> bool:
    """Best-effort stop of the transient timer :func:`schedule_restart`
    created, so a late-firing timer cannot restart the daemon in the middle
    of a later job (or bring back a daemon that is being stopped:
    ``during_shutdown``). Absolute ``systemctl``, bounded. Never raises."""
    if not unit or not unit.startswith("aipager-update-restart-"):
        return False
    systemctl = install_source.resolve_tool("systemctl")
    if systemctl is None:
        return False
    res = run_command([systemctl, "--user", "stop", f"{unit}.timer"],
                      timeout=SYSTEMCTL_TIMEOUT_SECONDS, env=_scrub_env(),
                      during_shutdown=during_shutdown)
    log.info("update.restart.timer_stopped%s unit=%s ok=%s", _job_tag(), unit, res.ok)
    return res.ok


def cli_restart_instruction() -> list[str]:
    """What the CLI tells the user to run after an upgrade on this machine.

    The CLI never restarts anything itself.
    """
    from aipager import service

    system = _system()
    if system == "Linux" and Path(service.LINUX_UNIT_PATH).exists():
        lines = []
        show = _systemctl_show("KillMode")
        if show is None or not _killmode_is_safe(show.get("KillMode")):
            lines.append("run `aipager service install` first - it sets "
                         "KillMode=process so the restart keeps your sessions")
        lines.append(f"then restart the daemon: systemctl --user restart {UNIT_NAME}"
                     if lines else
                     f"restart the daemon: systemctl --user restart {UNIT_NAME}")
        return lines
    if system == "Darwin" and Path(service.MACOS_PLIST_PATH).exists():
        return [f"restart the daemon: launchctl kickstart -k "
                f"gui/{os.getuid()}/{MACOS_LABEL}"]
    return ["restart your `aipager start` to run the new version"]


# ---------------------------------------------------------------------------
# The post-restart marker
# ---------------------------------------------------------------------------

def write_marker(data: dict) -> None:
    """Atomically write the marker (mode 0600). Raises OSError on failure."""
    path = Path(UPDATE_MARKER_PATH)
    check_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(data).encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


def clear_marker() -> None:
    check_write(UPDATE_MARKER_PATH)
    try:
        Path(UPDATE_MARKER_PATH).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("could not remove the update marker", exc_info=True)


def read_and_clear_marker() -> dict | None:
    """Claim the marker: read it and delete it (send-once)."""
    path = Path(UPDATE_MARKER_PATH)
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return None
    except OSError:
        log.warning("could not read the update marker", exc_info=True)
        return None
    clear_marker()
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# The owner's "update is only half done" notices
# ---------------------------------------------------------------------------

def read_hook_notices() -> list[dict]:
    """The notices remembered on disk (each a dict), oldest first; ``[]``
    when there are none or the file is unreadable. Never raises."""
    path = Path(HOOK_NOTICES_PATH)
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return []
    except OSError:
        log.warning("could not read the hook notices file", exc_info=True)
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


def write_hook_notices(entries: list[dict]) -> None:
    """Replace the remembered notices with the newest
    :data:`HOOK_NOTICES_MAX` of *entries* (atomically, mode 0600); an
    empty list removes the file. Raises OSError on failure."""
    path = Path(HOOK_NOTICES_PATH)
    check_write(path)
    entries = list(entries)[-HOOK_NOTICES_MAX:]
    if not entries:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(entries).encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


__all__ = [
    "CURRENT_JOB_ID", "CommandResult", "ClaudeUpdateResult", "RestartPlan",
    "NPM_NOT_WRITABLE_REASON", "UpdateLock", "begin_shutdown", "cancel_scheduled_restart",
    "claude_channel_info", "claude_update_blocker", "clear_marker", "cli_restart_instruction",
    "current_claude", "installed_version", "is_newer",
    "latest_aipager_version", "latest_claude_version", "parse_version",
    "probe_installed_version", "probe_restart_target", "read_and_clear_marker",
    "read_hook_notices", "write_hook_notices",
    "redact_output",
    "redacted_tail", "shutting_down",
    "restart_blockers", "restart_plan", "run_claude_update", "run_command",
    "running_command_count", "running_version", "schedule_restart",
    "terminate_running_commands", "write_marker",
]
