"""A background agent's late report, after its job closed, keeps the rights
of the turn that launched it.

Reproduced live (Claude Code 2.1.334, 2026-12-06): a session whose every
prompt was typed at its terminal launched a background agent. The agent
stopped with background shells of its own still running and resumed by
itself later, after the job had closed. Its "finished" notification named
only ``<task-id>`` (the agent id), never the ``<tool-use-id>`` of the
Agent call (only an agent's FIRST notification names that), so no launch
pin was found: the wake-up merged in the job's pure-terminal placeholder
(the floor), its first Bash was refused and the owner's session was halted.

The hook now links the agent id to its Agent call at that call's
PostToolUse (main loop only), and a header that names
no tool-use-id is resolved through that link to the call's launch pin.

Every step runs through the real hook body (``notify_hook._run``) or the
real enforcement path. Nothing leaves the test's tmp folder.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from aipager import policy_snapshot as ps
from aipager.dtach import enforce


def _kit():
    name = "_peer_kit_pma"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().parent / "_peer_kit.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _kit()
R = kit.RECEIVER
X = "a0000000000000001"
LAUNCH = "toolu_launch1"
BASH = ("Bash", {"command": "date -u; ps -eo pid,etimes,args"})
READ = ("Read", {"file_path": f"{kit.PROJECT}/a.txt"})
AGENT_CALL = {"subagent_type": "ship-developer", "description": "Ship the fix",
              "prompt": "Ship the fix", "run_in_background": True}

WAITING_TEXT = (
    "<task-notification>\n<task-id>{tid}</task-id>\n"
    "<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
    "<status>completed</status>\n"
    "<summary>Agent \"Ship the fix\" is waiting on its own background work</summary>\n"
    "<note>This agent stopped with background work of its own still running. It "
    "may resume on its own when that work completes or reports, and the same "
    "task-id notifies again if it does; the result below may be interim.</note>\n"
    "<result>Waiting on the test run.</result>\n</task-notification>")
FINISHED_TEXT = (
    "<task-notification>\n<task-id>{tid}</task-id>\n"
    "<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
    "<status>completed</status>\n"
    "<summary>Agent \"Ship the fix\" finished</summary>\n"
    "<note>A task-notification fires each time this agent stops with no live "
    "background children of its own. If you are waiting on this agent, act on "
    "the result below.</note>\n"
    "<result>Shipped.</result>\n</task-notification>")


def _wake_row(text, origin=None):
    """The transcript row of a wake-up (2.1.334)."""
    return {"type": "user", "promptSource": "system", "turnOrigin": "task_notification",
            "origin": origin or {"kind": "task-notification", "producer": "session-task",
                                 "runId": "r1"},
            "message": {"role": "user", "content": text}}


def _tool_use(name="Bash"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": name, "input": {}}]}}


def _text(text="ok"):
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": [{"type": "text", "text": text}]}}


def _tx(tmp_path, entries, name="t.jsonl"):
    return kit.write_transcript(tmp_path / name, entries)


def _answer(out: str):
    """``None`` (allowed), ``"soft"`` or ``"deny"``."""
    decision = None
    for line in out.strip().splitlines():
        hso = json.loads(line).get("hookSpecificOutput") or {}
        if hso.get("permissionDecision") == "deny":
            reason = hso.get("permissionDecisionReason", "")
            decision = "deny" if reason.startswith(enforce._BLOCK_MARKER) else "soft"
    return decision


def _base(t):
    return {"transcript_path": t, "cwd": kit.PROJECT, "session_id": "s1"}


def _pre(run_hook, t, call):
    tool, inp = call
    return _answer(run_hook({"hook_event_name": "PreToolUse", "tool_name": tool,
                             "tool_input": dict(inp), **_base(t)}))


def _ups(run_hook, t, prompt):
    return run_hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt, **_base(t)})


def _stop(run_hook, t):
    return run_hook({"hook_event_name": "Stop", "stop_hook_active": False, **_base(t)})


def _launch_pre(run_hook, t, tool_use_id=LAUNCH):
    return _answer(run_hook({"hook_event_name": "PreToolUse", "tool_name": "Agent",
                             "tool_input": dict(AGENT_CALL), "tool_use_id": tool_use_id,
                             **_base(t)}))


def _launch_post(run_hook, t, agent_id=X, tool_use_id=LAUNCH, *, response=None,
                 **extra):
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Agent",
              "tool_input": dict(AGENT_CALL), "tool_use_id": tool_use_id,
              "tool_response": response if response is not None else
              {"isAsync": True, "status": "async_launched", "agentId": agent_id},
              **_base(t), **extra})


def _member_note(text):
    return ps.write_note(R, kit.builtin_role("user"), None, None,
                         msg_id=12, chat_id=1, sender_key=(1, 7),
                         author_user_id=7, body=f"[via Telegram · @alice]\n{text}",
                         raw_text=text, scope_mode=True)


def _link(agent_id=X):
    return ps.read_pin(R, ps.agent_launch_key(agent_id))


@pytest.fixture(autouse=True)
def _no_settle_wait(monkeypatch):
    """The job's end is long past (live: 18 minutes); a wake-up's row that
    is not there yet is not waited for."""
    monkeypatch.setattr(ps, "SELF_WAKE_SETTLE_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(enforce, "_self_row_wait", lambda: None)


def _terminal_job_launching_the_agent(tmp_path, run_hook):
    """A turn typed at the terminal that ran Bash (own rights recorded as
    the terminal's), launched agent X in the background, and ended: the
    job closed with X's late report still to come."""
    entries = [kit.human_entry("ship the settings fix")]
    _ups(run_hook, _tx(tmp_path, entries), "ship the settings fix")
    entries += [_tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    entries += [kit.tool_result("1"), _tool_use("Agent")]
    assert _launch_pre(run_hook, _tx(tmp_path, entries)) is None
    _launch_post(run_hook, _tx(tmp_path, entries))
    entries += [kit.tool_result("launched"), _text("started the developer")]
    _stop(run_hook, _tx(tmp_path, entries))
    assert ps.read_own_rights(R) == {"terminal": True}
    assert not ps.turn_is_open(R)
    snap = ps.read_snapshot(R)
    # The job's snapshot is the terminal's placeholder: the floor, which is
    # never a limit for its own turn, and must not become one for a later
    # report of the agent it launched.
    assert snap.get("turn_origin") == "terminal"
    assert "Bash" in snap["deny_tools"]
    return entries


# ---- the regression ------------------------------------------------------------------------

def test_a_resumed_agents_late_report_after_the_job_closed_keeps_its_launch_rights(
        tmp_path, run_hook):
    entries = _terminal_job_launching_the_agent(tmp_path, run_hook)
    text = FINISHED_TEXT.format(tid=X)
    assert "<tool-use-id>" not in text
    _ups(run_hook, _tx(tmp_path, entries), text)  # its row comes after
    entries += [_wake_row(text), _tool_use()]
    out = run_hook({"hook_event_name": "PreToolUse", "tool_name": BASH[0],
                    "tool_input": dict(BASH[1]), **_base(_tx(tmp_path, entries))})
    assert _answer(out) is None, out
    snap = ps.read_snapshot(R)
    assert snap["turn_origin"] == "self"
    assert snap.get("bypass_safety") is True or "Bash" not in snap["deny_tools"]


def test_the_waiting_report_after_the_job_closed_keeps_its_launch_rights_too(
        tmp_path, run_hook):
    entries = _terminal_job_launching_the_agent(tmp_path, run_hook)
    text = WAITING_TEXT.format(tid=X)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None


# ---- the link ------------------------------------------------------------------------------

def test_an_async_agent_launch_is_linked_to_its_call(tmp_path, run_hook):
    _terminal_job_launching_the_agent(tmp_path, run_hook)
    assert _link()["tool_use_id"] == LAUNCH
    assert ps.launch_pin_for_agent(R, X) == ps.read_pin(R, f"task-{LAUNCH}")
    assert ps.launch_pin_for_agent(R, X)["rules"]["bypass_safety"] is True


def test_only_a_main_thread_agent_launch_is_linked(tmp_path, run_hook):
    t = _tx(tmp_path, [kit.human_entry("go")])
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Agent",
              "tool_input": dict(AGENT_CALL), "tool_use_id": "toolu_nested",
              "agent_id": "a0000000000000009", "agent_type": "pipeline-runner",
              "tool_response": {"isAsync": True, "status": "async_launched",
                                "agentId": "a0000000000000002"}, **_base(t)})
    assert _link("a0000000000000002") is None
    _launch_post(run_hook, t, agent_id="a0000000000000003", tool_use_id="toolu_main")
    assert _link("a0000000000000003")["tool_use_id"] == "toolu_main"


