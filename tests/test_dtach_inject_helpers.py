"""Extra coverage for aipager.dtach.inject — the helpers other than
``launch_session`` (already covered in test_dtach_inject_launch.py)."""

from __future__ import annotations

import asyncio
import signal as _signal
import socket as _socket

import pytest

from aipager import claude_paths
from aipager.dtach import inject


# ---- _resolve_dtach ------------------------------------------------------

def test_resolve_dtach_prefers_dtach_bin(monkeypatch):
    fake_path = "/opt/dtach-bin/dtach"

    class _FakeDtachBin:
        @staticmethod
        def path():
            return fake_path

    import sys
    monkeypatch.setitem(sys.modules, "dtach_bin", _FakeDtachBin)
    assert inject._resolve_dtach() == fake_path


def test_resolve_dtach_falls_back_to_path(monkeypatch):
    import sys
    # Force the dtach_bin import to fail
    monkeypatch.setitem(sys.modules, "dtach_bin", None)
    monkeypatch.setattr(inject.shutil, "which", lambda name: "/usr/bin/dtach")
    assert inject._resolve_dtach() == "/usr/bin/dtach"


def test_resolve_dtach_returns_dtach_literal_when_no_install(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "dtach_bin", None)
    monkeypatch.setattr(inject.shutil, "which", lambda name: None)
    assert inject._resolve_dtach() == "dtach"


# ---- _sock_path ----------------------------------------------------------

@pytest.mark.parametrize("session,expected", [
    ("claude-dev", "/tmp/claude-dtach-dev.sock"),
    ("dev", "/tmp/claude-dtach-dev.sock"),
    ("claude-claude-funny", "/tmp/claude-dtach-claude-funny.sock"),
    ("a", "/tmp/claude-dtach-a.sock"),
])
def test_sock_path(session, expected):
    assert inject._sock_path(session) == expected


# ---- _run ---------------------------------------------------------------

def test_run_success(monkeypatch, run_async):
    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        proc = AsyncMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"hello", b""))
        return proc

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    ok, out = run_async(inject._run(["echo"]))
    assert ok is True
    assert out == "hello"


def test_run_nonzero_exit_returns_false(monkeypatch, run_async):
    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        proc = AsyncMock()
        proc.returncode = 1
        proc.communicate = AsyncMock(return_value=(b"", b"err"))
        return proc

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    ok, out = run_async(inject._run(["false"]))
    assert ok is False
    assert out == ""


def test_run_timeout(monkeypatch, run_async):
    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        proc = AsyncMock()
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        return proc

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    ok, out = run_async(inject._run(["sleep", "999"], timeout=0.01))
    assert ok is False


def test_run_file_not_found(monkeypatch, run_async):
    async def _fake_exec(*args, **kwargs):
        raise FileNotFoundError("dtach gone")

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    ok, out = run_async(inject._run(["nope"]))
    assert ok is False


# ---- send_keys ----------------------------------------------------------

def test_send_keys_translates_logical_names(monkeypatch, run_async):
    captured = {}

    async def _fake_run(args, stdin=b"", timeout=5):
        captured["stdin"] = stdin
        captured["args"] = args
        return True, ""

    monkeypatch.setattr(inject, "_run", _fake_run)
    assert run_async(inject.send_keys("claude-jim", "Enter")) is True
    assert captured["stdin"] == b"\r"
    assert "-p" in captured["args"]


@pytest.mark.parametrize("keys", ["C-c", "hello", "x", "enter", ""])
def test_send_keys_refuses_what_is_not_a_key_name(monkeypatch, run_async, keys):
    """A name missing from KEYS is never typed as text (roadmap 8.137:
    "C-c" put C, -, c into Claude Code's input box): nothing is written."""
    writes = []

    async def _fake_run(args, stdin=b"", timeout=5):
        writes.append(stdin)
        return True, ""

    monkeypatch.setattr(inject, "_run", _fake_run)
    assert run_async(inject.send_keys("claude-jim", keys)) is False
    assert writes == []


def test_send_keys_returns_false_on_dtach_failure(monkeypatch, run_async):
    async def _fake_run(*a, **kw):
        return False, ""

    monkeypatch.setattr(inject, "_run", _fake_run)
    assert run_async(inject.send_keys("claude-jim", "Enter")) is False


# ---- send_text_and_enter -------------------------------------------------

