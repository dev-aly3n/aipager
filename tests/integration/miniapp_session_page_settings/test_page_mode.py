"""The Permissions control (design.md success criterion 7). Whether a switch
asks first is the server's ``restarts`` flag, never the mode's id. Driven in
a real browser; see conftest.py."""

from __future__ import annotations

import pytest

from aipager.miniapp import ui_text

from .conftest import ADMIN_REASON, text_of


def test_mode_is_a_radiogroup(run):
    assert run("look_idle")["mode_role"] == "radiogroup"


def test_mode_offers_ask_auto_full_access(run):
    assert run("look_idle")["modes"] == ["ask", "auto", "full"]


def test_mode_segments_read_ask_auto_full_access(run):
    assert run("look_idle")["mode_texts"] == ["Ask", "Auto", "Full access"]


def test_every_segment_is_a_radio(run):
    assert run("look_idle")["mode_roles"] == ["radio"] * 3


def test_current_mode_is_the_one_checked_segment(run):
    assert run("look_idle")["mode_checked"] == ["ask"]


@pytest.mark.parametrize("name,msg", [("look_idle", ui_text.NEW_MODE_ASK_HELP),
                                      ("look_full", ui_text.NEW_MODE_FULL_HELP)])
def test_meaning_of_the_current_mode_is_shown(run, name, msg):
    assert run(name)["mode_help"] == text_of(msg)


def test_full_access_meaning_is_warning_coloured(run):
    assert run("look_full")["mode_help_warn"] is True


def test_ask_meaning_is_not_warning_coloured(run):
    assert run("look_idle")["mode_help_warn"] is False


def test_a_mode_of_claude_codes_own_checks_no_segment(run):
    assert run("look_plan")["mode_checked"] == []


def test_a_mode_of_claude_codes_own_is_named_under_the_control(run):
    assert run("look_plan")["mode_help"] == "📋 Plan mode"


# ---- restarts false: at once ----

@pytest.mark.parametrize("name", ["mode_auto_now", "mode_ask_now_busy"])
def test_in_place_switch_opens_no_dialog(run, name):
    assert run(name)["overlay_open"] is False


@pytest.mark.parametrize("name", ["mode_auto_now", "mode_ask_now_busy"])
def test_in_place_switch_asks_telegram_nothing_either(run, name):
    assert run(name)["tg_confirms"] == 0


@pytest.mark.parametrize("name,mode", [("mode_auto_now", "auto"), ("mode_ask_now_busy", "ask")])
def test_in_place_switch_sends_one_request_with_the_mode(run, name, mode):
    assert [p["body"] for p in run(name)["posts"]] == [{"mode": mode}]


def test_in_place_switch_says_the_switch_was_sent(run):
    assert "Switch sent. Claude Code confirms it with its next step." in run(
        "mode_auto_now")["notice"]


def test_segments_are_disabled_while_the_switch_is_sending(run):
    assert run("mode_inflight")["disabled_while_sending"] == ["ask", "auto", "full"]


def test_a_second_tap_while_sending_sends_nothing_more(run):
    assert run("mode_inflight")["posts_inflight"] == 1


def test_tapping_the_current_mode_sends_nothing(run):
    assert run("mode_current")["posts"] == []


def test_tapping_the_current_mode_opens_nothing(run):
    assert run("mode_current")["overlay_open"] is False


def test_refused_switch_shows_the_servers_sentence(run):
    assert "You can't change modes." in run("mode_refused")["visible"]


# ---- restarts true: an in-app confirm sheet first ----

CONFIRMED = ["mode_full_ok", "mode_full_cancel", "mode_leave_full", "mode_restart_all",
             "mode_busy_full", "mode_tasks_full"]


@pytest.mark.parametrize("name", CONFIRMED)
def test_restarting_switch_opens_an_in_app_sheet(run, name):
    assert run(name)["overlay_sheet"] is True


@pytest.mark.parametrize("name", CONFIRMED)
def test_restarting_switch_sends_nothing_before_ok(run, name):
    assert run(name)["posts_before_ok"] == 0


@pytest.mark.parametrize("name", CONFIRMED)
def test_restarting_switch_never_uses_telegrams_own_dialog(run, name):
    assert run(name)["tg_confirms"] == 0


