"""Refuse writes under the operator's real home while pytest runs.

Roadmap 8.97: a probe placed outside ``tests/`` (so none of
``tests/conftest.py``'s redirects applied) ran the real ``aipager setup``
and overwrote the operator's ``~/.config/aipager/aipager.yaml`` and
``~/.claude/settings.json``. The conftest redirects are a list of known
constants and only apply inside ``tests/``; this check sits in the
writers themselves, so it holds wherever the code runs under pytest.

Every function that writes (or deletes) a file under the operator's home
calls :func:`check_write` with the target first. Under pytest (``pytest``
imported, or ``PYTEST_CURRENT_TEST`` set, which a test's subprocesses
inherit) a target whose resolved path is inside the REAL home of the OS
user raises :class:`RealHomeWriteError` (a ``RuntimeError``), unless it
is inside an allowed test root (pytest's base temp dir, the system temp
dir, or one registered with :func:`allow_root`). The real home comes
from the password database, not ``$HOME`` or ``Path.home()``, which
tests redirect. Each refusal is also recorded in :data:`refusals`, so
the conftest can fail a test whose refusal a broad ``except`` swallowed.
A refusal inside a subprocess of a test is refused all the same, but it
is recorded in that process only, never in the test's.
Outside pytest the check is one dict lookup and one environment lookup.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading

# HOME as it was when this module was first imported: the fallback when
# the password database has no entry for this uid (some containers).
_HOME_AT_IMPORT = os.environ.get("HOME", "")

_allowed_roots: list[str] = []

# Every refusal, in order. A writer inside a broad ``except`` (the daemon
# logs and carries on after a failed save) would hide one, so the
# conftest fails any test that leaves a refusal here it did not expect.
refusals: list[str] = []

# What aipager and Claude Code keep under the home: an allowed root that
# holds one of these (``TMPDIR=~/.config``, say) does not count.
_PROTECTED = (
    ".config/aipager", ".config/systemd", ".claude", ".claude.json",
    ".local/share/aipager", ".local/state/aipager",
    "Library/LaunchAgents", "Library/Logs",
)


class RealHomeWriteError(RuntimeError):
    """A write under the operator's real home was refused under pytest."""


def _pytest_imported() -> bool:
    return "pytest" in sys.modules


def under_pytest() -> bool:
    return _pytest_imported() or "PYTEST_CURRENT_TEST" in os.environ