def test_send_text_and_enter_sends_text_then_cr(monkeypatch, run_async):
    sent = []

    async def _fake_run(args, stdin=b"", timeout=5):
        sent.append(stdin)
        return True, ""

    monkeypatch.setattr(inject, "_run", _fake_run)
    # Skip the sleep
    async def _no_sleep(_):
        pass
    monkeypatch.setattr(inject, "_key_gap_sleep", _no_sleep)

    assert run_async(inject.send_text_and_enter("claude-jim", "hi")) is True
    assert sent == [b"hi", b"\r"]


def test_send_text_and_enter_aborts_on_text_failure(monkeypatch, run_async):
    calls = []

    async def _fake_run(args, stdin=b"", timeout=5):
        calls.append(stdin)
        return False, ""  # first call fails

    monkeypatch.setattr(inject, "_run", _fake_run)
    assert run_async(inject.send_text_and_enter("claude-jim", "hi")) is False
    # Should NOT have tried to send the trailing \r
    assert calls == [b"hi"]


# ---- a long prompt is typed in pieces (roadmap 8.123) ------------------

def _record_writes(monkeypatch, fail_at=None):
    """Every write and every pause of send_text_and_enter, in order."""
    events = []

    async def _fake_run(args, stdin=b"", timeout=5):
        events.append(("write", stdin))
        writes = [e for e in events if e[0] == "write"]
        return (fail_at is None or len(writes) <= fail_at), ""

    async def _pause(seconds):
        events.append(("pause", seconds))
    monkeypatch.setattr(inject, "_run", _fake_run)
    monkeypatch.setattr(inject, "_key_gap_sleep", _pause)
    return events


