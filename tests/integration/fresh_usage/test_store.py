"""Checked readings in the usage store: stored under the sign-in's key,
kept against an idle session's stale status-line numbers, persisted with
their source (design.md success criteria 10, 11 and 12)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aipager import config, usage_refresh, usage_store
from aipager.claude_bootstrap import SessionLogin
from aipager.statusline_file import Window
from aipager.usage_store import SAME_WINDOW_SLACK, newer_than_check

NOW = 1_794_000_000.0
T = int(NOW)
LOGIN = SessionLogin("saved", "", "/home/alice/.claude")
FIVE = int(NOW) + 3 * 3600          # the checked five-hour reset
CHECKED = {"five_hour": Window(42, FIVE)}


def _store_check(windows=None, *, now=NOW):
    usage_store.note_check(dict(windows or CHECKED), LOGIN, now=now)


def _shown():
    return usage_store.plan_windows(usage_store.plan_key(LOGIN), now=NOW + 1)


def _reading(scopes=None):
    (r,) = usage_store.snapshot(scopes, now=NOW + 1).plan
    return r


# ---- note_check ------------------------------------------------------------------------

def test_note_check_stores_under_the_sign_ins_key():
    _store_check()
    assert usage_store.plan_keys() == frozenset({usage_store.plan_key(LOGIN)})


def test_note_check_reports_a_change():
    assert usage_store.note_check(dict(CHECKED), LOGIN, now=NOW) is True


def test_note_check_of_the_same_numbers_again_reports_no_change():
    _store_check()
    assert usage_store.note_check(dict(CHECKED), LOGIN, now=NOW) is False


def test_note_check_over_an_equal_status_line_reading_reports_a_change():
    """The source changed even though the numbers did not."""
    usage_store.note_plan("frontend", dict(CHECKED), LOGIN, now=NOW)
    assert usage_store.note_check(dict(CHECKED), LOGIN, now=NOW) is True


def test_a_checked_reading_has_source_check():
    _store_check()
    assert _reading().source == "check"


def test_a_checked_reading_names_no_session():
    _store_check()
    assert _reading().session == ""


def test_a_checked_reading_has_scope_zero():
    _store_check()
    assert _reading().scope == 0


def test_a_status_line_reading_has_source_statusline():
    usage_store.note_plan("frontend", dict(CHECKED), LOGIN, now=NOW)
    assert _reading().source == "statusline"


def test_note_check_always_replaces_a_higher_status_line_reading():
    usage_store.note_plan("frontend", {"five_hour": Window(90, FIVE)}, LOGIN, now=NOW)
    _store_check(now=NOW + 5)
    assert _shown()["five_hour"].pct == 42


def test_note_check_replaces_an_older_check():
    _store_check()
    _store_check({"five_hour": Window(10, FIVE)}, now=NOW + 5)
    assert _shown()["five_hour"].pct == 10


def test_note_check_never_raises_on_odd_input():
    assert usage_store.note_check({}, SessionLogin("unknown"), now=NOW) in (True, False)


def test_a_check_through_refresh_lands_in_the_store(fake_usage_check, run_async):
    run_async(usage_refresh.refresh_for_view())
    key = usage_store.plan_key(usage_refresh.checkable_login())
    assert usage_store.plan_windows(key)["five_hour"].pct == 42


def test_a_check_through_refresh_reports_the_stored_key(fake_usage_check, run_async):
    result = run_async(usage_refresh.refresh_for_view())
    assert result.key in usage_store.plan_keys()


def test_an_unavailable_check_stores_nothing(fake_usage_check, run_async):
    fake_usage_check.unavailable()
    run_async(usage_refresh.refresh_for_view())
    assert usage_store.plan_keys() == frozenset()


def test_the_busy_cards_near_limit_lookup_sees_the_checked_reading():
    """The near-limit note reads plan_windows(key): same key, same windows."""
    _store_check({"five_hour": Window(97, FIVE)})
    assert _shown()["five_hour"].pct == 97


# ---- note_plan against a check ------------------------------------------------------------

def _statusline(windows, now=NOW + 60):
    return usage_store.note_plan("frontend", windows, LOGIN, now=now)


def test_an_equal_status_line_reading_returns_false():
    _store_check()
    assert _statusline({"five_hour": Window(42, FIVE)}) is False


def test_an_equal_status_line_reading_keeps_the_check():
    _store_check()
    _statusline({"five_hour": Window(42, FIVE)})
    assert _reading().source == "check"


def test_a_lower_status_line_reading_keeps_the_checked_number():
    _store_check()
    _statusline({"five_hour": Window(5, FIVE)})
    assert _shown()["five_hour"].pct == 42


def test_a_higher_status_line_reading_replaces_the_check():
    _store_check()
    _statusline({"five_hour": Window(50, FIVE)})
    assert _shown()["five_hour"].pct == 50


def test_a_higher_status_line_reading_returns_true():
    _store_check()
    assert _statusline({"five_hour": Window(50, FIVE)}) is True


def test_a_replacing_status_line_reading_is_a_status_line_reading():
    _store_check()
    _statusline({"five_hour": Window(50, FIVE)})
    assert _reading().source == "statusline"


def test_an_earlier_window_status_line_reading_keeps_the_check():
    _store_check()
    _statusline({"five_hour": Window(90, FIVE - 5 * 3600)})
    assert _shown()["five_hour"].pct == 42


def test_a_later_window_status_line_reading_replaces_the_check():
    _store_check()
    _statusline({"five_hour": Window(3, FIVE + 5 * 3600)})
    assert _shown()["five_hour"].pct == 3


def test_a_status_line_reading_after_the_checked_window_ended_replaces_it():
    _store_check({"five_hour": Window(42, T + 100)})
    _statusline({"five_hour": Window(1, T + 300)}, now=T + 200)
    assert usage_store.plan_windows(usage_store.plan_key(LOGIN),
                                    now=T + 201)["five_hour"].pct == 1


def test_a_status_line_reading_of_the_same_ended_window_keeps_the_check():
    """Its window ended too: it is no newer than the check."""
    _store_check({"five_hour": Window(42, T + 100), "seven_day": Window(61, T + 86400)})
    _statusline({"five_hour": Window(1, T + 100), "seven_day": Window(50, T + 86400)},
                now=T + 200)
    assert usage_store.plan_windows(usage_store.plan_key(LOGIN),
                                    now=T + 201)["seven_day"].pct == 61


def test_a_status_line_reading_with_a_window_the_check_lacks_replaces_it():
    _store_check()
    _statusline({"five_hour": Window(1, FIVE), "seven_day": Window(30, T + 86400)})
    assert "seven_day" in _shown()


def test_a_lower_status_line_of_the_same_window_does_not_replace_a_status_line():
    """Plan use only rises within a window: a lower status line is an idle
    session repeating older numbers (2026-12-10 report)."""
    usage_store.note_plan("frontend", {"five_hour": Window(42, FIVE)}, LOGIN, now=NOW)
    usage_store.note_plan("backend", {"five_hour": Window(5, FIVE)}, LOGIN, now=NOW + 1)
    assert _shown()["five_hour"].pct == 42


def test_another_sign_ins_status_line_does_not_touch_the_check():
    _store_check()
    usage_store.note_plan("backend", {"five_hour": Window(5, FIVE)},
                          SessionLogin("saved", "", "/home/alice/.claude-work"), now=NOW + 60)
    assert _shown()["five_hour"].pct == 42


# ---- newer_than_check: each rule and its boundary ---------------------------------------

def test_slack_is_an_hour():
    assert SAME_WINDOW_SLACK == 3600


@pytest.mark.parametrize("new_pct,expect", [
    pytest.param(41.0, False, id="lower"),
    pytest.param(42.0, False, id="equal"),
    pytest.param(42.4, False, id="rounds-equal"),
    pytest.param(42.6, True, id="rounds-higher"),
    pytest.param(43.0, True, id="higher"),
])
def test_same_window_percent_rule(new_pct, expect):
    assert newer_than_check({"five_hour": Window(new_pct, FIVE)}, CHECKED, NOW) is expect


@pytest.mark.parametrize("shift,expect", [
    pytest.param(SAME_WINDOW_SLACK, False, id="later-by-exactly-slack"),
    pytest.param(SAME_WINDOW_SLACK + 1, True, id="later-just-past-slack"),
    pytest.param(-SAME_WINDOW_SLACK, False, id="earlier-by-exactly-slack"),
    pytest.param(-SAME_WINDOW_SLACK - 1, False, id="earlier-just-past-slack"),
])
def test_window_shift_rule_with_a_lower_percent(shift, expect):
    new = {"five_hour": Window(10, FIVE + shift)}
    assert newer_than_check(new, CHECKED, NOW) is expect


def test_same_window_within_slack_still_compares_percent():
    new = {"five_hour": Window(50, FIVE - SAME_WINDOW_SLACK)}
    assert newer_than_check(new, CHECKED, NOW) is True


def test_an_earlier_window_with_a_higher_percent_is_rejected():
    new = {"five_hour": Window(99, FIVE - SAME_WINDOW_SLACK - 1)}
    assert newer_than_check(new, CHECKED, NOW) is False


@pytest.mark.parametrize("now,expect", [
    pytest.param(FIVE - 1, False, id="just-before-the-end"),
    pytest.param(FIVE, True, id="at-the-end"),
    pytest.param(FIVE + 1, True, id="after-the-end"),
])
def test_ended_window_rule(now, expect):
    new = {"five_hour": Window(1, FIVE + 60)}
    assert newer_than_check(new, CHECKED, now) is expect


@pytest.mark.parametrize("now", [
    pytest.param(FIVE, id="at-the-end"),
    pytest.param(FIVE + 1, id="after-the-end"),
])
def test_ended_window_rule_needs_the_new_window_still_open(now):
    new = {"five_hour": Window(1, FIVE)}
    assert newer_than_check(new, CHECKED, now) is False


def test_a_new_window_name_wins():
    new = {"five_hour": Window(1, FIVE), "seven_day": Window(1, T + 86400)}
    assert newer_than_check(new, CHECKED, NOW) is True


def test_a_subset_of_the_checked_windows_with_lower_numbers_loses():
    checked = {"five_hour": Window(42, FIVE), "seven_day": Window(61, T + 86400)}
    assert newer_than_check({"seven_day": Window(60, T + 86400)}, checked, NOW) is False


def test_one_higher_shared_window_is_enough():
    checked = {"five_hour": Window(42, FIVE), "seven_day": Window(61, T + 86400)}
    new = {"five_hour": Window(10, FIVE), "seven_day": Window(62, T + 86400)}
    assert newer_than_check(new, checked, NOW) is True


def test_an_empty_new_reading_loses():
    assert newer_than_check({}, CHECKED, NOW) is False


# ---- persistence -----------------------------------------------------------------------------

def _save_and_reload():
    usage_store.save_if_dirty(force=True)
    usage_store.reset_for_tests()
    usage_store.load()


def _file():
    return json.loads(Path(config.USAGE_STATE_FILE).read_text())


def _entries(doc):
    """Every dict in the saved document that looks like a reading entry."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if "windows" in node:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(doc)
    return found


