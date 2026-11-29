"""``_switch_effort_core`` types exactly ``/effort <level>`` into a ready
session and nothing after it, re-checks the refusal after its liveness
probe (a turn can start meanwhile), and leaves nothing pending when the
send fails. ``already`` types nothing and is ok."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from aipager.bot import session_ops
from aipager.state import Status


@pytest.fixture(autouse=True)
def _no_learned(monkeypatch):
    monkeypatch.setattr(session_ops, "effort_reread_models", set())


def _setup(mk_bot, monkeypatch, *, alive=True, sent=True):
    bot = mk_bot()
    sess = bot.registry.get_or_create("claude-x1")
    sess.label = "x1"
    sess.status = Status.IDLE
    sess.model_name = "Opus 5.5"
    sess.model_id = "claude-opus-5-5"
    sess.effort_level = "medium"
    bot._inject_prompt = AsyncMock(return_value=sent)
    monkeypatch.setattr("aipager.dtach.inject.is_alive", AsyncMock(return_value=alive))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda name: 42.0)
    return bot, sess


def test_types_exact_command_nothing_after(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    out = run_async(bot._switch_effort_core(sess, "high", driver_user_id=7))
    assert out.ok and out.reason == "sent" and out.previous_effort == "medium"
    bot._inject_prompt.assert_awaited_once()
    args, kwargs = bot._inject_prompt.await_args
    assert args[1] == "/effort high"
    assert kwargs.get("driver_user_id") == 7
    assert sess.effort_switch_pending() and sess.effort_check_running()
    assert sess.effort_write_at == 42.0


def test_rechecks_after_liveness_await(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)

    async def alive_but_turn_started(_name):
        sess.status = Status.BUSY
        return True
    monkeypatch.setattr("aipager.dtach.inject.is_alive", alive_but_turn_started)
    out = run_async(bot._switch_effort_core(sess, "high"))
    assert not out.ok and out.reason == "busy"
    bot._inject_prompt.assert_not_awaited()
    assert not sess.effort_switch_pending()


def test_already_types_nothing(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    out = run_async(bot._switch_effort_core(sess, "medium"))
    assert out.ok and out.reason == "already"
    bot._inject_prompt.assert_not_awaited()


def test_a_refused_session_is_not_typed_into(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    sess.model_id = "gpt-5"
    out = run_async(bot._switch_effort_core(sess, "high"))
    assert not out.ok and out.reason == "needs_reread"
    bot._inject_prompt.assert_not_awaited()


def test_a_dead_socket_is_not_live(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch, alive=False)
    out = run_async(bot._switch_effort_core(sess, "high"))
    assert out.reason == "not_live"
    bot._inject_prompt.assert_not_awaited()


def test_a_failed_send_leaves_nothing_pending(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch, sent=False)
    out = run_async(bot._switch_effort_core(sess, "high"))
    assert not out.ok and out.reason == "send_failed"
    assert not sess.effort_switch_pending()
    assert not sess.model_check_running()


def test_an_unknown_level_is_refused_before_anything(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    out = run_async(bot._switch_effort_core(sess, "ultracode"))
    assert not out.ok
    bot._inject_prompt.assert_not_awaited()


def test_a_parked_session_is_refused(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    sess.parked_job = "job-1"
    out = run_async(bot._switch_effort_core(sess, "high"))
    assert out.reason == "parked"
    bot._inject_prompt.assert_not_awaited()


def test_a_confirmed_switch_is_kept_for_a_relaunch(mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    monkeypatch.setattr(session_ops, "_sleep", _fast_sleep)
    monkeypatch.setattr("aipager.term_dialog.fresh_record", AsyncMock(return_value=None))
    run_async(bot._switch_effort_core(sess, "high"))

    async def flow():
        import time
        sess.effort_level = "high"
        sess.effort_reported_at = time.monotonic()
        return await bot._confirm_effort_switch(sess, user_id=None, chat_id=None,
                                                timeout=0.2)
    result, _saved = run_async(flow())
    assert result.code == "switched"
    assert sess.launch_effort == "high"
    assert not sess.effort_switch_pending()


async def _fast_sleep(_secs):
    import asyncio as _a
    await _a.sleep(0)


# ---- a model switch never types into an effort switch's window (rev-iter1-001) ----

def test_a_model_switch_is_refused_while_an_effort_switch_is_pending(
        mk_bot, monkeypatch, run_async):
    """The one rule every model surface uses (``model_switch_refusal``):
    while a typed ``/effort`` is unaccounted for, Claude Code's "Change
    effort level?" may be up, and ``/model x`` plus Enter would answer it."""
    from aipager.miniapp.sessions import EFFORT_SWITCH_PENDING_REASON

    bot, sess = _setup(mk_bot, monkeypatch)
    session_ops.mark_effort_switch_sent(sess, "high")
    assert session_ops.model_switch_refusal(sess) == (
        "switch_pending", EFFORT_SWITCH_PENDING_REASON)
    out = run_async(bot._switch_model_core(sess, "sonnet", driver_user_id=7))
    assert (out.ok, out.reason) == (False, "switch_pending")
    bot._inject_prompt.assert_not_awaited()
    # Accounted for: the model may be switched again.
    session_ops.clear_effort_switch_pending(sess)
    assert session_ops.model_switch_refusal(sess) is None


def test_an_effort_switch_is_refused_while_a_model_switch_is_pending(
        mk_bot, monkeypatch, run_async):
    bot, sess = _setup(mk_bot, monkeypatch)
    monkeypatch.setattr("aipager.dtach.model_switch_marker.write_marker",
                        lambda *a, **k: True)
    session_ops.mark_model_switch_sent(sess, "sonnet")
    out = run_async(bot._switch_effort_core(sess, "high", driver_user_id=7))
    assert (out.ok, out.reason) == (False, "switch_pending")
    bot._inject_prompt.assert_not_awaited()


def test_the_model_refusal_during_an_effort_switch_says_so_in_each_language():
    """Chosen by the refusal's own key, not the model-pending sentence
    (which points at the "Switch model?" question)."""
    from aipager import i18n
    from aipager.miniapp.sessions import (
        EFFORT_SWITCH_PENDING_REASON,
        MODEL_SWITCH_PENDING_REASON,
    )

    tr = i18n.get("de")
    got = session_ops.model_refusal_text(tr, "switch_pending", EFFORT_SWITCH_PENDING_REASON)
    assert got == tr.text(EFFORT_SWITCH_PENDING_REASON)
    assert got != tr.text(MODEL_SWITCH_PENDING_REASON)


def test_the_models_keyboard_types_nothing_during_an_effort_switch(
        mk_bot, monkeypatch, run_async, mk_update):
    """The chat's Models keyboard (``_send_command``) uses the same rule."""
    bot, sess = _setup(mk_bot, monkeypatch)
    bot._target = lambda update: sess
    session_ops.mark_effort_switch_sent(sess, "high")
    update = mk_update("Sonnet")
    run_async(bot._send_command(update, "/model sonnet"))
    bot._inject_prompt.assert_not_awaited()
