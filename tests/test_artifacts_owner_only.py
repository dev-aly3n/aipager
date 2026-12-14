"""The claude.ai artifacts connector reads the owner's whole account, so in
a session only the owner's rights may use it: the PreToolUse decision
refuses its tools for any other turn, /artifacts typed from Telegram is
the owner's only, and a publish only marks the Mini App's list stale."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aipager import policy, safety
from aipager import policy_snapshot as ps
from aipager.bot import safety_notice
from aipager.dtach import enforce
from aipager.dtach.hook_receiver import artifact_list_may_change

SESSION = "claude-proj"
SID = "5b1d7363-aaaa-bbbb-cccc-0000000000ab"
READ = "mcp__claude-artifacts__read_artifact"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home" / "op"
    h.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(ps, "snapshot_path", lambda n: tmp_path / f"{n}.policy.json")
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
    monkeypatch.delenv("TMPDIR", raising=False)
    return h


def _role(name):
    pol = policy.load_policy(Path("/nonexistent/p.yaml"), Path("/nonexistent/p.d"))
    ps.write_merged_snapshot(SESSION, ps.resolve_snapshot(pol.get_role(name), None, None))


def _data(tmp_path, cwd, tool, *, terminal=False):
    t = tmp_path / "t.jsonl"
    text = "show me" if terminal else "[via Telegram · @sara · role:x]\nshow me"
    t.write_text(json.dumps({"type": "user", "message": {"content": text}}) + "\n")
    return {"hook_event_name": "PreToolUse", "session": SESSION, "session_id": SID,
            "cwd": str(cwd), "tool_name": tool, "tool_input": {"slug": "s1"},
            "tool_use_id": "toolu_1", "transcript_path": str(t)}


@pytest.mark.parametrize("name", [
    "mcp__claude-artifacts__read_artifact", "mcp__claude-artifacts__list_artifacts",
    "mcp__claude_ai_claude-artifacts__publish_version",
    "mcp__claude-artifacts-1a2b3c4d__get_artifact",
    "mcp__claude_ai_Claude_Pages__read_artifact", "mcp__Claude_Docs__read_artifact",
    "mcp__claude_ai_Claude_Docs-0a1b2c3d__x",
    "Artifact", "ArtifactComments", "ArtifactData", "ArtifactCheck"])
def test_the_connectors_tools_are_recognised(name):
    assert safety.is_artifacts_tool(name)


@pytest.mark.parametrize("name", ["Read", "mcp__github__list_issues",
                                  "mcp__claude-artifactsx", "artifacts", None, 5, "artifact",
                                  "ArtifactX", "mcp__claude_pagesmith__x",
                                  # a user's own servers, not the connector
                                  "mcp__claude-docs__search", "mcp__my-claude-docs__search",
                                  "mcp__anthropic-claude-docs__fetch", "mcp__claude_docs_mcp__x",
                                  "mcp__Claude-Artifacts__read_artifact",
                                  "mcp__claude-artifacts-xyz__x"])
def test_other_tools_are_not(name):
    assert not safety.is_artifacts_tool(name)


@pytest.mark.parametrize("role", ["admin", "user", "read_only"])
def test_a_turn_without_the_owners_rights_is_refused(tmp_path, home, role):
    _role(role)
    block = enforce.decide(_data(tmp_path, home, READ))
    assert block is not None and not block.get("soft")
    assert block["reason"] == safety.artifacts_violation(READ)


def test_the_owners_turn_and_the_terminal_may_use_it(tmp_path, home):
    _role("owner")
    assert enforce.decide(_data(tmp_path, home, READ)) is None
    _role("user")
    assert enforce.decide(_data(tmp_path, home, READ, terminal=True)) is None


def test_another_mcp_tool_is_not_refused_for_an_admin(tmp_path, home):
    _role("admin")
    assert enforce.decide(_data(tmp_path, home, "mcp__github__list_issues")) is None


def test_the_refusal_reads_back_as_its_own_notice():
    reason = safety.artifacts_violation(READ)
    parsed = safety_notice.parse_reason(reason)
    assert parsed is not None
    assert parsed.code == safety.REASON_ARTIFACTS_OWNER_ONLY
    assert parsed.params == {"tool": READ}


def test_only_a_change_marks_the_list_stale():
    assert artifact_list_may_change("mcp__claude-artifacts__publish_version")
    assert artifact_list_may_change("mcp__claude_ai_claude-artifacts__edit_version")
    assert not artifact_list_may_change("mcp__claude-artifacts__read_artifact")
    assert not artifact_list_may_change("mcp__github__publish_version")


# ---- /artifacts typed from Telegram --------------------------------------------------

def _bot(mk_bot, role):
    from aipager.scope import Member, Scope
    from aipager.state import SessionRegistry
    scopes = [Scope(chat_id=-100, kind="group", label="team", members=(
        Member(id=111, label="alice", role="owner"),
        Member(id=555, label="ada", role=role)))]
    bot = mk_bot(SessionRegistry(), scopes=scopes)
    bot.policy = policy.load_policy(Path("/nonexistent/p.yaml"), Path("/nonexistent/p.d"))
    return bot


def test_artifacts_command_is_the_owners_only(mk_bot):
    bot = _bot(mk_bot, "admin")
    assert bot._command_needs_admin("/artifacts", 555, chat_id=-100) is True
    assert bot._command_needs_admin("/ARTIFACTS list", 555, chat_id=-100) is True
    assert bot._command_needs_admin("/artifacts", 111, chat_id=-100) is False
    # an admin still sends any other command
    assert bot._command_needs_admin("/usage", 555, chat_id=-100) is False


def test_the_refused_artifacts_command_says_owner(mk_bot, run_async, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from aipager import i18n
    from aipager.bot import session_ops
    bot = _bot(mk_bot, "admin")
    sent = []

    async def _reply(message, text, **kw):
        sent.append(text)
    monkeypatch.setattr(session_ops, "reply_text", _reply)
    monkeypatch.setattr(session_ops.i18n, "for_update", lambda update: i18n.get("en"))
    bot._react = AsyncMock()
    run_async(bot._reply_needs_admin(MagicMock(), "/artifacts"))
    run_async(bot._reply_needs_admin(MagicMock(), "/usage"))
    run_async(bot._reply_needs_admin(MagicMock()))
    assert sent == ["Only the owner can send that command.",
                    "That command needs an admin.", "That command needs an admin."]


# ---- a session's publish is a hint for the Mini App's list ---------------------------

def _post_tool_use(tool):
    return json.dumps({"hook_event_name": "PostToolUse", "session": "claude-known",
                       "tool_name": tool, "tool_input": {"content": "<p>x</p>"},
                       "tool_use_id": "toolu_9", "cwd": "/work",
                       "tool_response": [{"type": "text", "text": "{}"}]}).encode()


def test_a_publish_marks_the_list_stale_and_a_read_does_not(run_async):
    from aipager.artifacts import service as sv
    from aipager.dtach import hook_receiver as hr
    from aipager.state import SessionRegistry

    async def notify_fn(sess, kind, payload):
        pass
    reg = SessionRegistry()
    reg.get_or_create("claude-known")
    recv = hr.HookReceiver(reg, notify_fn)
    svc = sv.SERVICE
    svc._listing = sv.Listing("ok", ())
    svc._listed_at = sv._monotonic()
    run_async(recv._on_datagram(_post_tool_use("mcp__claude-artifacts__read_artifact")))
    assert svc._fresh()
    run_async(recv._on_datagram(_post_tool_use("mcp__claude-artifacts__publish_version")))
    assert not svc._fresh()


# ---- review 1: built-in tools, every name form, MCP resources, team mode -------------

def _data_input(tmp_path, cwd, tool, tool_input):
    data = _data(tmp_path, cwd, tool)
    data["tool_input"] = tool_input
    return data


@pytest.mark.parametrize("tool", ["Artifact", "ArtifactComments", "ArtifactData", "ArtifactCheck",
                                  "mcp__claude_ai_Claude_Pages__read_artifact"])
def test_an_admins_turn_is_refused_every_artifacts_tool(tmp_path, home, tool):
    _role("admin")
    block = enforce.decide(_data(tmp_path, home, tool))
    assert block is not None and block["reason"] == safety.artifacts_violation(tool)


@pytest.mark.parametrize("tool", ["ReadMcpResourceTool", "ListMcpResourcesTool"])
def test_mcp_resources_of_the_artifacts_server_are_refused(tmp_path, home, tool):
    _role("admin")
    block = enforce.decide(_data_input(tmp_path, home, tool,
                                       {"server": "claude_ai_Claude_Pages", "uri": "ui://x"}))
    assert block is not None and "claude.ai artifacts" in block["reason"]
    assert enforce.decide(_data_input(tmp_path, home, tool, {"server": "github"})) is None


@pytest.mark.parametrize("name, connected", [
    ("claude-artifacts", True), ("claude_ai_Claude_Pages", True), ("Claude_Docs-1a2b3c4d", True),
    ("claude.ai Claude_Pages", True), ("github", False), ("claude-docs", False),
    ("anthropic-claude-docs", False), ("Claude-Artifacts", False)])
def test_the_helper_finds_every_name_form(name, connected):
    from aipager.artifacts import helper
    row = helper._find_server({"mcpServers": [{"name": name, "status": "connected"}]})
    assert (row is not None) is connected


def test_the_helper_prefers_a_connected_server():
    from aipager.artifacts import helper
    rows = [{"name": "claude-artifacts", "status": "failed"},
            {"name": "claude_ai_Claude_Pages", "status": "connected"}]
    assert helper._find_server({"mcpServers": rows})["name"] == "claude_ai_Claude_Pages"


def test_a_builtin_publish_marks_the_list_stale():
    assert artifact_list_may_change("Artifact")
    assert not artifact_list_may_change("ArtifactCheck")


def test_artifacts_command_is_the_owners_only_in_team_mode(mk_bot, monkeypatch):
    from aipager.bot import report_flow
    from aipager.state import SessionRegistry
    from aipager.team import Role, Team, User
    team = Team(group_id=0, users={111: User(id=111, label="alice", role=Role.ADMIN),
                       555: User(id=555, label="ada", role=Role.ADMIN)})
    bot = mk_bot(SessionRegistry(), team=team)
    monkeypatch.setattr(report_flow, "resolve_owner", lambda b: 111)
    assert bot._command_needs_admin("/artifacts", 555, chat_id=111) is True
    assert bot._command_needs_admin("/artifacts", 111, chat_id=111) is False
    assert bot._command_needs_admin("/usage", 555, chat_id=111) is False


# ---- review 2 -----------------------------------------------------------------------------

def test_a_members_own_claude_docs_server_is_not_refused(tmp_path, home):
    _role("admin")
    assert enforce.decide(_data(tmp_path, home, "mcp__claude-docs__search")) is None


def test_the_helper_never_takes_a_users_own_docs_server():
    from aipager.artifacts import helper
    rows = [{"name": "claude-docs", "status": "connected"},
            {"name": "claude_ai_claude-artifacts", "status": "pending"}]
    assert helper._find_server({"mcpServers": rows})["name"] == "claude_ai_claude-artifacts"
    assert helper._find_server({"mcpServers": rows[:1]}) is None


def test_a_resource_list_naming_no_server_is_refused(tmp_path, home):
    _role("admin")
    block = enforce.decide(_data_input(tmp_path, home, "ListMcpResourcesTool", {}))
    assert block is not None and "claude.ai artifacts" in block["reason"]


@pytest.mark.parametrize("word, refused", [
    ("/ar", True), ("/art", True), ("/Artif", True), ("/artifact", True), ("/artifacts x", True),
    ("/a", False), ("/archive", False), ("/artifactsx", False), ("/usage", False)])
def test_a_shortened_artifacts_command_is_the_owners_only(mk_bot, word, refused):
    bot = _bot(mk_bot, "admin")
    assert bot._command_needs_admin(word, 555, chat_id=-100) is refused
    assert bot._command_needs_admin(word, 111, chat_id=-100) is False
