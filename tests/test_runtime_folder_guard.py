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




# ---- names relative to a folder descriptor, re-permits, writing opens ---------
# (review 3 of 8.173: the audit events carry only the relative name then.)

REAL = f"/run/user/{os.getuid()}"


@pytest.fixture
def real_folder_fd():
    """An open descriptor of the real runtime folder: only read through, never
    used to change anything (the guard refuses each try first)."""
    if not os.path.isdir(REAL):
        pytest.skip(f"no {REAL} on this machine")
    fd = os.open(REAL, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    yield fd
    os.close(fd)


NAME = "aipager-guard-probe-not-there"


@pytest.mark.parametrize("what", ["unlink", "rename", "mkdir", "rmdir", "chmod", "chown",
                                  "symlink", "link", "os.open", "open"])
def test_a_name_relative_to_the_real_folder_is_refused(what, real_folder_fd,
                                                      real_home_refusals_expected):
    fd = real_folder_fd
    def act():
        if what == "unlink":
            os.unlink(NAME, dir_fd=fd)
        elif what == "rename":
            os.rename(NAME, NAME + ".x", src_dir_fd=fd, dst_dir_fd=fd)
        elif what == "mkdir":
            os.mkdir(NAME + "/x", dir_fd=fd)      # its parent does not exist either
        elif what == "rmdir":
            os.rmdir(NAME, dir_fd=fd)
        elif what == "chmod":
            os.chmod(NAME, 0o600, dir_fd=fd)
        elif what == "chown":
            os.chown(NAME, -1, -1, dir_fd=fd)
        elif what == "symlink":
            os.symlink("/nowhere", NAME + "/x", dir_fd=fd)
        elif what == "link":
            os.link("/nowhere", NAME + "/x", dst_dir_fd=fd)
        elif what == "os.open":
            os.open(NAME + "/x", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd)
        else:
            open(f"/proc/self/fd/{fd}/{NAME}/x", "w")
    with pytest.raises(_test_guard.RuntimeFolderError):
        act()


@pytest.mark.parametrize("how", ["chmod", "chown"])
def test_the_real_folder_itself_is_never_re_permitted(how, real_folder_fd,
                                                     real_home_refusals_expected):
    """By its name, and through its descriptor (``fchmod``): the mode stays."""
    before = os.stat(REAL).st_mode
    with pytest.raises(_test_guard.RuntimeFolderError):
        if how == "chmod":
            os.chmod(REAL, before & 0o7777)
        else:
            os.chown(REAL, -1, -1)
    with pytest.raises(_test_guard.RuntimeFolderError):
        if how == "chmod":
            os.chmod(real_folder_fd, before & 0o7777)
        else:
            os.chown(real_folder_fd, -1, -1)
    assert os.stat(REAL).st_mode == before


@pytest.mark.parametrize("how", ["open", "os.open"])
def test_a_writing_open_by_its_full_name_is_refused(how, real_home_refusals_expected):
    with pytest.raises(_test_guard.RuntimeFolderError):
        if how == "open":
            open(PROBE, "a")
        else:
            os.open(PROBE, os.O_WRONLY | os.O_CREAT, 0o600)


def test_reading_and_tmp_folders_stay_free(tmp_path, real_folder_fd):
    """Only writes are refused; a folder descriptor elsewhere works as before,
    and shutil still takes its descriptor-based way."""
    import shutil
    assert os.listdir(REAL) is not None
    d = tmp_path / "d"
    d.mkdir()
    fd = os.open(d, os.O_RDONLY)
    try:
        f = os.open("x", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd)
        os.close(f)
        os.chmod("x", 0o644, dir_fd=fd)
        os.rename("x", "y", src_dir_fd=fd, dst_dir_fd=fd)
        os.unlink("y", dir_fd=fd)
    finally:
        os.close(fd)
    assert shutil.rmtree.avoids_symlink_attacks
    shutil.rmtree(d)
    # Code that asks whether os.open takes a dir_fd still hears yes.
    assert os.open in os.supports_dir_fd
