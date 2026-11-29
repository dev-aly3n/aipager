"""The chat's new-session default and "also switch the running sessions".

The default is stored first, on every surface, and storing it never
switches a running session. With sessions running, an offer follows: "New
sessions only" or "Switch running sessions too". For the model, "too"
only draws a warning (a cache re-read per session); only its confirm,
by the same person, still allowed, within 10 minutes, with the default
unchanged, switches. Each session then goes through its own core with its
own refusals, and gets a line in the report; a failure never stops the
loop, and one apply per chat runs at a time.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import preferences
from aipager.bot import model_effort, new_flow, session_ops
from aipager.bot.session_ops import ApplyResult, EffortSwitchOutcome, ModelSwitchOutcome
from aipager.config import MODEL_CHOICES
from aipager.state import Status

CHAT = 555
OWNER = 111
OTHER = 222


@pytest.fixture
def abot(mk_bot):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock()
    bot._is_admin_user = MagicMock(return_value=True)
    bot._switch_model_core = AsyncMock(side_effect=lambda s, m, **k: ModelSwitchOutcome(
        ok=True, reason="sent", label=s.label, previous_model="Sonnet 5"))
    bot._switch_effort_core = AsyncMock(side_effect=lambda s, lvl, **k: EffortSwitchOutcome(
        ok=True, reason="sent", label=s.label, previous_effort="medium"))
    bot._confirm_model_apply = AsyncMock(side_effect=lambda s, *a: ApplyResult(
        s.label, "switched", now="Opus 5.5"))
    bot._confirm_effort_apply = AsyncMock(side_effect=lambda s, *a: ApplyResult(
        s.label, "switched", now="high"))
    return bot


def _live(bot, *labels, status=Status.IDLE):
    out = []
    for label in labels:
        sess = bot.registry.get_or_create(f"claude-{label}")
        sess.label = label
        sess.scope_chat_id = CHAT
        bot.registry.transition(sess.name, status)
        out.append(sess)
    return out


@pytest.fixture
def mk_cb():
    def _mk(*, user_id=OWNER, chat_id=CHAT, message_id=900):
        query = MagicMock()
        query.answer = AsyncMock()
        query.message = MagicMock()
        query.message.message_id = message_id
        query.from_user = MagicMock()
        query.from_user.id = user_id
        update = MagicMock()
        update.callback_query = query
        update.effective_user = MagicMock()
        update.effective_user.id = user_id
        update.effective_chat = MagicMock()
        update.effective_chat.id = chat_id
        update.message = None
        return update, query
    return _mk


def _edit(bot) -> dict:
    return bot._app.bot.edit_message_text.await_args.kwargs


def _cbs(kb) -> list[str]:
    return [b.callback_data for row in kb.inline_keyboard for b in row]


def _tap(bot, run_async, update, query, data):
    assert data.startswith("_:")
    run_async(new_flow.handle_callback(bot, update, query, "_", data[2:]))


def _opus_idx():
    return next(i for i, (lbl, _c) in enumerate(MODEL_CHOICES) if lbl == "Opus")


def _offer_token(bot) -> str:
    cbs = _cbs(_edit(bot)["reply_markup"])
    run = next(c for c in cbs if c.startswith("_:set:ns:run:"))
    return run.rsplit(":", 1)[1]


# ---- storing never switches ------------------------------------------------------

def test_new_only_never_switches(abot, mk_cb, run_async, mk_update):
    """Every chat surface that sets a default: the screen (model, effort)
    and /model new, /effort new. Stored, offered, never switched."""
    _live(abot, "x1", "x2")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    assert preferences.get_new_session_defaults(CHAT).model == "Opus"
    assert "Switch the 2 running sessions too?" in _edit(abot)["text"]
    _tap(abot, run_async, update, query, "_:set:ns:effort:high")
    assert preferences.get_new_session_defaults(CHAT).effort == "high"
    for text in ("/model new sonnet", "/effort new low"):
        u = mk_update(text, chat_id=CHAT, user_id=OWNER)
        u.effective_chat.type = "private"
        handler = (model_effort.handle_model_cmd if text.startswith("/model")
                   else model_effort.handle_effort_cmd)
        run_async(handler(abot, u))
    assert preferences.get_new_session_defaults(CHAT).model == "Sonnet"
    assert preferences.get_new_session_defaults(CHAT).effort == "low"
    abot._switch_model_core.assert_not_awaited()
    abot._switch_effort_core.assert_not_awaited()


def test_new_sessions_only_switches_nothing(abot, mk_cb, run_async):
    _live(abot, "x1")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    _tap(abot, run_async, update, query, f"_:set:ns:only:{_offer_token(abot)}")
    abot._switch_model_core.assert_not_awaited()
    assert "Only new sessions get it." in _edit(abot)["text"]


def test_no_offer_without_running_sessions(abot, mk_cb, run_async):
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    assert not any(c.startswith("_:set:ns:run:") for c in _cbs(_edit(abot)["reply_markup"]))


def test_no_offer_for_default_model(abot, mk_cb, run_async):
    _live(abot, "x1")
    preferences.set_new_session_default(CHAT, "model", "Opus")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, "_:set:ns:model:default")
    assert not any(c.startswith("_:set:ns:run:") for c in _cbs(_edit(abot)["reply_markup"]))


# ---- the model's warning -------------------------------------------------------------

def test_model_run_only_renders_the_warning(abot, mk_cb, run_async):
    _live(abot, "x1", "x2")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    token = _offer_token(abot)
    _tap(abot, run_async, update, query, f"_:set:ns:run:{token}")
    edit = _edit(abot)
    assert edit["text"].startswith("⚠️ <b>This uses a lot of tokens</b>")
    assert "without the prompt cache" in edit["text"]
    go = edit["reply_markup"].inline_keyboard[0][0]
    assert go.callback_data == f"_:set:ns:runok:{token}"
    assert go.text == "⚠️ Switch 2 sessions"
    assert go.api_kwargs.get("style") == "danger" or getattr(go, "style", None) == "danger"
    abot._switch_model_core.assert_not_awaited()


def _warned(abot, mk_cb, run_async):
    _live(abot, "x1", "x2")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    token = _offer_token(abot)
    _tap(abot, run_async, update, query, f"_:set:ns:run:{token}")
    return token


def test_runok_after_the_warning_switches_and_reports(abot, mk_cb, run_async):
    token = _warned(abot, mk_cb, run_async)
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    assert abot._switch_model_core.await_count == 2
    text = _edit(abot)["text"]
    assert "✅ x1: now Opus 5.5" in text and "✅ x2: now Opus 5.5" in text


def test_runok_without_warning_switches_nothing(abot, mk_cb, run_async):
    _live(abot, "x1")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    token = _offer_token(abot)
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    abot._switch_model_core.assert_not_awaited()
    assert "out of date" in query.answer.await_args.args[0]


def test_runok_from_another_person_switches_nothing(abot, mk_cb, run_async):
    token = _warned(abot, mk_cb, run_async)
    update, query = mk_cb(user_id=OTHER)
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    abot._switch_model_core.assert_not_awaited()


def test_runok_after_ten_minutes_switches_nothing(abot, mk_cb, run_async):
    token = _warned(abot, mk_cb, run_async)
    abot._ns_apply_offers[CHAT][token]["created"] = time.monotonic() - 601
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    abot._switch_model_core.assert_not_awaited()


def test_runok_by_a_non_admin_in_a_group_switches_nothing(abot, mk_cb, run_async):
    # The offer was made to OWNER in the group; OWNER is no longer an admin.
    _live(abot, "x1")
    abot.registry.get("claude-x1").scope_chat_id = -100
    preferences.set_new_session_default(-100, "model", "Opus")
    offer = model_effort.offer_running(abot, -100, OWNER, "model", "Opus")
    assert offer is not None
    token = next(iter(abot._ns_apply_offers[-100]))
    abot._ns_apply_offers[-100][token]["warned"] = True
    abot._is_admin = MagicMock(return_value=False)
    update, query = mk_cb(chat_id=-100)
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    abot._switch_model_core.assert_not_awaited()


def test_runok_with_a_changed_default_switches_nothing(abot, mk_cb, run_async):
    token = _warned(abot, mk_cb, run_async)
    preferences.set_new_session_default(CHAT, "model", "Sonnet")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    abot._switch_model_core.assert_not_awaited()


# ---- effort applies at once ----------------------------------------------------------------

def test_effort_run_applies_with_no_warning(abot, mk_cb, run_async):
    _live(abot, "x1")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, "_:set:ns:effort:high")
    _tap(abot, run_async, update, query, f"_:set:ns:run:{_offer_token(abot)}")
    abot._switch_effort_core.assert_awaited_once()
    assert abot._switch_effort_core.await_args.args[1] == "high"
    text = _edit(abot)["text"]
    assert "✅ x1: now high" in text
    assert "Each session uses the new effort from its next message." in text


def test_effort_default_run_types_auto(abot, mk_cb, run_async):
    _live(abot, "x1")
    preferences.set_new_session_default(CHAT, "effort", "high")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, "_:set:ns:effort:default")
    _tap(abot, run_async, update, query, f"_:set:ns:run:{_offer_token(abot)}")
    assert abot._switch_effort_core.await_args.args[1] == "auto"


# ---- the apply itself -----------------------------------------------------------------------

def test_apply_skips_with_reasons_and_continues(abot, run_async, monkeypatch):
    x1, x2, x3, x4, x5 = _live(abot, "x1", "x2", "x3", "x4", "x5")
    x2.parked_job = "job-1"
    monkeypatch.setattr("aipager.bot.transport.mixed_sender_outstanding_for",
                        lambda sess, uid: sess.label == "x3")

    def core(sess, level, **k):
        if sess.label == "x4":
            raise RuntimeError("boom")
        if sess.label == "x5":
            return EffortSwitchOutcome(ok=False, reason="busy", label="x5")
        return EffortSwitchOutcome(ok=True, reason="sent", label=sess.label)
    abot._switch_effort_core = AsyncMock(side_effect=core)
    results = run_async(abot._apply_default_to_running(CHAT, OWNER, "effort", "high"))
    got = {r.label: (r.result, r.reason) for r in results}
    assert got == {"x1": ("switched", ""), "x2": ("skipped", "parked"),
                   "x3": ("skipped", "other_sender"), "x4": ("skipped", "send_failed"),
                   "x5": ("skipped", "busy")}


@pytest.mark.parametrize("reason", ["busy", "prompt_open", "not_live", "no_effort",
                                    "needs_reread", "unknown", "switch_pending"])
def test_apply_reports_each_refusal(abot, run_async, reason):
    _live(abot, "x1")
    abot._switch_effort_core = AsyncMock(return_value=EffortSwitchOutcome(
        ok=False, reason=reason, label="x1"))
    (r,) = run_async(abot._apply_default_to_running(CHAT, OWNER, "effort", "low"))
    assert (r.result, r.reason) == ("skipped", reason)
    line = model_effort.render_report(__import__("aipager").i18n.get("en"), "effort", "low",
                                      [r])
    assert "⏭ x1:" in line


def test_apply_no_permission(abot, run_async):
    _live(abot, "x1")
    abot._can_prompt_user = MagicMock(return_value=False)
    (r,) = run_async(abot._apply_default_to_running(CHAT, OWNER, "model", "Opus"))
    assert (r.result, r.reason) == ("skipped", "no_permission")
    abot._switch_model_core.assert_not_awaited()


def test_apply_ignores_ended_sessions_and_other_chats(abot, run_async):
    _live(abot, "x1")
    (gone,) = _live(abot, "x2")
    abot.registry.transition(gone.name, Status.GONE)
    other = abot.registry.get_or_create("claude-y1")
    other.label, other.scope_chat_id = "y1", 777
    abot.registry.transition(other.name, Status.IDLE)
    results = run_async(abot._apply_default_to_running(CHAT, OWNER, "model", "Opus"))
    assert [r.label for r in results] == ["x1"]


def test_apply_model_already_on_it(abot, run_async):
    (x1,) = _live(abot, "x1")
    x1.launch_model = "opus"
    (r,) = run_async(abot._apply_default_to_running(CHAT, OWNER, "model", "Opus"))
    assert r.result == "already"
    abot._switch_model_core.assert_not_awaited()


def test_one_apply_per_chat(abot, mk_cb, run_async):
    _live(abot, "x1")
    model_effort._applying(abot).add(CHAT)
    assert run_async(model_effort.apply_and_report(abot, CHAT, OWNER, "effort", "high")) is None
    update, query = mk_cb()
    _tap(abot, run_async, update, query, "_:set:ns:effort:high")
    token = _offer_token(abot)
    edits = abot._app.bot.edit_message_text.await_count
    _tap(abot, run_async, update, query, f"_:set:ns:run:{token}")
    abot._switch_effort_core.assert_not_awaited()
    assert "already being switched" in query.answer.await_args.args[0]
    # Refused before anything changed: the offer card is not turned into
    # "Switching ..." and the offer stays usable once the other apply ends.
    assert abot._app.bot.edit_message_text.await_count == edits
    assert token in abot._ns_apply_offers[CHAT]
    model_effort._applying(abot).discard(CHAT)
    _tap(abot, run_async, update, query, f"_:set:ns:run:{token}")
    abot._switch_effort_core.assert_awaited_once()


def test_real_confirmations_gather(mk_bot, run_async, monkeypatch):
    """Without stand-ins for the confirmations: the effort apply ends in the
    core's own confirmation (here: the statusline reports the level)."""
    bot = mk_bot()
    (x1,) = _live(bot, "x1")
    x1.model_id, x1.effort_level = "claude-opus-5-5", "medium"
    bot._inject_prompt = AsyncMock(return_value=True)
    monkeypatch.setattr("aipager.dtach.inject.is_alive", AsyncMock(return_value=True))
    monkeypatch.setattr("aipager.term_dialog.fresh_record", AsyncMock(return_value=None))

    async def fast(_s):
        x1.effort_level = "high"
        x1.effort_reported_at = time.monotonic()
    monkeypatch.setattr(session_ops, "_sleep", fast)
    monkeypatch.setattr(session_ops, "effort_reread_models", set())
    (r,) = run_async(bot._apply_default_to_running(CHAT, OWNER, "effort", "high"))
    assert (r.result, r.now) == ("switched", "high")
    assert x1.launch_effort == "high"


