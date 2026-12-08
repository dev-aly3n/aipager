"""A config home moved by the user-level settings.json is checked
(design.md, orchestrator decision after iteration 1): the check runs with
the sessions' unchanged environment and Claude Code makes the same hop for
every folder. A folder-dependent (relative) home is still skipped."""

from __future__ import annotations

import json
from pathlib import Path

from aipager import usage_refresh, usage_store

from ._kit import CHECKED, OWNER, api_get, hdr, plan_text, run_usage, update


def _user_settings_env(env):
    home = Path(usage_refresh.checkable_login().config_home)
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(json.dumps({"env": env}))


def _move(tmp_path):
    moved = tmp_path / "moved-home"
    moved.mkdir()
    _user_settings_env({"CLAUDE_CONFIG_DIR": str(moved)})
    return moved


def test_the_checkable_sign_in_is_the_moved_home(tmp_path):
    moved = _move(tmp_path)
    assert Path(usage_refresh.checkable_login().config_home) == moved


def test_the_moved_home_check_runs_in_the_check_folder(bot, fake_usage_check, run_async,
                                                       tmp_path):
    from aipager import config
    _move(tmp_path)
    run_usage(bot, update(OWNER, OWNER), run_async)
    (_argv, kwargs), = fake_usage_check.spawns
    assert Path(kwargs["cwd"]) == Path(config.USAGE_CHECK_DIR)


def test_the_moved_home_check_is_stored_under_the_moved_key(bot, fake_usage_check,
                                                            run_async, tmp_path):
    _move(tmp_path)
    run_usage(bot, update(OWNER, OWNER), run_async)
    key = usage_store.plan_key(usage_refresh.checkable_login())
    assert key in usage_store.plan_keys()


def test_the_moved_home_reply_has_the_checked_line(bot, fake_usage_check, run_async,
                                                   tmp_path):
    _move(tmp_path)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert CHECKED in plan_text(text)


def test_the_moved_home_reply_has_the_checked_percent(bot, fake_usage_check, run_async,
                                                      tmp_path):
    _move(tmp_path)
    (text,) = run_usage(bot, update(OWNER, OWNER), run_async)
    assert "42% used" in plan_text(text)


def test_the_moved_home_api_usage_starts_one_check(bot, fake_usage_check, run_async,
                                                   tmp_path):
    _move(tmp_path)
    run_async(api_get(bot, hdr(OWNER, OWNER)))
    assert len(fake_usage_check.spawns) == 1


def test_a_relative_home_in_user_settings_starts_no_check(bot, fake_usage_check, run_async):
    """Relative: resolved against each folder, so not reproducible."""
    _user_settings_env({"CLAUDE_CONFIG_DIR": "relative-claude-home"})
    run_usage(bot, update(OWNER, OWNER), run_async)
    assert fake_usage_check.spawns == []


def test_a_relative_home_in_user_settings_is_not_checkable():
    _user_settings_env({"CLAUDE_CONFIG_DIR": "relative-claude-home"})
    assert usage_refresh.checkable_login() is None
