"""aipager.usage_refresh: asking Claude Code for fresh plan limits.

Every check runs against the ``fake_usage_check`` fixture (tests/conftest.py):
no real claude is spawned and no real process group is signalled. The
sessions' environment comes from the ``_session_env`` seam, so nothing on
this machine changes an outcome."""

from __future__ import annotations

import asyncio
import json
import re
import signal
import stat
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from aipager import claude_paths, config, usage_refresh, usage_store
from aipager.claude_bootstrap import SessionLogin
from aipager.statusline_file import Window
from aipager.usage_refresh import CheckResult, parse_usage_answer

RID = "aipager-usage-0123456789abcdef"
NOW = int(time.time())


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _msg(body, *, subtype="success", rid=RID, kind="control_response"):
    response = {"subtype": subtype, "request_id": rid}
    if body is not None:
        response["response"] = body
    return {"type": kind, "response": response}


def _limits(**windows):
    return {"rate_limits_available": True, "rate_limits": windows}


FIVE = {"utilization": 42, "resets_at": _iso(NOW + 3 * 3600)}
WEEK = {"utilization": 61.5, "resets_at": _iso(NOW + 2 * 86400)}


# ---- the answer ------------------------------------------------------------------

def test_a_full_answer_gives_both_windows():
    result = parse_usage_answer(_msg(_limits(five_hour=FIVE, seven_day=WEEK,
                                             seven_day_opus=None, extra_usage={"x": 1})), RID)
    assert result == CheckResult("ok", "", {
        "five_hour": Window(42.0, NOW + 3 * 3600),
        "seven_day": Window(61.5, NOW + 2 * 86400)}, "")


def test_the_other_windows_are_ignored():
    result = parse_usage_answer(_msg(_limits(seven_day_opus=FIVE, seven_day_sonnet=FIVE,
                                             seven_day_oauth_apps=FIVE, five_hour=FIVE)), RID)
    assert set(result.windows) == {"five_hour"}


@pytest.mark.parametrize("message", [
    None, [], "x", {"type": "system", "subtype": "ui_invalidate"},
    {"type": "control_response"}, {"type": "control_response", "response": []},
    _msg(_limits(five_hour=FIVE), rid="someone-else"),
    _msg(_limits(five_hour=FIVE), kind="control_request"),
], ids=["none", "list", "str", "system", "no-response", "response-not-dict", "other-id",
        "a-request"])
def test_anything_but_the_matching_response_is_not_the_answer(message):
    assert parse_usage_answer(message, RID) is None


def test_an_error_reply_is_unsupported():
    result = parse_usage_answer(
        _msg(None, subtype="error"), RID)
    assert result.status == "unsupported"


def test_rate_limits_not_available_is_unavailable():
    body = {"rate_limits_available": False, "subscription_type": None, "rate_limits": None}
    assert parse_usage_answer(_msg(body), RID).status == "unavailable"


@pytest.mark.parametrize("body", [
    {"rate_limits_available": True, "rate_limits": None},
    {"rate_limits_available": True},
    {"rate_limits_available": True, "rate_limits": "x"},
], ids=["null", "missing", "not-dict"])
def test_no_rate_limits_is_a_failed_check(body):
    assert parse_usage_answer(_msg(body), RID) == CheckResult("failed", reason="no_windows")


@pytest.mark.parametrize("subtype, body", [
    ("success", None), ("success", "x"), ("weird", _limits(five_hour=FIVE)),
], ids=["no-body", "body-not-dict", "unknown-subtype"])
def test_a_shapeless_answer_is_a_failed_check(subtype, body):
    assert parse_usage_answer(_msg(body, subtype=subtype), RID) == CheckResult(
        "failed", reason="bad_answer")


@pytest.mark.parametrize("window", [
    {"utilization": None, "resets_at": _iso(NOW + 60)},
    {"utilization": 5, "resets_at": None},
    {"utilization": True, "resets_at": _iso(NOW + 60)},
    {"utilization": "5", "resets_at": _iso(NOW + 60)},
    {"utilization": float("nan"), "resets_at": _iso(NOW + 60)},
    {"utilization": float("inf"), "resets_at": _iso(NOW + 60)},
    {"utilization": -1, "resets_at": _iso(NOW + 60)},
    {"utilization": 1000.5, "resets_at": _iso(NOW + 60)},
    {"utilization": 5, "resets_at": NOW + 60},
    {"utilization": 5, "resets_at": "tomorrow"},
    {"utilization": 5, "resets_at": "1999-01-01T00:00:00Z"},
    {"utilization": 5, "resets_at": "2200-01-01T00:00:00Z"},
    {"utilization": 5, "resets_at": "2026-12-06T03:20:18.773571+00:00" + "0" * 40},
    "x",
], ids=["null-pct", "null-reset", "bool-pct", "str-pct", "nan", "inf", "negative",
        "over-1000", "unix-reset", "word-reset", "too-early", "too-late", "too-long", "str"])
