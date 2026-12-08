"""The Model row and its bottom sheet (design.md success criterion 5).
Driven in a real browser; see conftest.py."""

from __future__ import annotations

import pytest

from aipager.miniapp import ui_text

from .conftest import bare, text_of


def test_model_row_shows_the_sessions_model(run):
    assert run("look_idle")["model_value"] == "claude-opus-4-6"


def test_model_row_announces_a_dialog(run):
    assert run("look_idle")["model_row_haspopup"] == "dialog"


def test_model_row_is_on_for_a_switchable_session(run):
    assert run("look_idle")["model_row_state"] == "on"


def test_switchable_model_value_is_not_the_ink_colour(run):
    """Accent for what changes, ink for what does not: the switchable value
    and the read-only one differ in colour."""
    assert run("look_idle")["model_value_color"] != run("look_readonly")["model_value_color"]


def test_unswitchable_model_row_is_disabled(run):
    assert run("look_model_off")["model_row_disabled"] is True


def test_unswitchable_model_row_shows_the_reason(run):
    assert run("look_model_off")["model_note"] == "Model can't change while Claude is working."


def test_busy_session_model_row_shows_the_servers_reason(run):
    assert run("look_busy")["model_note"] != ""


# ---- the sheet ----

def test_tap_opens_a_bottom_sheet(run):
    assert run("model_sheet")["modal_sheet"] is True


def test_sheet_overlay_is_the_sheet_kind(run):
    assert run("model_sheet")["overlay_sheet"] is True


def test_sheet_title_names_the_session(run):
    assert run("model_sheet")["title"] == text_of(ui_text.MODEL_SHEET_TITLE, session="frontend")


def test_sheet_lists_every_choice_from_session_options(run):
    assert run("model_sheet")["choices"] == ["Opus", "Sonnet", "Haiku"]


def test_sheet_warning_is_an_alert(run):
    assert run("model_sheet")["warning"]["role"] == "alert"


def test_sheet_warning_title_has_the_warning_sign_and_title(run):
    assert run("model_sheet")["warning"]["title"] == "⚠️ " + text_of(ui_text.WARN_TITLE)


def test_sheet_warning_has_the_two_sentences(run):
    assert run("model_sheet")["warning"]["paras"] == [text_of(ui_text.MODEL_WARN_BODY),
                                                      text_of(ui_text.MODEL_WARN_CHEAPER)]


def test_sheet_has_no_ok_button(run):
    assert run("model_sheet")["ok_shown"] is False


def test_sheet_offers_cancel(run):
    assert run("model_sheet")["cancel_text"] == "Cancel"


def test_opening_the_sheet_sends_nothing(run):
    assert run("model_sheet")["posts_on_open"] == 0


def test_picking_a_model_closes_the_sheet(run):
    assert run("model_sheet")["overlay_after_pick"] is False


def test_picking_a_model_sends_one_request(run):
    assert len(run("model_sheet")["posts"]) == 1


def test_picking_a_model_sends_that_model(run):
    assert run("model_sheet")["posts"][0]["body"] == {"model": "Sonnet"}


def test_row_reads_switching_until_the_answer(run):
    assert run("model_sheet")["value_while_sending"] == text_of(ui_text.MODEL_SWITCHING)


def test_row_is_disabled_while_switching(run):
    assert run("model_sheet")["row_disabled_while_sending"] is True


def test_row_shows_the_new_model_after_the_answer(run):
    assert run("model_sheet")["value_after"] == "Sonnet"


def test_unconfirmed_switch_reads_not_confirmed(run):
    assert run("model_unconfirmed")["value"] == text_of(ui_text.MODEL_UNCONFIRMED)


def test_refused_switch_shows_the_servers_sentence(run):
    assert "Claude is answering a question right now." in run("model_conflict")["visible"]


def test_refused_switch_leaves_the_row_usable(run):
    assert run("model_conflict")["row_disabled"] is False


def test_network_failure_says_to_check_the_model(run):
    assert text_of(ui_text.MODEL_UNREACHABLE) in run("model_network")["visible"]


# ---- closing ----

WAYS = ["escape", "back", "cancel", "backdrop"]


@pytest.mark.parametrize("way", WAYS)
def test_sheet_closes(run, way):
    assert run("model_sheet_close")["ways"][way]["closed"] is True


@pytest.mark.parametrize("way", WAYS)
def test_closing_returns_focus_to_the_model_row(run, way):
    assert run("model_sheet_close")["ways"][way]["focused"] == "detail-model-row"


@pytest.mark.parametrize("way", WAYS)
def test_closing_stays_on_the_page(run, way):
    assert run("model_sheet_close")["ways"][way]["on_page"] is True


def test_closing_four_ways_sent_no_model_request(run):
    assert run("model_sheet_close")["posts"] == 0


def test_a_changed_offer_closes_the_sheet(run):
    assert run("model_sheet_change")["closed"] is True


def test_a_changed_offer_sends_nothing(run):
    assert run("model_sheet_change")["posts"] == 0


def test_an_unchanged_poll_keeps_the_sheet_open(run):
    assert run("model_sheet_poll_same")["still_open"] is True


# ---- Persian ----

def test_persian_sheet_title_is_translated(run):
    assert bare(run("model_sheet_fa")["title"]) == bare(
        text_of(ui_text.MODEL_SHEET_TITLE, "fa", session="frontend"))


def test_persian_sheet_warning_is_translated(run):
    assert [bare(p) for p in run("model_sheet_fa")["warning"]["paras"]] == [
        bare(text_of(ui_text.MODEL_WARN_BODY, "fa")),
        bare(text_of(ui_text.MODEL_WARN_CHEAPER, "fa"))]
