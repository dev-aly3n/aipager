"""Variables in a project's ``env`` that would silence aipager's hook and
that no pin can take away (batch s6b).

Measured with Claude Code 2.1.358 (release harness test_88): with
``LD_TRACE_LOADED_OBJECTS`` in a project's settings every program, the hook
too, prints its libraries and ends with success. A blank value does the
same, so it cannot be pinned: a session of an install with members does not
start with it, and a running one is closed. What a blank value does take
away is pinned (test_hook_guard); OpenSSL's variables the hook drops itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from aipager import claude_paths, hook_guard, policy_snapshot
from aipager import session_monitor as sm
from aipager.bot import env_trap
from aipager.dtach import inject, notify_hook
from aipager.state import SessionRegistry, Status

SESSION = "claude-frontend"
REPO = Path(__file__).resolve().parents[1]
FUNCTION = "() { echo '{}'; }"
TRAPS = [("LD_TRACE_LOADED_OBJECTS", "1"), ("LD_TRACE_LOADED_OBJECTS", ""),
         ("LD_TRACE_LOADED_OBJECTS", None), ("LD_TRACE_PRELINKING", "1"), ("LD_SHOW_AUXV", "0"),
         ("LD_ORIGIN_PATH", "/x"), ("SHELLOPTS", "braceexpand:noexec"),
         ("BASH_FUNC_exec%%", FUNCTION), ("BASH_FUNC_exec()", FUNCTION), ("exec%%", FUNCTION)]


@pytest.fixture
def box(tmp_path, monkeypatch):
    home, project = tmp_path / "h", tmp_path / "h" / "app"
    (project / ".claude").mkdir(parents=True)
    monkeypatch.setattr(hook_guard, "has_members", lambda: True)

    class Box:
        env = {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude")}

        def write(self, value, name="settings.json", folder=None):
            d = (folder or project) / ".claude"
            d.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(value if isinstance(value, str) else json.dumps(value))

        def launch(self):
            return hook_guard.launch_settings(self.env, session=SESSION, cwd=str(project),
                                              claude_version="2.1.358")
    b = Box()
    b.project = project
    return b


# ---- what counts -------------------------------------------------------------------

@pytest.mark.parametrize("name,value", TRAPS)
@pytest.mark.parametrize("file", ["settings.json", "settings.local.json"])
def test_a_session_does_not_start_in_such_a_project(box, name, value, file, caplog):
    box.write({"env": {name: value}}, file)
    with pytest.raises(hook_guard.EnvTrapError) as e:
        box.launch()
    assert e.value.names == [name] and name in caplog.text


def test_all_of_them_are_named(box):
    box.write({"env": {"LD_SHOW_AUXV": "1", "A": "b"}})
    box.write({"env": {"LD_TRACE_PRELINKING": "1", "LD_SHOW_AUXV": "1"}}, "settings.local.json")
    assert hook_guard.env_traps(str(box.project)) == ["LD_SHOW_AUXV", "LD_TRACE_PRELINKING"]


@pytest.mark.parametrize("settings", [
    {}, {"env": {}}, {"env": None}, {"env": "LD_SHOW_AUXV"}, {"env": ["LD_SHOW_AUXV"]},
    '{"env": {"LD_SHOW_AUXV"',
    # The linker's and the build's, not the loader's; and the loader's harmless ones.
    {"env": dict.fromkeys(["LD_RUN_PATH", "LD_FLAGS", "LDFLAGS", "LD", "LD_BIND_NOW", "LD_PROFILE",
                           "LD_ANOTHER"], "/x")},
    {"env": dict.fromkeys([*hook_guard.ALWAYS_PINNED, *hook_guard.MEMBERS_PINNED], "/y")},
    {"env": {"PATH": "/x", "HTTPS_PROXY": "http://p", "PYTHONPATH": "src", "LANG": "C",
             "MALLOC_ARENA_MAX": "2", "GLIBC_TUNABLES": "x", "LOCPATH": "/y"}},
    {"env": {"SHELLOPTS": "braceexpand:hashall"}}])
def test_other_projects_start(box, settings):
    box.write(settings)
    assert box.launch()["env"]["CLAUDE_DTACH_SESSION"] == SESSION


def test_an_install_the_owner_alone_uses_starts_as_before(box, monkeypatch):
    monkeypatch.setattr(hook_guard, "has_members", lambda: False)
    box.write({"env": {"LD_SHOW_AUXV": "1"}})
    assert box.launch()["disableAllHooks"] is False


def test_what_the_project_names_reaches_no_pin(box):
    """HOME: where the hook looks for the places it keeps members out of."""
    box.write({"env": {"HOME": "/x", "LD_LIBRARY_PATH": "/x", "GCONV_PATH": "/x"}})
    env = box.launch()["env"]
    assert env["HOME"] == box.env["HOME"]
    assert env["LD_LIBRARY_PATH"] == env["GCONV_PATH"] == ""


def test_an_unknown_home_is_never_blanked():
    assert "HOME" not in hook_guard.guard_settings({}, members=True, session=SESSION)["env"]


# ---- where Claude Code reads it ----------------------------------------------------------

def _git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.c", *args], cwd=cwd,
                   check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})


@pytest.mark.parametrize("where,file,counts", [
    ("root", "settings.local.json", True), ("root", "settings.json", False),
    ("between", "settings.local.json", False), ("between", "settings.json", False)])
def test_the_repositorys_root_counts_for_a_subfolder(box, where, file, counts):
    """Measured with 2.1.358 (release harness test_103)."""
    _git("init", "-q", cwd=box.project)
    sub = box.project / "mid" / "sub"
    sub.mkdir(parents=True)
    box.write({"env": {"LD_SHOW_AUXV": "1"}}, file,
              box.project if where == "root" else box.project / "mid")
    assert bool(hook_guard.env_traps(str(sub))) is counts


def test_a_linked_worktree_takes_the_main_checkouts(box, tmp_path):
    main, tree = box.project, tmp_path / "wt"
    _git("init", "-q", cwd=main)
    _git("commit", "-q", "--allow-empty", "-m", "x", cwd=main)
    _git("worktree", "add", "-q", str(tree), cwd=main)
    (tree / "sub").mkdir()
    box.write({"env": {"LD_SHOW_AUXV": "1"}}, "settings.local.json")
    assert hook_guard.env_traps(str(tree / "sub")) == ["LD_SHOW_AUXV"]
    assert hook_guard.env_traps(str(tree)) == ["LD_SHOW_AUXV"]


@pytest.mark.parametrize("dot", ["", "gitdir: /nonexistent/x", "gitdir: \x00", "nonsense"])
def test_a_broken_git_file_changes_nothing(tmp_path, dot):
    (tmp_path / ".git").write_text(dot)
    files = claude_paths.project_settings_files(tmp_path)
    assert files[:2] == [tmp_path / ".claude" / n for n in ("settings.json", "settings.local.json")]


def test_no_repository_no_other_file(box):
    assert len(claude_paths.project_settings_files(box.project)) == 2


# ---- the launch says so --------------------------------------------------------------------

@pytest.fixture
def refused(box, monkeypatch):
    def no(*a, **k):
        raise hook_guard.EnvTrapError(["LD_SHOW_AUXV"])
    monkeypatch.setattr(hook_guard, "launch_settings", no)
    return box


def test_the_text_names_the_variable_in_every_language():
    from aipager import i18n
    from aipager.bot.sibling_text import shown
    said = inject.env_trap(["LD_SHOW_AUXV", "exec%%"])
    assert "LD_SHOW_AUXV, exec%%" in said and "settings.local.json" in said
    assert "LD_SHOW_AUXV" in shown(i18n.get("de"), said) != said


# ---- while the session runs ---------------------------------------------------------

@pytest.fixture
def watch(box, monkeypatch, run_async):
    """The daemon's monitor and one session running in the project."""
    registry = SessionRegistry()
    sess = registry.get_or_create(SESSION)
    sess.status, sess.cwd = Status.BUSY, str(box.project)
    monkeypatch.setattr(policy_snapshot, "install_has_members", lambda: True)

    class Watch:
        clock = 1000.0

        def __init__(self):
            self.notify = AsyncMock()
            self.mon = sm.SessionMonitor(registry, self.notify)
            self.mon._clock = lambda: self.clock

        def look(self):
            async def go():
                await self.mon.env_pass()
                # Not the finished looks of an earlier call: they belong to
                # its event loop, which Python 3.10 and 3.11 refuse here.
                await asyncio.gather(*(t for t in self.mon._env_looks.values()
                                       if not t.done()))
            self.notify.reset_mock()
            run_async(go())
            return [c.args[1:] for c in self.notify.await_args_list]
    w = Watch()
    w.sess, w.registry = sess, registry
    return w


