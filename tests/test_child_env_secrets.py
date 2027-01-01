"""What reaches the programs aipager starts (roadmap 8.174).

aipager's own settings (``CLAUDE_TG_*``: the bot token, the chat id) reach
the daemon's environment from a legacy ``config.env`` (``aipager.config``
loads it into ``os.environ``), a service's ``EnvironmentFile=``, a
LaunchAgent's variables, ``docker run -e`` or a shell that exports them.
No program aipager starts needs them, and in a session anyone with a shell
could read the token. So:

- a Claude Code session (the daemon's ``/new`` and resume, ``aipager
  session`` in a terminal) and every Claude Code aipager runs (the usage
  check, the artifacts helper, ``claude agents``/``stop``, the auth probe)
  gets the daemon's environment without them, everything else unchanged
  (proxy variables, PATH, provider keys on purpose);
- every other program (dtach's client, git, ``ps``, ``pgrep``,
  ``systemctl``, cloudflared, tailscale, an installer) gets it without any
  secret name ``install_source`` lists;
- the daemon's own restart keeps everything (it may be the only place the
  token is).

The goldens compare the whole environment a child sees with the parent's.
"""

from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

import pytest

from aipager import daemon_secrets, install_source

REPO = Path(__file__).resolve().parent.parent

#: Made-up values, never a real secret.
OWN = {
    "CLAUDE_TG_BOT_TOKEN": "123456789:fake-bot-token-for-tests",
    "CLAUDE_TG_CHAT_ID": "-100123",
    "CLAUDE_TG_SOME_LATER_SETTING": "x",
}
CREDENTIALS = {
    "ANTHROPIC_API_KEY": "sk-ant-fake-key-for-tests",
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
    "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-fake-for-tests",
}
#: The person's own environment: every one must reach every child as it is.
PERSONS = {
    "HTTPS_PROXY": "http://127.0.0.1:3128",
    "https_proxy": "http://127.0.0.1:3128",
    "NO_PROXY": "localhost",
    "OPENAI_API_KEY": "fake-other-provider",
    "CLAUDE_CONFIG_DIR_UNRELATED": "kept",
    "AIPAGER_DEBUG": "1",
    "AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS": "30",
    "AIPAGER_TELEGRAM_API_BASE": "http://127.0.0.1:8081",
    "AIPAGER_REPORT_PROMPTS": "0",
    "AIPAGER_WHISPER_MODEL": "tiny",
}


@pytest.fixture
def daemon_env(monkeypatch):
    """The daemon's environment with aipager's settings, credentials and the
    person's own variables in it; no other secret-shaped or session name."""
    for name in list(os.environ):
        if install_source._is_secret_key(name) or name in daemon_secrets.SESSION_MARKERS:
            monkeypatch.delenv(name)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    for name, value in {**OWN, **CREDENTIALS, **PERSONS}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLAUDECODE", "1")      # aipager typed inside a session
    # Read when asked: pytest changes PYTEST_CURRENT_TEST between setup and call.
    return lambda: dict(os.environ)


def _session_golden(before: dict[str, str], daemon_file: dict[str, str] | None = None):
    out = {k: v for k, v in before.items()
           if k not in OWN and k != "CLAUDECODE"}
    out.update({k: v for k, v in (daemon_file or {}).items() if k not in OWN})
    return out


def _tool_golden(before: dict[str, str]):
    return {k: v for k, v in before.items() if k not in OWN and k not in CREDENTIALS}


def _claude_golden(before: dict[str, str]):
    return {k: v for k, v in before.items() if k not in OWN}


# ---- the three environments ------------------------------------------------------

def test_a_session_gets_the_daemons_environment_without_aipagers_own_settings(daemon_env):
    assert daemon_secrets.build_session_env() == _session_golden(daemon_env())


def test_a_session_keeps_provider_keys_proxies_path_and_aipager_names(daemon_env):
    env = daemon_secrets.build_session_env()
    for name in [*CREDENTIALS, *PERSONS, "PATH", "HOME"]:
        assert env.get(name) == daemon_env()[name], name


