"""aipager.artifacts.helper against a fake Claude Code process speaking the
stream-json control protocol: the capability check, waiting for the
artifacts server, the mcp_call request, falling back from
--strict-mcp-config, errors, a dead process and the stops. No real
claude, no real sign-in, no real signal."""

from __future__ import annotations

import asyncio
import json

import pytest

from aipager.artifacts import helper as h

CAP = h.CAPABILITY
#: Read at import, before the autouse tripwire replaces the attribute.
REAL_LAUNCH_ENV = h._launch_env


class FakeStdin:
    def __init__(self, proc):
        self.proc = proc
        self.closed = False

    def write(self, data):
        for line in data.decode().splitlines():
            self.proc.on_line(json.loads(line))

    async def drain(self):
        pass

    def close(self):
        self.closed = True
        self.proc.finish()


class FakeStdout:
    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()

    async def readline(self):
        return await self.queue.get()


class FakeClaude:
    """One fake helper process. ``servers`` is what mcp_status lists each
    time it is asked (the last entry repeats)."""

    pid_seq = 4000

    def __init__(self, args, *, caps=(CAP,), servers=None, tool=None):
        FakeClaude.pid_seq += 1
        self.pid = FakeClaude.pid_seq
        self.args = args
        self.caps = caps
        self.servers = servers if servers is not None else [
            [{"name": "claude-artifacts", "status": "connected"}]]
        self.tool = tool or (lambda name, args: {"content": [{"type": "text", "text": "ok"}]})
        self.requests: list[dict] = []
        self.returncode = None
        self.stdin = FakeStdin(self)
        self.stdout = FakeStdout()
        self.status_asks = 0

    def answer(self, rid, body=None, *, error=None):
        if error is not None:
            resp = {"subtype": "error", "request_id": rid, "error": error}
        else:
            resp = {"subtype": "success", "request_id": rid, "response": body}
        self.stdout.queue.put_nowait(
            (json.dumps({"type": "control_response", "response": resp}) + "\n").encode())

    def on_line(self, msg):
        self.requests.append(msg)
        req = msg["request"]
        rid = msg["request_id"]
        if req["subtype"] == "initialize":
            self.answer(rid, {"commands": [], "capabilities": list(self.caps)})
        elif req["subtype"] == "mcp_status":
            rows = self.servers[min(self.status_asks, len(self.servers) - 1)]
            self.status_asks += 1
            self.answer(rid, {"mcpServers": rows})
        elif req["subtype"] == "mcp_call":
            out = self.tool(req["tool"], req["arguments"])
            if isinstance(out, tuple) and out[0] == "error":
                self.answer(rid, error=out[1])
            elif out is not None:
                self.answer(rid, out)

    def finish(self):
        if self.returncode is None:
            self.returncode = 0
            self.stdout.queue.put_nowait(b"")

    async def wait(self):
        self.finish()
        return 0


class Spawner:
    def __init__(self, **kw):
        self.kw = kw
        self.procs: list[FakeClaude] = []
        self.per_call: list[dict] = []

    async def __call__(self, binary, *args, **kwargs):
        kw = self.per_call.pop(0) if self.per_call else self.kw
        proc = FakeClaude(args, **kw)
        proc.kwargs = kwargs
        self.procs.append(proc)
        return proc


