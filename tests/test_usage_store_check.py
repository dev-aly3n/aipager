"""Checked plan readings in aipager.usage_store: what aipager got by asking
Claude Code (``note_check``), kept beside status-line readings, and the
rule that an idle session's repeated status line never hides a newer
check (``newer_than_check``)."""

from __future__ import annotations

import json

import pytest

from aipager import config, usage_store
from aipager.claude_bootstrap import SessionLogin
from aipager.statusline_file import Window
from aipager.usage_store import SAME_WINDOW_SLACK, newer_than_check

LOGIN = SessionLogin("saved", "", "/home/alice/.claude")
OTHER = SessionLogin("saved", "", "/home/alice/.claude-work")
NOW = 1_800_000_000
FIVE_END = NOW + 3 * 3600
WEEK_END = NOW + 2 * 86400


def _w(pct, resets):
    return Window(float(pct), int(resets))


def _checked(five=42, week=61):
    return {"five_hour": _w(five, FIVE_END), "seven_day": _w(week, WEEK_END)}


def _only():
    (reading,) = usage_store.snapshot(None, now=NOW + 10).plan
    return reading


# ---- note_check ---------------------------------------------------------------------

def test_a_check_is_kept_with_its_source_and_no_session():
    assert usage_store.note_check(_checked(), LOGIN, now=NOW)
    reading = _only()
    assert (reading.source, reading.session, reading.scope) == ("check", "", 0)
    assert reading.key == usage_store.plan_key(LOGIN)
    assert reading.windows == _checked()
    assert reading.seen_at == NOW


def test_a_status_line_reading_is_a_statusline_one():
    usage_store.note_plan("frontend", _checked(), LOGIN, scope=-100, now=NOW)
    assert _only().source == "statusline"


def test_a_check_replaces_a_status_line_reading_whatever_it_says():
    usage_store.note_plan("frontend", _checked(90, 90), LOGIN, scope=-100, now=NOW)
    usage_store.note_check(_checked(10, 20), LOGIN, now=NOW + 1)
    reading = _only()
    assert reading.source == "check" and reading.windows == _checked(10, 20)
    assert reading.session == "" and reading.scope == 0


def test_a_change_of_source_alone_is_a_change():
    usage_store.note_plan("", _checked(), LOGIN, now=NOW)
    usage_store.save_if_dirty(force=True)
    assert usage_store.note_check(_checked(), LOGIN, now=NOW + 1)


def test_the_same_check_again_soon_is_no_change():
    usage_store.note_check(_checked(), LOGIN, now=NOW)
    assert not usage_store.note_check(_checked(), LOGIN, now=NOW + 5)


def test_an_empty_check_keeps_nothing():
    assert not usage_store.note_check({}, LOGIN, now=NOW)
    assert not usage_store.note_check({"weird": _w(1, FIVE_END)}, LOGIN, now=NOW)
    assert usage_store.snapshot(None, now=NOW).plan == ()


def test_a_check_leaves_other_sign_ins_alone():
    usage_store.note_plan("backend", _checked(5, 5), OTHER, now=NOW)
    usage_store.note_check(_checked(), LOGIN, now=NOW + 1)
    assert {r.key for r in usage_store.snapshot(None, now=NOW + 2).plan} == {
        usage_store.plan_key(LOGIN), usage_store.plan_key(OTHER)}


def test_plan_keys_lists_the_stored_sign_ins():
    assert usage_store.plan_keys() == frozenset()
    usage_store.note_plan("backend", _checked(), OTHER, now=NOW)
    usage_store.note_check(_checked(), LOGIN, now=NOW)
    assert usage_store.plan_keys() == {usage_store.plan_key(LOGIN), usage_store.plan_key(OTHER)}


def test_the_busy_card_lookup_sees_a_checked_reading():
    usage_store.note_check(_checked(), LOGIN, now=NOW)
    assert usage_store.plan_windows(usage_store.plan_key(LOGIN), now=NOW) == _checked()


# ---- the file ------------------------------------------------------------------------