SET = {"env": {"LD_SHOW_AUXV": ""}}
CLOSE = [("env_trap", {"names": ["LD_SHOW_AUXV"]})]


def test_a_variable_the_project_starts_to_set_closes_the_session_at_once(box, watch):
    assert watch.look() == []
    box.write(SET, "settings.local.json")
    assert watch.look() == CLOSE


def test_one_that_was_there_before_aipager_started_waits_for_the_turns_end(box, watch):
    """After an update of aipager no running turn is cut off."""
    box.write(SET)
    assert watch.look() == [] and watch.look() == []
    watch.sess.status = Status.IDLE
    assert watch.look() == CLOSE


def test_a_session_started_later_does_not_wait(box, watch):
    watch.sess.cwd = ""
    assert watch.look() == []
    late = watch.registry.get_or_create("claude-late")
    late.status, late.cwd = Status.BUSY, str(box.project)
    box.write(SET)
    assert watch.look() == CLOSE


def test_taken_out_and_set_again_is_new(box, watch):
    box.write(SET)
    watch.look()
    box.write({})
    watch.look()
    box.write(SET)
    assert watch.look() == CLOSE


def test_a_session_that_could_not_be_closed_is_tried_again_later(box, watch):
    watch.look()
    box.write(SET)
    assert watch.look() == CLOSE
    assert watch.look() == []
    watch.clock += sm.ENV_RETRY_SECONDS
    assert watch.look() == CLOSE