def test_a_window_with_a_bad_side_is_dropped(window):
    result = parse_usage_answer(_msg(_limits(five_hour=window, seven_day=WEEK)), RID)
    assert set(result.windows) == {"seven_day"}


def test_the_edges_of_the_percentage_are_kept():
    for pct in (0, 1000):
        window = {"utilization": pct, "resets_at": _iso(NOW + 60)}
        assert parse_usage_answer(_msg(_limits(five_hour=window)), RID).status == "ok"


@pytest.mark.parametrize("text, expected", [
    ("2026-12-06T03:20:18.773571+00:00", 1796527218),
    ("2026-12-06T03:20:18Z", 1796527218),
    ("2026-12-06T03:20:18z", 1796527218),
    ("2026-12-06T04:20:18+01:00", 1796527218),
    ("2026-12-06T03:20:18", 1796527218),
], ids=["offset-micro", "z", "lower-z", "plus-one", "naive-is-utc"])
def test_reset_times_read_as_unix_seconds(text, expected):
    window = {"utilization": 1, "resets_at": text}
    assert parse_usage_answer(_msg(_limits(five_hour=window)), RID).windows[
        "five_hour"].resets_at == expected


def test_only_null_windows_is_a_failed_check():
    result = parse_usage_answer(_msg(_limits(five_hour=None, seven_day=None)), RID)
    assert result == CheckResult("failed", reason="no_windows")


# ---- the check -------------------------------------------------------------------

@pytest.fixture
def env(monkeypatch, tmp_path):
    """The sessions' environment the check sees (a dict the test edits),
    and the default folder of new sessions."""
    current: dict[str, str] = {}
    monkeypatch.setattr(usage_refresh, "_session_env", lambda: dict(current))
    default = tmp_path / "work"
    default.mkdir()
    monkeypatch.setattr("aipager.dtach.inject._PROJECT_DIR", str(default))
    return current


def _home() -> str:
    return str(claude_paths.locate({}).config_home)


def _saved() -> SessionLogin:
    return SessionLogin("saved", "", _home())


def _fresh_credentials():
    creds = claude_paths.locate({}).credentials
    creds.parent.mkdir(parents=True, exist_ok=True)
    creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "x",
                                                    "expiresAt": (time.time() + 3600) * 1000}}))


async def _settle():
    """Let every reaper finish."""
    loop = asyncio.get_running_loop()
    for _ in range(3):
        mine = [t for t in usage_refresh._reapers if t.get_loop() is loop]
        if mine:
            await asyncio.gather(*mine)
        await asyncio.sleep(0)


def _check(run_async, login=None):
    async def go():
        result = await usage_refresh.refresh(login or _saved())
        await _settle()
        return result
    return run_async(go())


def test_a_check_runs_the_resolved_claude_with_its_flags(env, fake_usage_check, run_async):
    _check(run_async)
    assert len(fake_usage_check.spawns) == 1
    argv, kwargs = fake_usage_check.spawns[0]
    assert argv == ("/fake/bin/claude", "-p", "--input-format", "stream-json",
                    "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                    "--strict-mcp-config", "--settings", '{"disableAllHooks":true}')
    assert kwargs["cwd"] == str(config.USAGE_CHECK_DIR)
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] == asyncio.subprocess.PIPE
    assert kwargs["stdout"] == asyncio.subprocess.PIPE
    assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert kwargs["limit"] == usage_refresh.LINE_LIMIT


def test_the_binary_falls_back_to_claude(monkeypatch):
    monkeypatch.setattr("aipager.claude_resolve.try_resolve_claude_binary", lambda: None)
    assert usage_refresh._binary() == "claude"


def test_the_binary_is_the_resolved_one(monkeypatch):
    from types import SimpleNamespace
    resolved = SimpleNamespace(chosen=SimpleNamespace(path="/opt/claude/bin/claude"))
    monkeypatch.setattr("aipager.claude_resolve.try_resolve_claude_binary", lambda: resolved)
    assert usage_refresh._binary() == "/opt/claude/bin/claude"


