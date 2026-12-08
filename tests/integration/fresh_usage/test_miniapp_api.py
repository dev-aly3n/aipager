"""GET /api/usage checks the plan limits like /usage does (design.md
success criteria 3, 5, 7)."""

from __future__ import annotations

import time

from aipager import usage_refresh, usage_store
from aipager.statusline_file import Window

from ._kit import (ADMIN, CHECKED, FAILED_LINE, GROUP, OWNER, USER, api_get, hdr, run_usage,
                   update)


def _windows(body):
    (login,) = body["plan"]["logins"]
    return {w["id"]: w for w in login["windows"]}


def test_owner_api_usage_is_200(bot, fake_usage_check, run_async):
    status, _ = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert status == 200


def test_owner_api_usage_starts_one_check(bot, fake_usage_check, run_async):
    run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert len(fake_usage_check.spawns) == 1


def test_api_usage_shows_the_checked_five_hour_percent(bot, fake_usage_check, run_async):
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert _windows(body)["five_hour"]["pct"] == 42


def test_api_usage_shows_the_checked_weekly_percent(bot, fake_usage_check, run_async):
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert _windows(body)["seven_day"]["pct"] == 61


def test_api_usage_fresh_line_says_checked_with_claude_code(bot, fake_usage_check,
                                                           run_async):
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["logins"][0]["fresh"].endswith("(just now), " + CHECKED)


def test_api_usage_login_note_is_null_after_a_good_check(bot, fake_usage_check, run_async):
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["logins"][0]["note"] is None


def test_api_usage_plan_note_is_null_after_a_good_check(bot, fake_usage_check, run_async):
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["note"] is None


def test_api_usage_admin_gets_a_check(bot, fake_usage_check, run_async):
    run_async(api_get(bot, hdr(ADMIN, GROUP)))
    assert len(fake_usage_check.spawns) == 1


def test_api_and_telegram_show_the_same_fresh_line(bot, fake_usage_check, run_async):
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert body["plan"]["logins"][0]["fresh"] in text


def test_api_usage_without_init_data_is_401(bot, fake_usage_check, run_async):
    status, _ = run_async(api_get(bot, {}))
    assert status == 401


def test_api_usage_401_starts_no_check(bot, fake_usage_check, run_async):
    run_async(api_get(bot, {}))
    assert fake_usage_check.spawns == []


def test_api_usage_bad_signature_starts_no_check(bot, fake_usage_check, run_async):
    headers = hdr(OWNER, OWNER)
    headers["X-Telegram-Init-Data"] = headers["X-Telegram-Init-Data"][:-4] + "0000"
    run_async(api_get(bot, headers))
    assert fake_usage_check.spawns == []


def test_api_usage_for_a_plain_member_is_403(bot, fake_usage_check, run_async):
    assert run_async(api_get(bot, hdr(USER, GROUP))) == (403, {"error": "forbidden"})


def test_api_usage_403_starts_no_check(bot, fake_usage_check, run_async):
    run_async(api_get(bot, hdr(USER, GROUP)))
    assert fake_usage_check.spawns == []


def test_api_usage_failed_check_with_no_reading_puts_the_note_at_plan_level(
        bot, fake_usage_check, run_async):
    fake_usage_check.no_windows()
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["note"] == FAILED_LINE


def test_api_usage_failed_check_keeps_the_last_reading(bot, fake_usage_check, run_async):
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          usage_refresh.checkable_login())
    fake_usage_check.no_windows()
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert _windows(body)["seven_day"]["pct"] == 33


def test_api_usage_failed_check_notes_the_login_with_the_reading(bot, fake_usage_check,
                                                                 run_async):
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          usage_refresh.checkable_login())
    fake_usage_check.no_windows()
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["logins"][0]["note"] == FAILED_LINE


def test_api_usage_failed_check_with_a_login_note_has_no_plan_note(bot, fake_usage_check,
                                                                   run_async):
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          usage_refresh.checkable_login())
    fake_usage_check.no_windows()
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["note"] is None


def test_api_usage_failed_check_notes_only_its_own_sign_in(bot, fake_usage_check, run_async):
    from aipager.claude_bootstrap import SessionLogin
    usage_store.note_plan("backend", {"seven_day": Window(20, int(time.time()) + 86400)},
                          SessionLogin("token", "env"))
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          usage_refresh.checkable_login())
    fake_usage_check.no_windows()
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    notes = sorted(str(login["note"]) for login in body["plan"]["logins"])
    assert notes == sorted([FAILED_LINE, "None"])


def test_api_usage_unchecked_sign_in_logins_carry_a_null_note(bot, fake_usage_check,
                                                              run_async, monkeypatch):
    from aipager.claude_bootstrap import SessionLogin
    usage_store.note_plan("backend", {"seven_day": Window(20, int(time.time()) + 86400)},
                          SessionLogin("token", "env"))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-test")
    _, body = run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert body["plan"]["logins"][0]["note"] is None
