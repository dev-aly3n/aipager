"""Header, Info card and the ⋮ menu (design.md success criteria 2, 3, 4).
Driven in a real browser; see conftest.py."""

from __future__ import annotations

import pytest

from .conftest import bare

LOOKS = ["look_idle", "look_busy", "look_tasks", "look_background", "look_gone",
         "look_unknown", "look_readonly", "look_member", "look_full"]


# ---- header ----

def test_header_shows_the_name(run):
    assert run("look_idle")["label"] == "frontend"


def test_header_has_a_pencil_for_a_viewer_who_can_act(run):
    assert run("look_idle")["rename_btn_shown"] is True


def test_pencil_is_named_rename_for_screen_readers(run):
    assert run("look_idle")["rename_btn_aria"] == "Rename"


def test_inline_editor_is_closed_until_the_pencil_is_tapped(run):
    assert run("look_idle")["editor_shown"] is False


def test_pencil_is_disabled_when_rename_is_unavailable(run):
    assert run("look_rename_off")["rename_btn_disabled"] is True


def test_unavailable_pencil_carries_the_reason_as_its_title(run):
    assert run("look_rename_off")["rename_btn_title"] == "Rename is busy."


@pytest.mark.parametrize("name", LOOKS)
def test_header_lamp_carries_no_number(run, name):
    assert run(name)["ring_text"] == ""


@pytest.mark.parametrize("name,lamp", [("look_idle", "lamp-rest"), ("look_busy", "lamp-work"),
                                       ("look_gone", "lamp-out")])
def test_header_lamp_shows_the_status(run, name, lamp):
    assert lamp in run(name)["ring_class"].split()


def test_idle_state_line_carries_the_last_active_age(run):
    assert run("look_idle")["state_line"] == "Resting, last active 1m ago"


# ---- Info ----

def test_idle_info_holds_context_cost_and_folder_only(run):
    assert run("look_idle")["facts"] == ["context", "cost", "cwd"]


@pytest.mark.parametrize("name", ["look_busy", "look_gone", "look_background"])
def test_info_adds_last_active_when_the_state_line_has_no_age(run, name):
    assert "last_active" in run(name)["facts"]


@pytest.mark.parametrize("name", LOOKS)
@pytest.mark.parametrize("fact", ["model", "mode", "working"])
def test_info_never_shows_settings_or_state_facts(run, name, fact):
    assert fact not in run(name)["facts"]


def test_folder_fact_is_labelled_folder(run):
    assert run("look_idle")["fact_labels"][-1] == "Folder"


def test_folder_value_is_monospace(run):
    assert "monospace" in run("look_idle")["cwd_mono"]


def test_context_fact_has_a_meter(run):
    assert run("look_idle")["context_meter"] is True


@pytest.mark.parametrize("name", LOOKS)
def test_no_context_meter_outside_info(run, name):
    assert run(name)["meter_elsewhere"] == 0


def test_info_card_has_the_info_heading(run):
    assert run("look_idle")["info_heading"] == "Info"


def test_settings_card_has_the_settings_heading(run):
    assert run("look_idle")["settings_heading"] == "Settings"


def test_settings_card_comes_before_info(run):
    settings, info = run("look_idle")["order"]
    assert 0 <= settings < info


def test_changed_files_and_timeline_come_after_info_and_before_session_settings(run):
    """Rendered order: Latest reply, Settings, Info, Changed files,
    Timeline, then the Session settings heading and its groups."""
    order = run("look_idle")["section_order"]
    assert min(order) >= 0, order
    assert order == sorted(order), order


def test_model_name_appears_once_on_the_page(run):
    assert run("look_idle")["visible_text"].count("claude-opus-4-6") == 1


def test_context_percent_appears_once_on_the_page(run):
    assert run("look_idle")["visible_text"].count("27%") == 1


def test_persian_info_labels_folder_in_persian(run):
    assert bare(run("look_fa_gone")["fact_labels"][-1]) not in ("", "Folder")


@pytest.mark.parametrize("name", ["look_idle", "look_fa_gone"])
def test_page_does_not_scroll_sideways_at_320px(run, name):
    width, viewport = run(name)["scroll_320"]
    assert width <= viewport


@pytest.mark.parametrize("name", LOOKS + ["look_fa_gone"])
def test_page_raises_no_script_error(run, name):
    assert run(name)["__page_errors"] == []


# ---- ⋮ menu ----

@pytest.mark.parametrize("name,keys", [
    ("look_idle", ["compact", "clear", "kill", "restart"]),
    ("look_busy", ["stop", "clearqueue", "compact", "restart"]),
    ("look_background", ["bringback", "stop", "kill", "restart"]),
    ("look_gone", ["resume", "delete"]),
])
def test_menu_holds_exactly_the_actions_for_the_status(run, name, keys):
    assert run(name)["menu"]["keys"] == keys


def test_idle_menu_reads_compact_clear_kill_restart(run):
    assert run("look_idle")["menu"]["texts"] == ["Compact now", "Clear conversation", "Kill",
                                                 "Restart"]


@pytest.mark.parametrize("name", [n for n in LOOKS if n != "look_unknown"] + ["look_fa_gone"])
def test_menu_never_offers_rename(run, name):
    assert "rename" not in run(name)["menu"]["keys"]


@pytest.mark.parametrize("name", [n for n in LOOKS if n != "look_unknown"] + ["look_fa_gone"])
def test_menu_never_offers_a_mode_item(run, name):
    keys = run(name)["menu"]["keys"]
    assert not [k for k in keys if k == "perms" or k.startswith("mode-") or k.startswith("?")]


def test_read_only_viewer_can_tap_no_menu_item(run):
    assert run("look_readonly")["menu_enabled"] == []