def test_the_source_survives_a_save_and_load():
    usage_store.note_check(_checked(), LOGIN, now=NOW)
    usage_store.note_plan("backend", _checked(), OTHER, now=NOW)
    assert usage_store.save_if_dirty(force=True)
    usage_store.reset_for_tests()
    sources = {r.key: r.source for r in usage_store.snapshot(None, now=NOW + 1).plan}
    assert sources == {usage_store.plan_key(LOGIN): "check",
                       usage_store.plan_key(OTHER): "statusline"}


def test_a_status_line_reading_is_written_without_a_source():
    usage_store.note_plan("backend", _checked(), OTHER, now=NOW)
    usage_store.save_if_dirty(force=True)
    (entry,) = json.loads(config.USAGE_STATE_FILE.read_text())["plan"]
    assert "source" not in entry


def _file_with(**extra):
    entry = {"key": usage_store.plan_key(LOGIN), "kind": "saved", "host": "", "session": "",
             "scope": 0, "seen_at": float(NOW),
             "windows": {"five_hour": {"pct": 42.0, "resets_at": FIVE_END}}, **extra}
    config.USAGE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.USAGE_STATE_FILE.write_text(json.dumps({"version": 1, "plan": [entry]}))


@pytest.mark.parametrize("extra, source", [
    ({}, "statusline"),
    ({"source": "check"}, "check"),
    ({"source": "statusline"}, "statusline"),
    ({"source": "CHECK"}, "statusline"),
    ({"source": 1}, "statusline"),
    ({"source": None}, "statusline"),
], ids=["none", "check", "statusline", "other-case", "number", "null"])
def test_any_other_source_loads_as_a_status_line_reading(extra, source):
    _file_with(**extra)
    usage_store.reset_for_tests()
    assert _only().source == source


def test_a_file_read_back_keeps_only_the_check_source():
    _file_with(source="weird")
    (entry,) = usage_store.read()["plan"]
    assert "source" not in entry
    _file_with(source="check")
    (entry,) = usage_store.read()["plan"]
    assert entry["source"] == "check"


# ---- newer_than_check -----------------------------------------------------------------

def test_a_window_the_check_lacks_is_newer():
    checked = {"seven_day": _w(61, WEEK_END)}
    assert newer_than_check({"five_hour": _w(1, FIVE_END), "seven_day": _w(1, WEEK_END)},
                            checked, NOW)


def test_once_the_checked_window_ended_the_status_line_is_newer():
    # Within the slack, so only rule 2 can make it newer.
    checked = {"five_hour": _w(42, NOW - 1)}
    assert newer_than_check({"five_hour": _w(1, NOW + 60)}, checked, NOW)
    assert newer_than_check({"five_hour": _w(1, NOW + 1)}, {"five_hour": _w(42, NOW)}, NOW)


@pytest.mark.parametrize("ended", [NOW - 1, NOW], ids=["before", "at-now"])
def test_a_status_line_whose_window_ended_too_is_not_newer_for_it(ended):
    """Both shared windows ended: the status line's other, staler window
    must not replace the check's fresher one."""
    checked = {"five_hour": _w(42, ended), "seven_day": _w(61, WEEK_END)}
    assert not newer_than_check({"five_hour": _w(1, ended), "seven_day": _w(50, WEEK_END)},
                                checked, NOW)


def test_a_later_window_is_newer():
    checked = {"five_hour": _w(42, FIVE_END)}
    assert newer_than_check({"five_hour": _w(1, FIVE_END + SAME_WINDOW_SLACK + 1)}, checked,
                            NOW)
    assert not newer_than_check({"five_hour": _w(1, FIVE_END + SAME_WINDOW_SLACK)}, checked,
                                NOW)


def test_the_same_window_higher_is_newer():
    checked = {"five_hour": _w(42, FIVE_END)}
    assert newer_than_check({"five_hour": _w(43, FIVE_END)}, checked, NOW)
    assert newer_than_check({"five_hour": _w(43, FIVE_END - SAME_WINDOW_SLACK)}, checked, NOW)


