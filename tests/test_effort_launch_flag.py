"""The chat's effort default reaches a launch as ``--effort <level>``.

Version-gated (``xhigh`` arrived in Claude Code 2.1.111; an unknown flag
stops a launch), argv-safe (a value starting with ``-`` or not one of the
five levels is refused), never ``CLAUDE_CODE_EFFORT_LEVEL`` (probed: it
locks the session against a later ``/effort``). A relaunch passes the
session's ``launch_effort`` again while ``EFFORT_ON_RESUME`` holds
(probe P3: ``--resume <id> --effort low`` resumed the conversation at
``low`` with no dialog)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from aipager import claude_launch
from aipager.bot import session_ops
from aipager.cli import resume as cli_resume
from aipager.dtach import inject
from aipager.state import TrackedSession


@pytest.mark.parametrize("level,version,expected", [
    ("high", "2.1.328", ("--effort", "high")),
    ("xhigh", "2.1.111", ("--effort", "xhigh")),
    ("xhigh", "2.1.110", ()),
    ("low", None, ()),
    ("low", "garbage", ()),
    ("", "2.1.328", ()),
    ("auto", "2.1.328", ()),
    ("ultracode", "2.1.328", ()),
    ("-x", "2.1.328", ()),
])
def test_effort_args_gate(level, version, expected):
    assert claude_launch.effort_args(level, version) == expected


def test_the_probe_decided_effort_on_resume():
    assert claude_launch.EFFORT_ON_RESUME is True


@pytest.mark.parametrize("bad", ["-x", "--dangerously-skip-permissions", "ultracode", "auto",
                                 "HIGH"])
def test_launch_refuses_a_bad_effort(bad, run_async):
    ok, err = run_async(inject.launch_session("x1", mode="auto", effort=bad))
    assert ok is False and err == "Invalid effort level"


def _make_proc():
    proc = AsyncMock()
    proc.returncode = 0
    proc.communicate = AsyncMock(return_value=(b"", b""))
    return proc


def _launch(monkeypatch, run_async, *, version="2.1.328", **kw):
    """Run launch_session with the spawn and the binary stubbed (the
    module's own seams); return the bash command and the env it got."""
    captured = {}

    async def _fake_exec(*args, **kwargs):
        captured["args"] = args
        captured["env"] = kwargs.get("env") or {}
        return _make_proc()
    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    calls = {"n": 0}

    def _is_socket(self):
        calls["n"] += 1
        return calls["n"] > 1
    monkeypatch.setattr(inject.Path, "is_socket", _is_socket)
    from aipager.claude_resolve import ClaudeInstall, ResolvedClaude
    path = "/opt/alice/claude-fake"
    resolved = ResolvedClaude(chosen=ClaudeInstall(path=path, realpath=path, version=version))
    monkeypatch.setattr(inject.claude_resolve, "try_resolve_claude_binary",
                        lambda **k: resolved)
    ok, err = run_async(inject.launch_session("x1", mode="auto", **kw))
    assert ok, err
    return captured["args"][-1], captured["env"]


def test_launch_passes_the_flag_and_never_the_env(monkeypatch, run_async):
    cmd, env = _launch(monkeypatch, run_async, effort="high")
    assert "--effort high" in cmd
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in cmd
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in env


def test_an_old_claude_gets_no_flag(monkeypatch, run_async):
    cmd, _env = _launch(monkeypatch, run_async, version="2.1.100", effort="high")
    assert "--effort" not in cmd


def test_no_effort_no_flag(monkeypatch, run_async):
    cmd, _env = _launch(monkeypatch, run_async)
    assert "--effort" not in cmd


def test_relaunch_effort_follows_effort_on_resume(monkeypatch):
    sess = TrackedSession(name="claude-x1", label="x1")
    sess.launch_effort = "low"
    assert session_ops.relaunch_effort(sess) == "low"
    monkeypatch.setattr(claude_launch, "EFFORT_ON_RESUME", False)
    assert session_ops.relaunch_effort(sess) is None


def test_relaunch_effort_none_for_claude_codes_default():
    sess = TrackedSession(name="claude-x1", label="x1")
    assert session_ops.relaunch_effort(sess) is None


def test_cli_resume_passes_the_saved_effort(monkeypatch):
    assert cli_resume._saved_effort({"launch_effort": "xhigh"}) == "xhigh"
    assert cli_resume._saved_effort({"launch_effort": ""}) is None
    assert cli_resume._saved_effort({"launch_effort": "-x"}) is None
    assert cli_resume._saved_effort({}) is None
    monkeypatch.setattr(claude_launch, "EFFORT_ON_RESUME", False)
    assert cli_resume._saved_effort({"launch_effort": "xhigh"}) is None


def test_launch_effort_persists():
    from aipager.state import SessionRegistry
    reg = SessionRegistry()
    sess = reg.get_or_create("claude-x1")
    sess.label = "x1"
    sess.launch_effort = "high"
    reg.save()
    again = SessionRegistry()
    again.load()
    assert again.get("claude-x1").launch_effort == "high"
