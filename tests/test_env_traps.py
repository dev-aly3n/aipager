"""Variables in a project's ``env`` that would silence aipager's hook and
that no pin can take away (batch s6b).

Measured with Claude Code 2.1.358 (release harness test_88): with
``LD_TRACE_LOADED_OBJECTS`` in a project's settings every program, the hook
too, prints its libraries and ends with success, and a member read
``~/.ssh/key``. A blank value does the same, so it cannot be pinned: a
session of an install with members does not start with it, and a running one
is ended. What a blank value does take away is pinned (test_hook_guard);
OpenSSL's variables the hook drops itself.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from aipager import hook_guard, policy_snapshot
from aipager.bot import env_trap
from aipager.dtach import inject, notify_hook

SESSION = "claude-frontend"
REPO = Path(__file__).resolve().parents[1]
NAMES = ["LD_TRACE_LOADED_OBJECTS", "LD_TRACE_PRELINKING", "LD_SHOW_AUXV", "LD_A_NAME_OF_A_LATER_LOADER",
         "SHELLOPTS"]


@pytest.fixture
def box(tmp_path, monkeypatch):
    home, project = tmp_path / "h", tmp_path / "h" / "app"
    (project / ".claude").mkdir(parents=True)
    monkeypatch.setattr(hook_guard, "has_members", lambda: True)
    monkeypatch.setattr(hook_guard, "_own_hooks", lambda event, layers: [
        {"type": "command", "command": Box.command}])
    monkeypatch.setattr(hook_guard, "_isolated", None)

    class Box:
        command = "/opt/a/bin/python -E /opt/a/bin/aipager-hook"
        env = {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude")}

        def write(self, value, name="settings.json"):
            (project / ".claude" / name).write_text(
                value if isinstance(value, str) else json.dumps(value))

        def launch(self):
            return hook_guard.launch_settings(self.env, session=SESSION, cwd=str(project),
                                              claude_version="2.1.358")
    b = Box()
    b.project = project
    return b


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("file", ["settings.json", "settings.local.json"])
def test_a_session_does_not_start_in_such_a_project(box, name, file, caplog):
    box.write({"env": {name: "1"}}, file)
    with pytest.raises(hook_guard.EnvTrapError):
        box.launch()
    assert name in caplog.text


@pytest.mark.parametrize("value", ["", "0", None, 1])
def test_any_value_counts(box, value):
    box.write({"env": {"LD_SHOW_AUXV": value}})
    with pytest.raises(hook_guard.EnvTrapError):
        box.launch()


@pytest.mark.parametrize("settings", [
    {}, {"env": {}}, {"env": {"PATH": "/x", "HTTPS_PROXY": "http://p", "MALLOC_ARENA_MAX": "2",
                              "GLIBC_TUNABLES": "x", "LOCPATH": "/y", "LANG": "C"}},
    {"env": dict.fromkeys([*hook_guard.ALWAYS_PINNED, *hook_guard.MEMBERS_PINNED], "/y")},
    {"env": {"PYTHONPATH": "/y", "PYTHONSTARTUP": "/y"}},
    {"env": ["LD_SHOW_AUXV"]}, {"LD_SHOW_AUXV": "1"}, "{\"env\": {\"LD_SHOW_AUXV\""])
def test_other_projects_start(box, settings):
    box.write(settings)
    assert box.launch()["env"]["CLAUDE_DTACH_SESSION"] == SESSION


def test_an_install_the_owner_alone_uses_starts_as_before(box, monkeypatch):
    monkeypatch.setattr(hook_guard, "has_members", lambda: False)
    box.write({"env": dict.fromkeys(NAMES, "1")})
    assert box.launch()["env"]["CLAUDE_DTACH_SESSION"] == SESSION


def test_the_chat_and_the_terminal_say_where_to_look():
    assert ".claude/settings.json" in inject.env_trap() and "log" in inject.env_trap()


@pytest.mark.parametrize("command", ["/opt/a/bin/aipager-hook", "/nix/store/x/bin/aipager-hook"])
def test_a_hook_that_python_variables_reach_is_kept_from_them(box, command):
    """Wired without ``python -E`` (a wrapper script): a project's
    ``PYTHONPATH`` would put its own code into the hook."""
    type(box).command = command
    box.write({"env": {"PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "MY_PYTHONPATH": "/y"}})
    box.launch()
    for name in ("PYTHONPATH", "PYTHONUSERBASE", "PYTHONPYCACHEPREFIX", "PYTHON_A_LATER_NAME"):
        box.write({"env": {name: "/y"}})
        with pytest.raises(hook_guard.EnvTrapError):
            box.launch()


def test_an_unknown_wiring_counts_as_reachable(box, monkeypatch):
    def boom(*a):
        raise OSError("x")
    monkeypatch.setattr(hook_guard, "_own_hooks", boom)
    assert hook_guard.hook_isolated(box.env) is False
    monkeypatch.setattr(hook_guard, "_own_hooks", lambda *a: [])
    assert hook_guard.hook_isolated(box.env) is False


def test_only_blanked_names_of_the_loader_are_let_through():
    """What is let through is pinned, whatever the project writes."""
    pins = hook_guard.guard_settings({}, members=True, session=SESSION)["env"]
    for name in ("LD_PRELOAD", "LD_AUDIT", "LD_DEBUG", "LD_LIBRARY_PATH", "GCONV_PATH"):
        assert pins[name] == ""
        assert not hook_guard._is_trap(name, True)


# ---- while the session runs ---------------------------------------------------------

@pytest.fixture
def look(box, run_async, monkeypatch):
    """One look of the daemon's monitor at a session running in the project."""
    from aipager.session_monitor import SessionMonitor
    from aipager.state import SessionRegistry, Status
    registry = SessionRegistry()
    sess = registry.get_or_create(SESSION)
    sess.status, sess.cwd = Status.BUSY, str(box.project)
    monkeypatch.setattr(policy_snapshot, "install_has_members", lambda: True)
    notify = AsyncMock()

    def go():
        notify.reset_mock()
        run_async(SessionMonitor(registry, notify).env_pass())
        return [c.args[1:] for c in notify.await_args_list]
    go.sess = sess
    return go