@pytest.mark.parametrize("pct", [42, 41, 42.4, 0], ids=["equal", "lower", "same-shown", "zero"])
def test_the_same_window_not_higher_is_not_newer(pct):
    assert not newer_than_check({"five_hour": _w(pct, FIVE_END)},
                                {"five_hour": _w(42, FIVE_END)}, NOW)


def test_an_earlier_window_is_not_newer_however_high():
    checked = {"five_hour": _w(42, FIVE_END)}
    assert not newer_than_check({"five_hour": _w(99, FIVE_END - SAME_WINDOW_SLACK - 1)},
                                checked, NOW)


def test_one_newer_window_is_enough():
    checked = _checked(42, 61)
    assert newer_than_check({"five_hour": _w(1, FIVE_END), "seven_day": _w(62, WEEK_END)},
                            checked, NOW)


def test_a_subset_of_the_checked_windows_is_judged_on_what_it_has():
    assert not newer_than_check({"seven_day": _w(61, WEEK_END)}, _checked(42, 61), NOW)


# ---- note_plan against a check ---------------------------------------------------------

def test_an_idle_sessions_repeat_does_not_replace_a_check():
    usage_store.note_check(_checked(42, 61), LOGIN, now=NOW)
    assert not usage_store.note_plan("frontend", _checked(30, 61), LOGIN, scope=-100,
                                     now=NOW + 600)
    reading = _only()
    assert reading.source == "check" and reading.windows == _checked(42, 61)
    assert reading.seen_at == NOW


def test_an_equal_status_line_does_not_replace_a_check():
    usage_store.note_check(_checked(42, 61), LOGIN, now=NOW)
    assert not usage_store.note_plan("frontend", _checked(42, 61), LOGIN, now=NOW + 600)
    assert _only().source == "check"


def test_a_higher_status_line_replaces_a_check():
    usage_store.note_check(_checked(42, 61), LOGIN, now=NOW)
    assert usage_store.note_plan("frontend", _checked(44, 61), LOGIN, scope=-100, now=NOW + 600)
    reading = _only()
    assert (reading.source, reading.session, reading.scope) == ("statusline", "frontend", -100)
    assert reading.windows == _checked(44, 61)


def test_a_status_line_of_the_next_window_replaces_a_check():
    usage_store.note_check(_checked(42, 61), LOGIN, now=NOW)
    later = {"five_hour": _w(2, FIVE_END + 5 * 3600), "seven_day": _w(61, WEEK_END)}
    assert usage_store.note_plan("frontend", later, LOGIN, now=NOW + 600)
    assert _only().source == "statusline"


def test_a_status_line_after_the_checked_window_ended_replaces_it():
    usage_store.note_check({"five_hour": _w(42, NOW + 100)}, LOGIN, now=NOW)
    assert usage_store.note_plan("frontend", {"five_hour": _w(3, NOW + 300)}, LOGIN,
                                 now=NOW + 200)
    assert _only().source == "statusline"


def test_a_status_line_of_the_same_ended_window_keeps_the_check():
    usage_store.note_check({"five_hour": _w(42, NOW + 100)}, LOGIN, now=NOW)
    assert not usage_store.note_plan("frontend", {"five_hour": _w(42, NOW + 100)}, LOGIN,
                                     now=NOW + 200)
    assert _only().source == "check"


def test_a_status_line_only_meets_the_check_of_its_own_sign_in():
    usage_store.note_check(_checked(42, 61), OTHER, now=NOW)
    assert usage_store.note_plan("frontend", _checked(1, 1), LOGIN, now=NOW + 1)


def test_an_idle_sessions_older_numbers_do_not_replace_a_fresher_status_line():
    """The 2026-12-10 report: an active session showed 73% of the week,
    then an idle session's status line re-ran with last night's 40% of the
    same week and replaced it, stamped as seen now."""
    usage_store.note_plan("frontend", _checked(50, 73), LOGIN, scope=-100, now=NOW)
    assert not usage_store.note_plan("backend", _checked(10, 40), LOGIN, scope=-200,
                                     now=NOW + 600)
    reading = _only()
    assert reading.windows == _checked(50, 73)
    assert (reading.session, reading.scope, reading.seen_at) == ("frontend", -100, NOW)


