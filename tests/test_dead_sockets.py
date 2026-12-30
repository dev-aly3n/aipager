"""A dtach socket file whose process is gone is no running session.

The folder of the sockets can outlive a restart of the machine (/tmp in a
container), and a dtach that is killed leaves its file behind. Such a session
stood as idle for days: messages went nowhere, and ``aipager resume`` said
"already running". The other way round is worse: a session that runs must
never be taken for dead, and its socket never removed."""

from __future__ import annotations

import errno
import logging
import os
import socket

import pytest

from aipager.cli import resume
from aipager.dtach import inject


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(inject.instance, "runtime_tmp_dir", lambda: tmp_path)
    monkeypatch.setattr(inject, "SOCK_PREFIX", f"{tmp_path}/claude-dtach-")
    monkeypatch.setattr(inject, "_ANSWERED", {})
    monkeypatch.setattr(inject, "_DEAD_TOLD", set())
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [])
    return tmp_path


def _path(folder, name):
    return folder / f"claude-dtach-{name}.sock"


@pytest.fixture
def running(folder):
    """A socket somebody listens on."""
    opened = []

    def make(name):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(_path(folder, name)))
        s.listen(8)
        opened.append(s)
        return s
    yield make
    for s in opened:
        s.close()


def _dead(folder, name):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.bind(str(_path(folder, name)))
        s.listen(1)
    assert _path(folder, name).is_socket()
    return _path(folder, name)


def test_only_a_socket_that_answers_is_a_session(folder, running, run_async):
    running("web")
    _dead(folder, "old")
    (folder / "claude-dtach-file.sock").write_text("x")
    assert set(inject._scan_session_sockets()) == {"claude-web"}
    assert run_async(inject.list_sessions()) == ["claude-web"]
    assert run_async(inject.is_alive("claude-web")) is True
    assert run_async(inject.is_alive("claude-old")) is False
    assert run_async(inject.is_alive("claude-none")) is False
    assert _path(folder, "old").exists()  # looking removes nothing


@pytest.mark.parametrize("error", [errno.EAGAIN, errno.EACCES, errno.EPERM, errno.EMFILE,
                                   errno.EINTR, errno.EPROTOTYPE, errno.ENOBUFS])
def test_any_other_answer_leaves_the_session_alive(folder, running, monkeypatch, run_async, error):
    running("web")

    def says(sock):
        raise OSError(error, "x")
    monkeypatch.setattr(inject, "_connect", says)
    assert run_async(inject.is_alive("claude-web")) is True
    assert set(inject._scan_session_sockets()) == {"claude-web"}
    assert run_async(inject._clear_dead_socket(str(_path(folder, "web")))) is False
    assert _path(folder, "web").exists()


