"""A session's status-line reading that came from a new API answer (it
changed since the session's last one, or its Claude Code just started)
replaces the stored reading of its sign-in whatever the number: after an
account switch two tokens share one key, and the new account's lower
number is the true one (the 2026-12-12 report). An idle session repeating
what it last heard keeps the "newer only" rule."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from aipager import statusline_file, usage_store
from aipager.claude_bootstrap import SessionLogin
from aipager.dtach import hook_receiver as hr
from aipager.state import SessionRegistry, Status

OLD, NEW = "claude-frontend", "claude-backend"
WEEK_END = 4_000_000_000 - 10
TOKEN = SessionLogin("token", "env", "/home/alice/.claude")

_seq = iter(range(1, 1_000_000))


@pytest.fixture
def receiver(tmp_state_file, monkeypatch):
    monkeypatch.setattr(usage_store, "login_for", lambda sess: TOKEN)
    registry = SessionRegistry()
    return registry, hr.HookReceiver(registry, AsyncMock())


def _week(pct, end=WEEK_END):
    return {"seven_day": {"used_percentage": pct, "resets_at": end}}


def _status(recv, run_async, name, rate_limits):
    data = {"session_id": "conv-" + name, "context_window": {"used_percentage": 12},
            "rate_limits": rate_limits}
    statusline_file.status_file_path(name).write_text(json.dumps(data))
    run_async(recv._on_datagram(json.dumps({
        "type": "statusline", "session": name, "context_pct": 12,
        "seq": next(_seq)}).encode()))


def _start(recv, run_async, name):
    run_async(recv._on_datagram(json.dumps({
        "hook_event_name": "SessionStart", "session": name, "source": "startup",
        "session_id": "conv-" + name, "cwd": "/home/alice/project"}).encode()))


def _week_pct():
    return usage_store.plan_windows(usage_store.plan_key(TOKEN))["seven_day"].pct


def test_a_restarted_sessions_first_reading_replaces_the_old_accounts(receiver, run_async):
    registry, recv = receiver
    registry.get_or_create(OLD)
    registry.get_or_create(NEW)
    _status(recv, run_async, OLD, _week(28))
    assert _week_pct() == 28
    _start(recv, run_async, NEW)
    _status(recv, run_async, NEW, _week(5, WEEK_END - 86400))
    assert _week_pct() == 5


def test_an_idle_repeat_does_not_win_back_but_a_changed_reading_does(receiver, run_async):
    registry, recv = receiver
    registry.get_or_create(OLD)
    registry.get_or_create(NEW)
    _status(recv, run_async, OLD, _week(28))
    _start(recv, run_async, NEW)
    _status(recv, run_async, NEW, _week(5))
    # The old session's status line re-runs with what it last heard.
    _status(recv, run_async, OLD, _week(28))
    assert _week_pct() == 5
    # A new answer in the new session: changed, so fresh, even if lower
    # than another reading might be.
    _status(recv, run_async, NEW, _week(6))
    assert _week_pct() == 6


def test_after_a_daemon_restart_a_sessions_first_reading_is_not_trusted(receiver, run_async):
    """Not known what the session showed before (memory only): its first
    status line after a restart usually comes with its next prompt, busy
    and still showing old numbers. The older rule judges it; its next
    changed reading is fresh."""
    registry, recv = receiver
    old = registry.get_or_create(OLD)
    new = registry.get_or_create(NEW)
    _status(recv, run_async, OLD, _week(28))
    new.usage_last_reading = None
    new.status = Status.BUSY
    _status(recv, run_async, NEW, _week(5))
    assert _week_pct() == 28
    _status(recv, run_async, NEW, _week(6))
    assert _week_pct() == 6
    assert old.usage_last_reading == usage_store.reading_signature(
        statusline_file.parse_rate_limits({"rate_limits": _week(28)}))


def test_a_busy_sessions_known_repeat_is_not_fresh(receiver, run_async):
    """At a turn's start the status line shows the old numbers until the
    first answer: working, but a repeat."""
    registry, recv = receiver
    registry.get_or_create(OLD)
    new = registry.get_or_create(NEW)
    _start(recv, run_async, NEW)
    _status(recv, run_async, NEW, _week(40))
    _status(recv, run_async, OLD, _week(73))
    new.status = Status.BUSY
    _status(recv, run_async, NEW, _week(40))
    assert _week_pct() == 73
