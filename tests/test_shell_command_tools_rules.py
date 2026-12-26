"""Every tool that runs a shell command is held to the role's command
rules, not only Bash: an admin whose ``cat`` of the bot token was refused
through Bash could run it through Monitor (found 2026-12-26 on 1.10.5).

Everything goes through ``enforce.decide`` with snapshots resolved from
real roles.
"""

from __future__ import annotations

import pytest

from aipager import policy, safety
from aipager import policy_snapshot as ps
from aipager.dtach import enforce

SESSION = "claude-proj"
TOKEN = "cat ~/.config/aipager/aipager.yaml"
SHELLS = ["Bash", "Monitor", "PowerShell"]

_ROLES_YAML = """\
roles:
  dev:
    can_prompt: true
    deny_bash_patterns: ['\\bcurl\\b']
"""


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "snapshot_path", lambda n: tmp_path / f"{n}.policy.json")


def _decide(tmp_path, role_name, tool, tool_input):
    f = tmp_path / "policy.yaml"
    f.write_text(_ROLES_YAML)
    role = policy.load_policy(f, tmp_path / "none.d").get_role(role_name)
    assert role is not None and role.name == role_name
    ps.write_merged_snapshot(SESSION, ps.resolve_snapshot(role, None, None))
    transcript = tmp_path / "t.jsonl"
    transcript.write_text('{"type": "user", "message": {"content": '
                          '"[via Telegram \\u00b7 @bob \\u00b7 role:x]\\ngo"}}\n')
    return enforce.decide({
        "hook_event_name": "PreToolUse", "session": SESSION,
        "session_id": "5b1d7363-aaaa-bbbb-cccc-000000001226",
        "cwd": str(tmp_path), "tool_name": tool, "tool_input": tool_input,
        "transcript_path": str(transcript),
    })


def test_the_shell_tools_are_code_execution_tools():
    assert sorted(safety.SHELL_COMMAND_TOOLS) == sorted(SHELLS)
    assert safety.SHELL_COMMAND_TOOLS <= set(safety.CODE_EXECUTION_TOOLS)


@pytest.mark.parametrize("tool", SHELLS)
def test_an_admins_refused_command_is_refused_through_every_shell_tool(tmp_path, tool):
    got = _decide(tmp_path, "admin", tool, {"command": TOKEN, "description": "x"})
    assert got == {"tool": tool, "reason": safety.BASH_REASON}


@pytest.mark.parametrize("tool", SHELLS)
def test_a_roles_own_patterns_hold_for_every_shell_tool(tmp_path, tool):
    got = _decide(tmp_path, "dev", tool, {"command": "curl example.org"})
    assert got == {"tool": tool, "reason": safety.BASH_REASON}


@pytest.mark.parametrize("tool", SHELLS)
def test_an_ordinary_command_still_runs(tmp_path, tool):
    assert _decide(tmp_path, "admin", tool, {"command": "tail -n 5 build.log"}) is None


@pytest.mark.parametrize("tool", SHELLS)
def test_an_owner_is_not_checked(tmp_path, tool):
    assert _decide(tmp_path, "owner", tool, {"command": TOKEN}) is None


def test_a_monitor_without_a_command_still_runs(tmp_path):
    """Monitor's other form opens a WebSocket and carries no command."""
    assert _decide(tmp_path, "admin", "Monitor",
                   {"ws": {"url": "wss://example.org/s"}, "description": "x"}) is None


@pytest.mark.parametrize("tool", SHELLS)
@pytest.mark.parametrize("command", [None, 7, ["cat", "x"]], ids=["null", "number", "list"])
def test_a_command_that_is_not_text_is_refused(tmp_path, tool, command):
    assert _decide(tmp_path, "admin", tool, {"command": command}) is not None


def test_a_command_in_another_tools_input_is_not_read(tmp_path):
    """Only the shell tools' ``command`` is a command line."""
    assert _decide(tmp_path, "admin", "TodoWrite", {"command": TOKEN}) is None
