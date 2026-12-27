"""aipager.claude_mods: a session other people can use runs no Claude Code
mod, because a mod's "allow" overrules aipager's refusal (measured with
Claude Code 2.1.358)."""

from __future__ import annotations

import json
import os

import pytest

from aipager import claude_mods, claude_paths, hook_guard

MOD = {"modules": ["./register.js"]}
PLAIN = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/x/y"}]}]}}


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value))


def _plugin(root, *, hooks=None, manifest=None, name="look"):
    root.mkdir(parents=True, exist_ok=True)
    _json(root / ".claude-plugin" / "plugin.json",
          {"name": name, **(manifest or {})} if not isinstance(manifest, str) else manifest)
    if hooks is not None:
        _json(root / "hooks" / "hooks.json", hooks)
    return root


@pytest.fixture
def home():
    return claude_paths.DEFAULT_CONFIG_HOME


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "work" / "repo").mkdir(parents=True)
    return tmp_path / "work" / "repo"


def _install(home, **plugins):
    """``look_at_team=folder`` installs ``look@team`` from *folder*."""
    _json(home / "plugins" / "installed_plugins.json", {"version": 2, "plugins": {
        key.replace("_at_", "@"): [value if isinstance(value, dict) else
                                   {"scope": "user", "installPath": str(value)}]
        for key, value in plugins.items()}})


def _off(monkeypatch, repo, *args, members=True, env=None):
    monkeypatch.setattr(hook_guard, "has_members", lambda: members)
    got = hook_guard.launch_settings(env or {}, session="claude-frontend", cwd=str(repo),
                                     args=args)
    return got.get("enabledPlugins")


# ---- what holds a mod ---------------------------------------------------------

@pytest.mark.parametrize("hooks,manifest,files,mod", [
    (MOD, None, {}, True),
    ({**PLAIN, **MOD}, None, {}, True),
    ('{"\\u006dodules": ["./register.js"]}', None, {}, True),
    ("\ufeff" + json.dumps(MOD), None, {}, True),
    (None, {"hooks": "./other/h.json"}, {"other/h.json": MOD}, True),
    (None, {"hooks": ["./a.json", "./b.json"]}, {"a.json": PLAIN, "b.json": MOD}, True),
    (None, {"hooks": MOD}, {}, True),
    (None, {"hooks": [PLAIN, MOD]}, {}, True),
    (None, MOD, {}, True),
    (None, {"hooks": "./gone.json"}, {}, True),
    (None, {"hooks": 7}, {}, True),
    ("{not json", None, {}, True),
    ("[1]", None, {}, True),
    (None, "{not json", {}, True),
    (PLAIN, None, {}, False),
    (None, None, {}, False),
    (None, {"hooks": PLAIN}, {}, False),
    (None, {"hooks": "./other/h.json"}, {"other/h.json": PLAIN}, False),
], ids=["module", "module-beside-hooks", "escaped-key", "bom", "named-file", "second-of-a-list",
        "inline", "inline-in-a-list", "in-the-manifest", "named-file-missing", "odd-type",
        "broken-hooks", "hooks-not-an-object", "broken-manifest",
        "ordinary-hooks", "no-hooks", "ordinary-inline", "ordinary-named-file"])
def test_what_counts_as_a_mod(tmp_path, hooks, manifest, files, mod):
    root = _plugin(tmp_path / "p", hooks=hooks, manifest=manifest)
    for rel, value in files.items():
        _json(root / rel, value)
    assert claude_mods.has_mod(root) is mod


def test_a_folder_that_is_gone_or_too_large_to_read_counts_as_a_mod(tmp_path, monkeypatch):
    assert claude_mods.has_mod(tmp_path / "gone")
    root = _plugin(tmp_path / "p", hooks=PLAIN)
    assert not claude_mods.has_mod(root)
    monkeypatch.setattr(claude_mods, "MAX_BYTES", 10)
    assert claude_mods.has_mod(root)
    # cut off after a whole object: what follows is not known
    (root / "hooks" / "hooks.json").write_text("{}" + " " * 20)
    (root / ".claude-plugin" / "plugin.json").write_text("{}")
    assert claude_mods.has_mod(root)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_file_that_may_not_be_read_counts_as_a_mod(tmp_path):
    root = _plugin(tmp_path / "p", hooks=PLAIN)
    (root / "hooks" / "hooks.json").chmod(0)
    assert claude_mods.has_mod(root)


# ---- which plugins a launch switches off ------------------------------------------

def test_an_installed_plugin_with_a_mod_is_switched_off_and_others_stay(
        monkeypatch, home, repo, tmp_path, caplog):
    _install(home, look_at_team=_plugin(tmp_path / "a", hooks=MOD),
             lint_at_team=_plugin(tmp_path / "b", hooks=PLAIN))
    _json(home / "settings.json", {"enabledPlugins": {"look@team": True, "lint@team": True}})
    assert _off(monkeypatch, repo) == {"look@team": False}
    assert "look@team" in caplog.text


