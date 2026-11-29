"""``/effort`` and ``/model`` in chat, the label route and the role gates
(design.md criteria 7, 9 for the commands, 12, 14; entrypoints.md
"Telegram commands")."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from aipager import preferences
from aipager.state import Status

LEVELS = ["low", "medium", "high", "xhigh", "max"]


def _effort(rig, run_async, text, user, chat):
    return rig.cmd(run_async, "_handle_effort_cmd", text, user_id=user, chat_id=chat)


def _model(rig, run_async, text, user, chat):
    return rig.cmd(run_async, "_handle_model_cmd", text, user_id=user, chat_id=chat)


def _message(rig, run_async, h, text, user, chat):
    upd = _upd(text, user, chat)
    run_async(rig.bot._handle_message(upd, MagicMock(bot=MagicMock(id=87654321))))
    return upd


def _upd(text, user, chat):
    from unittest.mock import AsyncMock
    u = MagicMock()
    u.effective_chat = MagicMock(id=chat, type="private" if chat > 0 else "supergroup")
    u.effective_user = MagicMock(id=user, username=f"u{user}", first_name="U",
                                 last_name="")
    m = MagicMock()
    m.text = text
    m.caption = None
    m.message_id = 777
    m.reply_to_message = None
    m.quote = None
    m.external_reply = None
    m.forward_origin = None
    m.via_bot = None
    m.media_group_id = None
    m.chat = u.effective_chat
    m.from_user = u.effective_user
    m.reply_text = AsyncMock(return_value=MagicMock(message_id=902))
    u.message = m
    u.effective_message = m
    u.callback_query = None
    return u


# ===== /effort: targets and words (criterion 12) =====================================

def test_effort_label_level_switches_that_session(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    _effort(rig, run_async, "/effort x2 low", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-x2", "/effort low")]


def test_effort_high_high_reaches_a_session_named_high(rig, run_async, h):
    rig.session("high")
    rig.session("x1")
    _effort(rig, run_async, "/effort high high", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-high", "/effort high")]


def test_effort_level_then_session_named_like_a_level(rig, run_async, h):
    rig.session("max")
    rig.session("x1")
    _effort(rig, run_async, "/effort low max", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-max", "/effort low")]


def test_effort_level_alone_in_a_private_chat_with_one_session(rig, run_async, h):
    rig.session("mine", h.BOB_DM)
    _effort(rig, run_async, "/effort xhigh", h.BOB, h.BOB_DM)
    assert rig.effort_typed() == [("claude-mine", "/effort xhigh")]


def test_effort_level_word_is_the_level_even_with_a_session_of_that_name(rig, run_async, h):
    """Only session ``high`` lives in the private chat: ``/effort high`` sets
    level high on it (the level word wins), it never opens high's card."""
    rig.session("high", h.BOB_DM, effort="low")
    _effort(rig, run_async, "/effort high", h.BOB, h.BOB_DM)
    assert rig.effort_typed() == [("claude-high", "/effort high")]