# ---- each confirmation starts right after its own typing (rev-iter1-003) ----

def test_each_confirmation_starts_before_the_next_session_is_typed(abot, run_async):
    """The next session's typing (a liveness probe, the typing gate) must not
    eat into the previous one's confirmation window and hold."""
    import asyncio

    _live(abot, "x1", "x2")
    events = []

    async def core(sess, level, **k):
        await asyncio.sleep(0)          # the core's own awaits (is_alive, typing)
        await asyncio.sleep(0)
        events.append(f"type {sess.label}")
        return EffortSwitchOutcome(ok=True, reason="sent", label=sess.label)

    async def confirm(sess, *a):
        events.append(f"confirm {sess.label}")
        return ApplyResult(sess.label, "switched", now="high")
    abot._switch_effort_core = AsyncMock(side_effect=core)
    abot._confirm_effort_apply = AsyncMock(side_effect=confirm)
    results = run_async(abot._apply_default_to_running(CHAT, OWNER, "effort", "high"))
    assert events.index("confirm x1") < events.index("type x2")
    assert [(r.label, r.result) for r in results] == [("x1", "switched"),
                                                      ("x2", "switched")]


# ---- Claude Code's saved default is told in the report (rev-iter1-006) ----

def test_the_report_says_claude_code_saved_the_model_default(abot, mk_cb, run_async):
    abot._confirm_model_apply = AsyncMock(side_effect=lambda s, *a: ApplyResult(
        s.label, "switched", now="Opus 5.5", saved="opus"))
    token = _warned(abot, mk_cb, run_async)
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    text = _edit(abot)["text"]
    assert text.count("📌 Claude Code made it the default model for new sessions too.") == 1


