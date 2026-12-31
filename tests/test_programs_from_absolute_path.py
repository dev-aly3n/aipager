"""Programs aipager starts come only from an absolute PATH entry, never from
the folder it stands in or the project folder they run in (roadmap 8.169):
a ``.``, an empty entry or a relative one in the daemon's PATH would make
execvp or ``shutil.which`` take a ``git`` or ``dtach`` the folder holds."""

import ast
import inspect
import os
import stat

import pytest

from aipager import programs
from aipager.dtach import inject, launcher
from aipager.miniapp import diff


def _tool(folder, name="git"):
    path = folder / name
    path.write_text("#!/bin/sh\necho planted > \"$0.ran\"\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project folder holding a ``git`` and a ``dtach``, and the test
    standing in it, as the daemon could."""
    folder = tmp_path / "app"
    folder.mkdir()
    _tool(folder)
    _tool(folder, "dtach")
    (folder / "rel").mkdir()
    _tool(folder / "rel")
    monkeypatch.chdir(folder)
    return folder


RELATIVE = [".", "", "rel"]


def test_a_git_in_the_project_is_never_run(tmp_path, project, monkeypatch, run_async):
    tools = tmp_path / "bin"
    tools.mkdir()
    real = _tool(tools)
    monkeypatch.setenv("PATH", os.pathsep.join([*RELATIVE, str(tools)]))
    assert programs.find("git") == str(real)
    run_async(diff._run_git(["status"], str(project)))
    assert not (project / "git.ran").exists() and not (project / "rel" / "git.ran").exists()
    assert (tools / "git.ran").exists()


def test_only_relative_entries_find_no_git(project, monkeypatch, run_async):
    monkeypatch.setenv("PATH", os.pathsep.join(RELATIVE))
    assert programs.find("git") is None
    result = run_async(diff._run_git(["status"], str(project)))
    assert result.not_found and not (project / "git.ran").exists()


def _unpatched(module, name):
    """*module*'s own function *name*, made again from its source: conftest's
    ``_never_spawn_real_dtach`` replaces the launcher's resolver in every
    test (and must). Resolving spawns nothing."""
    tree = ast.parse(inspect.getsource(module))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    space = dict(vars(module))
    exec(compile(ast.Module([node], []), module.__file__, "exec"), space)
    return space[name]


def test_dtach_is_never_taken_from_the_folder(project, monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join(RELATIVE))
    monkeypatch.setitem(__import__("sys").modules, "dtach_bin", None)
    assert _unpatched(launcher, "_resolve_dtach")() is None
    assert inject._resolve_dtach() is None


def test_an_absolute_entry_is_found_as_before(tmp_path, monkeypatch):
    tools = tmp_path / "bin"
    tools.mkdir()
    real = _tool(tools, "dtach")
    monkeypatch.setenv("PATH", os.pathsep.join(["", str(tools)]))
    assert programs.find("dtach") == str(real)
    monkeypatch.delenv("PATH")
    assert programs.find("dtach") is None or os.path.isabs(programs.find("dtach"))


def test_without_dtach_nothing_runs_by_its_bare_name(project, monkeypatch, run_async):
    """No dtach through a full path: a launch says "dtach not installed" and
    a key sent to a session fails, and nothing is started at all."""
    started = []

    async def exec_(*args, **kwargs):
        started.append(args)
        raise AssertionError("started")
    monkeypatch.setattr(inject, "_create_subprocess_exec", exec_)
    monkeypatch.setattr(inject, "_DTACH", None)
    ok, err = run_async(inject.launch_session("web", mode="ask", cwd=str(project)))
    assert (ok, err) == (False, "dtach not installed")
    assert run_async(inject._run([inject._DTACH, "-p", "x.sock"], stdin=b"x")) == (False, "")
    assert started == []