def test_the_binary_is_resolved_off_the_loop(env, fake_usage_check, monkeypatch, run_async):
    seen = []

    async def to_thread(fn, *args):
        seen.append(fn)
        return "/fake/bin/claude"
    monkeypatch.setattr(usage_refresh, "_to_thread", to_thread)
    _check(run_async)
    assert seen == [usage_refresh._binary]


def test_the_check_folder_is_private(env, fake_usage_check, run_async):
    _check(run_async)
    folder = config.USAGE_CHECK_DIR
    assert folder.is_dir()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_the_request_is_one_get_usage_line(env, fake_usage_check, run_async):
    _check(run_async)
    written = fake_usage_check.procs[0].written
    assert len(written) == 1 and written[0].endswith(b"\n")
    request = json.loads(written[0])
    assert request["type"] == "control_request"
    assert request["request"] == {"subtype": "get_usage", "skip_behaviors": True}
    assert re.fullmatch(r"aipager-usage-[0-9a-f]{16}", request["request_id"])


def test_the_session_markers_are_not_passed_on(env, fake_usage_check, run_async):
    env.update(CLAUDECODE="1", CLAUDE_DTACH_SESSION="claude-frontend", PATH="/usr/bin")
    _check(run_async)
    passed = fake_usage_check.spawns[0][1]["env"]
    assert "CLAUDECODE" not in passed
    assert "CLAUDE_DTACH_SESSION" not in passed
    assert passed["PATH"] == "/usr/bin"


def test_the_config_dir_passes_through(env, fake_usage_check, run_async, tmp_path):
    home = tmp_path / "alt-claude"
    env["CLAUDE_CONFIG_DIR"] = str(home)
    _check(run_async, SessionLogin("saved", "", str(home)))
    assert fake_usage_check.spawns[0][1]["env"]["CLAUDE_CONFIG_DIR"] == str(home)


def test_a_token_is_dropped_when_the_credentials_file_is_fresh(env, fake_usage_check,
                                                               run_async):
    _fresh_credentials()
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "tok"
    _check(run_async)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in fake_usage_check.spawns[0][1]["env"]


def test_a_token_is_kept_without_a_fresh_credentials_file(env, fake_usage_check, run_async):
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "tok"
    _check(run_async)
    assert fake_usage_check.spawns[0][1]["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"


def test_the_real_session_env_is_the_sessions(monkeypatch):
    monkeypatch.setattr("aipager.daemon_secrets.build_session_env",
                        lambda base_env=None: {"MARK": "sessions"})
    assert usage_refresh._session_env() == {"MARK": "sessions"}


def test_an_answer_is_kept_as_a_checked_reading(env, fake_usage_check, run_async):
    result = _check(run_async)
    assert result.status == "ok"
    assert result.key == usage_store.plan_key(_saved())
    assert result.windows["five_hour"] == Window(42.0, fake_usage_check.five_resets)
    (reading,) = usage_store.snapshot(None).plan
    assert reading.source == "check" and reading.session == "" and reading.scope == 0
    assert reading.key == result.key
    assert reading.windows == result.windows


@pytest.mark.parametrize("mode, status, reason", [
    ("unsupported", "unsupported", "error_reply"),
    ("unavailable", "unavailable", "no_rate_limits"),
    ("no_windows", "failed", "no_windows"),
], ids=["unsupported", "unavailable", "no-windows"])
def test_an_answer_without_windows_keeps_nothing(env, fake_usage_check, run_async, mode,
                                                 status, reason):
    getattr(fake_usage_check, mode)()
    result = _check(run_async)
    assert (result.status, result.reason) == (status, reason)
    assert result.key == usage_store.plan_key(_saved())
    assert usage_store.snapshot(None).plan == ()


def test_other_lines_before_the_answer_are_skipped(env, fake_usage_check, run_async):
    fake_usage_check.lines = [
        b"not json\n", b"[1, 2]\n", b'{"type": "system", "subtype": "ui_invalidate"}\n',
        b'{"type": "control_response", "response": {"request_id": "x", "subtype": "error"}}\n',
        ValueError("Separator is found, but chunk is longer than limit"),
        b"\xff\xfe\n", b"[" * 100_000 + b"\n"]
    assert _check(run_async).status == "ok"


def test_eof_without_an_answer_is_a_failed_check(env, fake_usage_check, run_async):
    fake_usage_check.answer = None
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "eof")
    assert fake_usage_check.signals == []


def test_a_missing_claude_is_a_failed_check(env, fake_usage_check, run_async):
    fake_usage_check.spawn_error = FileNotFoundError("claude")
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "no_claude")


def test_an_error_is_a_failed_check(env, fake_usage_check, run_async, monkeypatch):
    def boom():
        raise RuntimeError("no env")
    monkeypatch.setattr(usage_refresh, "_session_env", boom)
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "error")
    assert result.key == usage_store.plan_key(_saved())


