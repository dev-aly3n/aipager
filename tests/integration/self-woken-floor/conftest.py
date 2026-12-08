"""Fixtures for the tester's black-box tests of "self-woken-floor": an
agent waiting on background work of its own keeps its job, and its late
report keeps the rights of the turn that launched it.

Two public surfaces only (entrypoints.md): the daemon's hook receiver
through ``tests/two_prompts_rig.Rig`` and the hook body
(``notify_hook._run``) on a stdin payload. Everything stays in the test's
tmp folder; no socket is bound, nothing reaches Telegram, a real dtach,
a real claude or the real home. ``asyncio`` and ``time`` are never patched.
"""

from __future__ import annotations

import io
import json
import sys
from unittest.mock import AsyncMock

import pytest

from aipager.dtach import hook_receiver as hr
from aipager.dtach import inject, notify_hook
from tests.two_prompts_rig import Rig

RECEIVER = "claude-backend"


@pytest.fixture
def rig(mk_bot, monkeypatch, run_async):
    """The real hook receiver and notify path, every notify event recorded
    in ``rig.events``."""
    monkeypatch.setattr(hr, "HOOK_DEDUP_WINDOW_SECONDS", -1.0)

    async def _ok(args, stdin=b"", timeout=5):
        return True, ""

    async def _gap(_delay):
        return None

    monkeypatch.setattr(inject, "_run", _ok)
    monkeypatch.setattr(inject, "_key_gap_sleep", _gap)
    monkeypatch.setattr("aipager.bot.session_ops._sleep", _gap)
    monkeypatch.setattr("aipager.bot.notify.send_rich_message",
                        AsyncMock(return_value={}))
    r = Rig(mk_bot, monkeypatch, run_async)
    r.events = []
    real = r.recv.notify_fn

    async def spy(sess, event, context=None):
        r.events.append((event, dict(context or {})))
        return await real(sess, event, context or {})

    r.recv.notify_fn = spy
    return r


@pytest.fixture
def hook_dirs():
    """The root conftest points the session files at a folder it does not
    create; the hook writes there, so make it."""
    from aipager import policy_snapshot as ps
    ps.snapshot_path(RECEIVER).parent.mkdir(parents=True, exist_ok=True)


@pytest.fixture
def run_hook(monkeypatch, tmp_path, hook_dirs):
    """Run aipager-hook's body on a payload; returns its stdout. Datagrams
    go nowhere (no daemon socket exists)."""
    def run(payload: dict, session: str = RECEIVER) -> str:
        monkeypatch.setattr(notify_hook, "SOCKET_PATH", str(tmp_path / "no-daemon"))
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        out = io.StringIO()
        monkeypatch.setattr(sys, "stdout", out)
        notify_hook._ERROR_CONTEXT.update(event=None, tool=None)
        notify_hook._run(session, [b"", False, False])
        return out.getvalue()
    return run