def _real_home() -> str:
    """The OS user's home from the password database (``$HOME`` only
    when there is no entry). Tests replace this to point the guard at a
    fake home; nothing may aim it at the real one."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return _HOME_AT_IMPORT


def allow_root(path) -> None:
    """Allow writes inside *path* even when it lies under the real home
    (a pytest ``--basetemp`` there, say). Registered by the conftest."""
    resolved = os.path.realpath(os.fspath(path))
    if resolved not in _allowed_roots:
        _allowed_roots.append(resolved)


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class LiveSocketSendError(RuntimeError):
    """A datagram to the live daemon's control socket was refused under
    pytest."""


def _live_control_sockets() -> set[str]:
    """Where the operator's own daemon listens (``instance``'s defaults,
    from the uid rather than ``$XDG_RUNTIME_DIR``, which tests redirect).
    A daemon on ``AIPAGER_SOCKET_PATH`` or in an ``AIPAGER_INSTANCE_DIR``
    is not covered here; the conftest redirect of every sender is."""
    return {"/tmp/aipager.sock", f"/run/user/{os.getuid()}/aipager.sock"}


def check_send(path) -> None:
    """Raise :class:`LiveSocketSendError` when running under pytest and
    *path* is the live daemon's control socket (roadmap 8.112: a test's
    made-up crash must never reach the operator's report store). A no-op
    outside pytest."""
    if not under_pytest():
        return
    target = os.path.realpath(os.fspath(path))
    if target not in {os.path.realpath(p) for p in _live_control_sockets()}:
        return
    message = (f"refusing to send to the live daemon socket {target} while pytest "
               "is running (roadmap 8.112): point the sender at a tmp path")
    refusals.append(
        f"{message} [test: {os.environ.get('PYTEST_CURRENT_TEST', '?')}; "
        f"thread: {threading.current_thread().name}]")
    raise LiveSocketSendError(message)


class LiveNetworkError(RuntimeError):
    """A real network request was refused under pytest."""


def check_network(what: str) -> None:
    """Raise :class:`LiveNetworkError` when running under pytest: a
    problem report (roadmap 8.112) sent by a test would reach the
    maintainer's Sentry and spend the month's quota, and the key file
    fetch would make the suite depend on GitHub. The sender takes an
    ``httpx`` transport; a test injects one (``httpx.MockTransport``)
    and only an un-injected client reaches this. A no-op outside
    pytest."""
    if not under_pytest():
        return
    message = (f"refusing real network access ({what}) while pytest is running "
               "(roadmap 8.112): inject an httpx transport")
    refusals.append(
        f"{message} [test: {os.environ.get('PYTEST_CURRENT_TEST', '?')}; "
        f"thread: {threading.current_thread().name}]")
    raise LiveNetworkError(message)


def check_write(path) -> None:
    """Raise :class:`RealHomeWriteError` (a :class:`RuntimeError`) when
    running under pytest and *path* resolves inside the operator's real
    home outside every allowed test root. A no-op outside pytest."""
    if not under_pytest():
        return
    home = _real_home()
    if not home:
        return
    home = os.path.realpath(home)
    if home == os.sep:
        return
    target = os.path.realpath(os.fspath(path))
    if not _inside(target, home):
        return
    for root in (tempfile.gettempdir(), *_allowed_roots):
        root = os.path.realpath(root)
        # A root that holds a folder the operator's config lives in (the
        # home itself with TMPDIR=$HOME, or TMPDIR=~/.config) does not
        # count.
        if any(_inside(os.path.join(home, p), root) for p in _PROTECTED):
            continue
        if _inside(target, root):
            return
    message = (
        f"refusing to write {target} under the real home {home} while "
        "pytest is running (roadmap 8.97): point this writer at a tmp "
        "path (tests/conftest.py redirects the known ones)"
    )
    # Who refused, so a refusal from a thread that outlived its test can
    # be traced to the code that made it.
    refusals.append(
        f"{message} [test: {os.environ.get('PYTEST_CURRENT_TEST', '?')}; "
        f"thread: {threading.current_thread().name}]")
    raise RealHomeWriteError(message)


class RuntimeFolderError(RuntimeError):
    """A bind, unlink, rename or send on the real runtime folder (where the
    operator's own daemon keeps its control socket) was refused under
    pytest."""


#: The audit events refused on the real runtime folder, with where their
#: paths are and the folder (``dir_fd``) each is relative to: what removes,
#: replaces, makes, links, re-permits or takes a file there, or reaches a
#: socket there. ``open`` (for writing only) is judged apart.
_PATH_ARGS = {
    "os.remove": ((0, 1),), "os.rmdir": ((0, 1),), "shutil.rmtree": ((0, 1),),
    "os.mkdir": ((0, 2),), "os.chmod": ((0, 2),), "os.chown": ((0, 3),),
    "os.rename": ((0, 2), (1, 3)), "os.link": ((1, 3),), "os.symlink": ((1, 2),),
    "os.truncate": ((0, None),),
}
_SOCKET_EVENTS = frozenset({"socket.bind", "socket.connect", "socket.sendto",
                            "socket.sendmsg"})
_RUNTIME_EVENTS = frozenset({*_PATH_ARGS, *_SOCKET_EVENTS, "open"})
#: Flags of an open that can change or make a file.
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
#: Linux's O_TMPFILE holds O_DIRECTORY's bit: only all of it means one.
_TMPFILE = getattr(os, "O_TMPFILE", 0)
_runtime_guard_on = False


def _real_runtime_places() -> tuple[str, ...]:
    """The operator's own runtime folder (from the uid, never from
    ``$XDG_RUNTIME_DIR``, which tests and pt.sh redirect) and the fallback
    socket: whatever a test patched, nothing below them is touched."""
    places = [f"/run/user/{os.getuid()}", "/tmp/aipager.sock"]
    return tuple(os.path.realpath(p) if os.path.exists(p) else p for p in places)


def _fd_path(fd: int) -> str | None:
    """The path an open file descriptor names (Linux ``/proc/self/fd``,
    macOS ``F_GETPATH``), or None when it cannot be told."""
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        pass
    try:
        import fcntl
        if hasattr(fcntl, "F_GETPATH"):
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024)
            return os.fsdecode(raw.split(b"\0", 1)[0]) or None
    except (OSError, ValueError, ImportError):
        pass
    return None


def _path_of(value, dir_fd=None) -> str | None:
    """The real path *value* names: a name (relative to *dir_fd* when one
    is given, else to the current folder) or an open file descriptor."""
    if isinstance(value, int) and not isinstance(value, bool):
        folder = _fd_path(value)
        return os.path.realpath(folder) if folder else None
    if isinstance(value, (str, bytes)) or hasattr(value, "__fspath__"):
        try:
            raw = os.fsdecode(os.fspath(value))
        except (TypeError, ValueError):
            return None
        if not raw or raw.startswith("\x00"):
            return None                    # an abstract socket name
        if not os.path.isabs(raw) and isinstance(dir_fd, int) and dir_fd >= 0:
            folder = _fd_path(dir_fd)
            if folder is None:
                return None
            raw = os.path.join(folder, raw)
        return os.path.realpath(os.path.abspath(raw))
    return None


def _writing(flags) -> bool:
    """An open with *flags* can change or make a file (``open``'s event
    carries the flags of any mode)."""
    return isinstance(flags, int) and bool(
        flags & _WRITE_FLAGS or (_TMPFILE and flags & _TMPFILE == _TMPFILE))


def _refuse_if_runtime(event: str, path: str | None) -> None:
    if path is None:
        return
    for place in _RUNTIME_PLACES:
        if _inside(path, place):
            message = (f"refusing {event} on {path} in the real runtime folder while "
                       "pytest is running (roadmap 8.173): point the test at a tmp path")
            refusals.append(
                f"{message} [test: {os.environ.get('PYTEST_CURRENT_TEST', '?')}; "
                f"thread: {threading.current_thread().name}]")
            raise RuntimeFolderError(message)


def _runtime_audit(event: str, args) -> None:
    """``sys.addaudithook`` hook: below every patch and every copy of the
    code (roadmap 8.173: a mutant in a test removed the live daemon's
    socket). Refuses the event when a path it names is in a real runtime
    place, a name relative to a folder descriptor (``dir_fd``) or an open
    descriptor (``fchmod``) included."""
    if event not in _RUNTIME_EVENTS:
        return
    if event in _SOCKET_EVENTS:
        _refuse_if_runtime(event, _path_of(args[1]) if len(args) > 1 else None)
        return
    if event == "open":
        # ``os.open``'s event does not carry its dir_fd: that one is judged
        # by the wrapper below (``_guarded_os_open``).
        if len(args) >= 3 and _writing(args[2]):
            _refuse_if_runtime(event, _path_of(args[0]))
        return
    for at, fd_at in _PATH_ARGS[event]:
        if at < len(args):
            dir_fd = args[fd_at] if fd_at is not None and fd_at < len(args) else None
            _refuse_if_runtime(event, _path_of(args[at], dir_fd))


_real_os_open = os.open


def _guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):
    """``os.open`` with its ``dir_fd`` judged (its audit event leaves it
    out): a writing open of a name in the real runtime folder is refused."""
    if dir_fd is not None and _writing(flags):
        _refuse_if_runtime("open", _path_of(path, dir_fd))
    if dir_fd is None:
        return _real_os_open(path, flags, mode)
    return _real_os_open(path, flags, mode, dir_fd=dir_fd)


def install_runtime_guard() -> bool:
    """Refuse every bind, unlink, rename or send on the real runtime folder
    for the rest of the process (an audit hook cannot be taken away).
    Only under pytest; True when it is on."""
    global _runtime_guard_on
    if not under_pytest():
        return False
    if not _runtime_guard_on:
        sys.addaudithook(_runtime_audit)
        for kind in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks"):
            group = getattr(os, kind, None)
            if isinstance(group, set) and _real_os_open in group:
                group.add(_guarded_os_open)     # shutil asks ``os.open in ...``
        os.open = _guarded_os_open
        _runtime_guard_on = True
    return True


_RUNTIME_PLACES = _real_runtime_places()
install_runtime_guard()
