"""A failed check keeps the last reading and says so once; unavailable
and unsupported add no line (design.md success criteria 5 and 6)."""

from __future__ import annotations

import time

import pytest

from aipager import usage_refresh, usage_store
from aipager.statusline_file import Window

from ._kit import CHECKED, FAILED_LINE, OWNER, run_usage, update


def _hang(fake):
    fake.hang = True


def _eof(fake):
    fake.answer = None


def _no_windows(fake):
    fake.no_windows()


def _empty_windows(fake):
    fake.answer = {"rate_limits_available": True, "rate_limits": {}}


def _all_windows_invalid(fake):
    fake.answer = {"rate_limits_available": True, "rate_limits": {
        "five_hour": {"utilization": None, "resets_at": None},
        "seven_day": {"utilization": "61", "resets_at": "soon"}}}


def _missing_binary(fake):
    fake.spawn_error = FileNotFoundError("claude")


def _no_permission(fake):
    fake.spawn_error = PermissionError("claude")


def _spawn_raises(fake):
    fake.spawn_error = RuntimeError("boom")


def _garbage_then_eof(fake):
    fake.answer = None
    fake.lines = [b"not json\n", b"[1, 2]\n", b'{"type": "assistant"}\n']


def _stdout_raises(fake):
    fake.answer = None
    fake.lines = [ValueError("line over the limit")]


FAILURES = [
    pytest.param(_hang, "timeout", id="timeout"),
    pytest.param(_eof, "eof", id="eof"),
    pytest.param(_no_windows, "no_windows", id="no-windows"),
    pytest.param(_empty_windows, "no_windows", id="empty-windows"),
    pytest.param(_all_windows_invalid, "no_windows", id="invalid-windows"),
    pytest.param(_missing_binary, "no_claude", id="no-claude"),
    pytest.param(_no_permission, "no_claude", id="no-permission"),
    pytest.param(_spawn_raises, "error", id="exception"),
    pytest.param(_garbage_then_eof, "eof", id="garbage-then-eof"),
    pytest.param(_stdout_raises, "eof", id="overlong-line-then-eof"),
]


def _reading(login):
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          login)


@pytest.mark.parametrize("make,_reason", FAILURES)
def test_a_failed_check_reports_status_failed(fake_usage_check, run_async, fast_timeouts,
                                              make, _reason):
    make(fake_usage_check)
    assert run_async(usage_refresh.refresh_for_view()).status == "failed"


@pytest.mark.parametrize("make,reason", FAILURES)
def test_a_failed_check_names_its_reason(fake_usage_check, run_async, fast_timeouts,
                                         make, reason):
    make(fake_usage_check)
    assert run_async(usage_refresh.refresh_for_view()).reason == reason


@pytest.mark.parametrize("make,_reason", FAILURES)
def test_a_failed_check_carries_its_sign_ins_key(fake_usage_check, run_async, fast_timeouts,
                                                 make, _reason):
    make(fake_usage_check)
    key = usage_store.plan_key(usage_refresh.checkable_login())
    assert run_async(usage_refresh.refresh_for_view()).key == key


@pytest.mark.parametrize("make,_reason", FAILURES)
def test_a_failed_check_keeps_the_last_reading(bot, fake_usage_check, run_async,
                                               fast_timeouts, make, _reason):
    _reading(usage_refresh.checkable_login())
    make(fake_usage_check)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "This week (all models): 33% used" in text


@pytest.mark.parametrize("make,_reason", FAILURES)
def test_a_failed_check_adds_the_failure_line_once(bot, fake_usage_check, run_async,
                                                   fast_timeouts, make, _reason):
    _reading(usage_refresh.checkable_login())
    make(fake_usage_check)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert text.count(FAILED_LINE) == 1


@pytest.mark.parametrize("make,_reason", FAILURES)
def test_a_failed_check_with_no_reading_still_says_so_once(bot, fake_usage_check, run_async,
                                                           fast_timeouts, make, _reason):
    make(fake_usage_check)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert text.count(FAILED_LINE) == 1


def test_a_failed_check_with_no_reading_puts_the_line_before_the_empty_text(
        bot, fake_usage_check, run_async):
    fake_usage_check.no_windows()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert text.index(FAILED_LINE) < text.index("Plan limits show here")


def test_a_failed_check_line_comes_after_the_readings_fresh_line(bot, fake_usage_check,
                                                                 run_async):
    _reading(usage_refresh.checkable_login())
    fake_usage_check.no_windows()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert text.index("from session frontend") < text.index(FAILED_LINE)