def test_a_higher_status_line_replaces_a_status_line():
    usage_store.note_plan("frontend", _checked(10, 40), LOGIN, now=NOW)
    assert usage_store.note_plan("backend", _checked(10, 73), LOGIN, scope=-200, now=NOW + 1)
    reading = _only()
    assert reading.windows == _checked(10, 73) and reading.session == "backend"


def test_an_equal_status_line_keeps_the_time_current():
    usage_store.note_plan("frontend", _checked(50, 73), LOGIN, now=NOW)
    assert usage_store.note_plan("backend", _checked(50, 73.4), LOGIN, scope=-200, now=NOW + 600)
    reading = _only()
    assert (reading.session, reading.scope, reading.seen_at) == ("backend", -200, NOW + 600)


def test_an_equal_percentage_of_a_later_window_is_not_a_repeat():
    """Same number, but a reset more than the slack away is another
    window: judged by the newer rule (later window wins), not as a repeat
    of an earlier one."""
    usage_store.note_plan("frontend", _checked(50, 73), LOGIN, now=NOW)
    earlier = {"five_hour": _w(50, FIVE_END - SAME_WINDOW_SLACK - 1),
               "seven_day": _w(73, WEEK_END)}
    assert not usage_store.note_plan("backend", earlier, LOGIN, now=NOW + 600)
    assert _only().session == "frontend"


def test_an_equal_status_line_with_a_window_fewer_is_not_a_repeat():
    usage_store.note_plan("frontend", _checked(50, 73), LOGIN, now=NOW)
    assert not usage_store.note_plan("backend", {"seven_day": _w(73, WEEK_END)}, LOGIN,
                                     now=NOW + 600)
    assert _only().session == "frontend"


def test_a_lower_status_line_of_the_next_window_replaces_a_status_line():
    usage_store.note_plan("frontend", _checked(50, 73), LOGIN, now=NOW)
    later = {"five_hour": _w(50, FIVE_END), "seven_day": _w(1, WEEK_END + 7 * 86400)}
    assert usage_store.note_plan("backend", later, LOGIN, now=NOW + 600)
    assert _only().windows == later


def test_a_status_line_replaces_one_whose_windows_all_ended():
    usage_store.note_plan("frontend", {"seven_day": _w(73, NOW + 100)}, LOGIN, now=NOW)
    assert usage_store.note_plan("backend", {"seven_day": _w(1, NOW + 100 + 7 * 86400)},
                                 LOGIN, now=NOW + 200)
    assert _only().session == "backend"


def test_an_ended_window_the_stored_reading_lacks_does_not_win():
    """A stale status line still carrying last night's 5-hour window is
    not newer for having it."""
    usage_store.note_plan("frontend", {"seven_day": _w(73, WEEK_END)}, LOGIN, now=NOW)
    stale = {"five_hour": _w(80, NOW - 3600), "seven_day": _w(40, WEEK_END)}
    assert not usage_store.note_plan("backend", stale, LOGIN, now=NOW + 600)
    assert _only().session == "frontend"


def test_an_ended_window_the_check_lacks_is_not_newer():
    assert not newer_than_check({"five_hour": _w(1, NOW), "seven_day": _w(61, WEEK_END)},
                                {"seven_day": _w(61, WEEK_END)}, NOW)


# ---- a fresh reading (from a new API answer) wins whatever its number --------------------

TOKEN = SessionLogin("token", "env", "/home/alice/.claude")


def test_after_an_account_switch_a_fresh_lower_reading_replaces_the_old_accounts():
    """The 2026-12-12 report: two tokens share one key, so the old
    account's 28% blocked the new account's real, lower number."""
    usage_store.note_plan("frontend", _checked(60, 28), TOKEN, now=NOW)
    assert usage_store.note_plan("backend", _checked(3, 5), TOKEN, scope=-200, now=NOW + 60,
                                 fresh=True)
    reading = _only()
    assert reading.windows == _checked(3, 5) and reading.session == "backend"