def test_a_running_session_is_closed_when_the_project_sets_one(box, look):
    assert look() == []
    box.write({"env": {"LD_SHOW_AUXV": ""}}, "settings.local.json")
    assert look() == [("env_trap", {"names": ["LD_SHOW_AUXV"]})]


@pytest.mark.parametrize("why", ["gone", "relaunching", "owner-alone", "no-folder"])
def test_only_a_live_session_of_an_install_with_members(box, look, monkeypatch, why):
    from aipager.state import Status
    box.write({"env": {"LD_SHOW_AUXV": "1"}})
    if why == "gone":
        look.sess.status = Status.GONE
    elif why == "relaunching":
        look.sess.relaunch_in_flight = True
    elif why == "owner-alone":
        monkeypatch.setattr(policy_snapshot, "install_has_members", lambda: False)
    else:
        look.sess.cwd = ""
    assert look() == []


def test_the_monitor_looks_on_its_own(monkeypatch, run_async):
    from aipager import session_monitor as sm
    mon = sm.SessionMonitor(None, AsyncMock())
    seen = []

    async def tick():
        seen.append("tick")

    async def env():
        seen.append("env")

    async def stop(_s):
        raise RuntimeError("end")
    monkeypatch.setattr(mon, "tick", tick)
    monkeypatch.setattr(mon, "env_pass", env)
    monkeypatch.setattr(sm, "_loop_sleep", stop)
    with pytest.raises(RuntimeError):
        run_async(mon._loop())
    assert seen == ["tick", "env"]


@pytest.mark.parametrize("killed", [True, False])
def test_the_chat_is_told_once_it_is_closed(mk_bot, monkeypatch, run_async, killed):
    bot = mk_bot()
    bot._app.bot.send_message = AsyncMock()
    kill = AsyncMock(return_value=killed)
    monkeypatch.setattr(inject, "kill_session", kill)
    sess = bot.registry.get_or_create(SESSION)
    sess.label, sess.claude_session_id, sess.scope_chat_id = "api", "sid", -100
    run_async(bot.notify(sess, "env_trap", {"names": ["LD_SHOW_AUXV"]}))
    kill.assert_awaited_once_with(SESSION)
    sent = [c.args[1] for c in bot._app.bot.send_message.await_args_list]
    assert (len(sent) == 1) is killed
    if killed:
        assert "LD_SHOW_AUXV" in sent[0] and "settings.local.json" in sent[0]
    assert bot.registry.get(SESSION) is sess        # still there, to be resumed


def test_a_parked_background_job_is_stopped_first(mk_bot, monkeypatch, run_async):
    from aipager import claude_jobs
    bot = mk_bot()
    bot._app.bot.send_message = AsyncMock()
    order = []

    async def run(args, timeout):
        order.append(tuple(args))
        raise OSError("x")

    async def kill(name):
        order.append(name)
        return True
    monkeypatch.setattr(claude_jobs, "run_claude", run)
    monkeypatch.setattr(inject, "kill_session", kill)
    sess = bot.registry.get_or_create(SESSION)
    sess.parked_job = "job1"
    assert run_async(env_trap.close(bot, sess, ["LD_DEBUG"])) is True
    assert order == [("stop", "job1"), SESSION]


# ---- the hook's own environment -------------------------------------------------------

def test_no_openssl_is_loaded_before_the_hook_drops_its_variables():
    code = ("import sys, aipager.dtach.notify_hook\n"
            "print([m for m in ('_hashlib', '_ssl', 'hashlib') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(REPO)}, timeout=60, check=True)
    assert out.stdout.strip() == "[]"


@pytest.mark.parametrize("name", ["OPENSSL_CONF", "OPENSSL_CONF_INCLUDE", "OPENSSL_MODULES",
                                  "OPENSSL_ENGINES", "OPENSSL_A_LATER_NAME", "SSL_CERT_FILE",
                                  "SSLKEYLOGFILE", "RANDFILE"])
def test_the_hook_drops_openssls_variables_first(monkeypatch, name):
    monkeypatch.setenv(name, "/srv/x")
    seen = []
    monkeypatch.setattr(notify_hook, "_resolve_worker",
                        lambda s: seen.append(os.environ.get(name)) or None)
    monkeypatch.setattr(notify_hook, "_prepare_cap_notifier", lambda *a: (None, b""))
    monkeypatch.setattr(notify_hook, "_run", lambda *a: None)
    monkeypatch.setattr(notify_hook.resource, "setrlimit", lambda *a: None)
    notify_hook.main()
    assert seen == [None]


def test_a_program_named_ps_in_the_projects_path_is_not_asked():
    """Off Linux the hook asks ``ps`` who its ancestors are."""
    for rel in ("aipager/peer_auth.py", "aipager/dtach/nested.py"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert '["/bin/ps"' in text and '["ps"' not in text
