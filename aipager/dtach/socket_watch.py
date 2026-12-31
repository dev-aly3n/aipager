"""Whether the daemon's control socket is still its own (roadmap 8.173).

The socket file can go while the daemon runs: a clean-up of the runtime
folder (systemd-tmpfiles, a tool), a test that unlinked the real path. Bound
again by nobody, every hook datagram is lost from then on: no answer reaches
the chat and every message says "Not taken by Claude Code". The receiver
notes the file it bound (device and inode), looks every
:data:`WATCH_SECONDS`, and binds again when the file is gone or another one.

The times it was gone are kept here (:func:`lost_between`), so the
"not taken" check never blames a message whose hook had nowhere to go.
"""

from __future__ import annotations

import os
import socket
import stat
import time

#: How often the receiver looks at its socket file.
WATCH_SECONDS = 2.0
#: The longest pause between two tries to bind it again.
RETRY_MAX_SECONDS = 60.0
#: How many gaps are kept (oldest dropped).
_GAPS_KEPT = 32

#: ``[start, end]`` (monotonic) of every time the socket was gone; ``end``
#: None while it still is.
_gaps: list[list] = []


class SocketTakenError(RuntimeError):
    """Another process answers on the control socket's path: this daemon
    must not take it. (English: the log and the command line.)"""

    def __init__(self, path: str):
        super().__init__(f"another process answers on the control socket {path}: "
                         "is a second aipager daemon running? Stop it first")
        self.path = path


def ident(path: str) -> tuple[int, int] | None:
    """``(device, inode)`` of the socket at *path*, or None when no socket
    is there (gone, another kind of file, unreadable)."""
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISSOCK(st.st_mode):
        return None
    return st.st_dev, st.st_ino


def answers(path: str) -> bool:
    """Somebody answers on the datagram socket at *path* (a probe is
    accepted). Refused or gone: nobody. Any other error (no right to it):
    counted as somebody, so it is never taken. Under pytest the real
    runtime folder is refused before the send (``_test_guard``)."""
    from aipager._test_guard import check_send
    check_send(path)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        s.settimeout(0.5)
        s.sendto(b'{"event":"_socket_probe"}', path)
    except (ConnectionRefusedError, FileNotFoundError):
        return False
    except OSError:
        return True
    finally:
        s.close()
    return True


def note_lost(since: float) -> None:
    """The socket is gone; it was last seen whole at *since* (monotonic)."""
    if _gaps and _gaps[-1][1] is None:
        return
    _gaps.append([since, None])
    del _gaps[:-_GAPS_KEPT]


def note_back(at: float | None = None) -> None:
    """The socket is bound again."""
    if _gaps and _gaps[-1][1] is None:
        _gaps[-1][1] = time.monotonic() if at is None else at


def lost_now() -> bool:
    """The socket is gone and not bound again yet."""
    return bool(_gaps) and _gaps[-1][1] is None


def lost_between(start: float, end: float | None = None) -> bool:
    """The socket was gone at some moment from *start* to *end* (monotonic;
    now by default)."""
    end = time.monotonic() if end is None else end
    return any(g_start <= end and (g_end is None or g_end >= start)
               for g_start, g_end in _gaps)


def reset() -> None:
    """Forget every gap (tests)."""
    _gaps.clear()