def test_the_report_says_claude_code_saved_the_effort_default(abot, mk_cb, run_async):
    abot._confirm_effort_apply = AsyncMock(side_effect=lambda s, *a: ApplyResult(
        s.label, "switched", now="high", saved="high", saved_model="Opus 5.5"))
    _live(abot, "x1", "x2")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, "_:set:ns:effort:high")
    _tap(abot, run_async, update, query, f"_:set:ns:run:{_offer_token(abot)}")
    text = _edit(abot)["text"]
    line = "📌 Claude Code made high the default effort for Opus 5.5 in new sessions too."
    assert text.count(line) == 1


def test_no_saved_line_when_nothing_was_saved(abot, mk_cb, run_async):
    token = _warned(abot, mk_cb, run_async)
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    assert "📌" not in _edit(abot)["text"]


def test_the_apply_carries_what_the_confirmation_saved(mk_bot, run_async):
    """``_confirm_effort_apply`` keeps ``_confirm_effort_switch``'s saved level
    (it used to drop it)."""
    bot = mk_bot()
    (x1,) = _live(bot, "x1")
    x1.model_name = "Opus 5.5"
    bot._confirm_effort_switch = AsyncMock(return_value=(
        session_ops.EffortResult("switched", "high"), "high"))
    r = run_async(bot._confirm_effort_apply(x1, OWNER, CHAT))
    assert (r.result, r.saved, r.saved_model) == ("switched", "high", "Opus 5.5")