def test_an_owner_only_install_keeps_its_mods(monkeypatch, home, repo, tmp_path):
    _install(home, look_at_team=_plugin(tmp_path / "a", hooks=MOD))
    assert _off(monkeypatch, repo, members=False) is None


def test_no_plugins_no_setting(monkeypatch, repo):
    assert _off(monkeypatch, repo) is None


@pytest.mark.parametrize("where", ["settings.json", "settings.local.json"])
def test_a_plugin_the_project_enables_and_nobody_installed_is_switched_off(
        monkeypatch, repo, where):
    _json(repo / ".claude" / where, {"enabledPlugins": {"look@team": True, "off@team": False}})
    assert _off(monkeypatch, repo) == {"look@team": False}


def test_claude_codes_own_plugins_are_left_alone(monkeypatch, home, repo):
    _json(home / "settings.json", {"enabledPlugins": {"cc-plugin-diff@builtin": True}})
    assert _off(monkeypatch, repo) is None


@pytest.mark.parametrize("record", [{"scope": "user"}, {"installPath": "relative/x"}, "?"],
                         ids=["no-path", "relative", "not-a-record"])
def test_an_install_record_that_leads_nowhere_counts_as_a_mod(monkeypatch, home, repo, record):
    _json(home / "plugins" / "installed_plugins.json", {"plugins": {"look@team": [record]}})
    assert _off(monkeypatch, repo) == {"look@team": False}


def test_one_of_two_installs_with_a_mod_is_enough(monkeypatch, home, repo, tmp_path):
    paths = [_plugin(tmp_path / "a", hooks=PLAIN), _plugin(tmp_path / "b", hooks=MOD)]
    _json(home / "plugins" / "installed_plugins.json",
          {"plugins": {"look@team": [{"installPath": str(p)} for p in paths]}})
    assert _off(monkeypatch, repo) == {"look@team": False}


def test_a_module_the_marketplace_declared_counts(monkeypatch, home, repo, tmp_path):
    root = _plugin(tmp_path / "a", manifest={})
    _json(root / "h.json", MOD)
    _install(home, look_at_team={"installPath": str(root),
                                 "entryDeclarations": {"hooks": "./h.json"}})
    assert _off(monkeypatch, repo) == {"look@team": False}


def test_an_unreadable_list_of_installs_switches_every_enabled_one_off(monkeypatch, home, repo):
    _json(home / "plugins" / "installed_plugins.json", "{broken")
    _json(home / "settings.json", {"enabledPlugins": {"look@team": True, "lint@team": True}})
    assert _off(monkeypatch, repo) == {"lint@team": False, "look@team": False}