def test_a_long_prompt_is_typed_in_paced_pieces_then_one_enter(monkeypatch, run_async):
    """One burst of a few thousand characters is a paste to Claude Code
    (words lost, the marker line among them): pieces of at most
    TYPE_CHUNK_CHARS characters with a pause between, then the Enter."""
    events = _record_writes(monkeypatch)
    text = "[via Telegram · @alice]\n" + " ".join(f"w{i:04d}" for i in range(1000))
    text += "x" * (inject.TYPE_CHUNK_CHARS + 7 - len(text) % inject.TYPE_CHUNK_CHARS)
    assert len(text) % inject.TYPE_CHUNK_CHARS == 7    # a short last piece
    assert run_async(inject.send_text_and_enter("claude-jim", text)) is True
    writes = [e[1] for e in events if e[0] == "write"]
    pieces, enter = writes[:-1], writes[-1]
    assert enter == b"\r"
    assert b"".join(pieces).decode() == text
    assert len(pieces) == -(-len(text) // inject.TYPE_CHUNK_CHARS)
    assert all(len(p.decode()) <= inject.TYPE_CHUNK_CHARS for p in pieces)
    assert inject.TYPE_CHUNK_CHARS <= 400           # far under Claude Code's 800
    # A pause between every two pieces; the settle pause before the Enter.
    kinds = [e[0] for e in events]
    assert kinds == ["write"] + ["pause", "write"] * (len(pieces) - 1) + ["pause", "write"]
    *gaps, settle = [e[1] for e in events if e[0] == "pause"]
    assert gaps and all(g == inject.TYPE_CHUNK_GAP_SECONDS > 0 for g in gaps)
    # The settle before the Enter scales with the whole text, not its last
    # piece: too short, and Claude Code swallows the Enter.
    assert settle == max(0.15, min(0.5, len(text) * 0.003)) == 0.5


def test_a_short_prompt_is_one_write(monkeypatch, run_async):
    events = _record_writes(monkeypatch)
    text = "x" * inject.TYPE_CHUNK_CHARS
    assert run_async(inject.send_text_and_enter("claude-jim", text)) is True
    assert [e[1] for e in events if e[0] == "write"] == [text.encode(), b"\r"]


def test_pieces_never_split_a_character(monkeypatch, run_async):
    """Cut by characters: every piece is whole UTF-8 (Persian, emoji)."""
    events = _record_writes(monkeypatch)
    text = ("سلام دنیا، این یک آزمایش است 🙂 " * 40).strip()
    assert run_async(inject.send_text_and_enter("claude-jim", text)) is True
    pieces = [e[1] for e in events if e[0] == "write"][:-1]
    assert len(pieces) > 1
    assert "".join(p.decode("utf-8") for p in pieces) == text


def test_a_failed_piece_stops_the_send_with_no_enter(monkeypatch, run_async):
    events = _record_writes(monkeypatch, fail_at=2)
    text = "y" * (inject.TYPE_CHUNK_CHARS * 4)
    assert run_async(inject.send_text_and_enter("claude-jim", text)) is False
    writes = [e[1] for e in events if e[0] == "write"]
    assert len(writes) == 3 and b"\r" not in writes


def test_a_long_prompt_is_counted_as_one_write(monkeypatch, run_async):
    """The pieces and the Enter are one send (the send-now chord compares
    write counts around its own keys)."""
    _record_writes(monkeypatch)
    before = inject._WRITES.get("claude-jim", 0)
    assert run_async(inject.send_text_and_enter("claude-jim", "z" * 1000)) is True
    assert inject._WRITES.get("claude-jim", 0) == before + 1


# ---- is_alive -----------------------------------------------------------

def test_is_alive_true_for_real_socket(tmp_path, run_async):
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    try:
        # is_alive uses /tmp/claude-dtach-<name>.sock — we need to redirect
        # via SOCK_PREFIX. Easier: just monkeypatch _sock_path.
        # Simpler: pretend the socket lives where _sock_path says it does.
        # Use a session name and create the expected file at /tmp.
        # NOTE: actually is_alive uses Path(...).is_socket() which we can
        # verify by stubbing _sock_path.
        from unittest.mock import patch
        with patch.object(inject, "_sock_path", return_value=str(sock_path)):
            assert run_async(inject.is_alive("claude-jim")) is True
    finally:
        srv.close()


def test_is_alive_false_when_missing(run_async, monkeypatch):
    monkeypatch.setattr(inject, "_sock_path",
                        lambda s: "/tmp/aipager-test-nope.sock")
    assert run_async(inject.is_alive("claude-x")) is False


# ---- kill_session -------------------------------------------------------

def test_kill_session_returns_false_when_no_socket(monkeypatch, run_async):
    monkeypatch.setattr(inject, "_sock_path",
                        lambda s: "/tmp/aipager-test-nope.sock")
    assert run_async(inject.kill_session("claude-x")) is False


def test_kill_session_sigterms_fuser_pids(tmp_path, monkeypatch, run_async):
    sock_path = tmp_path / "claude-dtach-jim.sock"
    # Make a real Unix socket so is_socket() returns True
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))

    killed = []

    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"12345 67890\n", b""))
        return proc

    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [])
    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)

    # Model a process that actually dies: SIGTERM is recorded, and the
    # liveness probe (signal 0) reports it gone from then on. kill_session
    # waits for exactly that before it returns.
    dead = set()

    def _fake_kill(pid, sig):
        if sig == 0:
            if pid in dead:
                raise ProcessLookupError(pid)
            return
        killed.append((pid, sig))
        dead.add(pid)

    monkeypatch.setattr("os.kill", _fake_kill)

    try:
        ok = run_async(inject.kill_session("claude-jim"))
        assert ok is True
        assert killed == [(12345, 15), (67890, 15)]  # SIGTERM=15
    finally:
        srv.close()


def test_kill_session_fails_and_keeps_socket_when_fuser_missing(
    tmp_path, monkeypatch, run_async,
):
    """No PID found → False, and the socket must survive.

    The socket is aipager's only handle on the session: unlinking it
    after a failed kill strands a live claude that the monitor then
    reports as gone.
    """
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [])

    async def _fake_exec(*args, **kwargs):
        raise OSError("fuser binary missing")

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)

    try:
        assert run_async(inject.kill_session("claude-jim")) is False
        assert sock_path.is_socket()
    finally:
        srv.close()


def test_kill_session_fails_when_no_pids_found(tmp_path, monkeypatch, run_async):
    """fuser succeeding but returning nothing is still a failed kill."""
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [])

    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"\n", b""))
        return proc

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)

    try:
        assert run_async(inject.kill_session("claude-jim")) is False
        assert sock_path.is_socket()
    finally:
        srv.close()


def test_kill_session_fails_when_sigterm_raises(tmp_path, monkeypatch, run_async):
    """A PID that cannot be signalled (already gone) is not a kill."""
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [12345])

    def _boom(pid, sig):
        raise ProcessLookupError("no such process")

    monkeypatch.setattr("os.kill", _boom)

    try:
        assert run_async(inject.kill_session("claude-jim")) is False
        assert sock_path.is_socket()
    finally:
        srv.close()


