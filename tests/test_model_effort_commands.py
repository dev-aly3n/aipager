"""``/model`` and ``/effort`` in chat, their cards, and ``/<label> /effort``.

``/effort [session] [level]`` and ``/model [session] [model]`` show the
session's card or switch straight away through the per-session cores;
``new`` sets the chat's default for new sessions. ``/<label> /effort
<level>`` goes through the same switch (its refusals, its guard);
``/<label> /effort`` bare, or with anything else, and ``/<label> /model``
are typed into Claude Code as they are."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import preferences
from aipager.bot import model_effort, session_ops
from aipager.bot.session_ops import ModelSwitchOutcome
from aipager.state import Status

CHAT = 555
USER = 111


@pytest.fixture(autouse=True)
def _seams(monkeypatch):
    monkeypatch.setattr(session_ops, "effort_reread_models", set())
    monkeypatch.setattr("aipager.dtach.inject.is_alive", AsyncMock(return_value=True))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 1.0)
    # The confirmation runs as its own task; these tests look at what was typed.
    monkeypatch.setattr(model_effort, "_spawn", lambda coro: coro.close())


@pytest.fixture
def cbot(mk_bot):
    bot = mk_bot()
    bot._inject_prompt = AsyncMock(return_value=True)
    bot._authorize = AsyncMock(return_value=True)
    return bot


def _sess(bot, label, *, status=Status.IDLE, effort="medium", model_id="claude-opus-5-5"):
    sess = bot.registry.get_or_create(f"claude-{label}")
    sess.label = label
    sess.scope_chat_id = CHAT
    bot.registry.transition(sess.name, status)
    sess.model_name = "Opus 5.5"
    sess.model_id = model_id
    sess.effort_level = effort
    return sess


def _msg(mk_update, text):
    update = mk_update(text, chat_id=CHAT, user_id=USER)
    update.effective_chat.type = "private"
    update.message.reply_text = AsyncMock(return_value=MagicMock(message_id=901))
    return update


def _replies(update) -> list[str]:
    return [c.args[0] for c in update.message.reply_text.await_args_list]


def _typed(bot) -> list[str]:
    return [c.args[1] for c in bot._inject_prompt.await_args_list]


def test_effort_session_level_switches(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    u = _msg(mk_update, "/effort x1 high")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _typed(cbot) == ["/effort high"]
    assert "x1" in _replies(u)[0] and "effort high" in _replies(u)[0]


def test_effort_level_word_wins_and_session_named_high(cbot, mk_update, run_async):
    _sess(cbot, "high")
    u = _msg(mk_update, "/effort high high")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _typed(cbot) == ["/effort high"]
    assert cbot._inject_prompt.await_args.args[0].label == "high"


def test_effort_default_word_types_auto(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    run_async(cbot._handle_effort_cmd(_msg(mk_update, "/effort x1 default"), MagicMock()))
    assert _typed(cbot) == ["/effort auto"]


def test_effort_leftover_is_usage(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    u = _msg(mk_update, "/effort x1 x2 low")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _typed(cbot) == []
    assert _replies(u)[0].startswith("⚠️ /effort takes a session name and a level")


def test_bare_effort_shows_the_card(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    u = _msg(mk_update, "/effort")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    kwargs = u.message.reply_text.await_args.kwargs
    assert "is on effort medium" in _replies(u)[0]
    row = kwargs["reply_markup"].inline_keyboard[0]
    assert [b.text for b in row] == ["low", "✅ medium", "high", "xhigh", "max"]
    assert _typed(cbot) == []


def test_several_sessions_ask_which(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    _sess(cbot, "x2")
    u = _msg(mk_update, "/effort high")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _replies(u)[0] == "Which session to switch to effort high?"
    assert _typed(cbot) == []


def test_a_refused_session_says_why_and_types_nothing(cbot, mk_update, run_async):
    _sess(cbot, "x1", status=Status.BUSY)
    u = _msg(mk_update, "/effort x1 low")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _typed(cbot) == []
    assert "change the effort when this turn ends" in _replies(u)[0]


def test_someone_who_may_not_prompt_is_refused(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    cbot._can_prompt_user = MagicMock(return_value=False)
    u = _msg(mk_update, "/effort x1 low")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _typed(cbot) == []
    assert _replies(u)[0] == "You can't change this session."


def test_another_members_message_waiting_refuses(cbot, mk_update, run_async, monkeypatch):
    _sess(cbot, "x1")
    monkeypatch.setattr(model_effort, "mixed_sender_outstanding_for", lambda s, u: True)
    u = _msg(mk_update, "/effort x1 low")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert _typed(cbot) == []
    assert "change the effort after it" in _replies(u)[0]


def test_unknown_session_name(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    u = _msg(mk_update, "/effort zz low")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert "No live session named <b>zz</b>" in _replies(u)[0]


def test_effort_new_sets_the_default(cbot, mk_update, run_async):
    u = _msg(mk_update, "/effort new xhigh")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert preferences.get_new_session_defaults(CHAT).effort == "xhigh"
    run_async(cbot._handle_effort_cmd(_msg(mk_update, "/effort new default"), MagicMock()))
    assert preferences.get_new_session_defaults(CHAT).effort == ""


def test_effort_new_in_a_group_needs_an_admin(cbot, mk_update, run_async):
    cbot._is_admin = MagicMock(return_value=False)
    u = mk_update("/effort new low", chat_id=-100, user_id=USER)
    u.message.reply_text = AsyncMock()
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert preferences.get_new_session_defaults(-100).effort == ""
    assert "Only an admin" in _replies(u)[0]


def test_model_session_model_switches_through_the_core(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    cbot._switch_model_core = AsyncMock(return_value=ModelSwitchOutcome(
        ok=True, reason="sent", label="x1", previous_model="Opus 5.5"))
    u = _msg(mk_update, "/model x1 sonnet")
    run_async(cbot._handle_model_cmd(u, MagicMock()))
    assert cbot._switch_model_core.await_args.args[1] == "sonnet"


def test_model_new_default_and_unlisted(cbot, mk_update, run_async):
    preferences.set_new_session_default(CHAT, "model", "Opus")
    run_async(cbot._handle_model_cmd(_msg(mk_update, "/model new default"), MagicMock()))
    assert preferences.get_new_session_defaults(CHAT).model == ""
    u = _msg(mk_update, "/model new claude-x-9")
    run_async(cbot._handle_model_cmd(u, MagicMock()))
    assert "is not on the model list" in _replies(u)[0]
    run_async(cbot._handle_model_cmd(_msg(mk_update, "/model new opus"), MagicMock()))
    assert preferences.get_new_session_defaults(CHAT).model == "Opus"


def test_model_default_word_is_not_a_session_switch(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    cbot._switch_model_core = AsyncMock()
    u = _msg(mk_update, "/model x1 default")
    run_async(cbot._handle_model_cmd(u, MagicMock()))
    cbot._switch_model_core.assert_not_awaited()


def test_bare_model_shows_the_card(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    u = _msg(mk_update, "/model")
    run_async(cbot._handle_model_cmd(u, MagicMock()))
    assert "is on Opus 5.5" in _replies(u)[0]
    texts = [b.text for row in u.message.reply_text.await_args.kwargs["reply_markup"]
             .inline_keyboard for b in row]
    assert "⚡ Effort ›" in texts


# ---- /<label> /effort ---------------------------------------------------------------

def test_label_route_effort_level_uses_core(cbot, mk_update, run_async):
    _sess(cbot, "x1", status=Status.BUSY)
    cbot._direct_send = AsyncMock()
    u = _msg(mk_update, "/x1 /effort low")
    run_async(cbot._handle_message(u, MagicMock()))
    cbot._direct_send.assert_not_awaited()
    assert _typed(cbot) == []
    assert "change the effort when this turn ends" in _replies(u)[0]


def test_label_route_effort_level_switches_an_idle_session(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    cbot._direct_send = AsyncMock()
    run_async(cbot._handle_message(_msg(mk_update, "/x1 /effort low"), MagicMock()))
    cbot._direct_send.assert_not_awaited()
    assert _typed(cbot) == ["/effort low"]


@pytest.mark.parametrize("text", ["/x1 /effort", "/x1 /effort ultracode on",
                                  "/x1 /model sonnet", "/x1 /effort low please"])
def test_label_route_bare_effort_raw(cbot, mk_update, run_async, text):
    _sess(cbot, "x1")
    cbot._direct_send = AsyncMock()
    run_async(cbot._handle_message(_msg(mk_update, text), MagicMock()))
    cbot._direct_send.assert_awaited_once()
    assert cbot._direct_send.await_args.args[2] == text.split(" ", 1)[1]


# ---- the cards' taps --------------------------------------------------------------------

def _tap(bot, run_async, sess, verb, user_id=USER):
    from aipager.bot import session_parity
    query = MagicMock()
    query.answer = AsyncMock()
    query.from_user = MagicMock(id=user_id)
    query.message = MagicMock(message_id=950)
    query.message.edit_text = AsyncMock()
    query.edit_message_text = AsyncMock()
    update = MagicMock()
    update.callback_query = query
    update.effective_chat = MagicMock(id=CHAT)
    update.effective_user = MagicMock(id=user_id)
    cb = session_parity.session_cb(bot, CHAT, sess, verb)
    name, action = session_parity.resolve_short_cb(bot, CHAT, "_", cb[2:])
    handled = run_async(model_effort.handle_callback(bot, update, query, name, action))
    return handled, query


def test_a_level_tap_switches(cbot, run_async):
    sess = _sess(cbot, "x1")
    handled, query = _tap(cbot, run_async, sess, f"effhigh{sess.turn_key}")
    assert handled and _typed(cbot) == ["/effort high"]


def test_a_level_tap_from_another_turn_redraws(cbot, run_async):
    sess = _sess(cbot, "x1")
    handled, query = _tap(cbot, run_async, sess, f"effhigh{sess.turn_key + 1}")
    assert handled and _typed(cbot) == []
    query.edit_message_text.assert_awaited()


def test_a_level_tap_by_someone_who_may_not_prompt(cbot, run_async):
    sess = _sess(cbot, "x1")
    cbot._can_prompt_user = MagicMock(return_value=False)
    handled, query = _tap(cbot, run_async, sess, f"efflow{sess.turn_key}")
    assert handled and _typed(cbot) == []
    assert query.answer.await_args.args[0] == "You can't change this session."


def test_the_card_taps_are_gated(cbot):
    from aipager.bot import tap_gate
    assert tap_gate.required_capability("x", "effcard") == tap_gate.VIEW
    assert tap_gate.required_capability("x", "effhigh123") == tap_gate.PROMPT
    assert tap_gate.required_capability("x", "mdl2k123") == tap_gate.PROMPT


def test_menu_has_the_model_and_effort_row(cbot):
    from aipager.bot import session_parity
    sess = _sess(cbot, "x1")
    _text, kb = session_parity._render_session_menu(cbot, CHAT, sess)
    texts = [b.text for row in kb.inline_keyboard for b in row]
    assert "🧠 Model and effort" in texts


def test_commands_are_registered_and_listed():
    from aipager.bot import lifecycle
    names = [n for n, _m in lifecycle._CMD_DESCRIPTIONS]
    assert "model" in names and "effort" in names
    from aipager.dtach.inject import _RESERVED
    assert {"model", "effort"} <= _RESERVED
    from aipager.policy_snapshot import LOCAL_COMMANDS
    assert "/effort" in LOCAL_COMMANDS


# ---- a typed claude-... model is validated before the core (rev-iter1-005) ----

@pytest.mark.parametrize("word, reason", [
    ("claude-" + "x" * 200, "must be 128 characters or fewer"),
    ("claude-opus;rm", "Use one of the listed models"),
])
def test_a_bad_typed_model_is_refused_with_the_reason(cbot, mk_update, run_async,
                                                      word, reason):
    _sess(cbot, "x1")
    cbot._switch_model_core = AsyncMock()
    u = _msg(mk_update, f"/model x1 {word}")
    run_async(cbot._handle_model_cmd(u, MagicMock()))
    cbot._switch_model_core.assert_not_awaited()
    assert reason in _replies(u)[0]


def test_a_good_typed_model_id_reaches_the_core(cbot, mk_update, run_async):
    _sess(cbot, "x1")
    cbot._switch_model_core = AsyncMock(return_value=ModelSwitchOutcome(
        ok=True, reason="sent", label="x1", previous_model="Opus 5.5"))
    u = _msg(mk_update, "/model x1 claude-opus-4-5")
    run_async(cbot._handle_model_cmd(u, MagicMock()))
    assert cbot._switch_model_core.await_args.args[1] == "claude-opus-4-5"


# ---- review nits ----

def test_effort_new_with_the_same_value_offers_nothing(cbot, mk_update, run_async):
    """Only a change is offered to the running sessions (as on the screen and
    in the Mini App)."""
    _sess(cbot, "x1")
    preferences.set_new_session_default(CHAT, "effort", "high")
    u = _msg(mk_update, "/effort new high")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    markup = u.message.reply_text.await_args.kwargs.get("reply_markup")
    datas = [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []
    assert not any(d.startswith("_:set:ns:run:") for d in datas)


def test_an_ended_named_session_is_named_in_the_reply(cbot, mk_update, run_async):
    """Review nit: an ended x2 is named, not "No live sessions here" (the
    name matches no live session, so it is answered as an unknown name)."""
    _sess(cbot, "x1")
    gone = _sess(cbot, "x2")
    cbot.registry.transition(gone.name, Status.GONE)
    u = _msg(mk_update, "/effort x2")
    run_async(cbot._handle_effort_cmd(u, MagicMock()))
    assert "No live session named <b>x2</b>" in _replies(u)[0]