def test_the_model_apply_carries_what_was_saved(mk_bot, run_async, monkeypatch):
    bot = mk_bot()
    (x1,) = _live(bot, "x1")
    monkeypatch.setattr(session_ops, "await_model_change", AsyncMock(return_value="Opus 5.5"))
    monkeypatch.setattr(session_ops, "settle_default", AsyncMock(return_value="opus"))
    r = run_async(bot._confirm_model_apply(x1, "Sonnet 5", OWNER, CHAT))
    assert (r.result, r.saved) == ("switched", "opus")


# ---- the offer's buttons are its owner's (rev-iter1-007) ----

def test_new_sessions_only_by_another_person_changes_nothing(abot, mk_cb, run_async):
    _live(abot, "x1")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    token = _offer_token(abot)
    edits = abot._app.bot.edit_message_text.await_count
    other_update, other_query = mk_cb(user_id=OTHER)
    _tap(abot, run_async, other_update, other_query, f"_:set:ns:only:{token}")
    assert token in abot._ns_apply_offers[CHAT]
    assert abot._app.bot.edit_message_text.await_count == edits
    assert other_query.answer.await_args.args[0].startswith("This is ")


def test_new_sessions_only_by_a_non_admin_in_a_group_changes_nothing(abot, mk_cb, run_async):
    _live(abot, "x1")
    abot.registry.get("claude-x1").scope_chat_id = -100
    model_effort.offer_running(abot, -100, OWNER, "model", "Opus")
    token = next(iter(abot._ns_apply_offers[-100]))
    # Its own person, who is no longer an admin: only the settings rule stops it.
    abot._is_admin = MagicMock(return_value=False)
    update, query = mk_cb(chat_id=-100, user_id=OWNER)
    _tap(abot, run_async, update, query, f"_:set:ns:only:{token}")
    assert token in abot._ns_apply_offers[-100]
    assert "Only an admin" in query.answer.await_args.args[0]