def test_kill_session_uses_proc_scan_without_fuser(tmp_path, monkeypatch, run_async):
    """The /proc scan alone suffices — fuser is never consulted."""
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [4242])

    killed = []
    dead = set()

    def _fake_kill(pid, sig):
        if sig == 0:
            if pid in dead:
                raise ProcessLookupError(pid)
            return
        killed.append((pid, sig))
        dead.add(pid)

    monkeypatch.setattr("os.kill", _fake_kill)

    async def _fail(*args, **kwargs):
        raise AssertionError("fuser must not run when /proc found a PID")

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fail)

    try:
        assert run_async(inject.kill_session("claude-jim")) is True
        assert killed == [(4242, 15)]  # SIGTERM
        assert not sock_path.exists()
    finally:
        srv.close()


def test_proc_socket_pids_ignores_non_dtach_processes(tmp_path, monkeypatch):
    """A process merely mentioning the socket path must not be signalled."""
    sock = "/tmp/claude-dtach-jim.sock"
    proc_dir = tmp_path / "proc"
    for pid, argv in {
        "10": [b"/usr/local/bin/dtach", b"-n", sock.encode(), b"-Ez"],
        "11": [b"/bin/grep", sock.encode(), b"/var/log/syslog"],
        "12": [b"/usr/bin/claude", b"--resume", b"abc"],
    }.items():
        d = proc_dir / pid
        d.mkdir(parents=True)
        (d / "cmdline").write_bytes(b"\0".join(argv) + b"\0")
    (proc_dir / "self").mkdir()  # non-numeric entry must be skipped

    real_path = inject.Path
    monkeypatch.setattr(
        inject, "Path",
        lambda arg, *a, **kw: real_path(proc_dir) if arg == "/proc"
        else real_path(arg, *a, **kw),
    )
    assert inject._proc_socket_pids(sock) == [10]


# ---- list_sessions ------------------------------------------------------

def test_list_sessions_finds_socket_files(tmp_path, monkeypatch, run_async):
    # Bind a real socket so is_socket() is True
    sock = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock))
    srv.listen(8)
    # Also create a regular file with the same naming pattern (should be ignored)
    (tmp_path / "claude-dtach-not-a-socket.sock").touch()

    # Patch glob target. Capture the real glob first to avoid recursion
    # when our replacement calls it on tmp_path.
    _real_glob = inject.Path.glob
    monkeypatch.setattr(inject.Path, "glob",
                        lambda self, pat: list(_real_glob(tmp_path, pat)))
    try:
        result = run_async(inject.list_sessions())
        assert "claude-jim" in result
        # The regular file is filtered out
        assert "claude-not-a-socket" not in result
    finally:
        srv.close()


# ---- kill_session waits for the process to actually exit -----------------

def test_kill_session_waits_before_unlinking(tmp_path, monkeypatch, run_async):
    """Live regression (2026-08-15): kill_session unlinked and returned while
    the process was still dying. `/perms` relaunched into the same socket
    path microseconds later, and the corpse removed the NEW session's socket
    on its way out — the restarted session vanished two seconds after being
    reported alive."""
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [4242])
    monkeypatch.setattr(inject, "_KILL_POLL_INTERVAL", 0.001)

    # Stays alive for the first few liveness probes, then exits.
    probes = {"n": 0}
    unlinked_while_alive = []

    def _fake_kill(pid, sig):
        if sig == 0:
            probes["n"] += 1
            if probes["n"] > 3:
                raise ProcessLookupError(pid)
            # Still running — the socket must NOT have been removed yet.
            unlinked_while_alive.append(not sock_path.exists())
            return
        return

    monkeypatch.setattr("os.kill", _fake_kill)

    try:
        assert run_async(inject.kill_session("claude-jim")) is True
        assert probes["n"] > 3, "did not wait for the process to exit"
        assert not any(unlinked_while_alive), (
            "socket was unlinked while the process was still alive"
        )
        assert not sock_path.exists()
    finally:
        srv.close()


