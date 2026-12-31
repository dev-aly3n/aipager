"""A home folder (or an instance folder, or the control socket's folder)
whose path holds ``[`` or ``]`` is still matched by the safety floor's own
patterns (roadmap 8.160). The floor builds its patterns by putting such a
path in front of a wildcard; read as a pattern, ``[i]`` is a class that
matches ``i``, never the folder's own name, so ``~/.netrc`` was readable
by a member's turn there."""

from __future__ import annotations

import os

import pytest

from aipager import hook_guard, instance, root_rule, safety, send_check

NAMES = ["al[i]ce", "a]b", "[x", "o[!a]p", "q*r?"]


@pytest.fixture(params=NAMES)
def home(tmp_path, monkeypatch, request):
    h = tmp_path / "home" / request.param
    (h / ".ssh").mkdir(parents=True)
    (h / ".claude").mkdir()
    (h / "proj").mkdir()
    monkeypatch.setenv("HOME", str(h))
    assert os.path.expanduser("~") == str(h)
    return h


def _read(path, cwd=None):
    return safety.path_violation("Read", {"file_path": str(path)},
                                 safety.DENY_PATHS_NO_ACCESS + safety.CREDENTIAL_PATHS, (),
                                 cwd=cwd)


@pytest.mark.parametrize("name", [".netrc", ".git-credentials", ".pgpass", ".npmrc",
                                  ".docker/config.json", ".ssh/id_rsa", ".claude/x"])
def test_a_credential_file_stays_protected(home, name):
    assert _read(home / name) is not None
    assert _read("~/" + name) is not None


def test_what_is_not_protected_stays_open(home):
    assert _read(home / "proj" / "a.py") is None
    assert _read(home / ".netrc2") is None


def test_claudes_login_is_never_edited(home):
    assert safety.is_never_edited(str(home / ".claude" / ".credentials.json"))
    assert not safety.is_never_edited(str(home / "proj" / "a.py"))


def test_the_rules_name_the_folder_itself(home):
    """The places named to Claude Code as deny rules are plain paths: its
    rule syntax gets every bracket with a backslash (hook_guard)."""
    for g in safety.never_edited():
        assert "[[]" not in g and "[*]" not in g and "[?]" not in g, g


def test_a_root_in_a_protected_folder_is_refused(home):
    """(A root whose path holds a wildcard character is refused anyway.)"""
    assert root_rule.root_problem(str(home / ".ssh" / "keys")) is not None
    assert root_rule.root_problem("~/.ssh/keys") is not None


def test_the_protected_spot_is_the_folder_itself(home):
    """Where ``~/.netrc`` lives: the home folder by its own name, the file
    by its literal one (``root_rule`` and the searches read these)."""
    assert safety._protected_spots("~/.netrc") == [(str(home / ".netrc"), None)]
    assert safety._protected_spots("~/.ssh/**") == [(str(home / ".ssh"), "**")]


def test_a_protected_file_is_never_sent(home):
    netrc = str(home / ".netrc")
    assert send_check._on_floor(netrc, netrc)


def test_a_search_into_a_protected_folder_is_refused(home):
    reason = safety.path_violation("Grep", {"pattern": "x", "path": str(home / ".ssh")},
                                   safety.DENY_PATHS_NO_ACCESS + safety.CREDENTIAL_PATHS, (),
                                   cwd=str(home / "proj"), write_roots=(str(home / "proj"),))
    assert reason is not None


@pytest.mark.parametrize("name", [*NAMES, "x[*]y", "x[[]y"])
def test_an_instance_folder_with_brackets(tmp_path, monkeypatch, name):
    folder = tmp_path / name
    folder.mkdir()
    monkeypatch.setenv(instance.INSTANCE_ENV, str(folder))
    monkeypatch.setattr(safety, "DENY_PATHS_NO_ACCESS",
                        safety.DENY_PATHS_NO_ACCESS + instance.protected_globs())
    assert safety.is_never_edited(str(folder / "claude-policy-web.json"))
    assert str(folder / "claude-policy-*") in safety.never_edited()
    for g in instance.protected_globs():
        kind = g.rsplit("claude-", 1)[1].split("-")[0]
        assert safety._matches_targets({str(folder / f"claude-{kind}-web.json")}, g), g
    for g in instance.spill_globs():
        assert safety._matches_targets({str(folder / (g.rsplit("/", 1)[1][:-1] + "x"))}, g), g
    for g in instance.no_write_globs():
        target = folder / ("aipager.sock" if g.endswith("**") else g.rsplit("/", 1)[1][:-1] + "x")
        assert safety._matches_targets({str(target)}, g), g
    assert not safety._matches_targets({str(tmp_path / "elsewhere" / "claude-policy-x")},
                                       instance.protected_globs()[0])
    rules = hook_guard.no_edit_rules()
    assert all("[[]" not in r for r in rules)


@pytest.mark.parametrize("name", ["al[i]ce", "q*r?"])
def test_a_home_behind_a_link(tmp_path, monkeypatch, name):
    """The home folder is a link to a folder with brackets in its name: a
    file there is protected by its real path too."""
    real = tmp_path / "disk" / name
    (real / ".ssh").mkdir(parents=True)
    link = tmp_path / "home"
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    assert _read(real / ".netrc") is not None
    assert _read(real / ".ssh" / "id_rsa") is not None
    assert _read(real / "notes.txt") is None


@pytest.mark.parametrize("name", ["l[i]nk", "l*n?k"])
def test_a_home_whose_link_has_brackets(tmp_path, monkeypatch, name):
    """The link itself has them: its real folder is found through it."""
    real = tmp_path / "disk" / "real"
    (real / ".claude").mkdir(parents=True)
    link = tmp_path / name
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    assert _read(real / ".netrc") is not None
    assert safety.is_never_edited(str(real / ".claude" / ".credentials.json"))
    assert str(real / ".claude" / ".credentials.json") in safety.never_edited()


def test_a_linked_home_with_brackets_is_named_plainly(tmp_path, monkeypatch):
    real = tmp_path / "disk" / "al[i]ce"
    (real / ".claude").mkdir(parents=True)
    link = tmp_path / "home"
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    assert str(real / ".claude" / ".credentials.json") in safety.never_edited()
    assert f"Edit({real}/.claude/.credentials.json)".replace("[", "\\[").replace(
        "]", "\\]").replace("Edit(", "Edit(/") in hook_guard.no_edit_rules()


@pytest.mark.parametrize("name", ["p[1]", "p*"])
def test_a_search_of_a_folder_that_holds_a_protected_one(tmp_path, monkeypatch, name):
    project = tmp_path / name
    (project / "inst").mkdir(parents=True)
    monkeypatch.setenv(instance.INSTANCE_ENV, str(project / "inst"))
    reason = safety.path_violation("Grep", {"pattern": "x", "path": str(project)},
                                   instance.protected_globs(), (), cwd=str(project),
                                   write_roots=(str(project),))
    assert reason is not None and "reaches protected path" in reason