def test_new_sessions_only_by_its_owner_ends_the_offer(abot, mk_cb, run_async):
    _live(abot, "x1")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:model:{_opus_idx()}")
    token = _offer_token(abot)
    _tap(abot, run_async, update, query, f"_:set:ns:only:{token}")
    assert token not in abot._ns_apply_offers[CHAT]


# ---- two offers confirmed at the same moment (rev-iter1-008) ----

def test_a_second_offer_confirmed_at_once_is_refused_untouched(abot, mk_cb, run_async):
    import asyncio

    _live(abot, "x1")
    preferences.set_new_session_default(CHAT, "effort", "high")
    model_effort.offer_running(abot, CHAT, OWNER, "effort", "high")
    model_effort.offer_running(abot, CHAT, OWNER, "effort", "high")
    tok1, tok2 = list(abot._ns_apply_offers[CHAT])
    gate = asyncio.Event()

    async def apply(*a, **k):
        await gate.wait()
        return [ApplyResult("x1", "switched", now="high")]
    abot._apply_default_to_running = apply
    u1, q1 = mk_cb(message_id=901)
    u2, q2 = mk_cb(message_id=902)

    async def answer(*a, **k):
        await asyncio.sleep(0)          # Telegram's answer really suspends
    q1.answer = AsyncMock(side_effect=answer)

    async def both():
        first = asyncio.ensure_future(new_flow.handle_callback(
            abot, u1, q1, "_", f"set:ns:run:{tok1}"))
        await asyncio.sleep(0)          # the first tap is inside its answer now
        # The gate opens by itself: with a broken claim the second tap waits
        # in the apply too, and must not hang the test.
        asyncio.get_running_loop().call_later(0.05, gate.set)
        await new_flow.handle_callback(abot, u2, q2, "_", f"set:ns:run:{tok2}")
        await first
    run_async(both())
    edited = [c.kwargs.get("message_id") for c in
              abot._app.bot.edit_message_text.await_args_list]
    assert 902 not in edited
    assert tok2 in abot._ns_apply_offers[CHAT]
    assert "already being switched" in q2.answer.await_args.args[0]
    assert 901 in edited


