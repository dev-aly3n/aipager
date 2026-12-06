"""Fixtures for "an agent waiting on background work of its own keeps the
job": the real hook receiver and the real notify path (tests/two_prompts_rig),
every outside effect recorded, payloads in Claude Code 2.1.334's shape.

Nothing reaches a real dtach, Telegram, a socket under /tmp or the real
home; nothing in ``asyncio`` or ``time`` is patched through a module path.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from aipager.dtach import hook_receiver as hr
from aipager.dtach import inject
from tests.two_prompts_rig import Rig


@pytest.fixture
def rig(mk_bot, monkeypatch, run_async):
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