def test_aipagers_own_settings_in_the_credential_file_do_not_reach_a_session(daemon_env):
    daemon_secrets.DAEMON_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    daemon_secrets.DAEMON_ENV_PATH.write_text(
        "CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-from-the-file\n"
        "CLAUDE_TG_BOT_TOKEN=42:from-the-file\n", encoding="utf-8")
    env = daemon_secrets.build_session_env()
    assert env == _session_golden(daemon_env(), {
        "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-from-the-file"})


def test_a_given_base_environment_loses_aipagers_settings_too():
    base = {"PATH": "/usr/bin", **OWN, "HTTPS_PROXY": "http://p:1"}
    assert daemon_secrets.build_session_env(base) == {"PATH": "/usr/bin",
                                                      "HTTPS_PROXY": "http://p:1"}


def test_a_recovered_credential_still_reaches_a_session(daemon_env, monkeypatch):
    monkeypatch.setattr(daemon_secrets, "_recovered",
                        {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-recovered"})
    env = daemon_secrets.build_session_env()
    assert env == {**_session_golden(daemon_env()),
                   "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-recovered"}


def test_a_program_that_is_not_claude_gets_no_secret(daemon_env):
    assert daemon_secrets.tool_env() == _tool_golden(daemon_env())


def test_a_claude_that_is_not_a_session_keeps_its_credentials(daemon_env):
    assert daemon_secrets.without_own_settings() == _claude_golden(daemon_env())


@pytest.mark.parametrize("name,own", [
    ("CLAUDE_TG_BOT_TOKEN", True), ("CLAUDE_TG_CHAT_ID", True), ("CLAUDE_TG_", True),
    ("CLAUDE_TGX", False), ("AIPAGER_DEBUG", False), ("CLAUDE_CODE_OAUTH_TOKEN", False),
    ("claude_tg_bot_token", False)])
def test_which_names_are_aipagers_own_settings(name, own):
    assert daemon_secrets.is_own_setting(name) is own


def test_the_daemons_own_environment_is_left_as_it_is(daemon_env):
    """Only copies are filtered: a restart (which re-executes with
    ``os.environ``) still has the token where only the environment holds it."""
    daemon_secrets.build_session_env()
    daemon_secrets.tool_env()
    daemon_secrets.without_own_settings()
    assert dict(os.environ) == daemon_env()


def test_a_restart_of_the_daemon_keeps_every_variable(daemon_env, monkeypatch):
    from aipager import self_restart
    monkeypatch.setattr(self_restart, "_launch", None)
    self_restart.capture_launch()
    assert self_restart._snapshot()["env"] == daemon_env()


# ---- what the child process really sees ------------------------------------------

@pytest.fixture
def fake_program(tmp_path):
    """A program that writes the environment it was started with to
    ``<tmp>/seen/<n>.json`` (with its arguments) and ends with 1. With no
    arguments it says ``dtach`` (what the launcher's probe looks for). The
    login shell asked for the token is left to the table below: conftest
    refuses to run it in any test."""
    seen = tmp_path / "seen"
    seen.mkdir()
    prog = tmp_path / "fakeprog"
    prog.write_text(
        f"#!{sys.executable} -I\n"
        "import json, os, sys\n"
        f"seen = {str(seen)!r}\n"
        "n = len(os.listdir(seen))\n"
        "if not sys.argv[1:]:\n"
        "    print('dtach - fake', file=sys.stderr)\n"
        "with open(os.path.join(seen, f'{n}.json'), 'w') as f:\n"
        "    json.dump({'argv': sys.argv[1:], 'env': dict(os.environ)}, f)\n"
        "sys.exit(1)\n", encoding="utf-8")
    prog.chmod(0o700)

    def runs() -> list[dict]:
        return [json.loads((seen / f"{i}.json").read_text())
                for i in range(len(list(seen.iterdir())))]
    return str(prog), runs


def test_the_daemons_new_session_sees_the_session_golden(daemon_env, fake_program,
                                                         monkeypatch, tmp_path, run_async):
    from aipager.dtach import inject
    prog, runs = fake_program
    monkeypatch.setattr(inject, "_DTACH", prog)
    ok, _ = run_async(inject.launch_session("envgolden", mode="ask", cwd=str(tmp_path)))
    assert not ok
    (run,) = [r for r in runs() if r["argv"][:1] == ["-n"]]
    assert run["env"] == _session_golden(daemon_env())


def test_a_resumed_session_sees_the_session_golden(daemon_env, fake_program,
                                                  monkeypatch, tmp_path, run_async):
    from aipager.dtach import inject
    prog, runs = fake_program
    monkeypatch.setattr(inject, "_DTACH", prog)
    monkeypatch.setattr(inject, "_conversation_exists", lambda *a, **k: True)
    run_async(inject.launch_session("envgolden", mode="ask", cwd=str(tmp_path),
                                    resume_id="0f0e0d0c-0000-4000-8000-000000000000"))
    (run,) = [r for r in runs() if r["argv"][:1] == ["-n"]]
    assert "--resume" in run["argv"][-1]
    assert run["env"] == _session_golden(daemon_env())


def test_a_terminal_session_sees_the_session_golden_and_its_probe_the_tool_one(
        daemon_env, fake_program, monkeypatch):
    from aipager.dtach import launcher
    prog, runs = fake_program
    monkeypatch.setattr(launcher, "_resolve_dtach", lambda: prog)
    monkeypatch.setattr(launcher, "_socket_alive", lambda s: False)
    launcher.launch("envgolden")
    (start,) = [r for r in runs() if r["argv"][:1] == ["-n"]]
    assert start["env"] == _session_golden(daemon_env())
    probes = [r for r in runs() if r["argv"] == []]
    assert probes and all(p["env"] == _tool_golden(daemon_env()) for p in probes)


def test_a_terminal_attach_sees_the_tool_golden(daemon_env, fake_program, monkeypatch):
    from aipager.dtach import launcher
    prog, runs = fake_program
    monkeypatch.setattr(launcher, "_master_survived", lambda *a: True)
    monkeypatch.setattr(launcher, "_set_title", lambda name: None)
    monkeypatch.setattr(launcher, "_keep_title", lambda name, stop: None)
    launcher._attach_following(prog, "/nonexistent/envgolden.sock", "envgolden",
                               redraw=False)
    (run,) = [r for r in runs() if r["argv"][:1] == ["-a"]]
    assert run["env"] == _tool_golden(daemon_env())


def test_dtachs_client_sees_the_tool_golden(daemon_env, fake_program, run_async):
    from aipager.dtach import inject
    prog, runs = fake_program
    run_async(inject._run([prog, "-p", "/nonexistent.sock"], stdin=b"x"))
    assert runs()[0]["env"] == _tool_golden(daemon_env())


def test_ps_for_the_session_scan_sees_the_tool_golden(daemon_env, fake_program,
                                                      monkeypatch, tmp_path):
    import subprocess

    from aipager.dtach import inject
    prog, runs = fake_program
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ps").symlink_to(prog)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(subprocess.CalledProcessError):
        inject._ps()
    golden = _tool_golden(daemon_env())
    golden.pop("COLUMNS")
    assert runs()[0]["env"] == golden


def test_systemctl_and_launchctl_see_the_tool_golden(daemon_env, fake_program):
    from aipager import service
    prog, runs = fake_program
    service._run([prog, "--user", "status"])
    service._run([prog, "--user", "status"], capture=False)
    assert [r["env"] for r in runs()] == [_tool_golden(daemon_env())] * 2


def test_doctors_dtach_probe_sees_the_tool_golden(daemon_env, fake_program):
    from aipager import doctor
    prog, runs = fake_program
    doctor._probe_binary(prog, "-V")
    assert runs()[0]["env"] == _tool_golden(daemon_env())


def test_ps_off_linux_sees_the_tool_golden(daemon_env, fake_program):
    from aipager.dtach import nested
    prog, runs = fake_program
    nested._run([prog, "-o", "command="], capture_output=True, check=False)
    assert runs()[0]["env"] == _tool_golden(daemon_env())


def test_claude_version_probe_keeps_the_credentials(daemon_env, fake_program):
    from aipager import claude_resolve
    prog, runs = fake_program
    claude_resolve._verify_candidate(prog)
    assert runs()[0]["env"] == _claude_golden(daemon_env())


def test_git_for_the_diff_sees_the_tool_golden(daemon_env, fake_program, monkeypatch,
                                               tmp_path, run_async):
    from aipager import programs
    from aipager.miniapp import diff
    prog, runs = fake_program
    monkeypatch.setattr(programs, "find", lambda name: prog)
    run_async(diff._run_git(["status"], str(tmp_path)))
    assert runs()[0]["env"] == _tool_golden(daemon_env())


def test_the_usage_check_and_claude_jobs_get_the_session_golden(daemon_env, monkeypatch):
    from aipager import claude_jobs, claude_resolve, usage_refresh
    monkeypatch.setattr(claude_resolve, "try_resolve_claude_binary", lambda **k: None)
    assert usage_refresh._session_env() == _session_golden(daemon_env())
    assert claude_jobs._claude_command(["agents"])[1] == _session_golden(daemon_env())


# ---- every place a program is started chooses its environment ---------------------

_SUBPROCESS = {"run", "Popen", "call", "check_call", "check_output"}
_OS = {"system", "popen", "execv", "execve", "execvp", "execvpe", "execl", "execle",
       "execlp", "execlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe",
       "posix_spawn", "posix_spawnp", "fork", "forkpty"}
_SEAMS = {"_popen", "_execve", "_create_subprocess_exec", "_subprocess_run",
          "run_command", "_run_command", "create_subprocess_exec",
          "create_subprocess_shell"}

#: ``file:function:callee`` -> the ``env`` it is given. A new place that
#: starts a program must be added here with an environment chosen on
#: purpose: ``tool_env()`` for anything that is not Claude Code, the
#: sessions' environment for Claude Code.
SPAWNS = {
    "artifacts/helper.py:_start:_create_subprocess_exec": "env",
    "bot/handlers.py:_install_voice_extra:_create_subprocess_exec": "tool_env()",
    "bot/update_flow.py:_aipager_step:run_command": "install_source.upgrade_env(source)",
    "claude_jobs.py:run_claude:_create_subprocess_exec": "env",
    "claude_jobs.py:run_claude_sync:_subprocess_run": "env",
    "claude_resolve.py:_verify_candidate:subprocess.run": "without_own_settings()",
    "claude_resolve.py:detect_auth:subprocess.run": "env",
    "claude_resolve.py:_run_probe:subprocess.run": "env",
    "doctor.py:_probe_binary:subprocess.run": "tool_env()",
    "dtach/inject.py:_run:_create_subprocess_exec": "daemon_secrets.tool_env()",
    "dtach/inject.py:_fuser_socket_pids:_create_subprocess_exec":
        "daemon_secrets.tool_env()",
    "dtach/inject.py:_ps:subprocess.run": "env",
    "dtach/inject.py:launch_session:_create_subprocess_exec": "session_env",
    "dtach/launcher.py:_dtach_works:subprocess.run": "daemon_secrets.tool_env()",
    "dtach/launcher.py:_attach_following:subprocess.run": "daemon_secrets.tool_env()",
    "dtach/launcher.py:launch:subprocess.run": "session_env",
    "dtach/nested.py:_run:subprocess.run": "tool_env()",
    "dtach/redraw.py:find_pty:subprocess.run": "tool_env()",
    "miniapp/diff.py:_run_git:create_subprocess_exec": "tool_env()",
    "miniapp/tunnel.py:detect_public_url:subprocess.run": "tool_env()",
    "miniapp/tunnel_manager.py:_boot_id:subprocess.run": "tool_env()",
    "miniapp/tunnel_manager.py:_cmdline:subprocess.run": "tool_env()",
    "miniapp/tunnel_manager.py:spawn_and_discover_url:_popen": "tool_env()",
    "miniapp/tunnel_manager.py:_start_guard:_popen": "tool_env()",
    "peer_auth.py:_ps_chain:subprocess.run": "tool_env()",
    # The daemon's own restart: everything it was started with.
    "self_restart.py:spawn_waiter:_popen": "target.env",
    "self_restart.py:after_shutdown:_execve": "target.env",
    "self_update.py:_run_command:subprocess.Popen": "env",
    "self_update.py:run_command:_run_command": "env",
    "self_update.py:_claude_version_at:run_command": "_scrub_env()",
    "self_update.py:probe_installed_version:run_command": "_scrub_env()",
    "self_update.py:probe_restart_target:run_command": "env",
    "self_update.py:run_claude_update:run_command": "_scrub_env()",
    "self_update.py:_systemctl_show:run_command": "_scrub_env()",
    "self_update.py:service_restart_running:run_command": "_scrub_env()",
    "self_update.py:schedule_restart:run_command": "_scrub_env()",
    "self_update.py:cancel_scheduled_restart:run_command": "_scrub_env()",
    "service.py:_run:subprocess.run": "tool_env()",
    "service.py:_discover_token_via_login_shell:subprocess.run": "without_own_settings()",
    "updater.py:cmd_update:run_command": "install_source.upgrade_env(source)",
    "updater.py:_stop_daemon:run_command": "tool_env()",
    "updater.py:_uninstall_binary:run_command": "install_source.spawn_env()",
    "usage_refresh.py:_run_process:_create_subprocess_exec": "env",
    "wizard/daemon_io.py:_detect_daemon_running:subprocess.run": "tool_env()",
    "wizard/daemon_io.py:_systemd_main_pid:subprocess.run": "tool_env()",
}


def _spawn_calls() -> dict[str, set[str | None]]:
    found: dict[str, set[str | None]] = {}
    pkg = REPO / "aipager"
    for path in sorted(pkg.rglob("*.py")):
        rel = path.relative_to(pkg).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack: list[str] = []

        def visit(node):
            is_def = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_def:
                stack.append(node.name)
            if isinstance(node, ast.Call):
                callee = _callee(node.func)
                if callee:
                    env = [k.value for k in node.keywords if k.arg == "env"]
                    if not env and callee.endswith("execve") and len(node.args) >= 3:
                        env = [node.args[2]]
                    key = f"{rel}:{stack[-1] if stack else ''}:{callee}"
                    found.setdefault(key, set()).add(ast.unparse(env[0]) if env else None)
            for child in ast.iter_child_nodes(node):
                visit(child)
            if is_def:
                stack.pop()
        visit(tree)
    return found


def _callee(func) -> str | None:
    if isinstance(func, ast.Name):
        return func.id if func.id in _SEAMS else None
    if not isinstance(func, ast.Attribute):
        return None
    base = func.value
    base_name = base.id if isinstance(base, ast.Name) else None
    if base_name in ("subprocess", "_subprocess") and func.attr in _SUBPROCESS:
        return f"subprocess.{func.attr}"
    if base_name == "os" and func.attr in _OS:
        return f"os.{func.attr}"
    if base_name in ("pty",) and func.attr in ("spawn", "fork"):
        return f"pty.{func.attr}"
    if func.attr in _SEAMS:
        return func.attr
    return None


_FOUND = _spawn_calls()


def test_no_place_starts_a_program_without_a_chosen_environment():
    assert sorted(set(_FOUND) - set(SPAWNS)) == []


@pytest.mark.parametrize("site", sorted(SPAWNS), ids=sorted(SPAWNS))
def test_each_place_gives_the_environment_chosen_for_it(site):
    assert _FOUND.get(site) == {SPAWNS[site]}