def test_effort_default_word_types_auto(rig, run_async, h):
    rig.session("x1")
    _effort(rig, run_async, "/effort x1 default", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort auto")]


@pytest.mark.parametrize("text", ["/effort x1 high extra", "/effort x1 x2",
                                  "/effort x1 bogus", "/effort low high"])
def test_effort_leftover_word_is_a_usage_reply_and_types_nothing(rig, run_async, h, text):
    rig.session("x1")
    rig.session("x2")
    u = _effort(rig, run_async, text, h.ALICE, h.GROUP)
    assert (rig.typed, len(h.replies(u)) >= 1) == ([], True)


def test_effort_case_insensitive_level(rig, run_async, h):
    rig.session("x1")
    _effort(rig, run_async, "/effort x1 HIGH", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort high")]


# ===== /effort: cards ===================================================================

def _card(u, h):
    marks = [m for m in h.reply_markups(u) if m is not None]
    return marks[-1] if marks else None


def _level_rows(markup, h):
    out = []
    for row in markup.inline_keyboard if markup else []:
        texts = [b.text for b in row]
        if sum(any(lv == t.replace("✅", "").strip() for lv in LEVELS) for t in texts) >= 2:
            out.append(texts)
    return out


def test_effort_card_has_one_row_of_the_five_levels(rig, run_async, h):
    rig.session("x1")
    u = _effort(rig, run_async, "/effort x1", h.ALICE, h.GROUP)
    rows = _level_rows(_card(u, h), h)
    assert [[t.replace("✅", "").strip() for t in r] for r in rows] == [LEVELS]


def test_effort_card_marks_the_current_level(rig, run_async, h):
    rig.session("x1", effort="xhigh")
    u = _effort(rig, run_async, "/effort x1", h.ALICE, h.GROUP)
    marked = [t for r in _level_rows(_card(u, h), h) for t in r if "✅" in t]
    assert marked == ["✅ xhigh"]


def test_effort_card_text_names_session_level_and_model(rig, run_async, h):
    rig.session("x1", effort="high")
    u = _effort(rig, run_async, "/effort x1", h.ALICE, h.GROUP)
    text = h.replies(u)[-1]
    assert "x1" in text and "high" in text and "Opus 5.5" in text


def test_effort_card_of_a_refused_session_has_no_level_buttons(rig, run_async, h):
    rig.session("x1", status=Status.BUSY)
    u = _effort(rig, run_async, "/effort x1", h.ALICE, h.GROUP)
    assert _level_rows(_card(u, h), h) == []


def test_bare_effort_in_a_group_opens_a_session_picker_and_types_nothing(rig, run_async, h):
    rig.session("x1")
    u = _effort(rig, run_async, "/effort", h.ALICE, h.GROUP)
    labels = [b[0] for b in h.buttons(_card(u, h))]
    assert (rig.typed, any("x1" in t for t in labels)) == ([], True)


def test_model_card_has_an_effort_button(rig, run_async, h):
    rig.session("x1")
    u = _model(rig, run_async, "/model x1", h.ALICE, h.GROUP)
    assert any("Effort" in b[0] for b in h.buttons(_card(u, h)))


# ===== roles on per-session switches =====================================================

def test_read_only_cannot_switch_effort(rig, run_async, h):
    rig.session("x1")
    _effort(rig, run_async, "/effort x1 high", h.RO, h.GROUP)
    assert rig.typed == []


def test_user_member_can_switch_effort(rig, run_async, h):
    rig.session("x1")
    _effort(rig, run_async, "/effort x1 high", h.BOB, h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort high")]


def test_busy_session_is_refused_with_a_reply(rig, run_async, h):
    rig.session("x1", status=Status.BUSY)
    u = _effort(rig, run_async, "/effort x1 high", h.ALICE, h.GROUP)
    assert (rig.typed, len(h.replies(u)) >= 1) == ([], True)


def test_session_of_another_chat_is_not_reachable(rig, run_async, h):
    rig.session("far", h.OTHER)
    _effort(rig, run_async, "/effort far high", h.ALICE, h.GROUP)
    assert rig.typed == []


# ===== /model ==============================================================================

def test_model_label_alias_switches(rig, run_async, h):
    rig.session("x1", model_name="Sonnet 5.5", model_id="claude-sonnet-5-5")
    _model(rig, run_async, "/model x1 opus", h.ALICE, h.GROUP)
    assert rig.typed_into("claude-x1") == ["/model opus"]


def test_model_full_id_switches(rig, run_async, h):
    rig.session("x1", model_name="Sonnet 5.5", model_id="claude-sonnet-5-5")
    _model(rig, run_async, "/model x1 claude-opus-5-5", h.ALICE, h.GROUP)
    assert rig.typed_into("claude-x1") == ["/model claude-opus-5-5"]


def test_model_read_only_is_refused(rig, run_async, h):
    rig.session("x1")
    _model(rig, run_async, "/model x1 sonnet", h.RO, h.GROUP)
    assert rig.typed == []


def test_model_busy_is_refused(rig, run_async, h):
    rig.session("x1", status=Status.BUSY)
    _model(rig, run_async, "/model x1 sonnet", h.ALICE, h.GROUP)
    assert rig.typed == []


def test_model_leftover_is_usage(rig, run_async, h):
    rig.session("x1")
    _model(rig, run_async, "/model x1 sonnet extra", h.ALICE, h.GROUP)
    assert rig.typed == []


def test_model_default_word_outside_new_scope_types_nothing(rig, run_async, h):
    """``default`` is a model value only in the ``new`` scope."""
    rig.session("x1")
    _model(rig, run_async, "/model x1 default", h.ALICE, h.GROUP)
    assert rig.typed == []


# ===== the new scope (criteria 9, 12) =======================================================

def test_effort_new_shows_the_chat_effort_list(rig, run_async, h):
    u = _effort(rig, run_async, "/effort new", h.ALICE, h.GROUP)
    datas = [b[1] for b in h.buttons(_card(u, h))]
    assert {f"_:set:ns:effort:{lv}" for lv in LEVELS} <= set(datas)


def test_effort_new_level_by_admin_saves_the_default(rig, run_async, h):
    _effort(rig, run_async, "/effort new low", h.DAVE, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == "low"


def test_effort_new_level_never_switches_running_sessions(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    _effort(rig, run_async, "/effort new low", h.ALICE, h.GROUP)
    assert rig.typed == []


def test_effort_new_level_offers_the_running_sessions(rig, run_async, h):
    rig.session("x1")
    u = _effort(rig, run_async, "/effort new low", h.ALICE, h.GROUP)
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m)]
    assert any(d.startswith("_:set:ns:run:") for d in datas) and \
        any(d.startswith("_:set:ns:only:") for d in datas)


def test_effort_new_without_running_sessions_offers_nothing(rig, run_async, h):
    u = _effort(rig, run_async, "/effort new low", h.ALICE, h.GROUP)
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m)]
    assert not any(d.startswith("_:set:ns:run:") for d in datas)


def test_effort_new_by_a_group_user_is_refused(rig, run_async, h):
    _effort(rig, run_async, "/effort new low", h.BOB, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == ""


def test_effort_new_by_read_only_is_refused(rig, run_async, h):
    _effort(rig, run_async, "/effort new max", h.RO, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == ""


def test_effort_new_in_own_private_chat_is_allowed(rig, run_async, h):
    _effort(rig, run_async, "/effort new high", h.BOB, h.BOB_DM)
    assert preferences.get_new_session_defaults(h.BOB_DM).effort == "high"


def test_effort_new_default_clears(rig, run_async, h):
    preferences.set_new_session_default(h.GROUP, "effort", "max")
    _effort(rig, run_async, "/effort new default", h.ALICE, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == ""


def test_effort_new_bad_level_changes_nothing(rig, run_async, h):
    preferences.set_new_session_default(h.GROUP, "effort", "max")
    _effort(rig, run_async, "/effort new ultra", h.ALICE, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == "max"


def test_effort_new_in_a_group_does_not_touch_the_other_chat(rig, run_async, h):
    _effort(rig, run_async, "/effort new low", h.ALICE, h.GROUP)
    assert preferences.get_new_session_defaults(h.OTHER).effort == ""


def test_model_new_saves_the_default(rig, run_async, h):
    _model(rig, run_async, "/model new opus", h.ALICE, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).model.lower() == "opus"


def test_model_new_never_switches_running_sessions(rig, run_async, h):
    rig.session("x1", model_name="Sonnet 5.5", model_id="claude-sonnet-5-5")
    _model(rig, run_async, "/model new opus", h.ALICE, h.GROUP)
    assert rig.typed == []


def test_model_new_default_clears_and_offers_nothing(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    u = _model(rig, run_async, "/model new default", h.ALICE, h.GROUP)
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m)]
    assert (preferences.get_new_session_defaults(h.GROUP).model,
            any(d.startswith("_:set:ns:run:") for d in datas)) == ("", False)


def test_model_new_by_a_group_user_is_refused(rig, run_async, h):
    _model(rig, run_async, "/model new opus", h.BOB, h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).model == ""


# ===== label route (criteria 7, 14) ==========================================================

def test_label_route_effort_level_types_it_once(rig, run_async, h):
    rig.session("x1")
    _message(rig, run_async, h, "/x1 /effort low", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_label_route_effort_level_on_a_busy_session_is_refused(rig, run_async, h):
    rig.session("x1", status=Status.BUSY)
    _message(rig, run_async, h, "/x1 /effort low", h.ALICE, h.GROUP)
    assert rig.effort_typed() == []


def test_label_route_effort_level_on_an_old_model_is_refused(rig, run_async, h):
    rig.session("x1", model_id="claude-opus-4-5")
    _message(rig, run_async, h, "/x1 /effort low", h.ALICE, h.GROUP)
    assert rig.effort_typed() == []


def test_label_route_member_may_send_a_level(rig, run_async, h):
    rig.session("x1")
    _message(rig, run_async, h, "/x1 /effort low", h.BOB, h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_label_route_bare_effort_is_typed_raw_for_the_owner(rig, run_async, h):
    rig.session("x1")
    _message(rig, run_async, h, "/x1 /effort", h.ALICE, h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort")]


@pytest.mark.parametrize("text", ["/x1 /effort", "/x1 /effort ultracode on",
                                  "/x1 /effort low x"],
                         ids=["bare", "ultracode", "level-plus-word"])
def test_label_route_member_cannot_send_other_effort_forms(rig, run_async, h, text):
    rig.session("x1")
    _message(rig, run_async, h, text, h.BOB, h.GROUP)
    assert rig.effort_typed() == []


def test_label_route_model_is_typed_raw(rig, run_async, h):
    rig.session("x1")
    _message(rig, run_async, h, "/x1 /model sonnet", h.ALICE, h.GROUP)
    assert rig.typed_into("claude-x1") == ["/model sonnet"]
