"""/usage in Telegram: a private /usage from the owner or an admin checks
the plan limits with Claude Code first (design.md success criteria 1, 2,
4, 5)."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock

import pytest

from aipager import usage_refresh, usage_store
from aipager.bot import usage_cmd
from aipager.statusline_file import Window

from ._kit import (ADMIN, CHECKED, FAILED_LINE, GROUP, OWNER, USER, plan_text, replies,
                   run_usage, typing_calls, update, until)


# ---- the checked reply (criterion 1) ----------------------------------------------

def test_owner_usage_starts_exactly_one_check(bot, fake_usage_check, run_async):
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert len(fake_usage_check.spawns) == 1


def test_owner_usage_sends_exactly_one_reply(bot, fake_usage_check, run_async):
    assert len(run_usage(bot, update(OWNER, OWNER), run_async)) == 1


def test_owner_usage_reply_shows_the_checked_five_hour_number(bot, fake_usage_check,
                                                             run_async):
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "5-hour window: 42% used" in text


def test_owner_usage_reply_shows_the_checked_weekly_number(bot, fake_usage_check,
                                                          run_async):
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "This week (all models): 61% used" in text


def test_owner_usage_reply_says_checked_with_claude_code_just_now(bot, fake_usage_check,
                                                                 run_async):
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "(just now), checked with Claude Code." in text


def test_owner_usage_reply_has_no_failure_line_after_a_good_check(bot, fake_usage_check,
                                                                 run_async):
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert FAILED_LINE not in text


def test_owner_usage_sends_a_typing_action_to_that_chat(bot, fake_usage_check, run_async):
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert any(OWNER in values for values in typing_calls(bot))


def test_admin_private_usage_starts_one_check(bot, fake_usage_check, run_async):
    run_usage(bot, update(ADMIN, ADMIN), run_async)
    assert len(fake_usage_check.spawns) == 1


def test_admin_private_usage_reply_is_checked(bot, fake_usage_check, run_async):
    (text,) = run_usage(bot, update(ADMIN, ADMIN), run_async)
    assert CHECKED in text


def test_checked_line_replaces_a_stale_status_line_reading(bot, fake_usage_check, run_async):
    """The bug report: an idle session's old numbers are what /usage showed."""
    login = usage_refresh.checkable_login()
    usage_store.note_plan("frontend", {"five_hour": Window(5, int(time.time()) + 3600)}, login,
                          now=time.time() - 3 * 3600)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "5-hour window: 42% used" in text and "5-hour window: 5% used" not in text


# ---- the dispatcher is not held (criterion 2) --------------------------------------

def test_the_handler_returns_before_the_check_answers(bot, fake_usage_check, run_async,
                                                      fast_timeouts):
    fake_usage_check.hang = True
    upd = update(OWNER, OWNER)

    async def go():
        await usage_cmd.handle_usage_cmd(bot, upd, MagicMock())
        at_return = len(upd.message.reply_text.await_args_list)
        await usage_cmd.drain_replies()
        return at_return
    assert run_async(go()) == 0


def test_another_update_is_answered_while_a_check_hangs(bot, fake_usage_check, run_async,
                                                        fast_timeouts):
    """A group /usage arriving during the owner's check is answered before
    the owner's reply (it never waits behind the check)."""
    fake_usage_check.hang = True
    owner_upd, group_upd = update(OWNER, OWNER), update(OWNER, GROUP)

    async def go():
        await usage_cmd.handle_usage_cmd(bot, owner_upd, MagicMock())
        await until(lambda: fake_usage_check.procs)
        await usage_cmd.handle_usage_cmd(bot, group_upd, MagicMock())
        group_done = bool(replies(group_upd))
        owner_done = bool(replies(owner_upd))
        await usage_cmd.drain_replies()
        return group_done, owner_done
    assert run_async(go()) == (True, False)


def test_a_hung_check_still_ends_in_one_reply(bot, fake_usage_check, run_async,
                                             fast_timeouts):
    fake_usage_check.hang = True
    assert len(run_usage(bot, update(OWNER, OWNER), run_async)) == 1


def test_typing_stops_once_the_reply_is_sent(bot, fake_usage_check, run_async, monkeypatch):
    monkeypatch.setattr("aipager.config.TYPING_INDICATOR_INTERVAL", 0.01)
    upd = update(OWNER, OWNER)

    async def go():
        await usage_cmd.handle_usage_cmd(bot, upd, MagicMock())
        await usage_cmd.drain_replies()
        before = bot._app.bot.send_chat_action.await_count
        await asyncio.sleep(0.06)
        return before, bot._app.bot.send_chat_action.await_count
    before, after = run_async(go())
    assert before == after


# ---- no check, reply as today (criterion 4) ---------------------------------------