def test_after_the_answer_the_process_is_let_go(env, fake_usage_check, run_async):
    _check(run_async)
    proc = fake_usage_check.procs[0]
    assert proc.stdin.closed and proc.returncode == 0
    assert fake_usage_check.signals == []
    assert usage_refresh._children == {}


def test_a_process_that_does_not_exit_after_the_answer_is_stopped(env, fake_usage_check,
                                                                 run_async, monkeypatch):
    monkeypatch.setattr(usage_refresh, "EXIT_GRACE", 0.01)
    fake_usage_check.exit_on_close = False
    assert _check(run_async).status == "ok"
    proc = fake_usage_check.procs[0]
    assert fake_usage_check.signals == [(proc.pid, signal.SIGTERM)]
    assert usage_refresh._children == {}


def test_a_check_past_its_time_is_killed_term_then_kill(env, fake_usage_check, run_async,
                                                       monkeypatch):
    monkeypatch.setattr(usage_refresh, "CHECK_ANSWER_TIMEOUT", 0.05)
    monkeypatch.setattr(usage_refresh, "TERM_GRACE", 0.01)
    fake_usage_check.hang = True
    fake_usage_check.ignore_term = True
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "timeout")
    pid = fake_usage_check.procs[0].pid
    assert fake_usage_check.signals == [(pid, signal.SIGTERM), (pid, signal.SIGKILL)]
    assert usage_refresh._children == {}


def test_a_check_past_its_time_that_takes_sigterm_gets_no_sigkill(env, fake_usage_check,
                                                                  run_async, monkeypatch):
    monkeypatch.setattr(usage_refresh, "CHECK_ANSWER_TIMEOUT", 0.05)
    fake_usage_check.hang = True
    _check(run_async)
    pid = fake_usage_check.procs[0].pid
    assert fake_usage_check.signals == [(pid, signal.SIGTERM)]


def test_stop_all_kills_every_live_check(env, fake_usage_check, run_async):
    fake_usage_check.hang = True

    async def go():
        task = asyncio.get_running_loop().create_task(usage_refresh.refresh(_saved()))
        for _ in range(20):
            await asyncio.sleep(0)
            if fake_usage_check.procs and usage_refresh._children:
                break
        usage_refresh.stop_all()
        result = await task
        await _settle()
        return result
    result = run_async(go())
    pid = fake_usage_check.procs[0].pid
    assert (pid, signal.SIGKILL) in fake_usage_check.signals
    assert result.status == "failed"


def test_stop_all_with_nothing_running_does_nothing(fake_usage_check):
    usage_refresh.stop_all()
    assert fake_usage_check.signals == []


def test_stop_all_spares_a_number_that_is_another_process_now(monkeypatch):
    """An ended check's group is ended while its number is nobody's (what it
    started may run); once a process has the number, never."""
    import os
    import types
    sent = []
    free = 2_000_000_000
    while True:
        try:
            os.kill(free, 0)
        except ProcessLookupError:
            break
        except OSError:
            pass
        free -= 1
    taken = os.getppid()
    running = os.getpid()       # a check still running: its number is its own
    monkeypatch.setattr(usage_refresh, "_killpg", lambda pid, sig: sent.append((pid, sig)))
    # 1 is another user's (PermissionError) unless this runs as root: taken either way.
    for pid, rc in ((taken, 0), (1, 0), (free, 0), (running, None)):
        monkeypatch.setitem(usage_refresh._children, pid,
                            types.SimpleNamespace(pid=pid, returncode=rc))
    usage_refresh.stop_all()
    assert sorted(sent) == sorted([(free, signal.SIGKILL), (running, signal.SIGKILL)])


def test_stop_all_survives_a_gone_process(monkeypatch):
    def gone(_pid, _sig):
        raise ProcessLookupError
    monkeypatch.setattr(usage_refresh, "_killpg", gone)
    usage_refresh._children[12345] = object()
    usage_refresh.stop_all()   # no raise


def test_no_check_starts_after_stop_all(env, fake_usage_check, run_async):
    """A /usage or Usage tab load between stop_all and the bot's stop
    spawns nothing (nothing would kill it): not even the folder is made."""
    usage_refresh.stop_all()
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "stopping")
    assert result.key == usage_store.plan_key(_saved())
    assert fake_usage_check.spawns == []
    assert not config.USAGE_CHECK_DIR.exists()


