"""Files and folders that are this user's own, in a folder everyone can write.

aipager's control files lie in ``/tmp`` (or beside its socket) under names
another OS user of the machine can know. In a sticky folder that user cannot
change or replace ours, but can be first: a folder made under such a name, a
file with rules of their own, a link that a write would follow. So:

- what is read must be a regular file of this user that no one else can
  write, opened without following a link or waiting on a pipe (:func:`read`);
- what is written goes to a new name nobody can have made before, and is
  then put in place (:func:`write`). In place of another user's file that
  fails, and the caller treats the content as not there. A file with a
  second name (a hard link) is not trusted either;
- a folder of ours is a real one of this user with no access for others
  (:func:`folder`); an older one of ours with wider modes is narrowed.

In the hook's import closure: the standard library only. On a machine with
one user this costs a stat or two per file.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import stat
import time
from pathlib import Path

log = logging.getLogger(__name__)

#: Every name aipager makes in the shared temp folder: what uninstall
#: removes and the daemon's start looks after (:func:`adopt`). The safety
#: floor names the same ones (``instance.protected_globs``).
FAMILY = ("claude-policy-*", "claude-notes-*", "claude-status-*", "claude-reply-*",
          "claude-dtach-*", "claude-bgjob-*", "claude-exit-*")

#: What lies beside the control socket: moved events, the typing gates, the
#: model switch notes and the flood signals. (The reply sockets have names
#: nobody can know; the socket itself is open to all on purpose.)
BESIDE_SOCKET = ("aipager-spill-*", "aipager-gate-*", "aipager-modelswitch-*",
                 "aipager-flood-*")

#: The files and folders beside a session's rules, ``claude-policy-<s><suffix>``.
#: With the notes folder and the floor file they decide what a turn may do:
#: with one of them in another user's hands no message goes out
#: (``policy_snapshot.foreign_file``).
RULES_SUFFIXES = (
    ".json",        # the turn's rules
    ".own",         # the rights for a turn the session starts itself
    ".lock",        # the lock around both
    ".verify",      # set: the turn's sender is to be checked
    ".notice",      # set: the turn is a notice's
    ".turns",       # who ran the last turns
    ".pins",        # the rights of running agents and tasks
    ".triggers",    # the rights of scheduled prompts
)

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_WARNED: set[str] = set()


# Seams: a test plays another user's file with them, never patching ``os``.
_lstat = os.lstat
_fstat = os.fstat


def _uid() -> int:
    """This process's user (a seam too)."""
    return os.getuid()


class NotOurs(OSError):
    """What lies at a name of ours is another user's, a link, or open to
    writes by others."""


def _ours(st: os.stat_result, uid: int | None) -> bool:
    # Not with a second name (a hard link): that is another file of ours that
    # somebody gave this name, one session's rights for another's. (None at
    # all: replaced by its writer since it was opened, which is fine.)
    return (st.st_uid == (_uid() if uid is None else uid) and not st.st_mode & 0o022
            and st.st_nlink <= 1)


def open_own(path, flags: int, *, uid: int | None = None) -> int:
    """Our own regular file *path*, opened (with ``O_CREAT`` made, 0600)
    without following a link or waiting on a pipe. Raises
    :class:`FileNotFoundError` when there is none, :class:`NotOurs` when it
    is not ours, any other ``OSError`` as it is."""
    try:
        fd = os.open(path, flags | _NOFOLLOW | _NONBLOCK, 0o600)
    except FileNotFoundError:
        raise
    except OSError as e:
        if foreign(path):
            raise NotOurs(f"not this user's own: {path}") from e
        raise
    try:
        st = _fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _ours(st, uid):
            raise NotOurs(f"not this user's own: {path}")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read(path, limit: int = -1, *, uid: int | None = None) -> bytes:
    """The content of our own regular file *path* (:func:`open_own`), at
    most *limit* + 1 bytes when a limit is given (more than *limit*: too
    big, the caller's to refuse)."""
    with os.fdopen(open_own(path, os.O_RDONLY, uid=uid), "rb") as fh:
        return fh.read(limit + 1 if limit >= 0 else -1)


