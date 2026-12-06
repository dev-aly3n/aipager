"""No check outlives the daemon (design.md success criterion 8): once
``stop_all`` has run at daemon stop, no new check process is started, and
callers still get an answer without raising."""

from __future__ import annotations

import asyncio

from aipager import usage_refresh

from ._kit import CHECKED, OWNER, api_get, hdr, run_usage, until, update


def test_no_check_is_spawned_after_stop_all(fake_usage_check, run_async):
    usage_refresh.stop_all()
    run_async(usage_refresh.refresh_for_view())
    assert fake_usage_check.spawns == []


def test_refresh_after_stop_all_returns_a_result(fake_usage_check, run_async):
    usage_refresh.stop_all()
    assert isinstance(run_async(usage_refresh.refresh_for_view()), usage_refresh.CheckResult)


def test_refresh_after_stop_all_is_not_ok(fake_usage_check, run_async):
    usage_refresh.stop_all()
    assert run_async(usage_refresh.refresh_for_view()).status != "ok"


def test_refresh_of_a_login_after_stop_all_spawns_nothing(fake_usage_check, run_async):
    login = usage_refresh.checkable_login()
    usage_refresh.stop_all()
    run_async(usage_refresh.refresh(login))
    assert fake_usage_check.spawns == []


def test_usage_after_stop_all_still_replies(bot, fake_usage_check, run_async):
    usage_refresh.stop_all()
    assert len(run_usage(bot, update(OWNER, OWNER), run_async)) == 1


def test_usage_after_stop_all_shows_no_checked_line(bot, fake_usage_check, run_async):
    usage_refresh.stop_all()
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert CHECKED not in text


def test_api_usage_after_stop_all_spawns_nothing(bot, fake_usage_check, run_async):
    usage_refresh.stop_all()
    run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert fake_usage_check.spawns == []


def test_a_caller_after_stop_all_during_a_check_spawns_no_second(fake_usage_check,
                                                                 run_async):
    fake_usage_check.hang = True

    async def go():
        first = asyncio.ensure_future(usage_refresh.refresh_for_view())
        await until(lambda: fake_usage_check.procs)
        usage_refresh.stop_all()
        await asyncio.wait_for(first, 5)
        await asyncio.wait_for(usage_refresh.refresh_for_view(), 5)
    run_async(go())
    assert len(fake_usage_check.spawns) == 1


def test_no_check_after_stop_all_even_past_the_reuse_window(fake_usage_check, run_async,
                                                            clock):
    usage_refresh.stop_all()
    clock[0] += usage_refresh.UNSUPPORTED_RETRY + 1
    run_async(usage_refresh.refresh_for_view())
    assert fake_usage_check.spawns == []
