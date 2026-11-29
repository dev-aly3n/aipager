"""Messages sent while a typed ``/effort`` is being checked are held, so
the next text can never land in a "Change effort level?" dialog the switch
may have opened, and go out once the switch is accounted for (confirmed or
timed out). The hold is the model switch's: ``model_check_running``."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from aipager import term_dialog
from aipager.bot import session_ops
from aipager.state import Status


async def _fast_sleep(_secs):
    await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def _seams(monkeypatch):
    monkeypatch.setattr(session_ops, "_sleep", _fast_sleep)
    monkeypatch.setattr(term_dialog, "fresh_record", AsyncMock(return_value=None))
    monkeypatch.setattr("aipager.dtach.inject.press_key_in_dialog",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(session_ops, "effort_reread_models", set())


def _bot(mk_bot):
    bot = mk_bot()
    sess = bot.registry.get_or_create("claude-x1")
    sess.label = "x1"
    sess.status = Status.IDLE
    sess.model_id = "claude-opus-5-5"
    sess.effort_level = "medium"
    bot._settle_model_hold = AsyncMock()
    return bot, sess


def test_message_held_during_effort_check(mk_bot):
    _bot_, sess = _bot(mk_bot)
    assert not sess.model_check_running()
    session_ops.mark_effort_switch_sent(sess, "high")
    assert sess.model_check_running()
    assert sess.model_hold_active()


def test_the_hold_ends_by_itself_after_its_window(mk_bot):
    _bot_, sess = _bot(mk_bot)
    session_ops.mark_effort_switch_sent(sess, "high")
    sess.effort_check_until = time.monotonic() - 1
    assert not sess.model_check_running()


def test_released_after_confirm(mk_bot, run_async):
    bot, sess = _bot(mk_bot)
    session_ops.mark_effort_switch_sent(sess, "high")
    sess.model_hold = True
    sess.effort_level = "high"
    sess.effort_reported_at = time.monotonic()
    result, _ = run_async(bot._confirm_effort_switch(sess, user_id=None, chat_id=None,
                                                     timeout=0.5))
    assert result.code == "switched"
    assert not sess.model_check_running()
    bot._settle_model_hold.assert_awaited_once_with(sess)


def test_released_after_timeout(mk_bot, run_async):
    bot, sess = _bot(mk_bot)
    session_ops.mark_effort_switch_sent(sess, "high")
    sess.model_hold = True
    result, _ = run_async(bot._confirm_effort_switch(sess, user_id=None, chat_id=None,
                                                     timeout=0.02))
    assert result.code == "unconfirmed"
    assert not sess.model_check_running()
    bot._settle_model_hold.assert_awaited_once_with(sess)


def test_notify_holds_a_drain_while_the_effort_check_runs(mk_bot, run_async):
    """The finish path's drain (notify ``_drain_next_queued``) keeps the
    queue and marks the hold while an effort check runs."""
    bot, sess = _bot(mk_bot)
    sess.queue_prompt("hello", 1, "", 5)
    session_ops.mark_effort_switch_sent(sess, "high")
    bot._inject_prompt = AsyncMock(return_value=True)
    run_async(bot._drain_next_queued(sess))
    bot._inject_prompt.assert_not_awaited()
    assert sess.model_hold is True