# ---- a session the offer named that ended since is reported (rev-iter1-009) ----

def test_a_session_that_ended_after_the_offer_is_reported(abot, mk_cb, run_async):
    x1, x2 = _live(abot, "x1", "x2")
    update, query = mk_cb()
    _tap(abot, run_async, update, query, "_:set:ns:effort:high")
    token = _offer_token(abot)
    abot.registry.transition(x2.name, Status.GONE)
    _tap(abot, run_async, update, query, f"_:set:ns:run:{token}")
    text = _edit(abot)["text"]
    assert "✅ x1: now high" in text
    assert "⏭ x2:" in text
    abot._switch_effort_core.assert_awaited_once()


def test_only_the_named_sessions_are_reported_as_ended(abot, run_async):
    _live(abot, "x1")
    (old,) = _live(abot, "x0")
    abot.registry.transition(old.name, Status.GONE)
    results = run_async(abot._apply_default_to_running(
        CHAT, OWNER, "effort", "high", ["x1", "x9"]))
    assert [(r.label, r.result, r.reason) for r in results] == [
        ("x1", "switched", ""), ("x9", "skipped", "not_live")]


# ---- the offer's age through its clock seam (tester-iter1-001) ----

def test_an_offer_older_than_ten_minutes_switches_nothing(abot, mk_cb, run_async,
                                                          monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(model_effort, "_now", lambda: clock["now"])
    token = _warned(abot, mk_cb, run_async)
    clock["now"] += model_effort.OFFER_TTL_SECONDS + 1
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    abot._switch_model_core.assert_not_awaited()


def test_control_an_offer_just_under_ten_minutes_still_switches(abot, mk_cb, run_async,
                                                                monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(model_effort, "_now", lambda: clock["now"])
    token = _warned(abot, mk_cb, run_async)
    clock["now"] += model_effort.OFFER_TTL_SECONDS - 1
    update, query = mk_cb()
    _tap(abot, run_async, update, query, f"_:set:ns:runok:{token}")
    assert abot._switch_model_core.await_count == 2