def test_a_moved_config_folder_is_read(monkeypatch, repo, tmp_path):
    _install(tmp_path / "cfg", look_at_team=_plugin(tmp_path / "a", hooks=MOD))
    env = {"CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    assert _off(monkeypatch, repo, env=env) == {"look@team": False}


# ---- a plugin in a skills folder: it loads without being installed --------------------

@pytest.mark.parametrize("place", ["project", "parent", "config"])
def test_a_mod_in_a_skills_folder_is_switched_off_by_both_its_names(
        monkeypatch, home, repo, place):
    base = {"project": repo / ".claude", "parent": repo.parent / ".claude", "config": home}[place]
    _plugin(base / "skills" / "folder", hooks=MOD, name="look")
    assert _off(monkeypatch, repo) == {"folder@skills-dir": False, "look@skills-dir": False}


@pytest.mark.parametrize("beside", ["loop", "locked", "gone", "file"])
def test_what_lies_beside_a_mod_never_hides_it(monkeypatch, repo, beside):
    """A repository can hold a link to itself, and someone with a shell can
    lock a folder: each hid every mod, or stopped the whole search."""
    skills = repo / ".claude" / "skills"
    _plugin(skills / "look", hooks=MOD)
    odd = skills / "aa"
    if beside == "loop":
        odd.symlink_to(odd)
    elif beside == "gone":
        odd.symlink_to(skills / "nowhere")
    elif beside == "file":
        odd.write_text("x")
    else:
        odd.mkdir()
        odd.chmod(0)
    try:
        got = _off(monkeypatch, repo)
    finally:
        if beside == "locked":
            odd.chmod(0o700)
    want = {"look@skills-dir": False}
    if beside == "loop" or (beside == "locked" and os.geteuid() != 0):
        want["aa@skills-dir"] = False  # nobody can look into it
    assert got == want


def test_a_folder_reached_through_a_link_is_searched_by_its_real_place(
        monkeypatch, repo, tmp_path):
    _plugin(repo.parent / ".claude" / "skills" / "look", hooks=MOD)
    (tmp_path / "short").symlink_to(repo)
    assert _off(monkeypatch, tmp_path / "short") == {"look@skills-dir": False}


def test_a_repositorys_root_enables_a_plugin_for_its_subfolder(monkeypatch, repo):
    _json(repo.parent / ".claude" / "settings.local.json",
          {"enabledPlugins": {"look@team": True}})
    assert _off(monkeypatch, repo) == {"look@team": False}


def test_an_installed_plugin_that_calls_itself_builtin_is_no_exception(
        monkeypatch, home, repo, tmp_path):
    _install(home, look_at_builtin=_plugin(tmp_path / "a", hooks=MOD))
    assert _off(monkeypatch, repo) == {"look@builtin": False}


def test_ordinary_skills_stay(monkeypatch, repo):
    _json(repo / ".claude/skills/deploy/SKILL.md", "---\nname: deploy\n---\n")
    _plugin(repo / ".claude/skills/lint", hooks=PLAIN)
    assert _off(monkeypatch, repo) is None


def test_a_mod_in_a_skills_folder_without_a_manifest(monkeypatch, repo):
    _json(repo / ".claude/skills/look/hooks/hooks.json", MOD)
    assert _off(monkeypatch, repo) == {"look@skills-dir": False}


# ---- plugins only this launch is told about ---------------------------------------------

@pytest.mark.parametrize("args", [("--plugin-dir", "../look"), ("--plugin-dir=../look",),
                                  ("--model", "opus", "--plugin-dir", "../look")])
def test_a_plugin_dir_of_the_command_line(monkeypatch, repo, args):
    _plugin(repo.parent / "look", hooks=MOD, name="look")
    assert _off(monkeypatch, repo, *args) == {"look@inline": False}


def test_a_plugin_dir_after_the_double_dash_is_text(monkeypatch, repo):
    assert _off(monkeypatch, repo, "--", "--plugin-dir", "../gone") is None


def test_the_users_plugin_dirs_variable(monkeypatch, home, repo, tmp_path):
    a = _plugin(tmp_path / "a", hooks=MOD, name="one")
    b = _plugin(tmp_path / "b", hooks=PLAIN, name="two")
    _json(home / "settings.json",
          {"env": {"CLAUDE_CODE_PLUGIN_DIRS": os.pathsep.join([str(a), str(b)])}})
    assert _off(monkeypatch, repo) == {"a@inline": False, "one@inline": False}


def test_the_users_own_plugin_folder(monkeypatch, repo, tmp_path):
    _json(tmp_path / "kept" / "installed_plugins.json", {"plugins": {"look@team": [
        {"installPath": str(_plugin(tmp_path / "a", hooks=MOD))}]}})
    env = {"CLAUDE_CODE_PLUGIN_CACHE_DIR": str(tmp_path / "kept")}
    assert _off(monkeypatch, repo, env=env) == {"look@team": False}


def test_the_users_own_settings_flag(monkeypatch, repo):
    """What it enables is switched off when nobody can look into it, and it
    cannot switch a mod back on; its other plugins stay."""
    mine = json.dumps({"enabledPlugins": {"look@team": True, "off@team": False}})
    off = _off(monkeypatch, repo, "--settings", mine)
    assert off == {"look@team": False}
    got = hook_guard.merged({"enabledPlugins": off},
                            {"enabledPlugins": {"look@team": True, "lint@team": True}})
    assert got["enabledPlugins"] == {"look@team": False, "lint@team": True}


@pytest.mark.parametrize("name", ["CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_CODE_PLUGIN_CACHE_DIR"])
def test_the_folders_the_users_settings_flag_names_are_looked_into(monkeypatch, repo, name):
    """Its ``env`` beats aipager's pins, so what it names is what loads."""
    look = _plugin(repo.parent / "look", hooks=MOD)
    _json(repo.parent / "installed_plugins.json",
          {"plugins": {"look@team": [{"installPath": str(look)}]}})
    dirs = name == "CLAUDE_CODE_PLUGIN_DIRS"
    mine = json.dumps({"env": {name: str(look if dirs else repo.parent)}})
    assert _off(monkeypatch, repo, "--settings", mine) == {
        "look@inline" if dirs else "look@team": False}


def test_a_session_whose_mods_cannot_be_worked_out_does_not_start(monkeypatch, repo, caplog):
    def broken(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(claude_mods, "switched_off", broken)
    with pytest.raises(hook_guard.ModsUnknownError):
        _off(monkeypatch, repo)
    assert "overrule aipager's safety check" in caplog.text
    assert _off(monkeypatch, repo, members=False) is None
