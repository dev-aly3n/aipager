"""What aipager writes into Claude Code's settings for its hook and status
line, for the ways people install it (Homebrew, pipx with and without
~/.local/bin on PATH, snap, Nix): pinned before the lookup moved to the
absolute PATH entries only (roadmap 8.169, review rev-iter1-003), so those
installs keep exactly the command they had. And a `.`, an empty or a
relative PATH entry never puts a relative command there."""

from __future__ import annotations

import os
import stat
import sys

import pytest

from aipager import claude_bootstrap, hook_command
from aipager.wizard import settings_patch

NAMES = ("aipager-hook", "aipager-statusline")


def _script(path, python):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{python}\nimport sys\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _python(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    path.chmod(0o755)
    return path


def _link(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)


def homebrew(t):
    cellar = t / "opt/homebrew/Cellar/aipager/1.10.12/libexec/bin"
    py = _python(cellar / "python")
    for n in NAMES:
        _script(cellar / n, py)
        _link(t / "opt/homebrew/bin" / n, cellar / n)
    return [t / "opt/homebrew/bin", t / "usr/bin"], py, t / "opt/homebrew/bin"


def pipx(t):
    venv = t / "home/.local/share/pipx/venvs/aipager/bin"
    py = _python(venv / "python")
    for n in NAMES:
        _script(venv / n, py)
        _link(t / "home/.local/bin" / n, venv / n)
    return [t / "home/.local/bin", t / "usr/bin"], py, t / "home/.local/bin"


def pipx_off_path(t):
    """The daemon under systemd: ~/.local/bin is not on its PATH; found
    beside the interpreter."""
    _, py, _ = pipx(t)
    return [t / "usr/bin"], py, py.parent


def snap(t):
    root = t / "snap/aipager/42"
    py = _python(root / "bin/python3")
    for n in NAMES:
        _script(root / "bin" / n, py)
    return [root / "bin", root / "usr/bin", t / "usr/bin"], py, root / "bin"


def nix(t):
    store = t / "nix/store/abc-aipager-1.10.12/bin"
    py = _python(t / "nix/store/def-python3-3.12/bin/python3.12")
    for n in NAMES:
        _script(store / n, py)
        _link(t / "home/.nix-profile/bin" / n, store / n)
    dtach = t / "nix/store/ghi-dtach/bin"
    dtach.mkdir(parents=True)
    return [dtach, t / "home/.nix-profile/bin", t / "usr/bin"], py, t / "home/.nix-profile/bin"


LAYOUTS = {f.__name__: f for f in (homebrew, pipx, pipx_off_path, snap, nix)}


@pytest.fixture(params=LAYOUTS)
def layout(request, tmp_path, monkeypatch):
    path, py, where = LAYOUTS[request.param](tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, path)))
    monkeypatch.setattr(sys, "executable", str(py))
    return py, where, where in path


@pytest.mark.parametrize("name", NAMES)
def test_each_install_gets_the_command_it_had(layout, name):
    py, where, _on_path = layout
    expected = str(where / name)
    assert claude_bootstrap._resolve(name) == expected
    assert settings_patch._resolve(name) == expected
    assert hook_command.build(settings_patch._resolve(name)) == f"{py} -E {expected}"


def test_the_wizard_shows_what_it_had(layout):
    _py, where, on_path = layout
    deps = {d.name: d.path for d in settings_patch.check_deps()}
    for n in NAMES:
        assert deps[n] == (str(where / n) if on_path else None)


# ---- a relative PATH entry never reaches the settings or a program run ----

@pytest.fixture
def folder_with_tools(tmp_path, monkeypatch):
    """The person stands in a folder holding all of these, and the PATH has
    `.`, an empty and a relative entry only."""
    here = tmp_path / "project"
    for n in (*NAMES, "pgrep", "pkill", "systemctl", "dtach"):
        _script(here / n, "/bin/sh")
        _script(here / "rel" / n, "/bin/sh")
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", "rel"]))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "nowhere" / "python"))
    return here


@pytest.mark.parametrize("python", ["elsewhere", "relative"])
@pytest.mark.parametrize("name", NAMES)
def test_nothing_relative_is_resolved(folder_with_tools, name, python, monkeypatch):
    if python == "relative":
        # An interpreter named without a folder: "beside it" is the folder
        # the person stands in.
        monkeypatch.setattr(sys, "executable", "python3")
    assert claude_bootstrap._resolve(name) is None
    assert settings_patch._resolve(name) is None
    deps = {d.name: d.path for d in settings_patch.check_deps()}
    assert deps[name] is None


