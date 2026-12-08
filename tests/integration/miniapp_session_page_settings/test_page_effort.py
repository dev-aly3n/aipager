"""The Effort stops (design.md success criterion 6). Driven in a real
browser; see conftest.py."""

from __future__ import annotations

import pytest

from aipager.miniapp import ui_text

from .conftest import text_of

LEVELS = ["auto", "low", "medium", "high", "xhigh", "max"]


def test_effort_has_six_stops_in_order(run):
    assert run("look_idle")["effort_levels"] == LEVELS


def test_effort_is_a_radiogroup(run):
    assert run("look_idle")["effort_role"] == "radiogroup"


def test_every_stop_is_a_radio(run):
    assert run("look_idle")["effort_roles"] == ["radio"] * 6


def test_stops_are_named_default_or_the_level_word(run):
    assert run("look_idle")["effort_arias"] == [text_of(ui_text.EFFORT_DEFAULT), "low", "medium",
                                                 "high", "xhigh", "max"]


def test_current_level_is_the_one_checked_stop(run):
    assert run("look_idle")["effort_checked"] == ["high"]


def test_current_level_is_shown_as_the_value(run):
    assert run("look_idle")["effort_value"] == "high"


def test_auto_effort_checks_the_default_stop(run):
    assert run("look_effort_auto")["effort_checked"] == ["auto"]


def test_auto_effort_reads_default(run):
    assert run("look_effort_auto")["effort_value"] == text_of(ui_text.EFFORT_DEFAULT)


def test_unknown_effort_checks_no_stop(run):
    assert run("look_effort_null")["effort_checked"] == []


def test_unknown_effort_reads_a_dash(run):
    assert run("look_effort_null")["effort_value"] == "-"


# ---- picking ----

@pytest.mark.parametrize("level", ["auto", "low", "max"])
def test_picking_another_stop_sends_one_request(run, level):
    assert len(run(f"effort_pick_{level}")["posts"]) == 1


@pytest.mark.parametrize("level", ["auto", "low", "max"])
def test_picking_a_stop_sends_that_level(run, level):
    assert run(f"effort_pick_{level}")["posts"][0]["body"] == {"level": level}


@pytest.mark.parametrize("level", ["auto", "low", "max"])
def test_every_stop_is_disabled_while_sending(run, level):
    assert run(f"effort_pick_{level}")["disabled_while_sending"] == 6


def test_value_reads_switching_while_sending(run):
    assert run("effort_pick_low")["value_while_sending"] == text_of(ui_text.EFFORT_SWITCHING)


def test_a_second_tap_while_sending_sends_nothing_more(run):
    assert run("effort_pick_max")["posts_after_second_tap"] == 1


def test_stops_come_back_after_the_answer(run):
    assert run("effort_pick_low")["disabled_after"] == 0


@pytest.mark.parametrize("name", ["effort_same", "effort_same_auto"])
def test_picking_the_current_stop_sends_nothing(run, name):
    assert run(name)["posts"] == 0


# ---- keyboard ----

def test_arrow_moves_focus_to_the_next_stop(run):
    assert run("effort_keys")["focused"] == "[data-level=xhigh]"


def test_arrow_alone_sends_nothing(run):
    assert run("effort_keys")["posts_after_arrow"] == 0


def test_enter_on_the_focused_stop_sends_it(run):
    assert [p["body"] for p in run("effort_keys")["posts"]] == [{"level": "xhigh"}]


def test_right_to_left_arrow_toward_the_line_end_moves_on(run):
    assert run("effort_keys_fa")["focused"] == "[data-level=xhigh]"


# ---- unavailable and refused ----

def test_unavailable_effort_disables_every_stop(run):
    assert len(run("look_effort_off")["effort_disabled"]) == 6


def test_unavailable_effort_shows_the_reason(run):
    assert run("look_effort_off")["effort_note"] == "Effort can't change while Claude is working."


def test_refused_effort_shows_the_servers_sentence(run):
    assert "Claude is answering a question right now." in run("effort_refused")["visible"]


@pytest.mark.parametrize("name", ["effort_refused", "effort_network"])
def test_stops_come_back_after_a_failure(run, name):
    assert run(name)["disabled_after"] == 0


@pytest.mark.parametrize("name", ["effort_refused", "effort_network"])
def test_a_failure_keeps_the_old_level_checked(run, name):
    assert run(name)["checked_after"] == ["high"]