def test_kill_session_escalates_to_sigkill(tmp_path, monkeypatch, run_async):
    """A process ignoring SIGTERM must not hang the caller forever."""
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [4242])
    monkeypatch.setattr(inject, "_KILL_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(inject, "_KILL_TIMEOUT", 0.01)

    sent = []
    dead = {"yes": False}

    def _fake_kill(pid, sig):
        if sig == 0:
            if dead["yes"]:
                raise ProcessLookupError(pid)
            return
        sent.append(sig)
        if sig == _signal.SIGKILL:
            dead["yes"] = True   # SIGKILL cannot be ignored

    monkeypatch.setattr("os.kill", _fake_kill)

    try:
        assert run_async(inject.kill_session("claude-jim")) is True
        assert _signal.SIGTERM in sent and _signal.SIGKILL in sent
    finally:
        srv.close()


def test_kill_session_gives_up_on_an_unkillable_process(
    tmp_path, monkeypatch, run_async,
):
    """Never hang: a pid that survives SIGKILL still returns."""
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [4242])
    monkeypatch.setattr(inject, "_KILL_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(inject, "_KILL_TIMEOUT", 0.01)
    monkeypatch.setattr("os.kill", lambda pid, sig: None)  # never dies

    try:
        assert run_async(inject.kill_session("claude-jim")) is True
    finally:
        srv.close()


# ---- resume only when there is a conversation to resume ------------------

def test_conversation_exists_finds_a_transcript(tmp_path, monkeypatch):
    projects = tmp_path / ".claude" / "projects" / "-home-alice"
    projects.mkdir(parents=True)
    (projects / "abc-123.jsonl").write_text("{}\n")
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", tmp_path / ".claude")
    assert inject._conversation_exists("abc-123") is True


def test_conversation_exists_false_for_an_unknown_id(tmp_path, monkeypatch):
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", tmp_path / ".claude")
    assert inject._conversation_exists("nope-999") is False
    assert inject._conversation_exists("") is False


def test_launch_drops_resume_when_the_conversation_is_missing(
    tmp_path, monkeypatch, run_async,
):
    """Live regression (2026-08-15): `/perms` on a freshly-created session
    relaunched it with `--resume <id>`, but a session that has taken no turns
    has no conversation on disk. Claude Code exits 1 with "No conversation
    found with session ID", so switching mode killed the session outright."""
    captured = {}

    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        captured["argv"] = args
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        proc.returncode = 0
        return proc

    monkeypatch.setattr(inject, "_conversation_exists", lambda sid, projects=None: False)
    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(inject, "_PROJECT_DIR", str(tmp_path))
    run_async(inject.launch_session("jim", mode="ask", resume_id="ghost-id",
                                    cwd=str(tmp_path)))
    joined = " ".join(str(a) for a in captured.get("argv", ()))
    assert "--resume" not in joined, "resumed a conversation that does not exist"


def test_launch_keeps_resume_when_the_conversation_exists(
    tmp_path, monkeypatch, run_async,
):
    captured = {}

    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        captured["argv"] = args
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        proc.returncode = 0
        return proc

    monkeypatch.setattr(inject, "_conversation_exists", lambda sid, projects=None: True)
    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(inject, "_PROJECT_DIR", str(tmp_path))
    run_async(inject.launch_session("jim", mode="ask", resume_id="real-id",
                                    cwd=str(tmp_path)))
    joined = " ".join(str(a) for a in captured.get("argv", ()))
    assert "--resume" in joined and "real-id" in joined


# ---- discard_queued_input / KEYS["KillLine"] (design.md "queue handoff") --

def test_kill_line_key_is_ctrl_u():
    assert inject.KEYS["KillLine"] == "\x15"


class _Pty:
    """discard_queued_input's ``dtach -p`` writes and its pauses, captured
    instead of sent. ``fail_at``: the index of the write that fails."""

    def __init__(self, fail_at: int | None = None) -> None:
        self.writes: list[tuple[str, bytes]] = []
        self.gaps: list[float] = []
        self.fail_at = fail_at

    async def run(self, args, stdin=b"", timeout=5):
        self.writes.append((args[-1], bytes(stdin)))
        return len(self.writes) - 1 != self.fail_at, ""

    async def gap(self, seconds):
        self.gaps.append(seconds)

    @property
    def data(self) -> list[bytes]:
        return [data for _sock, data in self.writes]


def _discard(monkeypatch, run_async, session="claude-jim", fail_at=None, chars=0):
    pty = _Pty(fail_at)
    monkeypatch.setattr(inject, "_run", pty.run)
    monkeypatch.setattr(inject, "_key_gap_sleep", pty.gap)
    return run_async(inject.discard_queued_input(session, chars)), pty


def _presses(pty) -> int:
    return sum(data.count(b"\x15") for data in pty.data)


def test_discard_sends_one_escape_first_then_only_ctrl_u(monkeypatch, run_async):
    """/clearqueue leaves the running turn alone: a second Escape could
    interrupt it."""
    ok, pty = _discard(monkeypatch, run_async)
    assert ok is True
    assert pty.data[0] == b"\x1b"
    assert len(pty.data) > 1
    assert all(data and set(data) == {0x15} for data in pty.data[1:]), pty.data
    assert b"".join(pty.data).count(b"\x1b") == 1


@pytest.mark.parametrize("chars", [0, 1, 39, 41, 4097, 2 * 4096 + 2])
def test_discard_presses_ctrl_u_once_per_queued_character_and_more(
        monkeypatch, run_async, chars):
    """Each Ctrl+U deletes at least one character of Claude Code's input
    box (one screen row or one line break), so one press per queued
    character wipes it whatever the line lengths; the floor covers text
    the caller could not count."""
    _ok, pty = _discard(monkeypatch, run_async, chars=chars)
    assert _presses(pty) >= chars + 480, (_presses(pty), chars)


def test_discard_wipes_short_lines_that_a_row_count_would_miss(monkeypatch, run_async):
    """Two queued 4,096-character messages of code (30-character lines)
    need a press per row AND per line break: 2 x 264 at any width. One
    press per character covers them; 480 presses did not."""
    line = "x = compute(alpha, beta)  # ok"
    message = "\n".join([line] * (4096 // (len(line) + 1)))
    presses_needed = 2 * (2 * message.count("\n") + 1)
    _ok, pty = _discard(monkeypatch, run_async, chars=2 * (len(message) + 1))
    assert _presses(pty) >= presses_needed > 480


def test_discard_is_capped_and_says_so(monkeypatch, run_async, caplog):
    """A huge count never holds the terminal's write lock for long."""
    with caplog.at_level("WARNING", logger=inject.log.name):
        _ok, pty = _discard(monkeypatch, run_async, chars=10**6)
    assert _presses(pty) == inject.DISCARD_MAX_PRESSES
    assert "wiping at most" in caplog.text


def test_discard_writes_ctrl_u_at_most_40_to_a_write(monkeypatch, run_async):
    """A write of about 40 Ctrl+U is what was seen to work live."""
    _ok, pty = _discard(monkeypatch, run_async)
    assert all(len(data) <= 40 for data in pty.data[1:]), [len(d) for d in pty.data]


def test_discard_lets_the_queue_surface_before_the_first_ctrl_u(monkeypatch, run_async):
    """Claude Code moves its queue into the box on the Escape; the Ctrl+U
    writes come 0.15 s later, then short pauses apart."""
    _ok, pty = _discard(monkeypatch, run_async)
    assert pty.gaps == [0.15] + [inject.DISCARD_KILL_GAP] * (len(pty.data) - 2)


def test_discard_stops_at_a_failed_escape(monkeypatch, run_async):
    ok, pty = _discard(monkeypatch, run_async, fail_at=0)
    assert ok is False
    assert pty.data == [b"\x1b"]


def test_discard_stops_at_a_failed_ctrl_u_write(monkeypatch, run_async):
    ok, pty = _discard(monkeypatch, run_async, fail_at=3)
    assert ok is False
    assert len(pty.data) == 4


def test_discard_queued_input_sends_to_the_named_session(monkeypatch, run_async):
    _ok, pty = _discard(monkeypatch, run_async, session="claude-target")
    assert {sock for sock, _data in pty.writes} == {inject._sock_path("claude-target")}


def test_kill_session_warns_when_the_socket_cannot_be_removed(
    tmp_path, monkeypatch, run_async, caplog,
):
    """The kill still succeeds, but a socket left behind is said out
    loud (roadmap 8.6): it is what the monitor's next scan re-adopts."""
    import logging
    from pathlib import Path
    sock_path = tmp_path / "claude-dtach-jim.sock"
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    monkeypatch.setattr(inject, "_sock_path", lambda s: str(sock_path))

    async def _fake_exec(*args, **kwargs):
        from unittest.mock import AsyncMock
        proc = AsyncMock()
        proc.communicate = AsyncMock(return_value=(b"12345\n", b""))
        return proc
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [])
    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    dead = set()

    def _fake_kill(pid, sig):
        if sig == 0:
            if pid in dead:
                raise ProcessLookupError(pid)
            return
        dead.add(pid)
    monkeypatch.setattr("os.kill", _fake_kill)
    real_unlink = Path.unlink

    def _refuse(self, *a, **kw):
        if self == sock_path:
            raise PermissionError(13, "Operation not permitted")
        return real_unlink(self, *a, **kw)
    monkeypatch.setattr(Path, "unlink", _refuse)
    try:
        with caplog.at_level(logging.WARNING, logger="aipager.dtach.inject"):
            ok = run_async(inject.kill_session("claude-jim"))
    finally:
        srv.close()

    assert ok is True
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("could not remove socket" in w and "re-adopt" in w for w in warnings), warnings


def test_the_suite_never_kills_a_session_at_a_real_socket_path(caplog, run_async):
    """conftest's ``_never_kill_a_live_dtach_session``: a kill aimed at the
    real socket folder (the operator's sessions) is refused, so a switch
    test that forgets to replace ``kill_session`` can never end a running
    session named like its fixture."""
    caplog.set_level("WARNING")
    assert inject._sock_path("claude-guard-probe").startswith("/tmp/claude-dtach-")
    assert run_async(inject.kill_session("claude-guard-probe")) is False
    assert "test guard: refused to kill claude-guard-probe" in caplog.text


# ---- kill_session: a pid that exited before the signal ------------------

class _SockPath(type(inject.Path())):
    """A path kill_session takes for a socket, with no socket bound."""
    unlinked: list = []

    def is_socket(self):
        return True

    def unlink(self, missing_ok=False):
        _SockPath.unlinked.append(str(self))


def _kill_rig(monkeypatch, pids, outcomes):
    """kill_session against *pids*, each signal answered by *outcomes*
    (an exception to raise, or None); no real signal, socket or wait."""
    _SockPath.unlinked = []
    sent, waited = [], []
    monkeypatch.setattr(inject, "Path", _SockPath)
    monkeypatch.setattr(inject, "_sock_path", lambda s: "claude-dtach-jim.sock")
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: list(pids))

    def _signal(pid, sig):
        sent.append((pid, sig))
        if outcomes.get(pid) is not None:
            raise outcomes[pid]

    async def _wait(signalled, session):
        waited.append(list(signalled))

    monkeypatch.setattr(inject, "_signal_pid", _signal)
    monkeypatch.setattr(inject, "_await_exit", _wait)
    return sent, waited


def test_kill_session_takes_a_pid_already_gone_quietly(monkeypatch, run_async, caplog):
    """`aipager session kill` printed a WARNING with a traceback for the
    claude that had already gone down with its dtach."""
    sent, waited = _kill_rig(monkeypatch, [111, 222],
                             {222: ProcessLookupError("no such process")})
    with caplog.at_level("DEBUG", logger=inject.log.name):
        assert run_async(inject.kill_session("claude-jim")) is True
    assert sent == [(111, _signal.SIGTERM), (222, _signal.SIGTERM)]
    assert waited == [[111]]
    assert _SockPath.unlinked  # the kill went through
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert any("already exited" in r.getMessage() and r.levelname == "DEBUG"
               for r in caplog.records)


def test_kill_session_with_every_pid_gone_still_reports_no_kill(monkeypatch, run_async, caplog):
    """The return value is as before: nothing this call signalled."""
    _kill_rig(monkeypatch, [111], {111: ProcessLookupError("no such process")})
    with caplog.at_level("DEBUG", logger=inject.log.name):
        assert run_async(inject.kill_session("claude-jim")) is False
    assert not _SockPath.unlinked
    assert not [r for r in caplog.records if r.exc_info]


def test_kill_session_still_warns_for_a_pid_it_may_not_signal(monkeypatch, run_async, caplog):
    _kill_rig(monkeypatch, [111, 222], {222: PermissionError("not ours")})
    with caplog.at_level("DEBUG", logger=inject.log.name):
        assert run_async(inject.kill_session("claude-jim")) is True
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert warned and "Could not SIGTERM PID 222" in warned[0].getMessage()
    assert warned[0].exc_info