def test_the_wizard_writes_no_relative_command(folder_with_tools):
    settings: dict = {}
    settings_patch._merge_hooks(settings)
    assert settings.get("hooks", {}) == {} and "statusLine" not in settings


def _venv_beside(tmp_path, monkeypatch):
    """The install's scripts beside its interpreter, its folder not on PATH."""
    venv = tmp_path / "venv" / "bin"
    py = _python(venv / "python")
    for n in NAMES:
        _script(venv / n, py)
    monkeypatch.setattr(sys, "executable", str(py))
    return venv


def test_a_statusline_found_only_through_a_relative_entry_is_replaced(
        folder_with_tools, tmp_path, monkeypatch):
    venv = _venv_beside(tmp_path, monkeypatch)
    settings = {"statusLine": {"type": "command", "command": "./aipager-statusline"}}
    settings_patch._merge_hooks(settings)
    assert settings["statusLine"]["command"] == str(venv / "aipager-statusline")
    settings = {"statusLine": {"type": "command", "command": "my-line"}}
    _script(folder_with_tools / "my-line", "/bin/sh")
    settings_patch._merge_hooks(settings)
    assert settings["statusLine"]["command"] == str(venv / "aipager-statusline")


def test_bootstrap_keeps_no_statusline_found_only_relatively(folder_with_tools, tmp_path,
                                                             monkeypatch):
    import json

    from aipager import claude_paths
    venv = _venv_beside(tmp_path, monkeypatch)
    _script(folder_with_tools / "my-line", "/bin/sh")
    home = tmp_path / "claude-home"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps(
        {"statusLine": {"type": "command", "command": "my-line"}}))
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", home)
    claude_bootstrap._ensure_hooks_and_statusline(claude_paths.locate({}))
    data = json.loads((home / "settings.json").read_text())
    assert data["statusLine"]["command"] == str(venv / "aipager-statusline")
    assert all(os.path.isabs(hook_command.script_of(h["command"]))
               for es in data["hooks"].values() for b in es for h in b["hooks"])


def test_the_wizards_daemon_checks_run_no_program_of_the_folder(folder_with_tools,
                                                               monkeypatch):
    import subprocess

    from aipager.wizard import daemon_io
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: ran.append(argv))
    assert daemon_io._systemd_main_pid() is None
    assert ran == []


def test_the_wizards_daemon_lookup_runs_no_pgrep_of_the_folder(folder_with_tools,
                                                               monkeypatch):
    import socket
    import subprocess

    from aipager.wizard import daemon_io

    class _Answers:
        def __init__(self, *a):
            pass

        def settimeout(self, t):
            pass

        def sendto(self, *a):
            pass

        def close(self):
            pass
    ran = []
    monkeypatch.setattr(daemon_io, "_socket_path", lambda: str(folder_with_tools / "x.sock"))
    monkeypatch.setattr(socket, "socket", _Answers)
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: ran.append(argv))
    assert daemon_io._detect_daemon_running() == -1      # up, number unknown
    assert ran == []


def test_uninstall_runs_no_pkill_of_the_folder(folder_with_tools, monkeypatch):
    from aipager import self_update, service, updater
    ran = []
    monkeypatch.setattr(service, "cmd_service", lambda args: 0)
    monkeypatch.setattr(self_update, "_run_command", lambda argv, **k: ran.append(
        argv) or self_update.CommandResult(0, "", False, None))
    updater._stop_daemon()
    assert ran == []


def test_with_a_real_pkill_it_is_run_by_its_full_path(tmp_path, monkeypatch):
    from aipager import self_update, service, updater
    tools = tmp_path / "bin"
    _script(tools / "pkill", "/bin/sh")
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tools)]))
    ran = []
    monkeypatch.setattr(service, "cmd_service", lambda args: 0)
    monkeypatch.setattr(self_update, "_run_command", lambda argv, **k: ran.append(
        list(argv)) or self_update.CommandResult(0, "", False, None))
    updater._stop_daemon()
    assert ran == [[str(tools / "pkill"), "-f", "aipager start"]]