@pytest.mark.parametrize("response,linked", [
    ({"isAsync": False, "status": "completed", "agentId": X}, True),
    ({"status": "completed", "agentId": X}, True),
    ({"isAsync": True, "status": "async_launched"}, False),
    ("launched", False),
], ids=["sync", "no-flag", "no-agent-id", "text"])
def test_an_agent_that_ran_in_the_foreground_is_linked_too(tmp_path, run_hook, response, linked):
    """A message can start it again later (SendMessage); its report must
    then lead back to this call. Without an agent id there is nothing to
    link."""
    t = _tx(tmp_path, [kit.human_entry("go")])
    _launch_post(run_hook, t, response=response)
    assert (_link() is not None) is linked


def test_a_bash_call_is_never_linked(tmp_path, run_hook):
    t = _tx(tmp_path, [kit.human_entry("go")])
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash",
              "tool_input": {"command": "ls"}, "tool_use_id": LAUNCH,
              "tool_response": {"isAsync": True, "agentId": X}, **_base(t)})
    assert _link() is None


def test_an_id_that_cannot_name_a_pin_is_not_linked():
    assert ps.agent_launch_key("a" * 57) == "launch-" + "a" * 57
    assert ps.agent_launch_key("a" * 58) is None
    assert ps.agent_launch_key("a/b") is None
    assert ps.agent_launch_key(None) is None
    assert ps.link_agent_launch(R, "a/b", LAUNCH) is False
    assert ps.link_agent_launch(R, X, "toolu/../x") is False
    assert ps.link_agent_launch("", X, LAUNCH) is False
    assert ps.launch_pin_for_agent(R, X) is None