def test_a_process_that_does_not_get_to_its_callers_is_alive(folder, run_async):
    """A dtach that hangs: its queue is full, nobody takes anybody out."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.bind(str(_path(folder, "web")))
        s.listen(0)
        waiting = []
        try:
            for _ in range(4):
                c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                c.setblocking(False)
                waiting.append(c)
                try:
                    c.connect(str(_path(folder, "web")))
                except BlockingIOError:
                    break
            else:
                pytest.skip("the queue of this system does not fill up")
            assert run_async(inject.is_alive("claude-web")) is True
        finally:
            for c in waiting:
                c.close()


def test_the_scan_knocks_seldom_on_one_that_answered(folder, running, monkeypatch):
    server, knocks = running("web"), []
    real, now = inject._connect, [1000.0]
    monkeypatch.setattr(inject, "_connect", lambda sock: (knocks.append(sock), real(sock)))
    monkeypatch.setattr(inject, "_now_mono", lambda: now[0])
    for _ in range(5):
        assert set(inject._scan_session_sockets()) == {"claude-web"}
        now[0] += 2.0
    assert len(knocks) == 1
    server.close()  # killed: the file stays
    now[0] = 1000.0 + inject.ANSWER_SECONDS
    assert set(inject._scan_session_sockets()) == set()


def test_a_new_file_under_the_name_is_asked_at_once(folder, running, monkeypatch):
    server = running("web")
    assert set(inject._scan_session_sockets()) == {"claude-web"}
    server.close()
    _path(folder, "web").unlink()
    os.utime(_dead(folder, "web"), ns=(1, 1))  # another file, whatever number it got
    assert set(inject._scan_session_sockets()) == set()


def test_a_message_asks_every_time(folder, running, run_async):
    server = running("web")
    assert set(inject._scan_session_sockets()) == {"claude-web"}
    server.close()
    assert run_async(inject.is_alive("claude-web")) is False


def test_the_log_names_a_dead_one_once(folder, caplog):
    _dead(folder, "old")
    with caplog.at_level(logging.INFO, logger=inject.log.name):
        for _ in range(3):
            set(inject._scan_session_sockets())
    assert [r.getMessage() for r in caplog.records if "nobody answers" in r.getMessage()] == [
        f"{_path(folder, 'old')}: nobody answers on it, its session is not running"]


# -- clearing the way ----------------------------------------------------------------

def test_a_dead_one_is_removed(folder, run_async):
    sock = _dead(folder, "old")
    assert run_async(inject._clear_dead_socket(str(sock))) is True
    assert not sock.exists()


def test_never_one_that_answers(folder, running, run_async):
    running("web")
    assert run_async(inject._clear_dead_socket(str(_path(folder, "web")))) is False
    assert _path(folder, "web").exists()


def test_never_one_a_process_holds(folder, monkeypatch, run_async):
    """macOS refuses for a full queue too; a dtach just starting is not
    listening yet."""
    sock = _dead(folder, "web")
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda s: [4242])
    assert run_async(inject._clear_dead_socket(str(sock))) is False
    assert sock.exists()


def test_without_proc_fuser_is_asked(folder, monkeypatch, run_async):
    sock = _dead(folder, "web")
    monkeypatch.setattr(inject, "_has_proc", lambda: False)

    async def held(s):
        return [4242]
    monkeypatch.setattr(inject, "_fuser_socket_pids", held)
    assert run_async(inject._clear_dead_socket(str(sock))) is False
    assert sock.exists()


def test_a_start_under_the_name_clears_it_and_goes_on(folder, monkeypatch, run_async, tmp_path):
    sock = _dead(folder, "web")
    seen = []
    monkeypatch.setattr(inject, "_forget_box", lambda name: seen.append((name, sock.exists())))
    ok, err = run_async(inject.launch_session("web", mode="ask", cwd=str(tmp_path / "gone")))
    assert (ok, err) == (False, "original project dir is gone")  # past "already exists"
    assert seen == [("claude-web", False)]


def test_a_start_beside_a_running_one_is_refused(folder, running, run_async):
    running("web")
    ok, err = run_async(inject.launch_session("web", mode="ask"))
    assert ok is False and "already exists" in str(err)
    assert _path(folder, "web").exists()


def test_ending_a_dead_one_is_done_at_once(folder, monkeypatch, run_async):
    sock = _dead(folder, "web")
    monkeypatch.setattr(inject, "_signal_pid", lambda *a: pytest.fail("signalled a process"))
    assert run_async(inject.kill_session("claude-web")) is True
    assert not sock.exists()


# -- aipager resume --------------------------------------------------------------------

@pytest.mark.parametrize("ended", [True, False], ids=["in-the-history", "saved-as-running"])
def test_resume_does_not_call_a_dead_one_running(folder, running, monkeypatch, ended):
    said = []
    import aipager.errors
    monkeypatch.setattr(aipager.errors, "friendly_error", lambda *lines: said.append(lines[0]))
    monkeypatch.setattr(inject.instance, "dtach_sock_prefix", lambda: f"{folder}/claude-dtach-")
    records = [{"name": f"claude-{n}", "label": n} for n in ("old", "web")]
    monkeypatch.setattr(resume, "_all_records", lambda: records)
    monkeypatch.setattr(resume, "_gone_history", lambda: records if ended else [])
    _dead(folder, "old")
    running("web")
    assert resume._resume_one("old") == 1 and resume._resume_one("web") == 1
    assert "already running" not in said[0] and "already running" in said[1]


def test_status_and_the_history_know_a_dead_one(folder, running, monkeypatch):
    from aipager import status
    monkeypatch.setattr(status.instance, "runtime_tmp_dir", lambda: folder)
    running("web")
    _dead(folder, "old")
    assert status._live_sessions() == {"claude-web"}
    sessions = {f"claude-{n}": {"name": f"claude-{n}", "claude_session_id": "x"}
                for n in ("web", "old")}
    monkeypatch.setattr(status, "_read_state", lambda: {"sessions": sessions})
    assert [r["name"] for r in resume._gone_history()] == ["claude-old"]