def test_a_check_whose_start_meets_stop_all_spawns_nothing(env, fake_usage_check, run_async,
                                                            monkeypatch):
    """stop_all lands while the binary is resolved (in a thread)."""
    async def to_thread(fn, *args):
        usage_refresh.stop_all()
        return "/fake/bin/claude"
    monkeypatch.setattr(usage_refresh, "_to_thread", to_thread)
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "stopping")
    assert fake_usage_check.spawns == []


def test_a_process_started_as_stop_all_ran_is_killed(env, fake_usage_check, run_async,
                                                     monkeypatch):
    """stop_all lands while the process is being spawned: it missed the
    process, so the check kills its group itself."""
    async def spawn(*argv, **kwargs):
        proc = await fake_usage_check.spawn(*argv, **kwargs)
        usage_refresh.stop_all()
        return proc
    monkeypatch.setattr(usage_refresh, "_create_subprocess_exec", spawn)
    result = _check(run_async)
    assert (result.status, result.reason) == ("failed", "stopping")
    (proc,) = fake_usage_check.procs
    assert (proc.pid, signal.SIGKILL) in fake_usage_check.signals
    assert proc.returncode is not None
    assert usage_store.plan_keys() == frozenset()


def test_reset_for_tests_forgets_a_stop_all(env, fake_usage_check, run_async):
    usage_refresh.stop_all()
    usage_refresh.reset_for_tests()
    assert _check(run_async).status == "ok"


# ---- one check per sign-in ---------------------------------------------------------

def test_concurrent_callers_share_one_check(env, fake_usage_check, run_async):
    async def go():
        results = await asyncio.gather(*(usage_refresh.refresh(_saved()) for _ in range(3)))
        await _settle()
        return results
    results = run_async(go())
    assert len(fake_usage_check.spawns) == 1
    assert all(r == results[0] and r.status == "ok" for r in results)


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(usage_refresh, "_monotonic", lambda: now[0])
    return now


@pytest.mark.parametrize("mode", ["ok", "no_windows"])
def test_a_finished_check_is_reused_for_a_minute(env, fake_usage_check, run_async, clock,
                                                 mode):
    if mode != "ok":
        getattr(fake_usage_check, mode)()
    first = _check(run_async)
    clock[0] += 59
    assert _check(run_async) == first
    assert len(fake_usage_check.spawns) == 1
    clock[0] += 2
    _check(run_async)
    assert len(fake_usage_check.spawns) == 2


@pytest.mark.parametrize("mode", ["unsupported", "unavailable"])
def test_an_unsupported_answer_is_not_asked_again_for_an_hour(env, fake_usage_check,
                                                              run_async, clock, mode):
    """unavailable: a sign-in Claude Code gives no numbers for (a token,
    maybe) stays so; not a new process every minute."""
    getattr(fake_usage_check, mode)()
    _check(run_async)
    clock[0] += 3599
    assert _check(run_async).status == mode
    assert len(fake_usage_check.spawns) == 1
    clock[0] += 2
    _check(run_async)
    assert len(fake_usage_check.spawns) == 2


def test_a_clock_set_back_checks_again(env, fake_usage_check, run_async, clock):
    _check(run_async)
    clock[0] -= 10
    _check(run_async)
    assert len(fake_usage_check.spawns) == 2


def test_a_caller_that_goes_away_does_not_stop_the_check(env, fake_usage_check, run_async,
                                                        monkeypatch):
    gate = {}

    async def go():
        gate["event"] = asyncio.Event()
        real_spawn = fake_usage_check.spawn

        async def slow_spawn(*argv, **kwargs):
            await gate["event"].wait()
            return await real_spawn(*argv, **kwargs)
        monkeypatch.setattr(usage_refresh, "_create_subprocess_exec", slow_spawn)
        loop = asyncio.get_running_loop()
        gone = loop.create_task(usage_refresh.refresh(_saved()))
        staying = loop.create_task(usage_refresh.refresh(_saved()))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gone.cancel()
        await asyncio.sleep(0)
        gate["event"].set()
        result = await staying
        await _settle()
        return gone.cancelled(), result
    cancelled, result = run_async(go())
    assert cancelled
    assert result.status == "ok"
    assert len(fake_usage_check.spawns) == 1
    assert fake_usage_check.signals == []


def test_a_check_left_on_another_loop_is_not_joined(env, fake_usage_check, run_async):
    """A pending check of a loop that is gone (tests make a loop per call)
    is never awaited from another loop."""
    fake_usage_check.hang = True

    async def start():
        asyncio.get_running_loop().create_task(usage_refresh.refresh(_saved()))
        await asyncio.sleep(0)
    run_async(start())
    fake_usage_check.hang = False
    assert _check(run_async).status == "ok"