@pytest.fixture
def spawn(monkeypatch):
    sp = Spawner()
    killed: list[tuple[int, int]] = []

    async def _thread(fn, *a):
        return fn(*a)

    async def _no_sleep(_s):
        await asyncio.sleep(0)

    monkeypatch.setattr(h, "_create_subprocess_exec", sp)
    monkeypatch.setattr(h, "_killpg", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(h, "_launch_env", lambda: {"HOME": "/home/alice"})
    monkeypatch.setattr(h, "_to_thread", _thread)
    monkeypatch.setattr(h, "_sleep", _no_sleep)
    monkeypatch.setattr("aipager.usage_refresh._binary", lambda: "/fake/bin/claude")
    sp.killed = killed
    return sp


def test_a_call_is_an_mcp_call_not_for_the_model(spawn, run_async):
    seen = []
    spawn.kw = {"tool": lambda name, args: seen.append((name, args)) or
                {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}}
    helper = h.Helper()
    assert run_async(helper.call("get_artifact", {"slug": "s1"})) == "ab"
    assert seen == [("mcp__claude-artifacts__get_artifact", {"slug": "s1"})]
    req = [r["request"] for r in spawn.procs[0].requests if r["request"]["subtype"] == "mcp_call"]
    assert req[0]["result_not_for_model"] is True
    proc = spawn.procs[0]
    assert "--no-session-persistence" in proc.args
    assert '{"disableAllHooks":true}' in proc.args
    assert "--strict-mcp-config" in proc.args
    assert proc.kwargs["start_new_session"] is True
    helper.stop_all()


def test_the_tool_prefix_follows_the_servers_real_name(spawn, run_async):
    seen = []
    spawn.kw = {"servers": [[{"name": "claude.ai claude-artifacts", "status": "connected"}]],
                "tool": lambda name, args: seen.append(name) or {"content": []}}
    helper = h.Helper()
    run_async(helper.call("list_artifacts", {}))
    assert seen == ["mcp__claude_ai_claude-artifacts__list_artifacts"]
    helper.stop_all()


def test_one_process_serves_every_call(spawn, run_async):
    helper = h.Helper()

    async def _twice():
        await helper.call("list_artifacts", {})
        await helper.call("list_artifacts", {})
    run_async(_twice())
    assert len(spawn.procs) == 1
    helper.stop_all()


def test_an_old_claude_code_is_unsupported(spawn, run_async):
    spawn.kw = {"caps": ()}
    helper = h.Helper()
    with pytest.raises(h.Unavailable) as e:
        run_async(helper.call("list_artifacts", {}))
    assert e.value.reason == "unsupported"
    assert spawn.killed and spawn.killed[0][0] == spawn.procs[0].pid


def test_it_waits_for_the_server_to_show_up(spawn, run_async):
    spawn.kw = {"servers": [[], [], [{"name": "claude-artifacts", "status": "pending"}]]}
    helper = h.Helper()
    run_async(helper.call("list_artifacts", {}))
    assert spawn.procs[0].status_asks == 3
    helper.stop_all()


def test_no_server_with_strict_starts_once_more_without_it(spawn, run_async, monkeypatch):
    t = [0.0]
    monkeypatch.setattr(h, "_monotonic", lambda: t[0])

    async def _tick(_s):
        t[0] += 10
        await asyncio.sleep(0)
    monkeypatch.setattr(h, "_sleep", _tick)
    spawn.per_call = [{"servers": [[]]}, {}]
    helper = h.Helper()
    assert run_async(helper.call("list_artifacts", {})) == "ok"
    assert "--strict-mcp-config" in spawn.procs[0].args
    assert "--strict-mcp-config" not in spawn.procs[1].args
    helper.stop()
    # remembered: the next start goes straight without it
    run_async(helper.call("list_artifacts", {}))
    assert "--strict-mcp-config" not in spawn.procs[2].args
    helper.stop_all()


def test_no_server_at_all_is_not_found(spawn, run_async, monkeypatch):
    t = [0.0]
    monkeypatch.setattr(h, "_monotonic", lambda: t[0])

    async def _tick(_s):
        t[0] += 10
        await asyncio.sleep(0)
    monkeypatch.setattr(h, "_sleep", _tick)
    spawn.kw = {"servers": [[]]}
    helper = h.Helper()
    with pytest.raises(h.Unavailable) as e:
        run_async(helper.call("list_artifacts", {}))
    assert e.value.reason == "not_found"
    assert len(spawn.procs) == 2


def test_a_server_needing_a_login_is_needs_auth(spawn, run_async):
    spawn.kw = {"servers": [[{"name": "claude-artifacts", "status": "needs-auth"}]]}
    helper = h.Helper()
    with pytest.raises(h.Unavailable) as e:
        run_async(helper.call("list_artifacts", {}))
    assert e.value.reason == "needs_auth"


def test_a_tool_error_is_a_tool_error(spawn, run_async):
    spawn.kw = {"tool": lambda name, args: {"content": [{"type": "text", "text": "nope"}],
                                            "isError": True}}
    helper = h.Helper()
    with pytest.raises(h.ToolError) as e:
        run_async(helper.call("read_artifact", {"slug": "x"}))
    assert e.value.text == "nope"
    helper.stop_all()


def test_an_error_answer_is_a_tool_error(spawn, run_async):
    spawn.kw = {"tool": lambda name, args: ("error", "not allowed")}
    helper = h.Helper()
    with pytest.raises(h.ToolError):
        run_async(helper.call("read_artifact", {"slug": "x"}))
    helper.stop_all()


def test_a_dead_process_fails_the_waiting_call_and_the_next_starts_anew(spawn, run_async):
    def _die(name, args):
        spawn.procs[-1].finish()
        return None
    spawn.kw = {"tool": _die}
    helper = h.Helper()
    with pytest.raises(h.Unavailable) as e:
        run_async(helper.call("list_artifacts", {}))
    assert e.value.reason == "eof"
    spawn.kw = {}
    assert run_async(helper.call("list_artifacts", {})) == "ok"
    assert len(spawn.procs) == 2
    helper.stop_all()


def test_no_claude_binary_is_no_claude(spawn, run_async, monkeypatch):
    async def _missing(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(h, "_create_subprocess_exec", _missing)
    with pytest.raises(h.Unavailable) as e:
        run_async(h.Helper().call("list_artifacts", {}))
    assert e.value.reason == "no_claude"


def test_a_sign_in_without_artifacts_starts_nothing(spawn, run_async, monkeypatch):
    def _no_login():
        raise h.Unavailable("no_login")
    monkeypatch.setattr(h, "_launch_env", _no_login)
    with pytest.raises(h.Unavailable) as e:
        run_async(h.Helper().call("list_artifacts", {}))
    assert e.value.reason == "no_login"
    assert spawn.procs == []


def test_after_stop_all_nothing_starts(spawn, run_async):
    helper = h.Helper()
    run_async(helper.call("list_artifacts", {}))
    helper.stop_all()
    assert spawn.killed[-1] == (spawn.procs[0].pid, 9)
    with pytest.raises(h.Unavailable) as e:
        run_async(helper.call("list_artifacts", {}))
    assert e.value.reason == "stopping"
    assert len(spawn.procs) == 1


def test_an_idle_helper_is_stopped(spawn, run_async, monkeypatch):
    t = [0.0]
    monkeypatch.setattr(h, "_monotonic", lambda: t[0])

    async def _later(_s):
        t[0] += h.IDLE_STOP + 1
        await asyncio.sleep(0)
    monkeypatch.setattr(h, "_sleep", _later)
    helper = h.Helper()

    async def _run():
        await helper.call("list_artifacts", {})
        for _ in range(20):
            await asyncio.sleep(0)
        return helper.running

    assert run_async(_run()) is False
    assert spawn.procs[0].stdin.closed


def test_the_launch_env_needs_a_saved_claude_ai_sign_in(monkeypatch):
    from aipager import claude_bootstrap, usage_refresh
    from aipager.claude_bootstrap import SessionLogin
    monkeypatch.setattr(usage_refresh, "_session_env", lambda: {"HOME": "/home/alice"})
    kinds = iter(["token", "gateway", "saved"])
    monkeypatch.setattr(claude_bootstrap, "session_login",
                        lambda env, folder: SessionLogin(next(kinds)))
    for _ in range(2):
        with pytest.raises(h.Unavailable) as e:
            REAL_LAUNCH_ENV()
        assert e.value.reason == "no_login"
    assert REAL_LAUNCH_ENV()["HOME"] == "/home/alice"


def test_the_launch_env_refuses_nonessential_traffic_off(monkeypatch):
    from aipager import claude_bootstrap, usage_refresh
    from aipager.claude_bootstrap import SessionLogin
    monkeypatch.setattr(usage_refresh, "_session_env",
                        lambda: {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
    monkeypatch.setattr(claude_bootstrap, "session_login",
                        lambda env, folder: SessionLogin("saved"))
    with pytest.raises(h.Unavailable) as e:
        REAL_LAUNCH_ENV()
    assert e.value.reason == "no_login"


def test_a_claude_ai_token_in_the_sessions_env_is_a_claude_ai_sign_in(monkeypatch):
    """Sessions run on CLAUDE_CODE_OAUTH_TOKEN (setup-token): its claude.ai
    connectors work, so the helper runs; an ANTHROPIC_AUTH_TOKEN beside it,
    a token only from a settings file, or an empty one does not count."""
    from aipager import claude_bootstrap, usage_refresh
    from aipager.claude_bootstrap import SessionLogin
    envs = iter([
        {"HOME": "/home/alice", "CLAUDE_CODE_OAUTH_TOKEN": "x"},
        {"CLAUDE_CODE_OAUTH_TOKEN": "x", "ANTHROPIC_AUTH_TOKEN": "y"},
        {"HOME": "/home/alice"},
        {"CLAUDE_CODE_OAUTH_TOKEN": "  "},
    ])
    monkeypatch.setattr(usage_refresh, "_session_env", lambda: dict(next(envs)))
    monkeypatch.setattr(claude_bootstrap, "session_login",
                        lambda env, folder: SessionLogin("token", "env"))
    monkeypatch.setattr(usage_refresh, "_check_env", lambda env, folder: dict(env))
    assert REAL_LAUNCH_ENV()["HOME"] == "/home/alice"
    for _ in range(3):
        with pytest.raises(h.Unavailable) as e:
            REAL_LAUNCH_ENV()
        assert e.value.reason == "no_login"


# ---- why a start failed, in the log -------------------------------------------------

def test_mask_err_hides_key_like_runs_and_unprintables():
    line = "Error: token sk-ant-oat01-AbCdEfGhIjKlMnOpQrStUvWxYz0123 rejected\x1b[0m\n"
    out = h.mask_err(line)
    assert "AbCdEf" not in out and "<masked>" in out and "\x1b" not in out
    assert out.startswith("Error: token") and out.endswith("rejected [0m")
    assert len(h.mask_err("x " * 500)) == 200


def test_server_names_lists_names_and_statuses_only():
    body = {"mcpServers": [{"name": "claude.ai Drive", "status": "connected", "config": {"url": "u"}},
                           {"name": "docs", "status": "pending"}, {"name": 5}, "x"]}
    assert h.server_names(body) == "claude_ai_Drive:connected,docs:pending"
    assert h.server_names({"mcpServers": []}) == "none"
    assert h.server_names(None) == "-"


def test_a_start_without_the_server_logs_the_servers_seen(spawn, run_async, monkeypatch, caplog):
    t = [0.0]
    monkeypatch.setattr(h, "_monotonic", lambda: t[0])

    async def _tick(_s):
        t[0] += 10
        await asyncio.sleep(0)
    monkeypatch.setattr(h, "_sleep", _tick)
    spawn.kw = {"servers": [[{"name": "docs", "status": "connected"}]]}
    helper = h.Helper()
    with caplog.at_level("INFO", logger="aipager.artifacts.helper"):
        with pytest.raises(h.Unavailable):
            run_async(helper.call("list_artifacts", {}))
    lines = [r.getMessage() for r in caplog.records if "start failed" in r.getMessage()]
    assert len(lines) == 2
    assert all("(not_found)" in m and "servers=[docs:connected]" in m for m in lines)


def test_a_debug_file_is_asked_for_only_with_an_absolute_path(monkeypatch):
    monkeypatch.delenv(h.DEBUG_FILE_ENV, raising=False)
    assert h._debug_args() == ()
    monkeypatch.setenv(h.DEBUG_FILE_ENV, "rel/debug.log")
    assert h._debug_args() == ()
    monkeypatch.setenv(h.DEBUG_FILE_ENV, "/srv/x/debug.log")
    assert h._debug_args() == ("--debug-file", "/srv/x/debug.log")