def test_a_checked_reading_keeps_its_source_across_save_and_load():
    _store_check()
    _save_and_reload()
    assert _reading().source == "check"


def test_a_checked_reading_keeps_its_numbers_across_save_and_load():
    _store_check()
    _save_and_reload()
    assert _shown()["five_hour"].pct == 42


def test_the_saved_file_marks_the_entry_source_check():
    _store_check()
    usage_store.save_if_dirty(force=True)
    assert [e.get("source") for e in _entries(_file())] == ["check"]


def test_the_saved_check_entry_has_an_empty_session():
    _store_check()
    usage_store.save_if_dirty(force=True)
    assert [e.get("session") for e in _entries(_file())] == [""]


def test_the_saved_check_entry_has_scope_zero():
    _store_check()
    usage_store.save_if_dirty(force=True)
    assert [e.get("scope") for e in _entries(_file())] == [0]


def test_the_schema_version_is_unchanged():
    _store_check()
    usage_store.save_if_dirty(force=True)
    assert _file().get("version", _file().get("schema")) == 1


def _rewrite_entries(fn):
    doc = _file()
    for entry in _entries(doc):
        fn(entry)
    Path(config.USAGE_STATE_FILE).write_text(json.dumps(doc))
    usage_store.reset_for_tests()
    usage_store.load()


