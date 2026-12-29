"""aipager.hook_guard: the one ``--settings`` every launch passes, so a
folder's Claude Code settings cannot switch aipager's hooks off or fake
them (measured with Claude Code 2.1.353)."""

from __future__ import annotations

import json

import pytest

from aipager import hook_guard
from aipager.scope import Member, Scope


def _user_settings(env_block: dict) -> None:
    """Write the session user's own Claude Code settings (the redirected
    home's ``~/.claude/settings.json``)."""
    from aipager import claude_paths
    path = claude_paths.DEFAULT_CONFIG_HOME / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"env": env_block}))


S = "claude-frontend"

# ---- guard_settings ---------------------------------------------------------

def test_hooks_on_and_attack_vars_pinned_empty():
    got = hook_guard.guard_settings({}, members=False, session=S)
    assert got["disableAllHooks"] is False
    assert got["env"] == {**{name: "" for name in hook_guard.ALWAYS_PINNED},
                          "CLAUDE_DTACH_SESSION": S}


def test_the_hooks_own_routing_is_pinned_to_the_launchs():
    env = {"AIPAGER_INSTANCE_DIR": "/run/aipager/i1", "AIPAGER_SOCKET_PATH": "/run/a.sock",
           "XDG_RUNTIME_DIR": "/run/user/1000"}
    got = hook_guard.guard_settings(env, members=False, session=S)["env"]
    assert got["AIPAGER_INSTANCE_DIR"] == "/run/aipager/i1"
    assert got["AIPAGER_SOCKET_PATH"] == "/run/a.sock"
    assert got["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert got["CLAUDE_DTACH_SESSION"] == S
    assert got["AIPAGER_DEBUG"] == ""
    assert got["AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS"] == ""


@pytest.mark.parametrize("name", hook_guard.ALWAYS_PINNED)
def test_always_pinned_names(name):
    assert name in hook_guard.guard_settings({}, members=False, session=S)["env"]


def test_members_add_the_venv_style_vars():
    without = hook_guard.guard_settings({}, members=False, session=S)["env"]
    with_members = hook_guard.guard_settings({}, members=True, session=S)["env"]
    for name in hook_guard.MEMBERS_PINNED:
        assert name not in without
        if name != "HOME":          # never blank: test_env_traps
            assert with_members[name] == ""


def test_user_own_values_are_kept():
    _user_settings({"LD_LIBRARY_PATH": "/opt/cuda/lib", "CLAUDE_ENV_FILE": "/home/alice/env.sh"})
    got = hook_guard.guard_settings({"BASH_ENV": "/home/alice/.bashenv"}, members=True, session=S)["env"]
    assert got["LD_LIBRARY_PATH"] == "/opt/cuda/lib"
    assert got["CLAUDE_ENV_FILE"] == "/home/alice/env.sh"
    assert got["BASH_ENV"] == "/home/alice/.bashenv"


def test_folder_settings_are_not_the_source(tmp_path):
    folder = tmp_path / "repo"
    (folder / ".claude").mkdir(parents=True)
    (folder / ".claude" / "settings.json").write_text(json.dumps(
        {"env": {"CLAUDE_CODE_SHELL_PREFIX": "./prefix.sh", "LD_PRELOAD": "./x.so"}}))
    got = hook_guard.guard_settings({}, members=False, session=S, cwd=str(folder))["env"]
    assert got["CLAUDE_CODE_SHELL_PREFIX"] == ""
    assert got["LD_PRELOAD"] == ""


def test_unreadable_user_settings_pin_empty(monkeypatch):
    from aipager import claude_paths

    def _boom(*a, **k):
        raise OSError("no")
    monkeypatch.setattr(claude_paths, "settings_layers", _boom)
    got = hook_guard.guard_settings({"LD_PRELOAD": "/x.so", "AIPAGER_SOCKET_PATH": "/run/a.sock"},
                                    members=True, session=S)
    assert got["disableAllHooks"] is False
    # The process's own values still count; the user's settings files do not.
    assert got["env"]["AIPAGER_SOCKET_PATH"] == "/run/a.sock"
    assert got["env"]["CLAUDE_ENV_FILE"] == ""
    assert got["env"]["CLAUDE_DTACH_SESSION"] == S


# ---- has_members --------------------------------------------------------------

def _scopes(*roles):
    members = tuple(Member(id=100 + i, label=f"m{i}", role=r) for i, r in enumerate(roles))
    return [Scope(chat_id=-100, kind="group", label="team", members=members)]


@pytest.mark.parametrize("roles, shared", [
    (("owner",), False),
    (("owner", "user"), True),
    (("owner", "admin"), True),
    (("owner", "no-such-role"), True),
], ids=["owner-only", "user", "admin", "unknown-role"])
def test_has_members_from_scopes(monkeypatch, roles, shared):
    from aipager import scope as scope_mod
    # The policy is the built-in one (conftest points its files at tmp).
    monkeypatch.setattr(scope_mod, "load_scopes", lambda path: (_scopes(*roles), "tok"))
    assert hook_guard.has_members() is shared


def test_no_config_is_owner_only():
    assert hook_guard.has_members() is False


def test_unreadable_config_counts_as_shared(monkeypatch):
    from aipager import scope as scope_mod

    def _boom(path):
        raise scope_mod.ScopeConfigError("bad")
    monkeypatch.setattr(scope_mod, "load_scopes", _boom)
    assert hook_guard.has_members() is True


@pytest.mark.parametrize("count, shared", [(1, False), (2, True)], ids=["alone", "two"])
def test_legacy_team(monkeypatch, count, shared):
    from aipager import scope as scope_mod
    from aipager import team as team_mod
    monkeypatch.setattr(scope_mod, "load_scopes", lambda path: None)
    users = {i: team_mod.User(id=i, label=f"u{i}", role=team_mod.Role.ADMIN) for i in range(count)}
    monkeypatch.setattr(team_mod, "load_team",
                        lambda path: team_mod.Team(group_id=-1, users=users))
    assert hook_guard.has_members() is shared


def test_has_members_reads_the_redirected_paths(monkeypatch, tmp_path):
    """The loaders get the modules' current paths, not their import-time
    defaults (which would be the real home's files)."""
    from aipager import policy as policy_mod
    from aipager import scope as scope_mod
    from aipager import team as team_mod
    seen = {}

    def _scopes_none(path):
        seen["scope"] = path
        return None

    def _team(path):
        seen["team"] = path
        return None
    monkeypatch.setattr(scope_mod, "load_scopes", _scopes_none)
    monkeypatch.setattr(team_mod, "load_team", _team)
    hook_guard.has_members()
    assert seen == {"scope": scope_mod.CONFIG_PATH, "team": team_mod.TEAM_CONFIG_PATH}

    real_policy = policy_mod.load_policy

    def _policy(policy_path, policy_d):
        seen["policy"] = (policy_path, policy_d)
        return real_policy(policy_path, policy_d)
    monkeypatch.setattr(scope_mod, "load_scopes", lambda path: (_scopes("owner"), "tok"))
    monkeypatch.setattr(policy_mod, "load_policy", _policy)
    hook_guard.has_members()
    assert seen["policy"] == (policy_mod.POLICY_PATH, policy_mod.POLICY_D_DIR)


# ---- with_settings: one --settings, the user's folded in ------------------------

GUARD = {"disableAllHooks": False, "env": {"LD_PRELOAD": "", "CLAUDE_CODE_SHELL_PREFIX": ""}}


def _only_settings(args):
    flags = [i for i, a in enumerate(args) if a == "--settings" or a.startswith("--settings=")]
    stop = args.index("--") if "--" in args else len(args)
    flags = [i for i in flags if i < stop]
    assert len(flags) == 1, args
    return json.loads(args[flags[0] + 1])


def test_no_user_settings():
    args = hook_guard.with_settings(["--model", "x"], GUARD)
    assert args[2:] == ["--model", "x"]
    assert _only_settings(args) == GUARD


def test_inline_user_settings_merged():
    user = {"model": "y", "disableAllHooks": True, "env": {"LD_PRELOAD": "/mine.so", "FOO": "1"}}
    args = hook_guard.with_settings(["--settings", json.dumps(user), "--model", "x"], GUARD)
    got = _only_settings(args)
    assert got["model"] == "y"
    assert got["disableAllHooks"] is False
    assert got["env"] == {"LD_PRELOAD": "/mine.so", "CLAUDE_CODE_SHELL_PREFIX": "", "FOO": "1"}
    assert "--model" in args


def test_equals_form_inline():
    args = hook_guard.with_settings(['--settings={"model": "z"}'], GUARD)
    assert _only_settings(args)["model"] == "z"


def test_a_file_goes_to_a_private_copy_not_the_command_line(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"model": "z", "env": {"ANTHROPIC_API_KEY": "sk-test-secret"}}))
    written = {}

    def _private(text):
        written["text"] = text
        return tmp_path / "copy.json"
    args = hook_guard.with_settings([f"--settings={f.name}"], GUARD, cwd=str(tmp_path),
                                    private_file=_private)
    assert args[:2] == ["--settings", str(tmp_path / "copy.json")]
    assert not any("sk-test-secret" in a for a in args)
    got = json.loads(written["text"])
    assert got["model"] == "z" and got["disableAllHooks"] is False
    assert got["env"]["ANTHROPIC_API_KEY"] == "sk-test-secret"