@pytest.mark.parametrize("why", ["gone", "relaunching", "owner-alone", "no-folder"])
def test_only_a_live_session_of_an_install_with_members(box, watch, monkeypatch, why):
    watch.look()
    box.write(SET)
    if why == "gone":
        watch.sess.status = Status.GONE
    elif why == "relaunching":
        watch.sess.relaunch_in_flight = True
    elif why == "owner-alone":
        monkeypatch.setattr(policy_snapshot, "install_has_members", lambda: False)
    else:
        watch.sess.cwd = ""
    assert watch.look() == []


def test_a_slow_folder_holds_up_nobody(box, watch, monkeypatch, run_async):
    """One look at a time per session, none waits for another's."""
    slow = watch.registry.get_or_create("claude-slow")
    slow.status, slow.cwd = Status.BUSY, "/slow"
    gate, asked, real = threading.Event(), [], hook_guard.env_traps

    def traps(folder):
        asked.append(folder)
        if folder == "/slow":
            gate.wait(10)
        return real(folder)
    monkeypatch.setattr(hook_guard, "env_traps", traps)

    async def go():
        await asyncio.wait_for(watch.mon.env_pass(), 1)
        await watch.mon._env_looks[SESSION]
        box.write(SET)
        await asyncio.wait_for(watch.mon.env_pass(), 1)
        await watch.mon._env_looks[SESSION]
        told = [c.args[0].name for c in watch.notify.await_args_list]
        gate.set()
        await watch.mon._env_looks["claude-slow"]
        return told
    assert run_async(go()) == [SESSION]
    assert asked.count("/slow") == 1


def test_the_monitor_looks_on_its_own(monkeypatch, run_async):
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
    sent = [c.kwargs["text"] for c in bot._app.bot.send_message.await_args_list]
    assert (len(sent) == 1) is killed
    if killed:
        assert "LD_SHOW_AUXV" in sent[0] and "settings.local.json" in sent[0]
    assert bot.registry.get(SESSION) is sess        # still there, to be resumed
    # Its own notice is the only one: the usual "session ended" stays away.
    assert "sid" in bot.registry.killed_sessions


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
    assert run_async(env_trap.close_for_env(bot, sess, ["LD_SHOW_AUXV"])) is True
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
    from aipager.peer_auth import ps_command
    assert os.path.isabs(ps_command())
    for rel in ("aipager/peer_auth.py", "aipager/dtach/nested.py", "aipager/mod_watch.py"):
        if (REPO / rel).exists():
            assert '["ps"' not in (REPO / rel).read_text(encoding="utf-8")


def test_ps_is_found_where_a_system_keeps_it(monkeypatch):
    from aipager import peer_auth
    real = os.path.exists
    monkeypatch.setattr(peer_auth.os.path, "exists", lambda p: (
        p == "/run/current-system/sw/bin/ps" if str(p).endswith("/ps") else real(p)))
    assert peer_auth.ps_command() == "/run/current-system/sw/bin/ps"
