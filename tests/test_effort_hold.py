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


# ---- a dialog the switch could not cancel keeps the messages (rev-iter1-004) ----

def _dialog_left_open(mk_bot, monkeypatch):
    """An effort switch typed into an idle session; Claude Code's record
    then shows a dialog the switch may not cancel (a hook came after the
    write), with a message held meanwhile."""
    bot, sess = _bot(mk_bot)
    del bot._settle_model_hold          # the real hold release
    stamp = time.monotonic()
    session_ops.mark_effort_switch_sent(sess, "high")
    sess.effort_write_at = stamp
    sess.last_hook_at = stamp + 0.1     # something happened since the write
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: stamp)
    entry = {"pid": 4242, "status": "waiting", "waitingFor": "dialog open",
             "statusAt": sess.effort_typed_wall + 0.2}
    monkeypatch.setattr(term_dialog, "fresh_record", AsyncMock(return_value=entry))
    sess.queue_prompt("hello", 1, "", 5)
    sess.model_hold = True
    bot._drain_next_queued = AsyncMock()
    return bot, sess, entry


def test_a_dialog_left_open_keeps_the_held_messages(mk_bot, monkeypatch, run_async):
    bot, sess, _entry = _dialog_left_open(mk_bot, monkeypatch)
    result, _ = run_async(bot._confirm_effort_switch(sess, user_id=None, chat_id=None,
                                                     timeout=0.05))
    assert result.code == "unconfirmed"
    # Taken on record at once, not at the monitor's next scan...
    assert sess.terminal_dialog_open()
    # ...so nothing held is typed into it, and the hold stays.
    bot._drain_next_queued.assert_not_awaited()
    assert sess.model_hold is True and sess.pending_queue


def test_a_dialog_left_open_gets_its_note(mk_bot, monkeypatch, run_async):
    """The switch is over, so it no longer owns the opening: the terminal
    dialog's "waiting on a question" note is due."""
    bot, sess, entry = _dialog_left_open(mk_bot, monkeypatch)
    run_async(bot._confirm_effort_switch(sess, user_id=None, chat_id=None, timeout=0.05))
    assert not sess.effort_switch_pending()
    assert term_dialog.card_due(sess, entry["statusAt"] + 5) is True


def test_the_hold_goes_once_that_dialog_is_gone(mk_bot, monkeypatch, run_async):
    bot, sess, _entry = _dialog_left_open(mk_bot, monkeypatch)
    run_async(bot._confirm_effort_switch(sess, user_id=None, chat_id=None, timeout=0.05))
    term_dialog.close(sess, time.monotonic())
    run_async(bot._settle_model_hold(sess))
    bot._drain_next_queued.assert_awaited_once_with(sess)


def test_control_no_dialog_releases_the_hold(mk_bot, monkeypatch, run_async):
    """With the record idle, the same unconfirmed switch sends the held
    message on (the tests above fail for their own reason)."""
    bot, sess, entry = _dialog_left_open(mk_bot, monkeypatch)
    monkeypatch.setattr(term_dialog, "fresh_record", AsyncMock(return_value={
        **entry, "status": "idle"}))
    run_async(bot._confirm_effort_switch(sess, user_id=None, chat_id=None, timeout=0.05))
    assert not sess.terminal_dialog_open()
    bot._drain_next_queued.assert_awaited_once_with(sess)