def write(path, data: str | bytes) -> None:
    """Put *data* at *path* (0600) in one step, never through a link and
    never into a file somebody made before. Raises ``OSError``; leaves no
    temporary file behind."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.urandom(8).hex()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode("utf-8") if isinstance(data, str) else data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def touch(path) -> None:
    """An empty file of ours at *path*, or the one that is there, emptied
    (:func:`open_own`)."""
    fd = open_own(path, os.O_WRONLY | os.O_CREAT)
    try:
        os.ftruncate(fd, 0)
    finally:
        os.close(fd)


def drop_leftovers(path, older: float = 60.0) -> None:
    """What a killed :func:`write` of *path* left beside it: a plain file of
    ours under exactly such a name, last written more than *older* seconds
    ago, so never one another process is writing now. Best effort."""
    path = Path(path)
    try:
        names = os.listdir(path.parent)
    except OSError:
        return
    for name in names:
        if name.startswith(path.name) and _TEMPORARY.fullmatch(name, len(path.name)):
            try:
                st = _lstat(path.with_name(name))
                if (stat.S_ISREG(st.st_mode) and st.st_uid == _uid()
                        and time.time() - st.st_mtime > older):
                    os.unlink(path.with_name(name))
            except OSError:
                continue


def folder(path, *, create: bool = False) -> str:
    """``"ours"``, ``"missing"`` or ``"foreign"`` for the folder *path*.
    *create*: made (0700) when missing. One of ours with access for others
    is narrowed first: a folder an older aipager made."""
    if create:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        except FileNotFoundError:           # an instance folder's own parent
            os.makedirs(path, 0o700, exist_ok=True)
    try:
        st = _lstat(path)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == _uid():
            if st.st_mode & 0o077:
                os.chmod(path, 0o700)
            return "ours"
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        pass
    return "foreign"


def foreign(path) -> bool:
    """Something aipager can neither trust nor simply replace lies at
    *path*: another user's (their aipager keeps its sessions' sockets under
    names like ours), a link, or a file with a second name (a hard link).
    Which of the two names is the right one cannot be told: ours that
    somebody named again, or another session's put under this name. So it
    is said, and neither removed nor written anew with what it holds."""
    try:
        st = _lstat(path)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return (st.st_uid != _uid() or stat.S_ISLNK(st.st_mode)
            or (stat.S_ISREG(st.st_mode) and st.st_nlink > 1))


def linked(path) -> bool:
    """What is in the way at *path* (:func:`foreign`) is this user's own: a
    link, or a file with a second name."""
    try:
        return _lstat(path).st_uid == _uid()
    except (OSError, ValueError):
        return False


#: A write's temporary name (:func:`write`), and how old one must be to be
#: a killed process' leftover.
_TEMPORARY = re.compile(r"\.[0-9a-f]{16}\.tmp\Z")
LEFTOVER_SECONDS = 3600.0


def adopt(base, patterns=FAMILY) -> int:
    """The daemon's start: what an older aipager left under *patterns* in
    the folder *base*, and in the folders there, with the login's modes
    (0664 with a umask of 002) becomes private, so that it is not refused
    (:func:`read`); a killed write's leftover goes. Only what is ours: a
    plain file with one name, a real folder. How many were narrowed."""
    done = 0
    for path in _matching(base, patterns):
        if folder(path) == "ours":
            done += sum(_narrow(p) for p in _matching(path, ("*",)))
        else:
            done += _narrow(path)
    return done


def remove_family(base, patterns=FAMILY) -> None:
    """Uninstall: everything of ours under *patterns* in *base*, files,
    sockets and the folders with the files in them. Best effort."""
    for path in _matching(base, patterns):
        try:
            st = _lstat(path)
            if st.st_uid != _uid():
                continue
            if stat.S_ISDIR(st.st_mode):
                for inner in _matching(path, ("*",)):
                    os.unlink(inner)
                os.rmdir(path)
            else:
                os.unlink(path)
        except OSError:
            continue


def _matching(base, patterns) -> list[Path]:
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    return [Path(base) / n for n in names if any(fnmatch.fnmatchcase(n, p) for p in patterns)]


def _narrow(path) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    except OSError:
        return False            # a socket, a link, another user's
    try:
        st = _fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != _uid() or st.st_nlink > 1:
            return False
        if _TEMPORARY.search(str(path)) and time.time() - st.st_mtime > LEFTOVER_SECONDS:
            os.unlink(path)
            return False
        if not st.st_mode & 0o077:
            return False
        os.fchmod(fd, 0o600)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def warn_foreign(path) -> None:
    """Say in the log, once per process and place, that *path* is not ours
    (:func:`foreign`)."""
    if str(path) in _WARNED:
        return
    _WARNED.add(str(path))
    log.warning("%s is not this user's own (another user of this machine made it, it is a link, "
                "or it has a second name, a hard link): aipager does not trust it. Remove it: its "
                "owner or root can",
                path)
