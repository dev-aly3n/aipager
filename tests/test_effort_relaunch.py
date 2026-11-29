"""A relaunch keeps the session's effort: a restart or a restarting mode
switch (``_kill_and_relaunch_core``) and a Telegram resume
(``_do_resume_core``) pass ``launch_effort`` as ``--effort`` while
``claude_launch.EFFORT_ON_RESUME`` holds (probe P3), and nothing when the
session has Claude Code's default."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import claude_launch
from aipager.state import Status, TrackedSession


def _fake_path_cls(exists):
    return MagicMock(return_value=MagicMock(is_socket=MagicMock(return_value=exists)))


def _relaunch(mk_bot, run_async, monkeypatch, effort):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.IDLE)
    sess.launch_effort = effort
    bot.registry._sessions["claude-jim"] = sess
    monkeypatch.setattr("aipager.bot.session_ops._PERMS_POLL_INTERVAL", 0)
    monkeypatch.setattr("aipager.bot.session_ops.Path", _fake_path_cls(False))
    monkeypatch.setattr("aipager.dtach.inject.kill_session", AsyncMock(return_value=True))
    launch = AsyncMock(return_value=(True, ""))
    monkeypatch.setattr("aipager.dtach.inject.launch_session", launch)
    run_async(bot._kill_and_relaunch_core(sess, target_mode="ask", interrupt_first=False))
    return launch.await_args.kwargs


def _resume(mk_bot, run_async, monkeypatch, effort):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.GONE)
    sess.claude_session_id = "uuid-1"
    sess.launch_effort = effort
    bot.registry._sessions["claude-jim"] = sess
    launch = AsyncMock(return_value=(True, ""))
    monkeypatch.setattr("aipager.dtach.inject.launch_session", launch)
    bot._maybe_update_bot_name = AsyncMock()
    bot._update_bot_commands = AsyncMock()
    run_async(bot._do_resume_core(sess, driver_user_id=None))
    return launch.await_args.kwargs


@pytest.mark.parametrize("path", [_relaunch, _resume], ids=["restart", "resume"])
def test_a_relaunch_passes_the_sessions_effort(mk_bot, run_async, monkeypatch, path):
    assert path(mk_bot, run_async, monkeypatch, "xhigh").get("effort") == "xhigh"


@pytest.mark.parametrize("path", [_relaunch, _resume], ids=["restart", "resume"])
def test_claude_codes_default_passes_none(mk_bot, run_async, monkeypatch, path):
    assert path(mk_bot, run_async, monkeypatch, "").get("effort") is None


@pytest.mark.parametrize("path", [_relaunch, _resume], ids=["restart", "resume"])
def test_without_effort_on_resume_nothing_is_passed(mk_bot, run_async, monkeypatch, path):
    monkeypatch.setattr(claude_launch, "EFFORT_ON_RESUME", False)
    assert path(mk_bot, run_async, monkeypatch, "low").get("effort") is None