def test_group_usage_starts_no_check(bot, fake_usage_check, run_async):
    run_usage(bot, update(OWNER, GROUP), run_async)
    assert fake_usage_check.spawns == []


def test_group_usage_reply_keeps_the_no_plan_in_a_group_text(bot, fake_usage_check,
                                                            run_async):
    (text,) = run_usage(bot, update(OWNER, GROUP), run_async)
    assert "Plan limits are not shown in a group." in text


def test_group_usage_sends_no_typing_action(bot, fake_usage_check, run_async):
    run_usage(bot, update(OWNER, GROUP), run_async)
    assert typing_calls(bot) == []


def test_group_usage_has_no_checked_line(bot, fake_usage_check, run_async):
    (text,) = run_usage(bot, update(OWNER, GROUP), run_async)
    assert CHECKED not in text


def test_non_admin_usage_starts_no_check(bot, fake_usage_check, run_async):
    run_usage(bot, update(USER, GROUP), run_async)
    assert fake_usage_check.spawns == []


def test_non_admin_usage_gets_the_denial(bot, fake_usage_check, run_async):
    assert run_usage(bot, update(USER, GROUP), run_async) == ["🚫 Only an admin can see usage."]


def test_non_admin_private_usage_starts_no_check(bot, fake_usage_check, run_async):
    run_usage(bot, update(USER, USER), run_async)
    assert fake_usage_check.spawns == []


SKIPPING_ENV = [
    pytest.param({"CLAUDE_CODE_OAUTH_TOKEN": "tok-test", "ANTHROPIC_AUTH_TOKEN": "tok2"},
                 id="token"),
    pytest.param({"ANTHROPIC_BASE_URL": "https://gateway.example"}, id="gateway"),
    pytest.param({"CLAUDE_CODE_USE_BEDROCK": "1"}, id="cloud-bedrock"),
    pytest.param({"CLAUDE_CODE_USE_VERTEX": "1"}, id="cloud-vertex"),
    pytest.param({"CLAUDE_CONFIG_DIR": "relative/claude-home"}, id="relative-home"),
    pytest.param({"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}, id="no-traffic-1"),
    pytest.param({"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "true"}, id="no-traffic-true"),
]


@pytest.mark.parametrize("env", SKIPPING_ENV)
def test_an_uncheckable_sign_in_starts_no_check(bot, fake_usage_check, run_async,
                                                monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert fake_usage_check.spawns == []


@pytest.mark.parametrize("env", SKIPPING_ENV)
def test_an_uncheckable_sign_in_reply_has_no_failure_line(bot, fake_usage_check, run_async,
                                                         monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert FAILED_LINE not in text


@pytest.mark.parametrize("env", SKIPPING_ENV)
def test_an_uncheckable_sign_in_reply_has_no_checked_line(bot, fake_usage_check, run_async,
                                                         monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert CHECKED not in text


def test_an_uncheckable_sign_in_still_shows_its_last_reading(bot, fake_usage_check,
                                                            run_async, monkeypatch):
    from aipager.claude_bootstrap import SessionLogin
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          SessionLogin("token", "env"))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-test")
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "This week (all models): 33% used" in plan_text(text)


@pytest.mark.parametrize("value", ["0", ""], ids=["zero", "empty"])
def test_nonessential_traffic_switched_off_value_still_checks(bot, fake_usage_check,
                                                              run_async, monkeypatch, value):
    """Boundary of the switch: a falsy value is not "traffic off"."""
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", value)
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert len(fake_usage_check.spawns) == 1


def _move_home_by_user_settings(tmp_path):
    import json
    from pathlib import Path
    home = Path(usage_refresh.checkable_login().config_home)
    home.mkdir(parents=True, exist_ok=True)
    moved = tmp_path / "moved-home"
    moved.mkdir()
    (home / "settings.json").write_text(json.dumps({"env": {"CLAUDE_CONFIG_DIR": str(moved)}}))
    return moved


def test_a_user_settings_moved_config_home_starts_one_check(bot, fake_usage_check, run_async,
                                                            tmp_path):
    """design.md, orchestrator decision after iteration 1: a home moved by
    the user-level settings is the same for every folder, so it is checked."""
    _move_home_by_user_settings(tmp_path)
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert len(fake_usage_check.spawns) == 1


def test_a_user_settings_moved_config_home_check_adds_no_config_dir(bot, fake_usage_check,
                                                                    run_async, tmp_path):
    """The check runs with the sessions' environment unchanged: Claude Code
    makes the settings hop itself, as it does in every session."""
    _move_home_by_user_settings(tmp_path)
    run_usage(bot, update(OWNER, OWNER), run_async)
    (_argv, kwargs), = fake_usage_check.spawns
    assert "CLAUDE_CONFIG_DIR" not in kwargs["env"]
