"""Inline rename in the header (design.md success criterion 1; entrypoints.md
"Page DOM contract", header). Driven in a real browser; see conftest.py."""

from __future__ import annotations

import pytest

from aipager.miniapp import ui_text

from .conftest import text_of


# ---- opening ----

def test_pencil_opens_the_inline_field(run):
    assert run("rename_open")["editor_shown"] is True


def test_label_is_hidden_while_editing(run):
    assert run("rename_open")["label_shown"] is False


def test_field_holds_the_current_name(run):
    assert run("rename_open")["input_value"] == "frontend"


def test_field_gets_the_focus(run):
    assert run("rename_open")["focused"] == "detail-rename-input"


def test_field_text_is_selected(run):
    assert run("rename_open")["selection"] == [0, 8, 8]


def test_field_caps_the_name_at_64(run):
    assert run("rename_open")["maxlength"] == "64"


@pytest.mark.parametrize("obs,want", [("input_aria", "New name"), ("save_aria", "Save"),
                                      ("cancel_aria", "Cancel")])
def test_editor_controls_have_their_names(run, obs, want):
    assert run("rename_open")[obs] == want


# ---- cancelling (Escape, Cancel, Back) restores and sends nothing ----

@pytest.mark.parametrize("name", ["rename_escape", "rename_cancel", "rename_back"])
def test_cancel_closes_the_field(run, name):
    assert run(name)["editor_shown"] is False


@pytest.mark.parametrize("name", ["rename_escape", "rename_cancel", "rename_back"])
def test_cancel_restores_the_name(run, name):
    assert run(name)["label"] == "frontend"


@pytest.mark.parametrize("name", ["rename_escape", "rename_cancel", "rename_back"])
def test_cancel_sends_no_request(run, name):
    assert run(name)["writes"] == []


@pytest.mark.parametrize("name", ["rename_escape", "rename_cancel"])
def test_cancel_returns_focus_to_the_pencil(run, name):
    assert run(name)["focused"] == "detail-rename-btn"


def test_escape_stays_on_the_page(run):
    assert run("rename_escape")["on_page"] is True


def test_back_while_editing_stays_on_the_page(run):
    assert run("rename_back")["on_page"] is True


def test_back_while_editing_does_not_show_the_grid(run):
    assert run("rename_back")["grid_shown"] is False


def test_back_after_the_edit_closed_leaves_the_page(run):
    """Boundary: Back is taken by the editor only while it is open."""
    assert run("rename_back")["second_back_left"] is True


def test_reopening_after_cancel_shows_the_name_not_the_typed_text(run):
    assert run("rename_reopen")["input_value"] == "frontend"


# ---- saving ----

@pytest.mark.parametrize("name", ["rename_enter", "rename_save_btn"])
def test_save_sends_exactly_one_rename(run, name):
    assert len(run(name)["posts"]) == 1


@pytest.mark.parametrize("name", ["rename_enter", "rename_save_btn"])
def test_save_sends_the_typed_name(run, name):
    assert run(name)["posts"][0]["body"] == {"label": "web-two"}


@pytest.mark.parametrize("name", ["rename_enter", "rename_save_btn"])
def test_page_shows_the_new_name_after_saving(run, name):
    assert run(name)["label"] == "web-two"


@pytest.mark.parametrize("name", ["rename_enter", "rename_save_btn"])
def test_field_closes_after_saving(run, name):
    assert run(name)["editor_shown"] is False


def test_save_is_enabled_for_a_valid_name(run):
    assert run("rename_save_btn")["save_disabled_valid"] is False


def test_save_is_disabled_while_the_request_is_open(run):
    assert run("rename_inflight")["save_disabled_inflight"] is True


def test_a_second_save_while_sending_sends_nothing_more(run):
    assert run("rename_inflight")["posts_inflight"] == 1


# ---- invalid names (client validation) ----

INVALID = {"empty": ui_text.RENAME_EMPTY, "spaces": ui_text.RENAME_EMPTY,
           "inner_space": ui_text.RENAME_PATTERN, "leading_hyphen": ui_text.RENAME_PATTERN,
           "slash": ui_text.RENAME_PATTERN, "non_latin": ui_text.RENAME_PATTERN}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_name_disables_save(run, case):
    assert run("rename_invalid")["cases"][case]["save_disabled"] is True


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_name_shows_the_reason(run, case):
    assert run("rename_invalid")["cases"][case]["error"] == text_of(INVALID[case])


@pytest.mark.parametrize("case", sorted(INVALID))
def test_enter_on_an_invalid_name_sends_nothing(run, case):
    assert run("rename_invalid")["cases"][case]["sent"] == 0


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_name_keeps_the_field_open(run, case):
    assert run("rename_invalid")["cases"][case]["editor_still_open"] is True


def test_typing_past_64_characters_keeps_64(run):
    assert run("rename_invalid")["typed_65_length"] == 64


@pytest.mark.parametrize("case", ["one_char", "max_64", "mixed", "digit_first"])
def test_valid_name_enables_save(run, case):
    assert run("rename_invalid")["valid"][case]["save_disabled"] is False


@pytest.mark.parametrize("case", ["one_char", "max_64", "mixed", "digit_first"])
def test_valid_name_shows_no_reason(run, case):
    assert run("rename_invalid")["valid"][case]["error_shown"] is False


# ---- refusals ----

REFUSED = {"rename_conflict": "A session named web-two already exists.",
           "rename_bad_request": "'status' is a reserved command name.",
           "rename_forbidden": str(ui_text.RENAME_FAILED)}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refusal_keeps_the_field_open(run, name):
    assert run(name)["editor_shown"] is True


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refusal_keeps_the_typed_name(run, name):
    assert run(name)["input_value"] == "web-two"


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refusal_shows_the_server_sentence_or_couldnt_rename(run, name):
    assert run(name)["error"] == REFUSED[name]


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refusal_sent_one_request(run, name):
    assert run(name)["posts"] == 1


def test_conflict_leaves_the_old_name_on_the_hidden_label(run):
    assert run("rename_conflict")["label"] == "frontend"


def test_a_poll_never_overwrites_what_is_being_typed(run):
    assert run("rename_conflict")["input_after_poll"] == "typed-by-me"


def test_a_poll_never_closes_the_field(run):
    assert run("rename_conflict")["editor_after_poll"] is True


# ---- network failure ----

def test_network_failure_keeps_the_field_open(run):
    assert run("rename_network")["editor_shown"] is True


def test_network_failure_keeps_the_typed_name(run):
    assert run("rename_network")["input_value"] == "web-two"


def test_network_failure_says_nothing_changed(run):
    assert str(ui_text.ACTION_UNREACHABLE) in run("rename_network")["visible"]


def test_save_works_again_after_a_network_failure(run):
    assert run("rename_network")["save_disabled_after"] is False
