"""One check process per sign-in, and none within a minute of the last
(design.md success criterion 7)."""

from __future__ import annotations

import asyncio

from aipager import usage_refresh

from ._kit import OWNER, api_get, hdr, run_usage, update, usage


def test_two_concurrent_refreshes_share_one_process(fake_usage_check, run_async):
    async def go():
        await asyncio.gather(usage_refresh.refresh_for_view(),
                             usage_refresh.refresh_for_view())
    run_async(go())
    assert len(fake_usage_check.spawns) == 1


def test_two_concurrent_refreshes_get_the_same_answer(fake_usage_check, run_async):
    async def go():
        return await asyncio.gather(usage_refresh.refresh_for_view(),
                                    usage_refresh.refresh_for_view())
    a, b = run_async(go())
    assert (a.status, a.windows) == (b.status, b.windows)


def test_ten_concurrent_refreshes_share_one_process(fake_usage_check, run_async):
    async def go():
        await asyncio.gather(*(usage_refresh.refresh_for_view() for _ in range(10)))
    run_async(go())
    assert len(fake_usage_check.spawns) == 1


def test_usage_and_a_mini_app_load_at_once_share_one_process(bot, fake_usage_check,
                                                             run_async):
    run_async(api_get(bot, hdr(OWNER, OWNER), also=usage(bot, update(OWNER, OWNER))))
    assert len(fake_usage_check.spawns) == 1


def test_a_caller_that_gives_up_does_not_kill_the_shared_check(fake_usage_check, run_async):
    """A Mini App client that goes away cancels its own wait only."""
    fake_usage_check.hang = True

    async def go():
        first = asyncio.ensure_future(usage_refresh.refresh_for_view())
        second = asyncio.ensure_future(usage_refresh.refresh_for_view())
        while not fake_usage_check.procs:
            await asyncio.sleep(0.005)
        first.cancel()
        await asyncio.sleep(0.02)
        fake_usage_check.procs[0].hang = False
        fake_usage_check.procs[0].killed.set()   # wake the hung reader
        return await asyncio.wait_for(second, 5)
    assert run_async(go()).status == "ok"


def test_a_second_usage_just_inside_a_minute_starts_no_process(bot, fake_usage_check,
                                                               run_async, clock):
    run_usage(bot, update(OWNER, OWNER), run_async)
    clock[0] += usage_refresh.MIN_CHECK_INTERVAL - 0.5
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert len(fake_usage_check.spawns) == 1


def test_a_reused_check_still_replies_checked(bot, fake_usage_check, run_async, clock):
    run_usage(bot, update(OWNER, OWNER), run_async)
    clock[0] += 30
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "checked with Claude Code." in text


def test_a_second_usage_just_past_a_minute_starts_a_new_process(bot, fake_usage_check,
                                                                run_async, clock):
    run_usage(bot, update(OWNER, OWNER), run_async)
    clock[0] += usage_refresh.MIN_CHECK_INTERVAL + 0.5
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert len(fake_usage_check.spawns) == 2


def test_a_mini_app_load_within_a_minute_of_usage_starts_no_process(bot, fake_usage_check,
                                                                    run_async, clock):
    run_usage(bot, update(OWNER, OWNER), run_async)
    clock[0] += 10
    run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert len(fake_usage_check.spawns) == 1


def test_a_new_check_after_the_minute_takes_the_new_numbers(bot, fake_usage_check,
                                                            run_async, clock):
    run_usage(bot, update(OWNER, OWNER), run_async)
    clock[0] += usage_refresh.MIN_CHECK_INTERVAL + 1
    fake_usage_check.answer["rate_limits"]["five_hour"]["utilization"] = 77
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "5-hour window: 77% used" in text