def test_a_fresh_reading_whose_reset_moved_earlier_replaces():
    usage_store.note_plan("frontend", _checked(60, 28), TOKEN, now=NOW)
    earlier = {"five_hour": _w(3, FIVE_END - 3600), "seven_day": _w(5, WEEK_END - 86400)}
    assert usage_store.note_plan("backend", earlier, TOKEN, now=NOW + 60, fresh=True)
    assert _only().windows == earlier


def test_an_unknown_reading_keeps_the_newer_only_rule():
    usage_store.note_plan("backend", _checked(3, 5), TOKEN, now=NOW, fresh=True)
    assert not usage_store.note_plan("frontend", _checked(3, 4), TOKEN, now=NOW + 60)
    assert usage_store.note_plan("frontend", _checked(3, 9), TOKEN, now=NOW + 60)
    assert _only().session == "frontend"


def test_a_known_repeat_never_replaces_even_when_higher():
    """An idle old-account session re-running its status line: its 28%
    was judged when first seen and lost since; it carries nothing new."""
    usage_store.note_plan("backend", _checked(3, 5), TOKEN, now=NOW, fresh=True)
    assert not usage_store.note_plan("frontend", _checked(60, 28), TOKEN, now=NOW + 60,
                                     fresh=False)
    assert _only().session == "backend"


def test_a_known_repeat_is_kept_when_nothing_is_stored():
    assert usage_store.note_plan("frontend", _checked(60, 28), TOKEN, now=NOW, fresh=False)


def test_a_fresh_status_line_does_not_override_the_check_rule():
    usage_store.note_check(_checked(42, 61), LOGIN, now=NOW)
    assert not usage_store.note_plan("frontend", _checked(10, 40), LOGIN, now=NOW + 60,
                                     fresh=True)
    assert _only().source == usage_store.SOURCE_CHECK


def test_fresh_reading_rule():
    windows = _checked(3, 5)
    sig = usage_store.reading_signature(windows)
    assert usage_store.fresh_reading(usage_store.USAGE_NEW_PROCESS, windows) is True
    assert usage_store.fresh_reading(usage_store.reading_signature(_checked(3, 4)),
                                     windows) is True
    # A known repeat is not fresh: a turn's status line shows the old
    # numbers until its first answer.
    assert usage_store.fresh_reading(sig, windows) is False
    # Not known (after a daemon restart): unknown, busy or not.
    assert usage_store.fresh_reading(None, windows) is None
    later = {"five_hour": _w(3, FIVE_END + 1), "seven_day": _w(5, WEEK_END)}
    assert usage_store.fresh_reading(sig, later) is True


def test_a_reading_that_only_lost_a_window_is_not_fresh():
    sig = usage_store.reading_signature(_checked(3, 5))
    assert usage_store.fresh_reading(sig, {"seven_day": _w(5, WEEK_END)}) is False
    assert usage_store.fresh_reading(sig, {"seven_day": _w(6, WEEK_END)}) is True
    week_sig = usage_store.reading_signature({"seven_day": _w(5, WEEK_END)})
    assert usage_store.fresh_reading(week_sig, _checked(3, 5)) is True


def test_a_known_repeat_of_the_stored_numbers_keeps_the_time_current():
    usage_store.note_plan("backend", _checked(3, 5), TOKEN, now=NOW, fresh=True)
    assert usage_store.note_plan("backend", _checked(3, 5), TOKEN, now=NOW + 600, fresh=False)
    assert _only().seen_at == NOW + 600


def test_a_known_repeat_of_a_checks_numbers_does_not_replace_the_check():
    usage_store.note_check(_checked(42, 61), LOGIN, now=NOW)
    assert not usage_store.note_plan("frontend", _checked(42, 61), LOGIN, now=NOW + 60,
                                     fresh=False)
    assert _only().source == usage_store.SOURCE_CHECK