def test_refresh_never_raises(monkeypatch, run_async):
    def boom(_login):
        raise RuntimeError("x")
    monkeypatch.setattr(usage_store, "plan_key", boom)
    result = run_async(usage_refresh.refresh(_saved()))
    assert (result.status, result.reason) == ("failed", "error")


# ---- which sign-in -------------------------------------------------------------------

def test_the_default_sign_in_of_new_sessions_is_checkable(env):
    assert usage_refresh.checkable_login() == _saved()


def test_a_stored_saved_sign_in_is_checkable_even_off_the_default(env, tmp_path, monkeypatch):
    # New sessions' folder makes them run on a token (a trusted folder's
    # settings), but the stored sign-in is the one the check folder gives.
    default = tmp_path / "work"
    paths = claude_paths.locate({}, cwd=str(default))
    paths.global_config.parent.mkdir(parents=True, exist_ok=True)
    paths.global_config.write_text(json.dumps(
        {"projects": {str(default.resolve()): {"hasTrustDialogAccepted": True}}}))
    (default / ".claude").mkdir()
    (default / ".claude" / "settings.local.json").write_text(
        json.dumps({"env": {"CLAUDE_CODE_OAUTH_TOKEN": "tok"}}))
    assert usage_refresh.checkable_login() is None
    usage_store.note_plan("frontend", {"seven_day": Window(10, NOW + 86400)}, _saved())
    assert usage_refresh.checkable_login() == _saved()


@pytest.mark.parametrize("variables", [
    {"CLAUDE_CODE_OAUTH_TOKEN": "tok", "ANTHROPIC_AUTH_TOKEN": "tok2"},
    {"ANTHROPIC_AUTH_TOKEN": "tok"},
    {"ANTHROPIC_BASE_URL": "https://gateway.example"},
    {"CLAUDE_CODE_USE_BEDROCK": "1"},
], ids=["token-and-auth-token", "auth-token", "gateway", "cloud"])
def test_other_sign_ins_are_not_checked(env, variables):
    env.update(variables)
    assert usage_refresh.checkable_login() is None


@pytest.mark.parametrize("value, checked", [
    ("1", False), ("true", False), (" ON ", False), ("yes", False),
    ("", True), ("0", True), ("false", True),
], ids=["1", "true", "on", "yes", "blank", "0", "false"])
def test_nonessential_traffic_off_means_no_check(env, value, checked):
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = value
    assert (usage_refresh.checkable_login() is not None) is checked


def test_a_relative_config_dir_is_not_checked(env, tmp_path):
    """Resolved against each folder, it is a different home from the check
    folder than for new sessions."""
    env["CLAUDE_CONFIG_DIR"] = "rel-claude"
    assert usage_refresh.checkable_login() is None


def test_a_sign_in_whose_key_is_hashed_is_not_checked(env, tmp_path):
    home = tmp_path / ("h" * 200) / ("o" * 200) / ("m" * 200) / ("e" * 200) / ("x" * 200)
    env["CLAUDE_CONFIG_DIR"] = str(home)
    login = SessionLogin("saved", "", str(home))
    assert usage_store.plan_key(login) != usage_store.login_key(login)
    assert usage_refresh.checkable_login() is None


def test_an_unknown_setup_is_not_checked(env, monkeypatch):
    monkeypatch.setattr("aipager.claude_bootstrap.session_login",
                        lambda env, folder: SessionLogin("unknown"))
    assert usage_refresh.checkable_login() is None


def test_checkable_login_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(usage_refresh, "_session_env", boom)
    assert usage_refresh.checkable_login() is None


def test_a_claude_ai_token_sign_in_is_checked(env, fake_usage_check, run_async):
    """Sessions on CLAUDE_CODE_OAUTH_TOKEN (setup-token) get a check too
    (2026-12-12: such a token reaches claude.ai's connectors, so Claude
    Code may give its plan numbers as well; if not, the answer is
    ``unavailable`` and kept an hour)."""
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "tok"
    login = usage_refresh.checkable_login()
    assert login is not None and login.kind == "token"
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "  "
    assert usage_refresh.checkable_login().kind == "saved"


def test_no_sign_in_to_check_is_skipped(env, fake_usage_check, run_async):
    env["ANTHROPIC_AUTH_TOKEN"] = "tok"
    assert run_async(usage_refresh.refresh_for_view()) == CheckResult("skipped")
    assert fake_usage_check.spawns == []


