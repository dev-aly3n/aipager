"""A read-only viewer and a session that is not live (design.md success
criteria 8 and 9). Driven in a real browser; see conftest.py."""

from __future__ import annotations

import pytest

from aipager.miniapp import ui_text

from .conftest import bare, text_of

NOT_LIVE = {
    "look_gone": "Session isn't running.",
    "look_unknown": "aipager hasn't seen this session's state yet - try again in a moment.",
    "look_background": "Bring frontend back from Claude Code's background first.",
}


# ---- read-only viewer ----

def test_read_only_viewer_sees_no_pencil(run):
    assert run("look_readonly")["rename_btn_shown"] is False


def test_read_only_viewer_sees_the_read_only_note(run):
    assert run("look_readonly")["readonly_note"] == text_of(ui_text.DETAIL_SETTINGS_READONLY)


def test_read_only_viewer_can_tap_nothing_in_settings(run):
    assert run("look_readonly")["settings_enabled_buttons"] == []


@pytest.mark.parametrize("obs", ["model_row_state", "effort_state"])
def test_read_only_controls_are_plain(run, obs):
    assert run("look_readonly")[obs] == "plain"


def test_read_only_viewer_still_sees_the_model(run):
    assert run("look_readonly")["model_value"] == "claude-opus-4-6"


def test_read_only_viewer_still_sees_the_current_mode(run):
    assert run("look_readonly")["mode_checked"] == ["ask"]


def test_read_only_viewer_gets_no_per_control_reason(run):
    r = run("look_readonly")
    assert (r["model_note"], r["effort_note"], r["mode_note"]) == ("", "", "")


def test_read_only_viewer_gets_no_not_live_reason(run):
    assert run("look_readonly")["settings_note"] == ""


def test_read_only_viewer_taps_send_no_request(run):
    assert run("readonly_taps")["writes"] == []


def test_read_only_viewer_taps_open_nothing(run):
    assert run("readonly_taps")["overlay_after"] is False


def test_read_only_wins_over_a_not_live_reason(run):
    """design.md: not ``can_act`` wins over every other reason."""
    assert run("look_readonly_gone")["readonly_note"] == text_of(
        ui_text.DETAIL_SETTINGS_READONLY)


def test_read_only_gone_session_shows_no_not_live_note(run):
    assert run("look_readonly_gone")["settings_note"] == ""


# ---- not live ----

@pytest.mark.parametrize("name", sorted(NOT_LIVE))
def test_settings_card_is_still_shown(run, name):
    assert run(name)["settings_shown"] is True


@pytest.mark.parametrize("name", sorted(NOT_LIVE))
def test_not_live_reason_is_shown(run, name):
    assert run(name)["settings_note"] == NOT_LIVE[name]


@pytest.mark.parametrize("name", sorted(NOT_LIVE))
def test_not_live_controls_are_all_disabled(run, name):
    assert run(name)["settings_enabled_buttons"] == []


@pytest.mark.parametrize("name", sorted(NOT_LIVE))
@pytest.mark.parametrize("obs", ["model_row_state", "effort_state"])
def test_not_live_controls_are_off(run, name, obs):
    assert run(name)[obs] == "off"


@pytest.mark.parametrize("name", sorted(NOT_LIVE))
def test_not_live_shows_no_read_only_note(run, name):
    assert run(name)["readonly_note"] == ""


@pytest.mark.parametrize("name", ["gone_taps", "background_taps"])
def test_not_live_taps_send_no_request(run, name):
    assert run(name)["writes"] == []


@pytest.mark.parametrize("name", ["gone_taps", "background_taps"])
def test_not_live_taps_open_no_sheet(run, name):
    assert run(name)["overlay_after"] is False


def test_persian_gone_reason_is_the_persian_sentence(run):
    from aipager import i18n
    from aipager.miniapp.sessions import controls_reason
    want = controls_reason("gone", parked=False, label="frontend", tr=i18n.get("fa"))
    assert bare(run("look_fa_gone")["settings_note"]) == bare(want)


def test_live_session_shows_no_settings_note(run):
    assert run("look_idle")["settings_note"] == ""
