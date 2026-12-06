"""Rule 2 in its tightened form (design.md, orchestrator decision,
iteration 2): a status-line reading replaces a check for an ended checked
window only while the status line's own window in it is still open,
``checked.resets_at <= now < new.resets_at``. Every case keeps the new
window within the slack and its percent lower, so rules 3 and 4 stay out."""

from __future__ import annotations

import pytest

from aipager import usage_store
from aipager.claude_bootstrap import SessionLogin
from aipager.statusline_file import Window
from aipager.usage_store import newer_than_check

NOW = 1_794_000_000.0
FIVE = int(NOW) + 3 * 3600            # the checked five-hour reset
WEEK = int(NOW) + 5 * 86400
CHECKED = {"five_hour": Window(42, FIVE)}
LOGIN = SessionLogin("saved", "", "/home/alice/.claude")


# ---- newer_than_check at the two edges of now --------------------------------------------

@pytest.mark.parametrize("new_end,expect", [
    pytest.param(FIVE + 1, True, id="new-window-ends-just-after-now"),
    pytest.param(FIVE, False, id="new-window-ends-at-now"),
    pytest.param(FIVE - 1, False, id="new-window-ended-just-before-now"),
])
def test_at_the_checked_end_the_new_window_must_still_be_open(new_end, expect):
    """now == checked.resets_at (just inside the checked-ended side)."""
    assert newer_than_check({"five_hour": Window(1, new_end)}, CHECKED, FIVE) is expect


@pytest.mark.parametrize("new_end,expect", [
    pytest.param(FIVE + 101, True, id="open-by-one-second"),
    pytest.param(FIVE + 100, False, id="ends-exactly-now"),
    pytest.param(FIVE + 99, False, id="ended-a-second-ago"),
])
def test_after_the_checked_end_the_new_window_must_still_be_open(new_end, expect):
    assert newer_than_check({"five_hour": Window(1, new_end)}, CHECKED, FIVE + 100) is expect


def test_an_open_new_window_before_the_checked_end_is_not_enough():
    """checked.resets_at > now: the lower bound of rule 2 is not met."""
    assert newer_than_check({"five_hour": Window(1, FIVE + 60)}, CHECKED, FIVE - 1) is False


def test_an_ended_earlier_window_does_not_beat_an_ended_check():
    new = {"five_hour": Window(1, FIVE - 600)}
    assert newer_than_check(new, CHECKED, FIVE + 10) is False


def test_one_ended_check_window_with_an_open_new_window_is_enough():
    checked = {"five_hour": Window(42, FIVE), "seven_day": Window(61, WEEK)}
    new = {"five_hour": Window(1, FIVE + 60), "seven_day": Window(50, WEEK)}
    assert newer_than_check(new, checked, FIVE + 10) is True


def test_an_ended_check_window_with_an_ended_new_window_beside_an_open_one_loses():
    """The weekly window is open in both but lower: only five_hour ended,
    and its status-line copy ended too."""
    checked = {"five_hour": Window(42, FIVE), "seven_day": Window(61, WEEK)}
    new = {"five_hour": Window(1, FIVE), "seven_day": Window(50, WEEK)}
    assert newer_than_check(new, checked, FIVE + 10) is False


# ---- the same edges through note_plan -----------------------------------------------------

def _shown(now):
    return usage_store.plan_windows(usage_store.plan_key(LOGIN), now=now)


def test_note_plan_with_its_window_open_one_second_replaces_an_ended_check():
    usage_store.note_check(dict(CHECKED), LOGIN, now=NOW)
    usage_store.note_plan("frontend", {"five_hour": Window(1, FIVE + 101)}, LOGIN,
                          now=FIVE + 100)
    assert _shown(FIVE + 100)["five_hour"].pct == 1


def test_note_plan_with_its_window_ending_now_keeps_an_ended_check():
    usage_store.note_check(dict(CHECKED), LOGIN, now=NOW)
    assert usage_store.note_plan("frontend", {"five_hour": Window(1, FIVE + 100)}, LOGIN,
                                 now=FIVE + 100) is False


def test_note_plan_with_its_window_ending_now_leaves_the_check_stored():
    checked = {"five_hour": Window(42, FIVE), "seven_day": Window(61, WEEK)}
    usage_store.note_check(dict(checked), LOGIN, now=NOW)
    usage_store.note_plan("frontend", {"five_hour": Window(1, FIVE + 100),
                                       "seven_day": Window(50, WEEK)}, LOGIN, now=FIVE + 100)
    assert _shown(FIVE + 100)["seven_day"].pct == 61
