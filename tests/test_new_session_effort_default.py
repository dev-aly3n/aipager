"""The chat's effort for new sessions (/settings -> 🆕 New sessions -> ⚡).

Stored per chat beside the model default (``new_session_effort``), one of
Claude Code's five levels or "" for its own default; /new and the Mini App
start a session with it (``--effort``), the session remembers it
(``launch_effort``), and the screen draws the levels as one row."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import preferences
from aipager.bot import new_flow

CHAT = 555
OWNER = 111


def test_the_effort_default_validates_and_clears():
    with pytest.raises(ValueError):
        preferences.set_new_session_default(CHAT, "effort", "auto")
    with pytest.raises(ValueError):
        preferences.set_new_session_default(CHAT, "effort", "-x")
    preferences.set_new_session_default(CHAT, "effort", "xhigh")
    assert preferences.get_new_session_defaults(CHAT).effort == "xhigh"
    preferences.set_new_session_default(CHAT, "effort", "")
    assert preferences.get_new_session_defaults(CHAT).effort == ""


def test_a_stored_value_of_the_wrong_shape_reads_as_unset():
    store = preferences._ensure_loaded()
    store[str(CHAT)] = {"new_session_effort": "ultracode"}
    assert preferences.get_new_session_defaults(CHAT).effort == ""


def test_resolve_carries_the_effort(mk_bot):
    bot = mk_bot()
    bot._is_admin_user = MagicMock(return_value=True)
    assert new_flow.resolve_new_session_settings(bot, CHAT, OWNER)["effort"] is None
    preferences.set_new_session_default(CHAT, "effort", "high")
    assert new_flow.resolve_new_session_settings(bot, CHAT, OWNER)["effort"] == "high"


def test_create_session_launches_with_it_and_remembers_it(mk_bot, run_async, monkeypatch):
    bot = mk_bot()
    launch = AsyncMock(return_value=(True, ""))
    monkeypatch.setattr("aipager.dtach.inject.launch_session", launch)
    bot._update_bot_commands = AsyncMock()
    bot._maybe_update_bot_name = AsyncMock()
    name, err = run_async(bot.create_session("x1", scope_chat_id=CHAT, mode="auto",
                                             effort="low"))
    assert name and not err
    assert launch.await_args.kwargs["effort"] == "low"
    assert bot.registry.get(name).launch_effort == "low"


def test_the_name_card_starts_the_session_with_it(mk_bot, mk_update, run_async):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock()
    bot._is_admin_user = MagicMock(return_value=True)
    got = {}

    async def create(label, **kw):
        got.update(kw)
        sess = bot.registry.get_or_create(f"claude-{label}")
        sess.label = label
        return sess.name, ""
    bot.create_session = create
    preferences.set_new_session_default(CHAT, "effort", "max")

    def msg(text):
        update = mk_update(text, chat_id=CHAT, user_id=OWNER, message_id=77)
        update.effective_chat.type = "private"
        update.message.reply_text = AsyncMock(return_value=MagicMock(message_id=900))
        return update
    run_async(new_flow.start_wizard(bot, msg("/new"), MagicMock()))
    run_async(new_flow.maybe_handle_text(bot, msg("x9"), MagicMock(), "x9"))
    assert got.get("effort") == "max"


def test_no_effort_default_passes_no_effort(mk_bot, mk_update, run_async):
    """Stand-ins of create_session without the keyword keep working: it is
    passed only when the chat has an effort default."""
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock()
    bot._is_admin_user = MagicMock(return_value=True)
    got = {}

    async def create(label, *, scope_chat_id, mode, cwd=None, driver_user_id=None,
                     model=None):
        got["called"] = True
        sess = bot.registry.get_or_create(f"claude-{label}")
        sess.label = label
        return sess.name, ""
    bot.create_session = create

    def msg(text):
        update = mk_update(text, chat_id=CHAT, user_id=OWNER, message_id=77)
        update.effective_chat.type = "private"
        update.message.reply_text = AsyncMock(return_value=MagicMock(message_id=900))
        return update
    run_async(new_flow.start_wizard(bot, msg("/new"), MagicMock()))
    run_async(new_flow.maybe_handle_text(bot, msg("x9"), MagicMock(), "x9"))
    assert got.get("called")


def test_the_effort_view_is_one_row_of_five(mk_bot):
    bot = mk_bot()
    preferences.set_new_session_default(CHAT, "effort", "high")
    text, kb = new_flow.render_new_session_defaults(bot, CHAT, view="effort")
    rows = kb.inline_keyboard
    assert [b.text for b in rows[0]] == ["low", "medium", "✅ high", "xhigh", "max"]
    assert [b.callback_data for b in rows[0]] == [
        f"_:set:ns:effort:{lvl}" for lvl in ("low", "medium", "high", "xhigh", "max")]
    assert rows[1][0].callback_data == "_:set:ns:effort:default"
    assert "Effort for new sessions" in text


def test_the_root_screen_shows_the_effort(mk_bot):
    bot = mk_bot()
    text, kb = new_flow.render_new_session_defaults(bot, CHAT)
    assert "Effort: Claude Code&#x27;s default" in text
    assert "_:set:ns:effort" in [b.callback_data for row in kb.inline_keyboard for b in row]
