"""The daemon's control socket file can go while it runs (roadmap 8.173: a
mutant in a test removed the live one on 2026-12-31, and the daemon heard
no hook for seven hours). The receiver notes the socket it bound, looks
every 2 s, binds again when the file is gone or another one, never takes a
socket somebody answers on, and removes only its own. And under pytest
nothing may touch the real runtime folder, whatever was patched."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from unittest.mock import AsyncMock

import pytest

from aipager.dtach import hook_receiver as hr
from aipager.dtach import hook_spill, socket_watch
from aipager.state import SessionRegistry, Status

LOGGER = "aipager.dtach.hook_receiver"


@pytest.fixture(autouse=True)
def _no_gaps():
    socket_watch.reset()
    yield
    socket_watch.reset()


@pytest.fixture
def sock_path(tmp_path, monkeypatch):
    path = str(tmp_path / "run" / "aipager.sock")
    os.makedirs(os.path.dirname(path), 0o700)
    monkeypatch.setattr(hr, "SOCKET_PATH", path)
    return path


def _receiver():
    handled: list = []
    recv = hr.HookReceiver(SessionRegistry(), AsyncMock())

    async def record(data, **kw):
        handled.append(json.loads(data))
    recv._on_datagram = record
    return recv, handled


def _send(path, payload):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        s.sendto(json.dumps(payload).encode(), path)
    finally:
        s.close()


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0.01)


def _counters(monkeypatch):
    seen: list = []
    monkeypatch.setattr(hr.report_store, "record_counter", seen.append)
    return seen


# ---- binding again ----------------------------------------------------------

@pytest.mark.parametrize("how", ["removed", "a file in its place", "folder removed",
                                 "a dead socket in its place"])
def test_a_lost_socket_is_bound_again(sock_path, run_async, monkeypatch, caplog, how):
    counters = _counters(monkeypatch)
    recv, handled = _receiver()
    back = []
    recv.on_socket_back = AsyncMock(side_effect=lambda since: back.append(since))

    async def scenario():
        await recv.start()
        try:
            assert await recv.check_socket() == socket_watch.WATCH_SECONDS
            os.unlink(sock_path)
            if how == "a file in its place":
                open(sock_path, "w").close()
            elif how == "folder removed":
                os.rmdir(os.path.dirname(sock_path))
            elif how == "a dead socket in its place":
                dead = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                dead.bind(sock_path)
                dead.close()
            with caplog.at_level(logging.WARNING, logger=LOGGER):
                assert await recv.check_socket() == socket_watch.WATCH_SECONDS
            _send(sock_path, {"hook_event_name": "Stop", "session": "claude-x"})
            await _settle()
            assert await recv.check_socket() == socket_watch.WATCH_SECONDS
        finally:
            recv.stop()
    run_async(scenario())
    assert [h["hook_event_name"] for h in handled] == ["Stop"]
    assert counters == ["control_socket_lost", "control_socket_rebound"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "bound again" in warnings[0].getMessage()
    assert len(back) == 1 and socket_watch.lost_between(back[0]) and not socket_watch.lost_now()
    assert not os.path.exists(sock_path)          # stop() removed its own


def _pause(transport) -> bool:
    """Hold the old socket's reading (Python 3.10's datagram transport
    cannot: the test then only shows it is kept)."""
    try:
        transport.pause_reading()
    except NotImplementedError:
        return False
    return True


def test_what_waits_in_the_old_socket_is_still_read(sock_path, run_async):
    """Sent just before the file went: still in the old socket's buffer,
    which is read until the next look."""
    recv, handled = _receiver()

    async def scenario():
        await recv.start()
        try:
            loop = asyncio.get_running_loop()
            old = recv._transport
            paused = _pause(old)
            _send(sock_path, {"hook_event_name": "PreToolUse", "session": "claude-x"})
            os.unlink(sock_path)
            await recv.check_socket()
            assert old in [t for t, _ in recv._retired]
            if paused:
                old.resume_reading()
            await _settle()
            del loop
        finally:
            recv.stop()
    run_async(scenario())
    assert [h["hook_event_name"] for h in handled] == ["PreToolUse"]


def test_another_daemons_socket_is_never_taken(sock_path, run_async, monkeypatch, caplog):
    """A second daemon answers on the path: this one says so once, in the
    log and the chat, waits ever longer, and binds again once it is gone."""
    _counters(monkeypatch)
    recv, handled = _receiver()
    told = []
    recv.on_socket_trouble = AsyncMock(side_effect=told.append)

    async def scenario():
        await recv.start()
        other = None
        try:
            os.unlink(sock_path)
            other = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            other.bind(sock_path)
            pauses = [await recv.check_socket() for _ in range(3)]
            assert pauses == [4.0, 8.0, 16.0]
            assert socket_watch.ident(sock_path) is not None     # still the other's
            assert socket_watch.lost_now()
            other.close()
            other = None
            assert await recv.check_socket() == socket_watch.WATCH_SECONDS
        finally:
            if other is not None:
                other.close()
            recv.stop()
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        run_async(scenario())
    assert told == ["taken"]
    assert sum("could not be bound again" in r.getMessage() for r in caplog.records) == 1
    assert not socket_watch.lost_now()


def test_the_pauses_stop_growing(sock_path, run_async, monkeypatch):
    _counters(monkeypatch)
    recv, _ = _receiver()

    async def failing():
        raise PermissionError(13, "no")

    async def scenario():
        await recv.start()
        try:
            os.unlink(sock_path)
            monkeypatch.setattr(recv, "_bind", failing)
            return [await recv.check_socket() for _ in range(8)]
        finally:
            recv.stop()
    pauses = run_async(scenario())
    assert pauses[-1] == socket_watch.RETRY_MAX_SECONDS and pauses == sorted(pauses)


# ---- start and stop --------------------------------------------------------

def test_start_never_takes_a_socket_somebody_answers_on(sock_path, run_async):
    other = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    other.bind(sock_path)
    try:
        recv, _ = _receiver()
        with pytest.raises(socket_watch.SocketTakenError, match="second aipager"):
            run_async(recv.start())
        assert socket_watch.ident(sock_path) == (os.stat(sock_path).st_dev,
                                                 os.stat(sock_path).st_ino)
    finally:
        other.close()


def test_start_clears_a_dead_socket(sock_path, run_async):
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    dead.bind(sock_path)
    dead.close()
    recv, _ = _receiver()

    async def scenario():
        await recv.start()
        ident = recv._ident
        recv.stop()
        return ident
    assert run_async(scenario()) is not None


def test_stop_removes_only_its_own(sock_path, run_async):
    recv, _ = _receiver()

    async def scenario():
        await recv.start()
        os.unlink(sock_path)
        other = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        other.bind(sock_path)
        recv.stop()
        kept = os.path.exists(sock_path)
        other.close()
        return kept
    assert run_async(scenario()) is True


def test_a_runtime_folder_emptied_under_it(sock_path, run_async):
    """systemd-tmpfiles or a clean-up tool empties the whole folder: the
    socket and the spill folder come back, and a hook event arrives."""
    import shutil
    recv, handled = _receiver()
    base = hr._spill_base()

    async def scenario():
        await recv.start()
        try:
            for entry in os.listdir(base):
                path = os.path.join(base, entry)
                shutil.rmtree(path) if os.path.isdir(path) else os.unlink(path)
            await recv.check_socket()
            _send(sock_path, {"hook_event_name": "Stop", "session": "claude-x"})
            await _settle()
            return os.path.isdir(hook_spill.spill_dir(base))
        finally:
            recv.stop()
    assert run_async(scenario()) is True
    assert [h["hook_event_name"] for h in handled] == ["Stop"]


def test_the_spill_folder_is_made_again(sock_path, run_async):
    recv, _ = _receiver()
    base = hr._spill_base()

    async def scenario():
        await recv.start()
        try:
            os.rmdir(hook_spill.spill_dir(base))
            await recv.check_socket()
            return os.path.isdir(hook_spill.spill_dir(base))
        finally:
            recv.stop()
    assert run_async(scenario()) is True


# ---- what was missed while it was gone ---------------------------------------

def _transcript(path, *, done: bool, text="the answer"):
    lines = [{"type": "user", "message": {"role": "user", "content": "hi"},
              "timestamp": "2099-01-01T00:00:00Z"}]
    if done:
        lines.append({"type": "assistant", "message": {
            "role": "assistant", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": text}]}, "timestamp": "2099-01-01T00:00:01Z"})
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return str(path)


@pytest.mark.parametrize("status,done", [(Status.BUSY, True), (Status.IDLE, True),
                                         (Status.IDLE, False), (Status.BUSY, False)])
def test_each_session_is_looked_at_once_after_the_rebind(tmp_path, run_async, status, done):
    registry = SessionRegistry()
    sess = registry.get_or_create("claude-web")
    sess.label = "web"
    sess.status = status
    sess.transcript_path = _transcript(tmp_path / "t.jsonl", done=done)
    old = registry.get_or_create("claude-old")
    old.status = Status.IDLE
    old.transcript_path = _transcript(tmp_path / "o.jsonl", done=True)
    os.utime(old.transcript_path, (1, 1))             # nothing new in it
    notify = AsyncMock()
    recv = hr.HookReceiver(registry, notify)
    seen: list = []

    async def record(data, **kw):
        seen.append(json.loads(data))
    recv._on_datagram = record
    import time
    run_async(recv._look_again(time.monotonic() - 5))
    if done:
        assert [(d["session"], d["notification_type"]) for d in seen] == [
            ("claude-web", "idle_prompt")]
    else:
        assert seen == []
        assert sess.status is Status.BUSY and sess.turn_hook_at > 0
        if status is Status.IDLE:
            assert [c.args[1] for c in notify.await_args_list] == ["user_prompt_submit"]


# ---- the hook's side, with no socket ------------------------------------------

@pytest.fixture
def hook_without_socket(monkeypatch, tmp_path, capsys):
    import io
    import sys

    from aipager import policy_snapshot as ps
    from aipager.dtach import notify_hook
    from aipager.policy import load_policy
    monkeypatch.setattr(notify_hook, "SOCKET_PATH", str(tmp_path / "gone" / "aipager.sock"))
    monkeypatch.setenv("CLAUDE_DTACH_SESSION", "claude-alone")

    def run(event, tool, tool_input, role):
        rules = load_policy(tmp_path / "none.yaml", tmp_path / "none.d").get_role(role)
        ps.write_merged_snapshot("claude-alone", ps.resolve_snapshot(rules, None, None))
        transcript = tmp_path / "t.jsonl"
        transcript.write_text(json.dumps({"type": "user", "message": {
            "content": f"[via Telegram · @bob · role:{role}]\ndo it"}}) + "\n")
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
            "hook_event_name": event, "tool_name": tool, "tool_input": tool_input,
            "tool_use_id": "toolu_1", "cwd": str(tmp_path), "session_id": "s1",
            "transcript_path": str(transcript)})))
        notify_hook.main()
        return capsys.readouterr().out.strip()
    return run


def test_a_permission_question_goes_to_the_terminal(hook_without_socket):
    """No daemon to ask: the hook answers nothing, so Claude Code asks the
    person in the terminal; it never allows by itself."""
    out = hook_without_socket("PermissionRequest", "Bash", {"command": "make deploy"}, "owner")
    assert out == "" or '"allow"' not in out


def test_a_refused_call_is_refused_without_a_socket(hook_without_socket):
    out = hook_without_socket("PreToolUse", "Read", {"file_path": "~/.ssh/id_rsa"}, "user")
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- "not taken" with the socket lost ---------------------------------------------

def _busy_sent(tmp_path, *, taken: bool):
    import time
    registry = SessionRegistry()
    sess = registry.get_or_create("claude-web")
    sess.label = "web"
    sess.status = Status.BUSY
    sess.busy_started_wall = time.time() - 60
    sess.prompt_sent_at = time.monotonic() - 60
    sess.prompt_sent_msg = (7, -1)
    sess.turn_hook_at = 0.0
    lines = [{"type": "assistant", "message": {"role": "assistant", "content": "old"},
              "timestamp": "2000-01-01T00:00:00Z"}]
    if taken:
        lines.append({"type": "user", "message": {"role": "user", "content": "hi"},
                      "timestamp": "2099-01-01T00:00:00Z"})
    t = tmp_path / "t.jsonl"
    t.write_text("".join(json.dumps(x) + "\n" for x in lines))
    sess.transcript_path = str(t)
    return registry, sess


@pytest.mark.parametrize("taken,still_lost", [(True, False), (False, False), (True, True)])
def test_not_taken_reads_the_transcript_when_the_socket_was_lost(tmp_path, run_async,
                                                                 monkeypatch, taken, still_lost):
    """The monitor's own scan: a send whose hook had nowhere to go is
    "taken" when the transcript shows it (no notice at all), else the
    notice says the connection was lost, never that the message was."""
    import time

    from aipager import session_monitor as sm
    from aipager.config import PROMPT_HOOK_GRACE_SECONDS
    registry, sess = _busy_sent(tmp_path, taken=taken)
    sess.prompt_sent_at = sess.busy_started_at = time.monotonic() - PROMPT_HOOK_GRACE_SECONDS - 5
    socket_watch.note_lost(time.monotonic() - PROMPT_HOOK_GRACE_SECONDS)
    if not still_lost:
        socket_watch.note_back()

    async def names():
        return ["claude-web"]
    monkeypatch.setattr("aipager.dtach.inject.list_sessions", names)
    notify = AsyncMock()
    run_async(sm.SessionMonitor(registry, notify)._scan())
    fired = [c.args[2] for c in notify.await_args_list if c.args[1] == "prompt_not_taken"]
    if taken and not still_lost:
        assert fired == [] and sess.turn_hook_at > 0
    else:
        assert fired == [{"grace": PROMPT_HOOK_GRACE_SECONDS, "msg": (7, -1),
                          "socket_lost": True}]


def test_without_a_lost_socket_nothing_changes(tmp_path, run_async, monkeypatch):
    import time

    from aipager import session_monitor as sm
    from aipager.config import PROMPT_HOOK_GRACE_SECONDS
    registry, sess = _busy_sent(tmp_path, taken=True)
    sess.prompt_sent_at = sess.busy_started_at = time.monotonic() - PROMPT_HOOK_GRACE_SECONDS - 5

    async def names():
        return ["claude-web"]
    monkeypatch.setattr("aipager.dtach.inject.list_sessions", names)
    notify = AsyncMock()
    run_async(sm.SessionMonitor(registry, notify)._scan())
    fired = [c.args[2] for c in notify.await_args_list if c.args[1] == "prompt_not_taken"]
    assert fired == [{"grace": PROMPT_HOOK_GRACE_SECONDS, "msg": (7, -1)}]


def test_the_notice_does_not_blame_the_message(mk_bot, run_async, monkeypatch):
    from aipager.state import TrackedSession
    bot = mk_bot()
    sess = TrackedSession(name="claude-web", label="web", status=Status.BUSY)
    sess.scope_chat_id = -1
    sess.busy_msg_id = 42
    bot.registry._sessions[sess.name] = sess
    texts = []
    bot._settle_card_text = AsyncMock(side_effect=lambda s, t: texts.append(t) or True)
    marked = []
    monkeypatch.setattr("aipager.bot.reactions.mark_all",
                        AsyncMock(side_effect=lambda *a, **k: marked.append(a)))
    run_async(bot.notify(sess, "prompt_not_taken", {"grace": 45, "msg": (7, -1),
                                                    "socket_lost": True}))
    assert "No word from Claude Code" in texts[0] and "slash" not in texts[0]
    assert marked == []                               # its fate is not known: no 🤷
    run_async(bot.notify(sess, "prompt_not_taken", {"grace": 45, "msg": (8, -1)}))
    assert "Not taken by Claude Code" in texts[1] and len(marked) == 1


def test_a_socket_this_user_may_not_write_to_is_never_taken(sock_path, run_async):
    """It cannot be told whether somebody answers there: counted as
    somebody (never removed), not as a dead socket."""
    if os.geteuid() == 0:
        pytest.skip("root may write to any socket")
    other = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    other.bind(sock_path)
    os.chmod(sock_path, 0)
    try:
        assert socket_watch.answers(sock_path) is True
        recv, _ = _receiver()
        with pytest.raises(socket_watch.SocketTakenError):
            run_async(recv.start())
        assert os.path.exists(sock_path)
    finally:
        os.chmod(sock_path, 0o600)
        other.close()