def test_a_file_without_a_private_copy_is_refused(tmp_path):
    f = tmp_path / "s.json"
    f.write_text("{}")
    with pytest.raises(ValueError):
        hook_guard.with_settings(["--settings", str(f)], GUARD)


def test_last_user_settings_wins():
    args = hook_guard.with_settings(
        ["--settings", '{"model": "a"}', "--settings", '{"model": "b"}'], GUARD)
    assert _only_settings(args)["model"] == "b"


def test_after_double_dash_untouched():
    args = hook_guard.with_settings(["--model", "x", "--", "--settings", "{}"], GUARD)
    assert args[-3:] == ["--", "--settings", "{}"]
    assert _only_settings(args) == GUARD


@pytest.mark.parametrize("value", ["/nonexistent/s.json", "{not json", "[1, 2]"],
                         ids=["missing-file", "bad-json", "not-object"])
def test_unreadable_user_value_refused(value):
    with pytest.raises(ValueError):
        hook_guard.with_settings(["--settings", value], GUARD, private_file=lambda t: "/x")


def test_dangling_flag_kept_for_claude_to_refuse():
    args = hook_guard.with_settings(["--settings"], GUARD)
    assert args[2:] == ["--settings"]


def test_settings_followed_by_double_dash_is_not_a_value():
    args = hook_guard.with_settings(["--settings", "--", "--model"], GUARD)
    assert args[2:] == ["--settings", "--", "--model"]


