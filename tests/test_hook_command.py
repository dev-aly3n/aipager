"""aipager.hook_command: the hook runs as ``<python> -E <aipager-hook>``,
so a folder's PYTHONPATH cannot reach it; and every reader of the
settings file still knows that command as aipager's hook."""

from __future__ import annotations

import json
import os
import shlex
import sys

import pytest

from aipager import claude_bootstrap, hook_command


def _script(folder, name="aipager-hook", first=None):
    """A console script whose first line names *first* (default: this
    test's own interpreter)."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    shebang = first if first is not None else f"#!{sys.executable}"
    path.write_text(f"{shebang}\nimport sys\n")
    path.chmod(0o755)
    return str(path)


# ---- build -----------------------------------------------------------------

def test_python_script_runs_with_E(tmp_path):
    script = _script(tmp_path / "bin")
    cmd = hook_command.build(script)
    assert shlex.split(cmd) == [sys.executable, "-E", script]


def test_shell_wrapper_stays_plain(tmp_path):
    script = _script(tmp_path / "bin", first="#!/bin/sh")
    assert hook_command.build(script) == script


def test_pip_long_path_trampoline_stays_plain(tmp_path):
    # pip writes "#!/bin/sh" + an exec line when the interpreter path is long.
    script = _script(tmp_path / "bin", first="#!/bin/sh\n'''exec' \"/x/python\" \"$0\" \"$@\"")
    assert hook_command.build(script) == script


def test_shebang_with_flags_stays_plain(tmp_path):
    script = _script(tmp_path / "bin", first=f"#!{sys.executable} -s")
    assert hook_command.build(script) == script


def test_missing_interpreter_stays_plain(tmp_path):
    script = _script(tmp_path / "bin", first="#!/nonexistent/bin/python3")
    assert hook_command.build(script) == script


def test_relative_or_bare_stays_plain():
    assert hook_command.build("aipager-hook") == "aipager-hook"


def test_unreadable_script_stays_plain(tmp_path):
    assert hook_command.build(str(tmp_path / "gone" / "aipager-hook")) == \
        str(tmp_path / "gone" / "aipager-hook")


def test_spaces_are_quoted_and_read_back(tmp_path):
    script = _script(tmp_path / "my bin")
    cmd = hook_command.build(script)
    assert shlex.split(cmd)[2] == script
    assert hook_command.script_of(cmd) == script
    assert hook_command.is_ours(cmd, "aipager-hook")


# ---- script_of / is_ours ---------------------------------------------------

@pytest.mark.parametrize("cmd, script", [
    ("/v/bin/aipager-hook", "/v/bin/aipager-hook"),
    ("aipager-hook", "aipager-hook"),
    ("/v/bin/python -E /v/bin/aipager-hook", "/v/bin/aipager-hook"),
    ("/v/bin/python -E", "/v/bin/python -E"),
    ("'unclosed -E x", "'unclosed -E x"),
], ids=["plain", "bare", "isolated", "two-words", "bad-quotes"])
def test_script_of(cmd, script):
    assert hook_command.script_of(cmd) == script


@pytest.mark.parametrize("cmd, ours", [
    ("/v/bin/aipager-hook", True),
    ("aipager-hook", True),
    ("/v/bin/python -E /v/bin/aipager-hook", True),
    ("/v/bin/aipager-hook-capped.sh", False),
    ("/v/bin/python -E /v/bin/other", False),
    ("echo aipager-hook", False),
], ids=["plain", "bare", "isolated", "wrapper", "other-script", "mention"])
def test_is_ours(cmd, ours):
    assert hook_command.is_ours(cmd, "aipager-hook") is ours


# ---- the bootstrap writes it and brings its own old entries to it ----------

def _events(settings):
    return {e: [h["command"] for b in blocks for h in b["hooks"]]
            for e, blocks in settings["hooks"].items()}


def test_bootstrap_wires_the_isolated_command(tmp_path):
    script = _script(tmp_path / "bin")
    settings: dict = {}
    assert claude_bootstrap._wire_hooks(settings, hook_command.build(script), None)
    want = hook_command.build(script)
    assert all(cmds == [want] for cmds in _events(settings).values())


@pytest.mark.parametrize("old", ["aipager-hook", "PLAIN"], ids=["bare", "plain-path"])
def test_bootstrap_upgrades_its_own_entries(tmp_path, old):
    script = _script(tmp_path / "bin")
    old = script if old == "PLAIN" else old
    want = hook_command.build(script)
    settings = {"hooks": {e: [{"hooks": [{"type": "command", "command": old}]}]
                          for e in claude_bootstrap._HOOK_EVENTS}}
    assert claude_bootstrap._wire_hooks(settings, want, None)
    assert all(cmds == [want] for cmds in _events(settings).values())
    # Idempotent: a second pass changes nothing.
    assert not claude_bootstrap._wire_hooks(settings, want, None)


def test_bootstrap_upgrades_through_a_symlink(tmp_path):
    script = _script(tmp_path / "venv" / "bin")
    link = tmp_path / "local-bin" / "aipager-hook"
    link.parent.mkdir()
    os.symlink(script, link)
    want = hook_command.build(script)
    settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": str(link)}]}]}}
    claude_bootstrap._wire_hooks(settings, want, None)
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == want


@pytest.mark.parametrize("kept", ["/home/alice/bin/aipager-hook-capped.sh", "OTHER"],
                         ids=["wrapper", "another-install"])
def test_bootstrap_leaves_wrappers_and_other_installs(tmp_path, kept):
    script = _script(tmp_path / "bin")
    kept = _script(tmp_path / "other" / "bin") if kept == "OTHER" else kept
    want = hook_command.build(script)
    settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": kept}]}]}}
    claude_bootstrap._wire_hooks(settings, want, None)
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == kept


@pytest.mark.parametrize("form", ["{0}", "/old/venv/bin/python -E {0}"],
                         ids=["plain", "isolated"])
def test_bootstrap_repoints_a_hook_that_no_longer_exists(tmp_path, form):
    """aipager moved to another folder: the old path can run nothing, and a
    session of an install with members would refuse every message."""
    want = hook_command.build(_script(tmp_path / "bin"))
    gone = form.format("/old/venv/bin/aipager-hook")
    settings = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": gone}, {"type": "command", "command": "/x/other"}]}]}}
    assert claude_bootstrap._wire_hooks(settings, want, None)
    assert [h["command"] for h in settings["hooks"]["PreToolUse"][0]["hooks"]] == [
        want, "/x/other"]


def test_bootstrap_counts_the_isolated_form_as_wired(tmp_path):
    script = _script(tmp_path / "bin")
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": hook_command.build(script)}]}]}}))
    assert claude_bootstrap.hooks_wired(path)


def test_ensure_hooks_writes_isolated_form(tmp_path, monkeypatch):
    script = _script(tmp_path / "bin")
    monkeypatch.setattr(claude_bootstrap, "_resolve",
                        lambda cmd: script if cmd == claude_bootstrap._HOOK_CMD else None)
    from aipager import claude_paths
    paths = claude_paths.for_sessions()
    assert claude_bootstrap._ensure_hooks_and_statusline(paths)
    data = json.loads(paths.user_settings.read_text())
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == hook_command.build(script)


# ---- the wizard and doctor read it the same way -----------------------------

def test_wizard_writes_and_repoints_to_isolated_form(tmp_path, monkeypatch):
    from aipager.wizard import settings_patch
    script = _script(tmp_path / "bin")
    monkeypatch.setattr(settings_patch, "_resolve",
                        lambda cmd: script if cmd == "aipager-hook" else cmd)
    want = hook_command.build(script)
    settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": script}]}]}}
    settings_patch._merge_hooks(settings)
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == want
    assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == want
    # A second run leaves one entry per event, still the isolated form.
    settings_patch._merge_hooks(settings)
    assert _events(settings)["Stop"] == [want]


@pytest.mark.parametrize("cmd", ["/v/bin/python -E /v/bin/aipager-hook",
                                 "'/my apps/bin/python' -E '/my apps/bin/aipager-hook'"],
                         ids=["plain", "quoted"])
def test_doctor_sees_the_isolated_form(cmd):
    from aipager import doctor
    hooks = {"Stop": [{"hooks": [{"type": "command", "command": cmd}]}]}
    assert doctor._aipager_hook_commands(hooks)


def test_bootstrap_counts_a_quoted_isolated_form_as_wired(tmp_path):
    script = _script(tmp_path / "my bin")
    entries = [{"hooks": [{"type": "command", "command": hook_command.build(script)}]}]
    assert claude_bootstrap._has_hook_cmd(entries, "aipager-hook")


def test_interpreter_that_cannot_run_stays_plain(tmp_path):
    py = tmp_path / "venv" / "bin" / "python3"
    py.parent.mkdir(parents=True)
    py.write_text("")
    py.chmod(0o644)
    script = _script(tmp_path / "venv" / "bin", first=f"#!{py}")
    assert hook_command.build(script) == script


# ---- Homebrew: the keg path is gone after `brew upgrade`, opt/ is not ---------

def _brew(tmp_path, version="1.10.1"):
    """A Homebrew-like layout: the venv's python and the script in the
    versioned keg, opt/aipager -> that keg, bin/aipager-hook -> the script."""
    prefix = tmp_path / "homebrew"
    keg_bin = prefix / "Cellar" / "aipager" / version / "libexec" / "bin"
    keg_bin.mkdir(parents=True)
    py = keg_bin / "python"
    os.symlink(sys.executable, py)
    script = _script(keg_bin, first=f"#!{py}")
    opt = prefix / "opt" / "aipager"
    opt.parent.mkdir(exist_ok=True)
    if opt.is_symlink():
        opt.unlink()
    os.symlink(prefix / "Cellar" / "aipager" / version, opt)
    link = prefix / "bin" / "aipager-hook"
    link.parent.mkdir(exist_ok=True)
    if link.is_symlink():
        link.unlink()
    os.symlink(script, link)
    return prefix, str(link)


def test_homebrew_interpreter_is_named_by_its_opt_link(tmp_path):
    prefix, link = _brew(tmp_path)
    words = shlex.split(hook_command.build(link))
    assert words == [f"{prefix}/opt/aipager/libexec/bin/python", "-E", link]


def test_homebrew_command_survives_an_upgrade(tmp_path):
    prefix, link = _brew(tmp_path, "1.10.1")
    before = hook_command.build(link)
    _brew(tmp_path, "1.10.2")
    import shutil
    shutil.rmtree(prefix / "Cellar" / "aipager" / "1.10.1")   # brew's cleanup
    assert hook_command.build(link) == before
    assert os.path.exists(shlex.split(before)[0])


def test_keg_path_without_an_opt_link_stays(tmp_path):
    keg_bin = tmp_path / "Cellar" / "aipager" / "1.0" / "bin"
    keg_bin.mkdir(parents=True)
    os.symlink(sys.executable, keg_bin / "python")
    script = _script(keg_bin, first=f"#!{keg_bin / 'python'}")
    assert shlex.split(hook_command.build(script))[0] == str(keg_bin / "python")


# ---- a launch notices a changed command and wires it again -----------------

def test_launch_rewires_when_the_command_changes(tmp_path, monkeypatch):
    from aipager import claude_paths
    bin_dir = tmp_path / "bin"
    script = _script(bin_dir)
    monkeypatch.setattr(claude_bootstrap, "_resolve",
                        lambda cmd: script if cmd == claude_bootstrap._HOOK_CMD else None)
    paths = claude_paths.for_sessions()
    assert claude_bootstrap.ensure_session_hooks(paths)
    first = hook_command.build(script)
    data = json.loads(paths.user_settings.read_text())
    assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == first
    # The interpreter the script names is replaced (a reinstall elsewhere).
    other = tmp_path / "py2" / "python3"
    other.parent.mkdir()
    os.symlink(sys.executable, other)
    (bin_dir / "aipager-hook").write_text(f"#!{other}\nimport sys\n")
    assert claude_bootstrap.ensure_session_hooks(paths)
    data = json.loads(paths.user_settings.read_text())
    want = hook_command.build(script)
    assert want != first
    assert {h["command"] for blocks in data["hooks"].values()
            for b in blocks for h in b["hooks"]} == {want}


def test_launch_does_not_rewire_when_nothing_changed(tmp_path, monkeypatch):
    from aipager import claude_paths
    script = _script(tmp_path / "bin")
    monkeypatch.setattr(claude_bootstrap, "_resolve",
                        lambda cmd: script if cmd == claude_bootstrap._HOOK_CMD else None)
    paths = claude_paths.for_sessions()
    assert claude_bootstrap.ensure_session_hooks(paths)
    stamp = paths.user_settings.stat().st_mtime_ns
    calls = []
    real = claude_bootstrap._wire_and_check
    monkeypatch.setattr(claude_bootstrap, "_wire_and_check",
                        lambda p: calls.append(p) or real(p))
    assert claude_bootstrap.ensure_session_hooks(paths)
    assert calls == [] and paths.user_settings.stat().st_mtime_ns == stamp
