"""Under pytest nothing binds, removes, renames or sends on the operator's
real runtime folder (/run/user/<uid>, where the live daemon's socket is),
whatever a test patched and whatever copy of the code it runs (roadmap
8.173: on 2026-12-31 a mutant's stop() in a test removed the live socket).
An audit hook, below every patch. The probe paths do not exist, so a
broken guard harms nothing."""

from __future__ import annotations

import os
import socket

import pytest

from aipager import _test_guard
from aipager.dtach import hook_receiver as hr
from aipager.dtach import socket_watch
from aipager.state import SessionRegistry


PROBE = f"/run/user/{os.getuid()}/aipager-guard-probe-not-there/aipager.sock"


@pytest.mark.parametrize("what", ["unlink", "rename", "rmdir", "bind", "sendto", "connect"])
def test_nothing_touches_the_real_runtime_folder(what, real_home_refusals_expected):
    """Below every patch (an audit hook): a path that does not exist, so a
    broken guard harms nothing."""
    def act():
        if what == "unlink":
            os.unlink(PROBE)
        elif what == "rename":
            os.rename(PROBE, PROBE + ".x")
        elif what == "rmdir":
            os.rmdir(os.path.dirname(PROBE))
        else:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                if what == "bind":
                    s.bind(PROBE)
                elif what == "sendto":
                    s.sendto(b"x", PROBE)
                else:
                    s.connect(PROBE)
            finally:
                s.close()
    with pytest.raises(_test_guard.RuntimeFolderError):
        act()


def test_the_mutant_that_removed_the_live_socket_is_stopped(monkeypatch, run_async,
                                                           real_home_refusals_expected):
    """2026-12-31: a broken copy's stop() unlinked SOCKET_PATH whoever held
    it, in a test where it was the real path. Its ownership check broken
    here too: the unlink is still refused."""
    monkeypatch.setattr(hr, "SOCKET_PATH", PROBE)
    recv = hr.HookReceiver(SessionRegistry(), None)
    recv._ident = (1, 2)
    monkeypatch.setattr(socket_watch, "ident", lambda path: (1, 2))
    with pytest.raises(_test_guard.RuntimeFolderError):
        recv.stop()
    with pytest.raises(_test_guard.RuntimeFolderError):
        run_async(recv.start())
    assert any("roadmap 8.173" in r for r in _test_guard.refusals)


def test_a_tmp_path_is_free(tmp_path):
    p = tmp_path / "x"
    p.write_text("")
    os.unlink(p)