@pytest.mark.parametrize("name", CONFIRMED)
def test_confirm_focuses_the_safe_button(run, name):
    assert run(name)["focused"] == "confirm-cancel"


@pytest.mark.parametrize("name,mode", [("mode_full_ok", "full"), ("mode_leave_full", "auto"),
                                       ("mode_restart_all", "auto")])
def test_ok_sends_one_request_with_the_mode(run, name, mode):
    assert [p["body"] for p in run(name)["posts"]] == [{"mode": mode}]


def test_ask_to_auto_on_a_session_that_restarts_for_it_asks_first(run):
    assert run("mode_restart_all")["title"] == text_of(ui_text.CONFIRM_PERMS_AUTO,
                                                       session="frontend")


def test_full_access_confirm_title(run):
    assert run("mode_full_ok")["title"] == text_of(ui_text.CONFIRM_PERMS_FULL, session="frontend")


def test_full_access_confirm_body(run):
    assert run("mode_full_ok")["body"] == text_of(ui_text.CONFIRM_PERMS_FULL_BODY)


def test_leaving_full_access_confirm_body(run):
    assert run("mode_leave_full")["body"] == text_of(ui_text.CONFIRM_PERMS_LEAVE_FULL_BODY)


def test_idle_confirm_buttons_read_switch(run):
    assert run("mode_full_ok")["ok"] == text_of(ui_text.BTN_SWITCH)


def test_idle_confirm_cancel_reads_cancel(run):
    assert run("mode_full_ok")["cancel"] == text_of(ui_text.BTN_CANCEL)


def test_cancelling_the_confirm_sends_nothing(run):
    assert run("mode_full_cancel")["posts"] == []


def test_cancelling_the_confirm_returns_focus_to_the_segment(run):
    assert run("mode_full_cancel")["focused_after_cancel"] == "[data-mode=full]"


# ---- busy and tasks wording ----

@pytest.mark.parametrize("name", ["mode_busy_full", "mode_tasks_full"])
def test_working_session_confirm_title_stops_the_task(run, name):
    assert run(name)["title"] == text_of(ui_text.CONFIRM_PERMS_BUSY_FULL, session="frontend")


@pytest.mark.parametrize("name", ["mode_busy_full", "mode_tasks_full"])
def test_working_session_ok_reads_stop_task_and_switch(run, name):
    assert run(name)["ok"] == text_of(ui_text.BTN_STOP_AND_SWITCH)


@pytest.mark.parametrize("name", ["mode_busy_full", "mode_tasks_full"])
def test_working_session_cancel_reads_not_now(run, name):
    assert run(name)["cancel"] == text_of(ui_text.BTN_NOT_NOW)


# ---- who may pick what ----

def test_full_access_is_disabled_for_a_member(run):
    assert run("look_member")["mode_disabled"] == ["full"]


def test_member_sees_why_full_access_is_disabled(run):
    assert run("look_member")["mode_note"] == ADMIN_REASON


def test_disabled_segment_points_at_the_reason(run):
    assert run("look_member")["mode_describedby"] == ["detail-mode-note"]


def test_disabled_segment_is_still_shown(run):
    assert "full" in run("look_member")["modes"]


def test_tapping_a_disabled_segment_sends_nothing(run):
    assert run("mode_member_full")["posts"] == []


def test_tapping_a_disabled_segment_opens_nothing(run):
    assert run("mode_member_full")["overlay_open"] is False


def test_a_poll_that_takes_full_access_away_closes_its_confirm(run):
    assert run("mode_confirm_change")["closed"] is True


def test_a_closed_stale_confirm_sent_nothing(run):
    assert run("mode_confirm_change")["posts"] == 0


def test_a_closed_stale_confirm_says_the_session_changed(run):
    assert text_of(ui_text.MENU_CHANGED) in run("mode_confirm_change")["notice"]


# ---- the background job is still working ----

def test_bg_busy_asks_in_the_app(run):
    assert run("mode_bg_busy")["question_open"] is True


def test_bg_busy_never_uses_telegrams_own_dialog(run):
    assert run("mode_bg_busy")["tg_confirms"] == 0


def test_bg_busy_ok_resends_with_force(run):
    assert [p["body"] for p in run("mode_bg_busy")["posts"]] == [
        {"mode": "auto"}, {"mode": "auto", "force": True}]
