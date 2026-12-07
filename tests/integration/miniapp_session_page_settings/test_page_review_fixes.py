"""Three behaviours the first review asked for (review-1.md rev-iter1-001,
-003, -004), held to the design's contracts:

- "one layer at a time; Back, Escape and a backdrop tap close it" plus
  "Telegram BackButton while editing cancels and stays on the page"
  (entrypoints.md): with the model sheet or ⋮ opened over an inline rename,
  Back closes the top layer first and the typed name survives; the next
  Back cancels the rename on the page; the one after leaves.
- Focus stays on the control a keyboard user picked once the pick settles
  (design.md: "When a gated rebuild happens while focus is inside it, focus
  goes back to the same data-level/data-mode"; the sheet returns focus to
  the row).
- Reduced motion: the sheet has no running animation (design.md: "a
  sheet-up keyframe (reduced motion: none)").

Driven in a real browser; see conftest.py."""

from __future__ import annotations

import pytest

LAYERS = ["rename_sheet_back", "rename_menu_back"]
ALL = LAYERS + ["rename_sheet_escape", "rename_menu_escape"]


def _step(run, name, i):
    steps = run(name)["steps"]
    assert len(steps) > i, steps
    return steps[i]


# ---- a layer over the inline rename ----

@pytest.mark.parametrize("name", ALL)
def test_layer_opens_over_the_open_editor(run, name):
    assert run(name)["layer_opened"] is True


@pytest.mark.parametrize("name", ALL)
def test_first_press_closes_the_layer(run, name):
    assert _step(run, name, 0)["layer_open"] is False


@pytest.mark.parametrize("name", ALL)
def test_first_press_keeps_the_editor_open(run, name):
    assert _step(run, name, 0)["editor_shown"] is True


@pytest.mark.parametrize("name", ALL)
def test_first_press_keeps_the_typed_name(run, name):
    assert _step(run, name, 0)["input_value"] == "web-two"


@pytest.mark.parametrize("name", ALL)
def test_first_press_stays_on_the_page(run, name):
    assert _step(run, name, 0)["on_page"] is True


@pytest.mark.parametrize("name", LAYERS)
def test_second_back_cancels_the_rename(run, name):
    assert _step(run, name, 1)["editor_shown"] is False


@pytest.mark.parametrize("name", LAYERS)
def test_second_back_restores_the_name(run, name):
    assert _step(run, name, 1)["label"] == "frontend"


@pytest.mark.parametrize("name", LAYERS)
def test_second_back_stays_on_the_page(run, name):
    assert _step(run, name, 1)["on_page"] is True


@pytest.mark.parametrize("name", LAYERS)
def test_third_back_leaves_the_page(run, name):
    assert _step(run, name, 2)["on_page"] is False


@pytest.mark.parametrize("name", ALL)
def test_closing_the_layers_sends_nothing(run, name):
    assert run(name)["writes"] == []


# ---- focus after a pick settles ----

FOCUS = [("focus_effort", "[data-level=low]"), ("focus_model", "detail-model-row"),
         ("focus_mode_now", "[data-mode=auto]"), ("focus_mode_confirm", "[data-mode=full]")]


@pytest.mark.parametrize("name", [n for n, _ in FOCUS])
def test_the_pick_sent_one_request(run, name):
    assert run(name)["posts"] == 1


@pytest.mark.parametrize("name,want", FOCUS)
def test_focus_is_on_the_picked_control_when_the_answer_lands(run, name, want):
    assert run(name)["focused_on_answer"] == want


@pytest.mark.parametrize("name,want", FOCUS)
def test_focus_is_on_the_picked_control_after_the_next_poll(run, name, want):
    assert run(name)["focused"] == want


@pytest.mark.parametrize("name", [n for n, _ in FOCUS])
def test_focus_never_drops_to_the_body(run, name):
    assert run(name)["on_body"] is False


# ---- reduced motion ----

def test_sheet_animates_without_reduced_motion(run):
    # The probe's control: without the preference the sheet does rise, so
    # an empty list under reduced motion means something.
    assert run("sheet_motion_normal")["running"] != []


def test_sheet_opens_under_reduced_motion(run):
    assert run("sheet_motion_reduced")["opened"] is True


def test_sheet_has_no_running_animation_under_reduced_motion(run):
    assert run("sheet_motion_reduced")["running"] == []


def test_sheet_rests_in_place_under_reduced_motion(run):
    assert run("sheet_motion_reduced")["transform"] == "none"