def test_an_unknown_source_loads_as_statusline():
    _store_check()
    usage_store.save_if_dirty(force=True)
    _rewrite_entries(lambda e: e.__setitem__("source", "telepathy"))
    assert _reading().source == "statusline"


def test_a_non_string_source_loads_as_statusline():
    _store_check()
    usage_store.save_if_dirty(force=True)
    _rewrite_entries(lambda e: e.__setitem__("source", 1))
    assert _reading().source == "statusline"


def test_an_old_file_without_source_loads_as_statusline():
    usage_store.note_plan("frontend", dict(CHECKED), LOGIN, now=NOW)
    usage_store.save_if_dirty(force=True)
    _rewrite_entries(lambda e: e.pop("source", None))
    assert _reading().source == "statusline"


def test_an_old_file_without_source_keeps_its_numbers():
    usage_store.note_plan("frontend", dict(CHECKED), LOGIN, now=NOW)
    usage_store.save_if_dirty(force=True)
    _rewrite_entries(lambda e: e.pop("source", None))
    assert _shown()["five_hour"].pct == 42


def test_a_loaded_check_still_beats_a_stale_status_line_reading():
    _store_check()
    _save_and_reload()
    _statusline({"five_hour": Window(5, FIVE)})
    assert _shown()["five_hour"].pct == 42