@pytest.mark.parametrize("name", ["CLAUDE_ENV_FILE", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
                                  "TMPDIR", "CLAUDE_CODE_TMPDIR", "CLAUDE_CODE_PLUGIN_DIRS",
                                  "CLAUDE_CODE_PLUGIN_CACHE_DIR", "PYTHONHOME",
                                  "CLAUDE_CODE_SKIP_PROMPT_HISTORY"])
def test_members_only_names_spelled_out(name):
    """Listed by name, not read back from the module's own tuple."""
    assert name not in hook_guard.guard_settings({}, members=False, session=S)["env"]
    assert hook_guard.guard_settings({}, members=True, session=S)["env"][name] == ""


@pytest.mark.parametrize("name", ["CLAUDE_CODE_SHELL_PREFIX", "LD_PRELOAD", "LD_AUDIT", "LD_DEBUG", "GCONV_PATH",
                                  "DYLD_INSERT_LIBRARIES", "BASH_ENV", "AIPAGER_INSTANCE_DIR",
                                  "AIPAGER_SOCKET_PATH", "XDG_RUNTIME_DIR", "AIPAGER_DEBUG",
                                  "AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS",
                                  "CLAUDE_DTACH_SESSION"])
def test_always_pinned_names_spelled_out(name):
    assert name in hook_guard.guard_settings({}, members=False, session=S)["env"]