def test_a_failed_check_stores_nothing(fake_usage_check, run_async):
    fake_usage_check.no_windows()
    run_async(usage_refresh.refresh_for_view())
    assert usage_store.plan_keys() == frozenset()


def test_the_reply_goes_out_even_if_the_refresh_raises(bot, run_async, monkeypatch):
    async def boom():
        raise RuntimeError("unexpected")
    monkeypatch.setattr(usage_refresh, "refresh_for_view", boom)
    assert len(run_usage(bot, update(OWNER, OWNER), run_async)) == 1


def test_the_reply_after_a_raising_refresh_carries_the_failure_line(bot, run_async,
                                                                   monkeypatch):
    async def boom():
        raise RuntimeError("unexpected")
    monkeypatch.setattr(usage_refresh, "refresh_for_view", boom)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert FAILED_LINE in text


def test_refresh_never_raises_on_a_bad_login(fake_usage_check, run_async):
    from aipager.claude_bootstrap import SessionLogin
    result = run_async(usage_refresh.refresh(SessionLogin("saved", "", "\0bad")))
    assert isinstance(result, usage_refresh.CheckResult)


# ---- unavailable and unsupported (criterion 6) -------------------------------------

def test_an_api_key_sign_in_reports_unavailable(fake_usage_check, run_async):
    fake_usage_check.unavailable()
    assert run_async(usage_refresh.refresh_for_view()).status == "unavailable"


def test_an_unavailable_check_adds_no_line(bot, fake_usage_check, run_async):
    fake_usage_check.unavailable()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert FAILED_LINE not in text


def test_an_unavailable_check_shows_no_checked_line(bot, fake_usage_check, run_async):
    _reading(usage_refresh.checkable_login())
    fake_usage_check.unavailable()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert CHECKED not in text


def test_an_error_reply_reports_unsupported(fake_usage_check, run_async):
    fake_usage_check.unsupported()
    assert run_async(usage_refresh.refresh_for_view()).status == "unsupported"


def test_an_unsupported_check_adds_no_line(bot, fake_usage_check, run_async):
    fake_usage_check.unsupported()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert FAILED_LINE not in text


def test_an_unsupported_check_keeps_the_last_reading(bot, fake_usage_check, run_async):
    _reading(usage_refresh.checkable_login())
    fake_usage_check.unsupported()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "This week (all models): 33% used" in text


def test_unsupported_is_not_retried_just_inside_an_hour(fake_usage_check, run_async, clock):
    fake_usage_check.unsupported()
    run_async(usage_refresh.refresh_for_view())
    clock[0] += usage_refresh.UNSUPPORTED_RETRY - 1
    run_async(usage_refresh.refresh_for_view())
    assert len(fake_usage_check.spawns) == 1


def test_unsupported_is_retried_just_past_an_hour(fake_usage_check, run_async, clock):
    fake_usage_check.unsupported()
    run_async(usage_refresh.refresh_for_view())
    clock[0] += usage_refresh.UNSUPPORTED_RETRY + 1
    run_async(usage_refresh.refresh_for_view())
    assert len(fake_usage_check.spawns) == 2


def test_unsupported_reuse_returns_unsupported_again(fake_usage_check, run_async, clock):
    fake_usage_check.unsupported()
    run_async(usage_refresh.refresh_for_view())
    clock[0] += 120
    assert run_async(usage_refresh.refresh_for_view()).status == "unsupported"


def test_unavailable_is_retried_after_an_hour(fake_usage_check, run_async, clock):
    """A sign-in Claude Code gives no numbers for stays so: no new
    process every minute."""
    fake_usage_check.unavailable()
    run_async(usage_refresh.refresh_for_view())
    clock[0] += usage_refresh.MIN_CHECK_INTERVAL + 1
    run_async(usage_refresh.refresh_for_view())
    assert len(fake_usage_check.spawns) == 1
    clock[0] += usage_refresh.UNSUPPORTED_RETRY
    run_async(usage_refresh.refresh_for_view())
    assert len(fake_usage_check.spawns) == 2


def test_a_failed_check_is_retried_after_a_minute(fake_usage_check, run_async, clock):
    fake_usage_check.no_windows()
    run_async(usage_refresh.refresh_for_view())
    clock[0] += usage_refresh.MIN_CHECK_INTERVAL + 1
    run_async(usage_refresh.refresh_for_view())
    assert len(fake_usage_check.spawns) == 2


def test_skipped_when_no_sign_in_is_checkable(fake_usage_check, run_async, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-test")
    assert run_async(usage_refresh.refresh_for_view()).status == "skipped"


def test_skipped_result_has_an_empty_key(fake_usage_check, run_async, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-test")
    assert run_async(usage_refresh.refresh_for_view()).key == ""