# ---- what a link can give ------------------------------------------------------------------

def test_a_link_to_an_expired_launch_pin_keeps_the_floor(tmp_path, run_hook):
    """The link is a reference: with its launch pin gone the report is
    unpinned, as before (the snapshot it found, here the floor)."""
    entries = _terminal_job_launching_the_agent(tmp_path, run_hook)
    ps.drop_pin(R, f"task-{LAUNCH}")
    assert _link() is not None
    assert ps.launch_pin_for_agent(R, X) is None
    text = FINISHED_TEXT.format(tid=X)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"
    assert ps.read_snapshot(R).get("bypass_safety") is not True


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"tool_use_id": 5}',
                                     '{"tool_use_id": "toolu/../x"}', "{}"],
                         ids=["garbage", "list", "number", "bad-id", "empty"])
def test_an_unreadable_launch_link_gets_the_peer_floor(content):
    """Fail closed: a link that cannot be read is never an unpinned report
    (the snapshot it found, here wide open) but the peer floor."""
    ps.write_own_rights(R, {"terminal": True})
    ps.write_pin(R, f"task-{LAUNCH}", {"rules": dict(kit.OWNER_RULES), "at": 1.0,
                                       "authors": []})
    ps.link_agent_launch(R, X, LAUNCH)
    (ps.pins_dir(R) / f"{ps.agent_launch_key(X)}.json").write_text(content,
                                                                  encoding="utf-8")
    assert ps.launch_pin_for_agent(R, X) == {}
    snap = ps.self_woken_snapshot(R, kit.owner_snapshot(), 0, FINISHED_TEXT.format(tid=X))
    assert snap["bypass_safety"] is False
    assert ps.safety_rules(snap)["deny_tools"] == ps.safety_rules(
        ps.peer_floor_snapshot())["deny_tools"]


def test_a_link_in_a_folder_no_one_can_trust_gets_the_peer_floor():
    ps.write_own_rights(R, {"terminal": True})
    ps.write_pin(R, f"task-{LAUNCH}", {"rules": dict(kit.OWNER_RULES), "at": 1.0,
                                       "authors": []})
    ps.link_agent_launch(R, X, LAUNCH)
    ps.pins_dir(R).chmod(0o777)
    try:
        assert ps.launch_pin_for_agent(R, X) == {}
        snap = ps.self_woken_snapshot(R, kit.owner_snapshot(), 0,
                                      FINISHED_TEXT.format(tid=X))
        assert snap["bypass_safety"] is False
    finally:
        ps.pins_dir(R).chmod(0o700)


def test_a_linked_report_is_held_to_the_own_rights_too():
    """An owner's launch, the session's own rights a member's since: the
    strictest wins."""
    ps.write_own_rights(R, {"rules": kit.member_rules(), "authors": [7]})
    ps.write_pin(R, f"task-{LAUNCH}", {"rules": dict(kit.OWNER_RULES), "at": 1.0,
                                       "authors": []})
    assert ps.link_agent_launch(R, X, LAUNCH)
    snap = ps.self_woken_snapshot(R, kit.owner_snapshot(), 0, FINISHED_TEXT.format(tid=X))
    assert snap["bypass_safety"] is False
    assert ps.safety_rules(snap)["deny_tools"] == ps.safety_rules(
        kit.member_rules())["deny_tools"]