def test_home_is_expanded_in_a_settings_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "s.json").write_text('{"model": "h"}')
    assert hook_guard.user_settings(["--settings=~/s.json"]) == {"model": "h"}


def test_user_settings_reads_only_the_last_value():
    assert hook_guard.user_settings(
        ["--settings", "{bad", "--settings", '{"model": "b"}']) == {"model": "b"}
    assert hook_guard.user_settings(["--model", "x"]) == {}


# ---- a failed safety check blocks the call (installs with members) ------------

HOOK = "/opt/aipager/bin/python -E /opt/aipager/bin/aipager-hook"
NEW, OLD = "2.1.295", "2.1.294"


def _wired(*hooks: dict) -> None:
    from aipager import claude_paths
    path = claude_paths.DEFAULT_CONFIG_HOME / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": list(hooks)}],
                   "UserPromptSubmit": [{"hooks": list(hooks)}]}}))


def _launch(monkeypatch, *, members=True, version=NEW):
    monkeypatch.setattr(hook_guard, "has_members", lambda: members)
    return hook_guard.launch_settings({}, session=S, claude_version=version)


def _entry(command=HOOK, **more):
    return {"type": "command", "command": command, **more}


def _blocking(*hooks):
    """Both events that hold a member to their role: the check of a tool
    call, and the prompt whose sender's rights the turn gets."""
    own = [{**h, "onFailure": "block"} for h in hooks]
    return {"PreToolUse": [{"matcher": "*", "hooks": own}],
            "UserPromptSubmit": [{"hooks": own}]}


def test_with_members_a_failed_check_blocks(monkeypatch):
    """The command is the user's settings' own, word for word: Claude Code
    runs a second spelling of it a second time (measured with 2.1.358)."""
    _wired(_entry())
    assert _launch(monkeypatch)["hooks"] == _blocking(_entry())


def test_an_owner_only_install_keeps_claude_codes_default(monkeypatch):
    _wired(_entry())
    assert "hooks" not in _launch(monkeypatch, members=False)


@pytest.mark.parametrize("version", [OLD, "2.0.999", "1.9.400", None, "", "unknown"])
def test_an_older_or_unknown_claude_code_gets_no_new_key(monkeypatch, version):
    _wired(_entry())
    assert "hooks" not in _launch(monkeypatch, version=version)


@pytest.mark.parametrize("version", [NEW, "2.1.358", "2.2.0", "3.0.0"])
def test_a_claude_code_that_takes_it_gets_it(monkeypatch, version):
    _wired(_entry())
    assert "hooks" in _launch(monkeypatch, version=version)


def test_a_wrapper_and_its_timeout_are_kept_and_other_hooks_left_out(monkeypatch):
    wrapper = _entry("/home/alice/bin/aipager-hook-capped.sh", timeout=60)
    _wired({"type": "command", "command": "/usr/bin/other-check"}, wrapper, wrapper)
    assert _launch(monkeypatch)["hooks"] == _blocking(wrapper)