def test_refresh_for_view_checks_the_checkable_sign_in(env, fake_usage_check, run_async):
    async def go():
        result = await usage_refresh.refresh_for_view()
        await _settle()
        return result
    result = run_async(go())
    assert result.status == "ok" and result.key == usage_store.plan_key(_saved())


def test_refresh_for_view_never_raises(monkeypatch, run_async):
    def boom(why=None):
        raise RuntimeError("x")
    monkeypatch.setattr(usage_refresh, "_checkable", boom)
    assert run_async(usage_refresh.refresh_for_view()).status == "failed"


def test_refresh_for_view_works_out_the_sign_in_off_the_loop(env, fake_usage_check,
                                                              monkeypatch, run_async):
    """checkable_login reads .claude.json and settings files (a torn read
    sleeps): it runs through the _to_thread seam, not on the loop."""
    seen = []

    async def to_thread(fn, *args):
        seen.append(fn)
        return "/fake/bin/claude" if fn is usage_refresh._binary else fn(*args)
    monkeypatch.setattr(usage_refresh, "_to_thread", to_thread)

    async def go():
        result = await usage_refresh.refresh_for_view()
        await _settle()
        return result
    assert run_async(go()).status == "ok"
    assert usage_refresh._checkable in seen


def test_refresh_for_view_reads_the_sessions_env_once(env, fake_usage_check, monkeypatch,
                                                      run_async):
    """The sign-in and the check's environment rest on one reading."""
    reads = []

    def session_env():
        reads.append(1)
        return dict(env)
    monkeypatch.setattr(usage_refresh, "_session_env", session_env)

    async def go():
        result = await usage_refresh.refresh_for_view()
        await _settle()
        return result
    assert run_async(go()).status == "ok"
    assert reads == [1]


def _move_home_by_user_settings(tmp_path, start: str) -> str:
    """The user-level settings.json of *start* moves the config home to an
    absolute folder (the same for every session folder)."""
    moved = tmp_path / "moved-home"
    moved.mkdir()
    Path(start).mkdir(parents=True, exist_ok=True)
    (Path(start) / "settings.json").write_text(
        json.dumps({"env": {"CLAUDE_CONFIG_DIR": str(moved)}}))
    return str(moved)


@pytest.mark.parametrize("start_in_env", [False, True], ids=["default-home", "env-home"])
def test_a_user_settings_moved_home_is_checked_as_is(env, fake_usage_check, run_async,
                                                     tmp_path, start_in_env):
    """Orchestrator decision after iteration 1: a home moved by the
    user-level settings is checked, with the sessions' environment
    unchanged (no CLAUDE_CONFIG_DIR added or changed): Claude Code makes
    the same settings hop for the check folder as for every session."""
    if start_in_env:
        start = str(tmp_path / "start-home")
        env["CLAUDE_CONFIG_DIR"] = start
    else:
        start = _home()
    moved = _move_home_by_user_settings(tmp_path, start)
    login = SessionLogin("saved", "", moved)
    usage_store.note_plan("frontend", {"seven_day": Window(10, NOW + 86400)}, login)
    assert usage_refresh.checkable_login() == login

    async def go():
        result = await usage_refresh.refresh_for_view()
        await _settle()
        return result
    result = run_async(go())
    assert (result.status, result.key) == ("ok", usage_store.plan_key(login))
    (_argv, kwargs), = fake_usage_check.spawns
    assert kwargs["env"].get("CLAUDE_CONFIG_DIR") == env.get("CLAUDE_CONFIG_DIR")


def test_the_daemon_kills_live_checks_when_it_stops():
    """The daemon's stop path calls stop_all (after the self-update
    shutdown, before the bot stops), so no check outlives it."""
    import inspect

    from aipager.cli import daemon
    src = inspect.getsource(daemon._run_daemon)
    assert "usage_refresh.stop_all()" in src
    at = src.index("usage_refresh.stop_all()")
    assert src.index("await _shutdown_updates(bot)") < at < src.index("await bot.stop()")


@pytest.fixture
def tehran_zone(monkeypatch):
    """The process's local zone set far from UTC for one test (this
    machine and CI run in UTC, where a naive time reads the same either
    way), then put back. The zone is set back by hand before ``tzset``
    because monkeypatch restores TZ only after this fixture's teardown;
    its own restore then leaves the same value."""
    import os
    before = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Asia/Tehran")
    time.tzset()
    yield
    if before is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", before)
    time.tzset()


def test_a_naive_reset_time_is_utc_whatever_the_local_zone(tehran_zone):
    window = {"utilization": 1, "resets_at": "2026-12-06T03:20:18"}
    assert parse_usage_answer(_msg(_limits(five_hour=window)), RID).windows[
        "five_hour"].resets_at == 1796527218