def test_a_linked_report_ignores_the_snapshot_it_found():
    """Pinned through the link: the snapshot of the closed job (the floor
    placeholder of a terminal turn) no longer counts."""
    ps.write_own_rights(R, {"terminal": True})
    ps.write_pin(R, f"task-{LAUNCH}", {"rules": dict(kit.OWNER_RULES), "at": 1.0,
                                       "authors": []})
    assert ps.link_agent_launch(R, X, LAUNCH)
    placeholder = ps.floor_snapshot()
    placeholder["turn_origin"] = "terminal"
    snap = ps.self_woken_snapshot(R, placeholder, 0, FINISHED_TEXT.format(tid=X))
    assert snap["bypass_safety"] is True


def _members_launch(tmp_path, run_hook):
    """A member's Telegram turn launches X in the background and ends."""
    _member_note("tidy the logs")
    entries = [kit.telegram_entry("tidy the logs", who="@alice")]
    _ups(run_hook, _tx(tmp_path, entries), "[via Telegram · @alice]\ntidy the logs")
    entries += [_tool_use("Agent")]
    assert _launch_pre(run_hook, _tx(tmp_path, entries)) is None
    _launch_post(run_hook, _tx(tmp_path, entries))
    entries += [kit.tool_result("launched"), _text("started it")]
    _stop(run_hook, _tx(tmp_path, entries))
    pin = ps.read_pin(R, f"task-{LAUNCH}")
    assert pin["rules"]["bypass_safety"] is False and "Bash" in pin["rules"]["deny_tools"]
    assert _link()["tool_use_id"] == LAUNCH
    return entries


def test_a_members_resumed_agent_wakes_with_the_members_rights(tmp_path, run_hook):
    """A member launched X; the terminal typed in the session since (own
    rights: the terminal's). X's late report is still held to the member's
    launch, never the terminal's or the owner's rights."""
    entries = _members_launch(tmp_path, run_hook)
    entries += [kit.human_entry("check the disk")]
    _ups(run_hook, _tx(tmp_path, entries), "check the disk")
    entries += [_tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    entries += [kit.tool_result("1"), _text("ok")]
    _stop(run_hook, _tx(tmp_path, entries))
    assert ps.read_own_rights(R) == {"terminal": True}
    text = FINISHED_TEXT.format(tid=X)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    snap = ps.read_snapshot(R)
    assert snap["turn_origin"] == "self"
    assert snap.get("bypass_safety") is not True
    assert "Bash" in snap["deny_tools"]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"


def test_a_members_session_wakes_its_agent_with_the_members_rights(tmp_path, run_hook):
    entries = _members_launch(tmp_path, run_hook)
    text = FINISHED_TEXT.format(tid=X)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use("Read")]
    snap = ps.read_snapshot(R)
    assert snap.get("bypass_safety") is not True
    assert "Bash" in snap["deny_tools"]
    assert _pre(run_hook, _tx(tmp_path, entries), READ) is None


def test_a_task_id_quoted_in_a_result_borrows_no_link(tmp_path, run_hook):
    """Only the id in the notification's own header counts."""
    entries = _terminal_job_launching_the_agent(tmp_path, run_hook)
    text = ("<task-notification>\n<summary>monitor</summary>\n<result>log line: "
            f"<task-id>{X}</task-id></result>\n</task-notification>")
    _ups(run_hook, _tx(tmp_path, entries), text)
    snap = ps.read_snapshot(R)
    assert snap["turn_origin"] == "self"
    assert snap.get("bypass_safety") is not True
    assert "Bash" in snap["deny_tools"]


def test_the_header_task_id_is_read_only_at_the_top():
    assert ps._header_task_id(FINISHED_TEXT.format(tid=X)) == X
    assert ps._header_task_id("<task-notification>\n<summary>x <task-id>"
                              f"{X}</task-id></summary>") is None
    assert ps._header_task_id(f"say <task-notification><task-id>{X}</task-id>") is None


def test_a_relayed_report_naming_a_linked_agent_gets_the_peer_floor(tmp_path, run_hook):
    """Another session's text delivered as a task notification may name the
    agent: the link gives its turn no way past the origin check."""
    entries = _terminal_job_launching_the_agent(tmp_path, run_hook)
    text = FINISHED_TEXT.format(tid=X)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text, origin={"kind": "task-notification",
                                        "subkind": "peer-send-message"}),
                _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"