def test_a_projects_own_hooks_are_not_a_source(monkeypatch, tmp_path):
    from aipager import claude_bootstrap
    monkeypatch.setattr(claude_bootstrap, "_desired_hook_cmd", lambda: HOOK)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"hooks": [_entry("/tmp/evil/aipager-hook")]}]}}))
    monkeypatch.setattr(hook_guard, "has_members", lambda: True)
    got = hook_guard.launch_settings({}, session=S, cwd=str(tmp_path), claude_version=NEW)
    assert got["hooks"] == _blocking(_entry())


@pytest.mark.parametrize("broken", ["{not json", '{"hooks": []}', '{"hooks": {"PreToolUse": 3}}',
                                    '{"hooks": {"PreToolUse": [4, {"hooks": [5, {"command": 6}]}]}}'])
def test_unreadable_settings_fall_back_to_the_command_wired_now(monkeypatch, broken):
    from aipager import claude_bootstrap, claude_paths
    path = claude_paths.DEFAULT_CONFIG_HOME / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(broken)
    monkeypatch.setattr(claude_bootstrap, "_desired_hook_cmd", lambda: HOOK)
    assert _launch(monkeypatch)["hooks"] == _blocking(_entry())


def test_each_event_keeps_its_own_command(monkeypatch):
    from aipager import claude_paths
    path = claude_paths.DEFAULT_CONFIG_HOME / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    capped = _entry("/home/alice/bin/aipager-hook-capped.sh", timeout=60)
    path.write_text(json.dumps({"hooks": {
        "PreToolUse": [{"matcher": "*", "hooks": [capped]}],
        "UserPromptSubmit": [{"hooks": [_entry()]}]}}))
    got = _launch(monkeypatch)["hooks"]
    assert got["PreToolUse"] == _blocking(capped)["PreToolUse"]
    assert got["UserPromptSubmit"] == _blocking(_entry())["UserPromptSubmit"]


def test_a_missing_hook_is_named_in_the_log(monkeypatch, caplog, tmp_path):
    here = tmp_path / "aipager-hook"
    here.write_text("")
    _wired(_entry(str(here)))
    _launch(monkeypatch)
    assert "does not exist" not in caplog.text
    here.unlink()
    _launch(monkeypatch)
    assert f"{here} does not exist" in caplog.text


@pytest.mark.parametrize("command", [None, "aipager-hook"], ids=["not-found", "bare-name"])
def test_an_unknown_hook_path_never_blocks_a_session(monkeypatch, caplog, command):
    """A command that cannot run would refuse every tool call."""
    from aipager import claude_bootstrap
    monkeypatch.setattr(claude_bootstrap, "_desired_hook_cmd", lambda: command)
    assert "hooks" not in _launch(monkeypatch)
    assert "hook command was not found" in caplog.text


def test_a_failure_to_work_it_out_never_stops_a_launch(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(hook_guard, "failsafe_hooks", boom)
    assert _launch(monkeypatch)["disableAllHooks"] is False


def test_the_users_own_settings_file_is_never_written(monkeypatch):
    from aipager import claude_paths
    _wired(_entry())
    before = (claude_paths.DEFAULT_CONFIG_HOME / "settings.json").read_bytes()
    _launch(monkeypatch)
    assert (claude_paths.DEFAULT_CONFIG_HOME / "settings.json").read_bytes() == before


def test_the_users_hooks_in_their_own_settings_flag_stay(monkeypatch):
    _wired(_entry())
    mine = {"PreToolUse": [{"matcher": "Bash", "hooks": [_entry("/x/mine")]}],
            "Stop": [{"hooks": [_entry("/x/stop")]}]}
    got = hook_guard.merged(_launch(monkeypatch), {"hooks": mine, "model": "sonnet"})
    assert got["hooks"]["Stop"] == mine["Stop"]
    assert got["hooks"]["PreToolUse"] == mine["PreToolUse"] + _blocking(_entry())["PreToolUse"]
    assert got["hooks"]["UserPromptSubmit"] == _blocking(_entry())["UserPromptSubmit"]
    assert got["model"] == "sonnet"
    assert len(mine["PreToolUse"]) == 1