def test_an_existing_check_folder_is_made_private(env, fake_usage_check, run_async):
    folder = config.USAGE_CHECK_DIR
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    _check(run_async)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_the_check_folder_goes_through_the_write_guard(env, fake_usage_check, run_async,
                                                       monkeypatch):
    seen = []

    def guard(path):
        seen.append(path)
        raise RuntimeError("refused")
    monkeypatch.setattr(usage_refresh, "check_write", guard)
    result = _check(run_async)
    assert seen == [config.USAGE_CHECK_DIR]
    assert (result.status, result.reason) == ("failed", "error")
    assert fake_usage_check.spawns == []
    assert not config.USAGE_CHECK_DIR.exists()


def test_a_check_that_errs_is_remembered_like_any_other(env, fake_usage_check, run_async,
                                                        monkeypatch, clock):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("no env")
    monkeypatch.setattr(usage_refresh, "_session_env", boom)
    _check(run_async)
    clock[0] += 30
    assert _check(run_async).reason == "error"
    assert calls == [1]


# ---- why no check ran -------------------------------------------------------------------

def _skip_lines(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "aipager.usage_refresh" and "usage.check skipped" in r.getMessage()]


@pytest.mark.parametrize("variables, reason", [
    ({"CLAUDE_CODE_OAUTH_TOKEN": "tok-secret-value", "ANTHROPIC_AUTH_TOKEN": "x"}, "token"),
    ({"ANTHROPIC_BASE_URL": "https://gateway.example"}, "gateway"),
    ({"CLAUDE_CODE_USE_BEDROCK": "1"}, "cloud"),
    ({"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}, "no_traffic"),
    ({"CLAUDE_CONFIG_DIR": "rel-claude"}, "not_stored"),
], ids=["token", "gateway", "cloud", "no-traffic", "not-stored"])
def test_a_skipped_check_says_why(env, variables, reason, fake_usage_check, run_async, caplog):
    """The 2026-12-10 report: no check ever ran on a token sign-in and
    nothing said so."""
    env.update(variables)
    caplog.set_level("INFO", logger="aipager.usage_refresh")
    assert run_async(usage_refresh.refresh_for_view()) == CheckResult("skipped")
    assert _skip_lines(caplog) == [f"usage.check skipped reason={reason}"]
    assert "tok-secret-value" not in caplog.text


def test_a_hashed_sign_in_is_said_to_be_skipped(env, tmp_path, fake_usage_check, run_async,
                                                caplog):
    home = tmp_path / ("h" * 200) / ("o" * 200) / ("m" * 200) / ("e" * 200) / ("x" * 200)
    env["CLAUDE_CONFIG_DIR"] = str(home)
    caplog.set_level("INFO", logger="aipager.usage_refresh")
    assert run_async(usage_refresh.refresh_for_view()) == CheckResult("skipped")
    assert _skip_lines(caplog) == ["usage.check skipped reason=hashed"]


@pytest.mark.parametrize("kind, reason", [("unknown", "unknown"), ("weird", "unknown")],
                         ids=["unknown", "other-kind"])
def test_an_unknown_sign_in_is_said_to_be_skipped(env, monkeypatch, kind, reason,
                                                  fake_usage_check, run_async, caplog):
    monkeypatch.setattr("aipager.claude_bootstrap.session_login",
                        lambda env, folder: SessionLogin(kind))
    caplog.set_level("INFO", logger="aipager.usage_refresh")
    assert run_async(usage_refresh.refresh_for_view()) == CheckResult("skipped")
    assert _skip_lines(caplog) == [f"usage.check skipped reason={reason}"]


def test_a_sign_in_that_cannot_be_worked_out_is_said_to_be_skipped(env, monkeypatch,
                                                                   fake_usage_check,
                                                                   run_async, caplog):
    def boom(env, folder):
        raise RuntimeError("x")
    monkeypatch.setattr("aipager.claude_bootstrap.session_login", boom)
    caplog.set_level("INFO", logger="aipager.usage_refresh")
    assert run_async(usage_refresh.refresh_for_view()) == CheckResult("skipped")
    assert _skip_lines(caplog) == ["usage.check skipped reason=error"]


def test_a_check_that_runs_says_no_skip(env, fake_usage_check, run_async, caplog):
    caplog.set_level("INFO", logger="aipager.usage_refresh")

    async def go():
        result = await usage_refresh.refresh_for_view()
        await _settle()
        return result
    assert run_async(go()).status == "ok"
    assert _skip_lines(caplog) == []
