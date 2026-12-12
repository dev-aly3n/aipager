"""The check process: command, environment, folder, request, and that it
never outlives its answer, its deadline or the daemon (design.md success
criteria 8 and 9)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import stat
import time
from pathlib import Path

import pytest

from aipager import config, usage_refresh

from ._kit import until


def _check(run_async):
    return run_async(usage_refresh.refresh_for_view())


def _argv(fake):
    ((argv, _kwargs),) = fake.spawns
    return list(argv)


def _kwargs(fake):
    ((_argv, kwargs),) = fake.spawns
    return kwargs


# ---- command line -------------------------------------------------------------------

@pytest.mark.parametrize("flag", ["-p", "--verbose", "--no-session-persistence",
                                  "--strict-mcp-config"])
def test_the_command_carries_flag(fake_usage_check, run_async, flag):
    _check(run_async)
    assert flag in _argv(fake_usage_check)


@pytest.mark.parametrize("opt", ["--input-format", "--output-format"])
def test_the_command_uses_stream_json(fake_usage_check, run_async, opt):
    _check(run_async)
    argv = _argv(fake_usage_check)
    assert argv[argv.index(opt) + 1] == "stream-json"


def test_the_command_switches_hooks_off(fake_usage_check, run_async):
    _check(run_async)
    argv = _argv(fake_usage_check)
    assert json.loads(argv[argv.index("--settings") + 1]) == {"disableAllHooks": True}


def test_the_command_runs_the_resolved_binary(fake_usage_check, run_async):
    _check(run_async)
    assert _argv(fake_usage_check)[0] == "/fake/bin/claude"


# ---- environment ------------------------------------------------------------------------

def _env(fake):
    return _kwargs(fake)["env"]


def test_the_check_gets_no_claudecode(fake_usage_check, run_async, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    _check(run_async)
    assert "CLAUDECODE" not in _env(fake_usage_check)


def test_the_check_gets_no_dtach_session(fake_usage_check, run_async, monkeypatch):
    monkeypatch.setenv("CLAUDE_DTACH_SESSION", "claude-frontend")
    _check(run_async)
    assert "CLAUDE_DTACH_SESSION" not in _env(fake_usage_check)


def test_the_check_keeps_an_absolute_config_dir_unchanged(fake_usage_check, run_async,
                                                          monkeypatch, tmp_path):
    home = tmp_path / "claude-home"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    _check(run_async)
    assert _env(fake_usage_check).get("CLAUDE_CONFIG_DIR") == str(home)


def test_the_check_adds_no_config_dir_by_default(fake_usage_check, run_async):
    _check(run_async)
    assert "CLAUDE_CONFIG_DIR" not in _env(fake_usage_check)


def test_the_check_runs_for_an_absolute_config_dir_sign_in(fake_usage_check, run_async,
                                                           monkeypatch, tmp_path):
    home = tmp_path / "claude-home"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    _check(run_async)
    assert len(fake_usage_check.spawns) == 1


def _fresh_credentials(expires_in):
    home = Path(usage_refresh.checkable_login().config_home)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-access", "refreshToken": "fake-refresh",
        "expiresAt": int((time.time() + expires_in) * 1000),
        "scopes": ["user:inference"]}}))


def test_the_token_is_removed_when_the_credentials_file_is_fresh(fake_usage_check,
                                                                 run_async, monkeypatch):
    _fresh_credentials(3600)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-test")
    _check(run_async)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in _env(fake_usage_check)


def test_a_token_with_a_stale_credentials_file_is_checked_with_the_token(
        fake_usage_check, run_async, monkeypatch):
    """The token stays the session's sign-in (kind token): the check runs
    on it, as the sessions do (it is not stripped)."""
    _fresh_credentials(-3600)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-test")
    _check(run_async)
    assert len(fake_usage_check.spawns) == 1
    assert _env(fake_usage_check).get("CLAUDE_CODE_OAUTH_TOKEN") == "tok-test"


def test_the_check_keeps_unrelated_variables(fake_usage_check, run_async, monkeypatch):
    monkeypatch.setenv("AIPAGER_TEST_MARKER", "kept")
    _check(run_async)
    assert _env(fake_usage_check).get("AIPAGER_TEST_MARKER") == "kept"


# ---- folder and process group -----------------------------------------------------------

def test_the_check_runs_in_the_private_check_folder(fake_usage_check, run_async):
    _check(run_async)
    assert Path(_kwargs(fake_usage_check)["cwd"]) == Path(config.USAGE_CHECK_DIR)


def test_the_check_folder_exists_when_the_check_starts(fake_usage_check, run_async):
    _check(run_async)
    assert Path(config.USAGE_CHECK_DIR).is_dir()


def test_the_check_folder_is_private(fake_usage_check, run_async):
    _check(run_async)
    assert stat.S_IMODE(os.stat(config.USAGE_CHECK_DIR).st_mode) == 0o700


def test_the_check_folder_is_left_empty(fake_usage_check, run_async):
    _check(run_async)
    assert list(Path(config.USAGE_CHECK_DIR).iterdir()) == []


def test_the_check_runs_in_its_own_process_group(fake_usage_check, run_async):
    _check(run_async)
    assert _kwargs(fake_usage_check).get("start_new_session") is True


# ---- the request ------------------------------------------------------------------------

def _request(fake):
    (proc,) = fake.procs
    (line,) = proc.written
    return line


def test_one_request_line_is_written(fake_usage_check, run_async):
    _check(run_async)
    assert len(fake_usage_check.procs[0].written) == 1


def test_the_request_line_ends_with_a_newline(fake_usage_check, run_async):
    _check(run_async)
    assert _request(fake_usage_check).endswith(b"\n")


def test_the_request_is_a_get_usage_control_request(fake_usage_check, run_async):
    _check(run_async)
    msg = json.loads(_request(fake_usage_check))
    assert (msg["type"], msg["request"]) == ("control_request",
                                             {"subtype": "get_usage", "skip_behaviors": True})


def test_the_request_id_has_the_documented_form(fake_usage_check, run_async):
    _check(run_async)
    rid = json.loads(_request(fake_usage_check))["request_id"]
    assert re.fullmatch(r"aipager-usage-[0-9a-f]{16}", rid)


def test_each_check_uses_a_new_request_id(fake_usage_check, run_async, clock):
    _check(run_async)
    clock[0] += usage_refresh.MIN_CHECK_INTERVAL + 1
    _check(run_async)
    ids = {json.loads(p.written[0])["request_id"] for p in fake_usage_check.procs}
    assert len(ids) == 2


def test_an_answer_to_another_request_id_is_ignored(fake_usage_check, run_async):
    """A stale control_response with a foreign id, then EOF: failed."""
    fake_usage_check.answer = None
    fake_usage_check.lines = [json.dumps({"type": "control_response", "response": {
        "subtype": "success", "request_id": "aipager-usage-0000000000000000",
        "response": {"rate_limits_available": True, "rate_limits": {
            "five_hour": {"utilization": 9, "resets_at": "2030-01-01T00:00:00Z"}}}}}
    ).encode() + b"\n"]
    assert _check(run_async).status == "failed"


def test_other_lines_before_the_answer_are_skipped(fake_usage_check, run_async):
    fake_usage_check.lines = [b"\n", b"garbage\n", b'"a string"\n',
                              b'{"type": "system", "subtype": "init"}\n',
                              b'{"type": "control_response"}\n']
    assert _check(run_async).status == "ok"


# ---- never left behind ------------------------------------------------------------------

def test_after_an_answer_stdin_is_closed(fake_usage_check, run_async):
    async def go():
        await usage_refresh.refresh_for_view()
        await until(lambda: fake_usage_check.procs[0].stdin.closed)
    run_async(go())
    assert fake_usage_check.procs[0].stdin.closed


def test_after_an_answer_the_process_is_reaped(fake_usage_check, run_async):
    async def go():
        await usage_refresh.refresh_for_view()
        await until(lambda: fake_usage_check.procs[0].returncode is not None)
    run_async(go())
    assert fake_usage_check.procs[0].waits >= 1


def test_a_process_that_exits_after_its_answer_gets_no_signal(fake_usage_check, run_async):
    async def go():
        await usage_refresh.refresh_for_view()
        await until(lambda: fake_usage_check.procs[0].returncode is not None)
        await asyncio.sleep(0.05)
    run_async(go())
    assert fake_usage_check.signals == []


def test_a_process_lingering_after_its_answer_is_killed(fake_usage_check, run_async,
                                                        monkeypatch):
    monkeypatch.setattr(usage_refresh, "EXIT_GRACE", 0.05)
    monkeypatch.setattr(usage_refresh, "TERM_GRACE", 0.05)
    fake_usage_check.exit_on_close = False

    async def go():
        await usage_refresh.refresh_for_view()
        await until(lambda: fake_usage_check.procs[0].returncode is not None)
    run_async(go())
    assert fake_usage_check.signals[0] == (fake_usage_check.procs[0].pid, signal.SIGTERM)


def test_the_answer_does_not_wait_for_the_exit(fake_usage_check, run_async, monkeypatch):
    """The caller gets its result while the process still lingers."""
    monkeypatch.setattr(usage_refresh, "EXIT_GRACE", 5.0)
    fake_usage_check.exit_on_close = False

    async def go():
        loop = asyncio.get_running_loop()
        start = loop.time()
        await usage_refresh.refresh_for_view()
        took = loop.time() - start
        usage_refresh.stop_all()
        await until(lambda: fake_usage_check.procs[0].returncode is not None)
        return took
    assert run_async(go()) < 1.0


def test_a_check_past_its_deadline_reports_timeout(fake_usage_check, run_async,
                                                   fast_timeouts):
    fake_usage_check.hang = True
    assert _check(run_async).reason == "timeout"


def test_a_check_past_its_deadline_gets_sigterm_then_sigkill(fake_usage_check, run_async,
                                                             fast_timeouts):
    fake_usage_check.hang = True
    fake_usage_check.ignore_term = True

    async def go():
        await usage_refresh.refresh_for_view()
        await until(lambda: fake_usage_check.procs[0].returncode is not None)
    run_async(go())
    pid = fake_usage_check.procs[0].pid
    assert fake_usage_check.signals == [(pid, signal.SIGTERM), (pid, signal.SIGKILL)]


def test_a_check_past_its_deadline_signals_its_group(fake_usage_check, run_async,
                                                     fast_timeouts):
    fake_usage_check.hang = True

    async def go():
        await usage_refresh.refresh_for_view()
        await until(lambda: fake_usage_check.procs[0].returncode is not None)
    run_async(go())
    assert {pg for pg, _sig in fake_usage_check.signals} == {fake_usage_check.procs[0].pid}


def test_the_default_deadline_is_twelve_seconds():
    assert usage_refresh.CHECK_ANSWER_TIMEOUT == 12.0


def test_a_lookup_error_while_killing_is_swallowed(fake_usage_check, run_async,
                                                   fast_timeouts, monkeypatch):
    fake_usage_check.hang = True

    def gone(pgid, sig):
        fake_usage_check.signals.append((pgid, sig))
        for proc in fake_usage_check.procs:
            proc.exit(-9)
        raise ProcessLookupError()
    monkeypatch.setattr(usage_refresh, "_killpg", gone)
    assert _check(run_async).status == "failed"


def test_stop_all_kills_a_live_check_group(fake_usage_check, run_async):
    fake_usage_check.hang = True

    async def go():
        task = asyncio.ensure_future(usage_refresh.refresh_for_view())
        await until(lambda: fake_usage_check.procs)
        usage_refresh.stop_all()
        await asyncio.wait_for(task, 5)
    run_async(go())
    assert (fake_usage_check.procs[0].pid, signal.SIGKILL) in fake_usage_check.signals


def test_stop_all_with_nothing_running_signals_nothing(fake_usage_check):
    usage_refresh.stop_all()
    assert fake_usage_check.signals == []


def test_stop_all_never_raises(fake_usage_check, run_async, monkeypatch):
    fake_usage_check.hang = True

    def refuse(pgid, sig):
        raise PermissionError()

    async def go():
        task = asyncio.ensure_future(usage_refresh.refresh_for_view())
        await until(lambda: fake_usage_check.procs)
        monkeypatch.setattr(usage_refresh, "_killpg", refuse)
        usage_refresh.stop_all()
        monkeypatch.setattr(usage_refresh, "_killpg", fake_usage_check.killpg)
        usage_refresh.stop_all()
        await asyncio.wait_for(task, 5)
    run_async(go())   # no raise
    assert fake_usage_check.procs[0].returncode is not None
