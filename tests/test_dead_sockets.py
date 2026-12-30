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
import shutil
import socket
import subprocess
import sys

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
    assert not sock.exists() and inject._DEAD_TOLD == set()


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


PS = """    1 /sbin/launchd
  812 /Users/Al Ice/venv/bin/dtach -n {sock} -Ez bash -c claude
  813 grep {sock}
  900 /opt/x/dtach -n /tmp/claude-dtach-other.sock -Ez bash
{me} python -m pytest
"""


@pytest.mark.parametrize("said, holders", [
    (PS, [812]), (PS.replace("venv/bin/dtach", "venv/bin/other"), []),
    (PS.replace("{me} ", "77 "), None), ("", None)],
    ids=["held", "nobody", "without-ourselves", "empty"])
def test_without_proc_ps_says_who_holds_it(folder, monkeypatch, said, holders):
    sock = _dead(folder, "web")
    monkeypatch.setattr(inject, "_has_proc", lambda: False)
    monkeypatch.setattr(inject, "_ps", lambda: said.format(sock=sock, me=os.getpid()))
    assert inject._holders(str(sock)) == holders
    assert inject.clear_dead_socket(str(sock)) is (holders == [])
    assert sock.exists() is (holders != [])


@pytest.mark.parametrize("error", [FileNotFoundError("ps"),
                                   subprocess.TimeoutExpired("ps", 5),
                                   subprocess.CalledProcessError(1, "ps")])
def test_when_nobody_can_say_who_holds_it_the_file_stays(folder, monkeypatch, error):
    sock = _dead(folder, "web")
    monkeypatch.setattr(inject, "_has_proc", lambda: False)

    def fails():
        raise error
    monkeypatch.setattr(inject, "_ps", fails)
    assert inject.clear_dead_socket(str(sock)) is False
    assert sock.exists()


def test_the_real_ps_gives_whole_lines(monkeypatch, tmp_path):
    """Long paths, a narrow terminal: a line cut before the socket's name
    would say that nobody holds it."""
    if shutil.which("ps") is None:
        pytest.skip("no ps here")
    monkeypatch.setattr(inject, "_has_proc", lambda: False)
    monkeypatch.setenv("COLUMNS", "40")
    name = "x" * 150 + os.urandom(8).hex()  # in nobody else's line
    holder = subprocess.Popen([sys.executable, "-c", "input()", "bin/dtach", name],
                              stdin=subprocess.PIPE)
    try:
        assert inject._holders(name) == [holder.pid]
        assert inject._holders(os.urandom(8).hex()) == []
    finally:
        holder.communicate(b"\n", timeout=30)


def test_a_session_started_there_meanwhile_is_left_alone(folder, running, monkeypatch):
    sock = _dead(folder, "web")

    def one_starts(path):
        os.unlink(path)
        (folder / "keeps-the-number").write_text("")
        running("web")
        return []
    monkeypatch.setattr(inject, "_holders", one_starts)
    assert inject.clear_dead_socket(str(sock)) is False
    assert sock.exists()


def test_a_file_that_goes_while_it_is_asked_is_no_session(folder, running, monkeypatch, run_async):
    running("web")

    def gone(sock):
        raise FileNotFoundError(sock)
    monkeypatch.setattr(inject, "_connect", gone)
    assert run_async(inject.is_alive("claude-web")) is False


def test_a_refused_message_and_the_scan_say_the_same(folder, running, run_async):
    """Killed the hard way: the chat says "not found", and Resume beside it
    must not say "already running" for another half minute."""
    server = running("web")
    assert set(inject._scan_session_sockets()) == {"claude-web"}
    server.close()
    assert run_async(inject.is_alive("claude-web")) is False
    assert set(inject._scan_session_sockets()) == set()


# -- aipager session ---------------------------------------------------------------------

def test_a_terminal_start_takes_a_slow_session_for_alive(folder, running, monkeypatch):
    from aipager.dtach import launcher
    running("web")

    def busy(sock):
        raise BlockingIOError
    monkeypatch.setattr(inject, "_connect", busy)
    assert launcher._socket_alive(str(_path(folder, "web"))) is True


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
