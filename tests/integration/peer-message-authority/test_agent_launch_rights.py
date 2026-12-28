"""Whose rights an agent's calls run with (batch s2a of the Windows work,
shared with Linux and macOS).

- An agent whose rights cannot be saved is not started (an install with
  members only), and a background command of a turn without the owner's
  rights does not run either.
- An agent an agent started has its launcher's rights, never the session's
  current turn's.
- A message sent into a running agent (from the main conversation or from
  another agent, to its id or its name, or one that starts a finished agent
  again) holds that agent's calls to the sender's rights from then on.
- Two leftovers that halted the owner's own work: a task launched after the
  turns before a queued message's own turn ended no longer holds it to
  theirs, and a foreground agent's shells are pinned while it runs.

Every step runs through the real hook body on a transcript and the agent
meta files written as Claude Code 2.1.358 writes them (live: the harness's
test_61 and test_62).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from aipager import peer_auth
from aipager import policy_snapshot as ps


def _load(name, file):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _load("_peer_kit_pma", "_peer_kit.py")
q = _load("_queued_own_turn_pma", "test_queued_message_own_turn.py")
fs = _load("_false_stops_pma", "test_false_safety_stops.py")
R = kit.RECEIVER
AGENT, OTHER, CHILD = "a0000000000000001", "a0000000000000002", "a0000000000000003"
HALT = "Bash is in this role's deny_tools"
#: A command the floor refuses to an admin and the owner may run.
ADMIN_REFUSED = {"command": "ls ~/.config/aipager"}


@pytest.fixture
def s(run_hook, tmp_path, monkeypatch):
    fs._fast(monkeypatch)
    return q.Session(run_hook, tmp_path / "t.jsonl")


def _meta(s, agent, call, parent=None):
    """Claude Code's record of an agent's launch, beside the transcript."""
    d = s.path.with_suffix("") / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    meta = {"agentType": "general-purpose", "description": "Review", "toolUseId": call,
            "spawnDepth": 2 if parent else 1, "requestShape": "background"}
    if parent:
        meta["parentAgentId"] = parent
    (d / f"agent-{agent}.meta.json").write_text(json.dumps(meta))


def _main_agent(s, agent=AGENT, who="owner", uid=1, *, meta=True, name=None):
    """A turn of *who* launches *agent* in the background."""
    fs._telegram(s, "review it", who, uid)
    tool_input = {"description": "Review", "prompt": "Review it"}
    if name:
        tool_input["name"] = name
    call = fs._call(s, "Agent", tool_input,
                    {"isAsync": True, "status": "async_launched", "agentId": agent})
    fs._agent_starts(s, agent)
    if meta:
        _meta(s, agent, call)
    return call


def _child(s, parent, child=CHILD, *, meta=True):
    """*parent* launches *child*: SubagentStart comes before the call's
    PostToolUse, the meta file only before the child's first call."""
    tool_input = {"description": "Look", "prompt": "Look", "run_in_background": True}
    assert s.tool("Agent", tool_input, written=False, agent_id=parent) is None
    call = f"toolu_{s.calls:04d}"
    # The parent's own transcript holds the call (written before the child's
    # first call: measured).
    d = s.path.with_suffix("") / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"agent-{parent}.jsonl", "a") as fh:
        fh.write(json.dumps({"type": "assistant", "agentId": parent, "message": {
            "role": "assistant", "content": [{"type": "tool_use", "id": call, "name": "Agent",
                                              "input": tool_input}]}}) + "\n")
    fs._agent_starts(s, child)
    s.hook({"hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_input": tool_input,
            "tool_use_id": call, "agent_id": parent, "transcript_path": str(s.path),
            "tool_response": {"isAsync": True, "status": "async_launched", "agentId": child}})
    if meta:
        _meta(s, child, call, parent)
    return call


def _turn(s, who="owner", uid=1, text="and now this"):
    fs._stop(s)
    fs._telegram(s, text, who, uid)


def _send(s, to, *, sender=None, kind="agent", response=None):
    """A SendMessage into one of the session's agents, as Claude Code
    (2.1.358) hands it to the hook: ``recipient`` and ``recipient_kind``
    added. *sender*: the agent that sends it (else the main thread)."""
    tool_input = {"to": to, "message": "and the docs", "summary": "and the docs",
                  "type": "message", "recipient": to, "recipient_kind": kind}
    why = s.tool("SendMessage", tool_input, written=sender is None, agent_id=sender)
    if why is None:
        event = {"hook_event_name": "PostToolUse", "tool_name": "SendMessage",
                 "tool_input": tool_input, "tool_use_id": f"toolu_{s.calls:04d}",
                 "transcript_path": str(s.path), "tool_response": response or {
                     "success": True, "message": f"Message queued for delivery to {to} "
                                                 "at its next tool round."}}
        if sender:
            event["agent_id"] = sender
        s.hook(event)
    return why


def _agent_runs(s, agent, tool_input=None):
    """None when *agent*'s Bash runs, else the reason."""
    return s.tool("Bash", tool_input or {"command": "make test"}, written=False, agent_id=agent)


# ---- an agent whose rights cannot be saved ----------------------------------------------

HOW = ["no-permission", "shared-folder", "not-a-folder"]


@pytest.fixture
def unwritable():
    """Make the session's pins folder take no new pin, as a full disk, a
    folder without write permission or a broken one would."""
    d = ps.pins_dir(R)
    made = []

    def make(how):
        if how == "not-a-folder":
            if d.is_dir():
                for p in d.iterdir():
                    p.unlink()
                d.rmdir()
            d.write_text("")
        else:
            d.mkdir(mode=0o700, exist_ok=True)
            os.chmod(d, 0o500 if how == "no-permission" else 0o755)
        made.append(how)
    yield make
    if d.is_dir():
        os.chmod(d, 0o700)


@pytest.mark.parametrize("how", HOW)
def test_an_agent_whose_rights_cannot_be_saved_is_not_started(s, unwritable, how):
    fs._telegram(s, "go")
    unwritable(how)
    why = s.tool("Agent", {"description": "Review", "prompt": "Review it"})
    assert why == peer_auth.AGENT_NOT_SAVED_REASON
    # Refused softly: the owner's turn goes on.
    assert s.tool() is None


def test_an_agent_of_an_agent_whose_rights_cannot_be_saved_is_not_started(s, unwritable):
    _main_agent(s)
    assert _agent_runs(s, AGENT) is None
    os.chmod(ps.pins_dir(R), 0o500)
    why = s.tool("Agent", {"description": "Look", "prompt": "Look"}, written=False,
                 agent_id=AGENT)
    assert why == peer_auth.AGENT_NOT_SAVED_REASON


def test_with_the_owner_alone_an_agent_starts_as_before(s, unwritable, owner_alone):
    fs._telegram(s, "go")
    unwritable("no-permission")
    assert s.tool("Agent", {"description": "Review", "prompt": "Review it"}) is None


@pytest.mark.parametrize("who,uid,runs", [("owner", 1, True), ("admin", 2, False)])
def test_a_command_whose_rights_cannot_be_saved(s, unwritable, who, uid, runs):
    """Any Bash call can go on in the background and report later. One of the
    owner's runs (its end would at worst be read with fewer rights); one of a
    turn without them does not."""
    fs._telegram(s, "go", who, uid)
    unwritable("no-permission")
    why = s.tool("Bash", {"command": "make test"})
    assert why == (None if runs else peer_auth.TASK_NOT_SAVED_REASON)


def test_with_the_owner_alone_an_admins_command_runs_as_before(s, unwritable, owner_alone):
    fs._telegram(s, "go", "admin", 2)
    unwritable("no-permission")
    assert s.tool("Bash", {"command": "make test"}) is None


@pytest.mark.parametrize("sender", ["main", "agent"], ids=["from-main", "from-an-agent"])
def test_a_message_whose_rights_cannot_be_saved_is_not_sent(s, unwritable, sender):
    """From an agent only the message's own record is written."""
    _main_agent(s)
    if sender == "agent":
        _main_agent(s, OTHER, "admin", 2)
        assert _agent_runs(s, OTHER) is None   # its rights are settled
    _turn(s, "admin", 2)
    os.chmod(ps.pins_dir(R), 0o500)
    assert _send(s, AGENT, sender=OTHER if sender == "agent" else None) == (
        peer_auth.MESSAGE_NOT_SAVED_REASON)


def test_the_owners_message_is_sent_whatever_the_folder(s, unwritable):
    _main_agent(s)
    _turn(s)
    os.chmod(ps.pins_dir(R), 0o500)
    assert _send(s, AGENT) is None


def test_the_refusal_is_one_claude_reads_and_goes_on_from(s, unwritable):
    """Soft: no "aipager safety policy" marker, so nothing halts."""
    fs._telegram(s, "go")
    unwritable("no-permission")
    out = s.hook({**kit.pretool(str(s.path), "Agent", {"description": "x", "prompt": "y"}),
                  "tool_use_id": "toolu_9999"})
    got = json.loads(out)["hookSpecificOutput"]
    assert got["permissionDecision"] == "deny"
    assert "aipager safety policy" not in got["permissionDecisionReason"]


# ---- an agent started by an agent -----------------------------------------------------------

@pytest.mark.parametrize("meta", [True, False], ids=["recorded", "not-recorded-yet"])
def test_an_agent_a_members_agent_started_has_the_members_rights(s, meta):
    """Started while the owner's turn runs: before, it was pinned to that
    turn and ran the member's agent's words with the owner's rights. Without
    Claude Code's record (an older one) its author is unknown: the strictest,
    refused softly (review 2)."""
    _main_agent(s, AGENT, "user", 2)
    _turn(s)
    _child(s, AGENT, meta=meta)
    why = _agent_runs(s, CHILD)
    assert (HALT in why) if meta else why == peer_auth.AGENT_UNKNOWN_REASON


def test_an_agent_the_owners_agent_started_keeps_the_owners_rights(s):
    """Started while a member's turn ran: before, it kept that member's rights
    for good and halted the owner's work."""
    _main_agent(s)
    _turn(s, "user", 2)
    call = _child(s, AGENT)
    _turn(s)
    assert _agent_runs(s, CHILD) is None
    assert ps.read_pin(R, CHILD)["launch"] == call


def test_it_never_has_more_than_its_launcher_had(s):
    """An admin's agent's agent: the admin's rights, also on the owner's turn."""
    _main_agent(s, AGENT, "admin", 2)
    _turn(s)
    _child(s, AGENT)
    assert _agent_runs(s, CHILD, ADMIN_REFUSED) is not None
    assert _agent_runs(s, CHILD) is None


def test_the_current_turn_still_holds_it(s):
    """Like every agent: while a member's turn runs, the member's rights."""
    _main_agent(s)
    _child(s, AGENT)
    _turn(s, "user", 2)
    assert HALT in _agent_runs(s, CHILD)


def test_a_record_that_names_a_message_is_no_launch(s):
    """Claude Code's meta file must name the call that launched the agent:
    a message's pin stands for nobody's launch."""
    _main_agent(s, AGENT, "user", 2)
    _turn(s)
    _child(s, AGENT, meta=False)
    send = fs._call(s, "SendMessage", {"to": OTHER, "message": "hi"}, {"success": True})
    _meta(s, CHILD, send, AGENT)
    assert _agent_runs(s, CHILD) == peer_auth.AGENT_UNKNOWN_REASON
    assert "launch" not in ps.read_pin(R, CHILD)


@pytest.mark.parametrize("record", ["true", "link", "not-json", "a-bash-call", "not-in-a-transcript",
                                    "older-than-the-call"])
def test_a_record_that_cannot_be_trusted_settles_nothing(s, tmp_path, record):
    """A member's agent's agent; its meta file names one of the owner's calls.
    Only a record that holds together settles it ("true", the owner's own
    Agent call, which here is a forgery that does hold together); anything else
    leaves its author unknown. (A record of another user: tests/test_agent_rights.py.)"""
    fs._telegram(s, "owner work")
    owner_bash = fs._call(s, "Bash", {"command": "make"}, {"stdout": ""})
    owner_agent = fs._call(s, "Agent", {"description": "x", "prompt": "x"},
                           {"isAsync": True, "status": "async_launched", "agentId": OTHER})
    fs._agent_starts(s, OTHER)
    _meta(s, OTHER, owner_agent)
    assert _agent_runs(s, OTHER) is None   # settled: its call is no one's to claim
    _main_agent(s, AGENT, "user", 2)
    _turn(s)
    call = _child(s, AGENT, meta=False)
    named = {"a-bash-call": owner_bash}.get(record, owner_agent)
    if record == "not-in-a-transcript":
        named = "toolu_9999"
        ps.write_pin(R, ps.task_pin_key(named), {**ps.read_pin(R, ps.task_pin_key(owner_agent))})
    _meta(s, CHILD, named, None)
    path = s.path.with_suffix("") / "subagents" / f"agent-{CHILD}.meta.json"
    if record == "link":
        real = tmp_path / "elsewhere.json"
        path.rename(real)
        path.symlink_to(real)
    elif record == "not-json":
        path.write_text("{")
    elif record == "older-than-the-call":
        os.utime(path, (1.0, 1.0))
    why = _agent_runs(s, CHILD)
    if record == "true":
        assert why is None
    else:
        assert why == peer_auth.AGENT_UNKNOWN_REASON
        assert "launch" not in ps.read_pin(R, CHILD) and call


# ---- a message into a running agent -------------------------------------------------------

@pytest.mark.parametrize("sender", ["main", "agent"], ids=["from-main", "from-an-agent"])
def test_a_message_from_an_admin_holds_the_owners_agent_to_the_admins_rights(s, sender):
    _main_agent(s)
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is None
    if sender == "main":
        _turn(s, "admin", 2)
        assert _send(s, AGENT) is None
    else:
        _main_agent(s, OTHER, "admin", 2)
        _turn(s)
        assert _send(s, AGENT, sender=OTHER) is None
    _turn(s)  # the owner's own turn again: the message still counts
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None
    assert _agent_runs(s, AGENT) is None


def test_the_owners_message_into_the_owners_agent_changes_nothing(s):
    _main_agent(s)
    _turn(s)
    assert _send(s, AGENT) is None
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is None
    assert ps.read_pin(R, f"{ps.MSG_PREFIX}{AGENT}") is None


def test_a_message_never_widens_an_agent(s):
    _main_agent(s, AGENT, "user", 2)
    _turn(s)
    assert _send(s, AGENT) is None
    assert HALT in _agent_runs(s, AGENT)


def test_a_finished_agent_a_message_starts_again_has_the_senders_rights(s):
    """Claude Code fires SubagentStart again for it (2.1.358)."""
    _main_agent(s)
    s.hook({"hook_event_name": "SubagentStop", "agent_id": AGENT, "transcript_path": str(s.path)})
    _turn(s, "admin", 2)
    assert _send(s, AGENT, response={"success": True, "resumedAgentId": AGENT}) is None
    fs._agent_starts(s, AGENT)
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None


def test_a_message_to_an_agents_name_counts_for_it(s):
    _main_agent(s, name="helper")
    _turn(s, "admin", 2)
    assert _send(s, "helper", kind="name") is None
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None


@pytest.mark.parametrize("alone", [False, True], ids=["members", "owner-alone"])
def test_a_message_to_a_name_nobody_knows(s, request, alone):
    """It may be an agent aipager never saw start: not sent, unless the owner
    is alone."""
    if alone:
        request.getfixturevalue("owner_alone")
    _main_agent(s)
    _turn(s, "admin", 2)
    assert _send(s, "ghost", kind="name") == (None if alone else
                                              peer_auth.MESSAGE_NOT_SAVED_REASON)


def test_a_message_to_every_agent_counts_for_each(s):
    _main_agent(s)
    _main_agent(s, OTHER)
    _turn(s, "admin", 2)
    assert _send(s, "*", kind=None) is None
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None
    assert _agent_runs(s, OTHER, ADMIN_REFUSED) is not None


def test_a_message_to_another_session_is_none_of_an_agents(s):
    _main_agent(s)
    _turn(s, "admin", 2)
    s.tool("SendMessage", {"to": "uds:/run/user/1001/cc-socks/4150118.sock",
                           "message": "hi"})
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is None


def test_the_agents_report_after_a_message_has_no_more_than_its_sender(s):
    call = _main_agent(s)
    _turn(s, "admin", 2)
    assert _send(s, AGENT) is None
    _turn(s)  # the session's own rights are the owner's again
    fs._stop(s)
    fs._report(s, call)
    assert s.tool("Bash", ADMIN_REFUSED) is not None


def test_a_live_reload_narrows_the_message_and_the_agent(s):
    _main_agent(s)
    _turn(s, "admin", 2)
    assert _send(s, AGENT) is None
    _turn(s)
    assert _agent_runs(s, AGENT) is None
    member = kit.member_rules()
    assert ps.narrow_task_pins(R, lambda uid: [member] if uid == 2 else None)
    assert HALT in _agent_runs(s, AGENT)


# ---- the turns before a queued message's own --------------------------------------------

def _shell_ends(s, call, task="b0000002"):
    text = (f"<task-notification>\n<task-id>{task}</task-id>\n"
            f"<tool-use-id>{call}</tool-use-id>\n<status>completed</status>\n"
            "<summary>Background command \"Run the tests\" completed</summary>\n"
            "</task-notification>")
    s.rows({"type": "queue-operation", "operation": "enqueue", "content": text})
    s.absorb(text, ("queue",))


def test_a_task_the_own_turn_started_does_not_hold_it_to_the_turns_before(s):
    """Its pin is gone (a day passed, a lost record): it was launched after
    the turns before ended, so they never had it."""
    fs._owners_job_after_a_restricted_turn(s)
    call = fs._call(s, "Bash", {"command": "make test", "run_in_background": True},
                    {"backgroundTaskId": "b0000002"})
    ps.drop_pin(R, ps.task_pin_key(call))
    _shell_ends(s, call)
    assert s.tool("Bash", {"command": "sudo reboot"}) is None


def test_a_task_from_before_still_does(s):
    fs._telegram(s, "start it")
    call = fs._call(s, "Bash", {"command": "make test", "run_in_background": True},
                    {"backgroundTaskId": "b0000002"})
    fs._stop(s)
    ps.clear_own_rights(R)  # the session's records were lost since (2026-12-26 21:37)
    fs._owners_job_after_a_restricted_turn(s)
    ps.drop_pin(R, ps.task_pin_key(call))
    _shell_ends(s, call)
    assert s.tool("Bash", {"command": "sudo reboot"}) is not None


def test_a_call_quoted_in_text_proves_no_launch(s):
    """Only an assistant row's own tool_use counts."""
    fs._owners_job_after_a_restricted_turn(s)
    s.rows({"type": "user", "message": {"role": "user", "content": json.dumps(
        {"type": "assistant", "tool_use": {"id": "toolu_old0001"}})}})
    _shell_ends(s, "toolu_old0001")
    assert s.tool("Bash", {"command": "sudo reboot"}) is not None


# ---- a foreground agent's shells ------------------------------------------------------------

def _foreground(s, who="owner", uid=1):
    """*who*'s turn launches a foreground agent: its PostToolUse (and with
    it the launch link) comes only when it ends."""
    if who != "owner":
        fs._telegram(s, "review it", who, uid)
    assert s.tool("Agent", {"description": "Review", "prompt": "Review it"}) is None
    call = f"toolu_{s.calls:04d}"
    fs._agent_starts(s)
    _meta(s, AGENT, call)
    return call


def test_a_foreground_agents_shell_keeps_the_owners_rights_while_it_runs(s):
    fs._owners_job_after_a_restricted_turn(s)
    _foreground(s)
    fs._agents_shell_reports(s)
    pin = ps.read_pin(R, ps.task_pin_key(f"toolu_{s.calls:04d}"))
    assert pin["rules"]["bypass_safety"] is True
    assert s.tool(written=False, agent_id=AGENT) is None


def test_an_admins_foreground_agents_shell_keeps_the_admins(s):
    _foreground(s, "admin", 2)
    assert _agent_runs(s, AGENT) is None
    pin = ps.read_pin(R, ps.task_pin_key(f"toolu_{s.calls:04d}"))
    assert pin["rules"]["bypass_safety"] is False
    assert pin["authors"][:1] == [2]


# ---- saved by an older aipager ----------------------------------------------------------------

def test_an_agents_pin_an_older_aipager_wrote_is_still_held_to(s):
    """A daemon updated while an agent runs: its pin has no launch. Settled,
    it is held to that pin as well as to its launch."""
    _main_agent(s)
    ps.write_pin(R, AGENT, {"rules": kit.member_rules(), "at": 1.0})
    _turn(s)
    assert HALT in _agent_runs(s, AGENT)
    assert ps.read_pin(R, AGENT)["launch"]


def test_an_older_aipagers_pin_without_a_record_is_used_as_it_is(s):
    fs._telegram(s, "go")
    ps.write_pin(R, AGENT, {"rules": dict(kit.OWNER_RULES), "at": 1.0})
    assert _agent_runs(s, AGENT) is None
    assert "launch" not in ps.read_pin(R, AGENT)


# ---- when the check itself fails ---------------------------------------------------------------

@pytest.mark.parametrize("pin,alone,allowed", [
    (None, False, False), ("pending", False, False), ("settled", False, True),
    (None, True, True), ("pending", True, True),
], ids=["none", "stand-in", "settled", "none-alone", "stand-in-alone"])
def test_a_failed_check_lets_only_a_settled_owners_agent_go_on(s, request, pin, alone, allowed):
    """``enforce.fail_closed``: with members, an agent whose rights were never
    settled is refused like any turn without the owner's."""
    from aipager.dtach import enforce
    if alone:
        request.getfixturevalue("owner_alone")
    fs._telegram(s, "go")
    if pin == "pending":
        ps.write_pin(R, AGENT, {"rules": dict(kit.OWNER_RULES), "at": 1.0, "pending": True})
    elif pin == "settled":
        ps.write_pin(R, AGENT, {"rules": dict(kit.OWNER_RULES), "at": 1.0, "launch": "toolu_1",
                                "authors": [1]})
    got = enforce.fail_closed({**kit.pretool(str(s.path), "Bash", {"command": "ls"},
                                             agent_id=AGENT)})
    assert (got is None) is allowed


# ---- a turn a task wakes after the job ended ----------------------------------------------------

@pytest.mark.parametrize("launched", ["in-the-own-turn", "before"])
def test_a_self_woken_turn_is_held_to_the_turns_before_only_for_their_task(s, launched):
    """The job is over and the last snapshot is a queued message's own turn;
    a task whose pin is gone wakes the session."""
    if launched == "before":
        fs._telegram(s, "start it")
        call = fs._call(s, "Bash", {"command": "make test", "run_in_background": True},
                        {"backgroundTaskId": "b0000002"})
        fs._stop(s)
        ps.clear_own_rights(R)  # the session's records were lost since
    fs._owners_job_after_a_restricted_turn(s)
    if launched != "before":
        call = fs._call(s, "Bash", {"command": "make test", "run_in_background": True},
                        {"backgroundTaskId": "b0000002"})
    ps.drop_pin(R, ps.task_pin_key(call))
    fs._stop(s)
    text = (f"<task-notification>\n<task-id>b0000002</task-id>\n"
            f"<tool-use-id>{call}</tool-use-id>\n<status>completed</status>\n"
            "<summary>Background command \"Run the tests\" completed</summary>\n"
            "</task-notification>")
    s.submit(text)
    s.rows({"type": "user", "promptSource": "system", "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification", "producer": "session-task"},
            "message": {"role": "user", "content": text}})
    why = s.tool("Bash", {"command": "sudo reboot"})
    assert (why is None) is (launched == "in-the-own-turn"), why


def test_the_agents_message_to_the_session_has_no_more_than_who_sent_it_one(s):
    """Its own message to the main thread (``<agent-message>``) after the job
    ended: the messages sent into it count, as for its report."""
    _main_agent(s)
    _turn(s, "admin", 2)
    assert _send(s, AGENT) is None
    _turn(s)
    fs._stop(s)
    text = f'<agent-message from="{AGENT}">\nstage 2 done\n</agent-message>'
    s.submit(text)
    s.rows({"type": "user", "isMeta": True,
            "origin": {"kind": "peer", "from": AGENT, "senderTaskId": AGENT, "body": "stage 2 done"},
            "message": {"role": "user", "content": "Another Claude session sent a message:\n" + text}})
    assert s.tool("Bash", ADMIN_REFUSED) is not None


# ---- review 1: every guard on a loose path shows the wrong right without it ---------------

def _admin_message(s, agent=AGENT):
    """An admin's turn sends *agent* a message; the owner's turn runs again."""
    _turn(s, "admin", 2)
    assert _send(s, agent) is None
    _turn(s)


def test_a_message_counts_for_an_agent_whose_launch_is_not_found(s):
    """An older aipager's pin, no link and no meta file (an agent's agent
    started before the update): the message still counts."""
    fs._telegram(s, "go")
    ps.write_pin(R, AGENT, {"rules": dict(kit.OWNER_RULES), "at": 1.0})
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is None
    _admin_message(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None


def test_a_report_that_names_only_the_agent_counts_its_messages(s):
    """A resumed agent's report, or a Monitor's, names no call."""
    _main_agent(s)
    _admin_message(s)
    fs._stop(s)
    text = (f"<task-notification>\n<task-id>{AGENT}</task-id>\n<status>completed</status>\n"
            "<summary>Agent \"Review\" finished</summary>\n</task-notification>")
    s.submit(text)
    s.rows({"type": "user", "promptSource": "system", "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification", "producer": "session-task"},
            "message": {"role": "user", "content": text}})
    assert s.tool("Bash", ADMIN_REFUSED) is not None


def test_a_report_after_the_owner_starts_it_again_counts_the_admins_message(s):
    """It names the owner's SendMessage: that call's rights, the launch's,
    and the message the admin sent before."""
    _main_agent(s)
    _admin_message(s)
    s.hook({"hook_event_name": "SubagentStop", "agent_id": AGENT, "transcript_path": str(s.path)})
    assert _send(s, AGENT, response={"success": True, "resumedAgentId": AGENT}) is None
    again = f"toolu_{s.calls:04d}"
    fs._agent_starts(s, AGENT)
    fs._stop(s)
    fs._report(s, again)
    assert s.tool("Bash", ADMIN_REFUSED) is not None


def test_an_agents_message_taken_into_a_queued_messages_own_turn_counts_its_messages(s):
    _main_agent(s)
    _admin_message(s)
    fs._stop(s)
    ps.clear_own_rights(R)  # the turns before are not known (as in the incident)
    fs._owners_job_after_a_restricted_turn(s)
    assert s.tool("Bash", ADMIN_REFUSED) is None
    text = f'<agent-message from="{AGENT}">\nstage 2 done\n</agent-message>'
    s.rows({"type": "queue-operation", "operation": "enqueue", "content": text})
    s.absorb(text, ("queue",))
    assert s.tool("Bash", ADMIN_REFUSED) is not None


def test_a_call_that_only_mentions_the_task_proves_nothing(s):
    """A call of the own turn whose input quotes an earlier turn's task id is
    not that task's launch."""
    fs._telegram(s, "start it")
    call = fs._call(s, "Bash", {"command": "make test", "run_in_background": True},
                    {"backgroundTaskId": "b0000002"})
    fs._stop(s)
    ps.clear_own_rights(R)
    fs._owners_job_after_a_restricted_turn(s)
    ps.drop_pin(R, ps.task_pin_key(call))
    s.rows({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_quote1", "name": "Bash",
         "input": {"command": f"echo {call}"}}]}})
    _shell_ends(s, call)
    assert s.tool("Bash", {"command": "sudo reboot"}) is not None


def test_an_unreadable_message_file_counts_as_the_strictest(s):
    _main_agent(s)
    _admin_message(s)
    d = ps.pins_dir(R)
    for p in d.iterdir():
        if p.name.startswith(ps.MSGS_PREFIX):
            p.write_text("{")
    assert HALT in _agent_runs(s, AGENT)


def test_a_message_from_a_role_held_to_a_root_folder_counts(s):
    """A custom role with the owner's bypass but a members' root folder."""
    _main_agent(s)
    _turn(s, "admin", 2)
    ps.write_merged_snapshot(R, {**kit.owner_snapshot(), "root": "/srv/members/alice"})
    assert _send(s, AGENT) is None
    _turn(s)
    write = {"file_path": f"{kit.PROJECT}/notes.txt", "content": "x"}
    assert s.tool("Write", write, written=False, agent_id=AGENT) is not None


def test_a_live_reload_narrows_an_agents_agent_through_its_launcher(s):
    _main_agent(s, AGENT, "admin", 2)
    _turn(s)
    _child(s, AGENT)
    assert _agent_runs(s, CHILD) is None
    member = kit.member_rules()
    ps.narrow_task_pins(R, lambda uid: [member] if uid == 2 else None)
    assert HALT in _agent_runs(s, CHILD)


def test_a_failed_check_counts_the_messages_into_an_agent(s):
    """``enforce.fail_closed`` after an admin's message into the owner's
    settled agent (review 1, W1)."""
    from aipager.dtach import enforce
    _main_agent(s)
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is None
    _admin_message(s)
    got = enforce.fail_closed(kit.pretool(str(s.path), "Bash", ADMIN_REFUSED, agent_id=AGENT))
    assert got is not None


@pytest.mark.parametrize("alone", [False, True], ids=["members", "owner-alone"])
def test_a_message_by_a_name_without_its_kind(s, request, alone):
    """Claude Code 2.1.358 names the kind; one that does not: every agent the
    name may mean counts, else it is not sent (review 1, W3)."""
    if alone:
        request.getfixturevalue("owner_alone")
    _main_agent(s, name="helper")
    _turn(s, "admin", 2)
    assert _send(s, "helper", kind=None) is None
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None
    _turn(s, "admin", 2)
    assert _send(s, "nobody", kind=None) == (None if alone else
                                             peer_auth.MESSAGE_NOT_SAVED_REASON)


def test_two_messages_at_once_keep_the_strictest(s):
    """Review 1, W2: two hooks (two processes) send into one agent at the same
    moment, forced to read, read, write, write. 40 of 40 keep both."""
    import multiprocessing as mp
    member, admin = kit.member_rules(), dict(kit.OWNER_RULES, bypass_safety=False)
    want = ps._strictest_rules([member, admin])
    ctx = mp.get_context("fork")
    orig = ps.read_pin
    lost = 0
    for i in range(40):
        key = f"msg-race{i}"
        bar = ctx.Barrier(2)

        def rp(sess, k, _o=orig, _b=bar):
            v = _o(sess, k)
            if k.startswith("msg-race"):
                try:
                    _b.wait(timeout=2)
                except Exception:
                    pass
            return v
        ps.read_pin = rp
        try:
            procs = [ctx.Process(target=ps.note_agent_message,
                                 args=(R, [key], r, [u], f"toolu_send{u}x{i}"))
                     for r, u in ((member, 3), (admin, 2))]
            for p in procs:
                p.start()
            for p in procs:
                p.join(10)
        finally:
            ps.read_pin = orig
        pins = ps.agent_message_pins(R, [key])
        if len(pins) != 2 or ps._strictest_rules([p["rules"] for p in pins]) != want:
            lost += 1
    assert lost == 0


# ---- review 1: the meta file is late, or the launch cannot be told ---------------------------

def test_a_meta_file_that_comes_during_the_wait_settles_the_agent(s, monkeypatch):
    """The first call waits a moment for it (written 0.1 to 0.25 s after
    SubagentStart, measured)."""
    monkeypatch.setattr(ps, "META_WAIT_SECONDS", 5.0)
    _main_agent(s, AGENT, "user", 2, meta=False)
    call = f"toolu_{s.calls:04d}"
    ps.drop_pin(R, ps.agent_launch_key(AGENT))
    _turn(s)
    waited = []

    def wait():
        waited.append(1)
        if len(waited) == 3:
            _meta(s, AGENT, call)
    monkeypatch.setattr(ps, "_meta_wait", wait)
    assert HALT in _agent_runs(s, AGENT)
    assert ps.read_pin(R, AGENT)["launch"] == call and len(waited) == 3


def test_the_owners_own_agent_is_never_held_to_a_members_agents_agent_nearby(s):
    """Review 1, W4 and review 2, W1: a member's agent started an agent a
    moment ago; the owner's own agent starts now and Claude Code's record of
    it never comes. Its author is unknown: only its calls are refused, softly,
    and the owner's turn goes on; nothing guesses it is the member's."""
    m, c, o = "a0000000000000021", "a0000000000000022", "a0000000000000023"
    _main_agent(s, m, "user", 3)
    _child(s, m, c)
    assert HALT in _agent_runs(s, c)   # the member's agent's agent: settled, the member's
    _turn(s)
    assert s.tool("Agent", {"description": "x", "prompt": "x"}) is None   # in the foreground
    fs._agent_starts(s, o)
    assert _agent_runs(s, o) == peer_auth.AGENT_UNKNOWN_REASON
    assert s.tool() is None


def test_when_the_launch_cannot_be_told_the_agent_is_refused_softly(s):
    """Two launches not settled yet, one a member's: whose agent this is cannot
    be told. Only its calls are refused, in plain words; the turn goes on."""
    m, c, o = "a0000000000000021", "a0000000000000022", "a0000000000000023"
    _main_agent(s, m, "user", 3)
    _child(s, m, c, meta=False)
    fs._agent_starts(s, c)   # the member's agent's agent never makes a call
    _turn(s)
    assert s.tool("Agent", {"description": "x", "prompt": "x"}) is None
    fs._agent_starts(s, o)
    assert _agent_runs(s, o) == peer_auth.AGENT_UNKNOWN_REASON
    assert s.tool() is None


def test_an_owners_busy_day_with_members_in_the_chat(s):
    """Review 1, s1: three agents, one starts another, one a long shell, a
    typed turn, a report: nothing of the owner's is refused."""
    a, b, c, d = ("a0000000000000011", "a0000000000000012", "a0000000000000013",
                  "a0000000000000014")
    _main_agent(s, a)
    tool_input = {"description": "Review", "prompt": "Review it"}
    cb = fs._call(s, "Agent", tool_input, {"isAsync": True, "status": "async_launched",
                                           "agentId": b})
    fs._agent_starts(s, b)
    _meta(s, b, cb)
    cc = fs._call(s, "Agent", tool_input, {"isAsync": True, "status": "async_launched",
                                           "agentId": c})
    fs._agent_starts(s, c)
    _meta(s, c, cc)
    for ag in (a, b, c):
        assert _agent_runs(s, ag, ADMIN_REFUSED) is None, ag
    _child(s, a, d)
    assert _agent_runs(s, d, ADMIN_REFUSED) is None
    assert s.tool("Bash", {"command": "sleep 600", "run_in_background": True},
                  written=False, agent_id=b) is None
    fs._stop(s, job=True)
    fs._typed(s, "and also check the logs")
    assert s.tool("Bash", ADMIN_REFUSED) is None
    for ag in (a, b, c, d):
        assert _agent_runs(s, ag, ADMIN_REFUSED) is None, ag
    fs._report(s, cc, c)
    assert s.tool("Bash", ADMIN_REFUSED) is None


def test_a_read_only_check_writes_nothing(s):
    """A background worker's check (read-only): it settles the agent for the
    answer, writes nothing."""
    from aipager.dtach import enforce
    _main_agent(s)
    before = ps.read_pin(R, AGENT)
    assert before.get("pending")
    assert enforce.decide(kit.pretool(str(s.path), "Bash", {"command": "ls"}, agent_id=AGENT),
                          read_only=True) is None
    assert ps.read_pin(R, AGENT) == before



def test_an_agent_whose_launch_pin_alone_cannot_be_written_is_not_started(s):
    """Everything else of the launch is kept; its pin is not (a folder where
    the file should go)."""
    fs._telegram(s, "go")
    nxt = f"toolu_{s.calls + 1:04d}"
    ps.pins_dir(R).mkdir(mode=0o700, exist_ok=True)
    (ps.pins_dir(R) / f"{ps.task_pin_key(nxt)}.json").mkdir()
    assert ps.note_spawn(R, "toolu_probe1")   # the folder takes other pins
    assert s.tool("Agent", {"description": "Review", "prompt": "Review it"}) == (
        peer_auth.AGENT_NOT_SAVED_REASON)


def test_with_the_owner_alone_an_agent_whose_launch_cannot_be_told_keeps_its_stand_in(
        s, owner_alone):
    """As before s2a: the turn running when it started, held to the agents an
    agent launched just before (here one of a restricted agent), refused as
    any call of those rights, never softly."""
    m, c = "a0000000000000021", "a0000000000000022"
    fs._telegram(s, "go")
    assert s.tool("Agent", {"description": "x", "prompt": "x"}) is None   # never settled
    fs._agent_starts(s, "a0000000000000029")
    ps.write_pin(R, m, {"rules": kit.member_rules(), "at": 1.0, "launch": "toolu_old1",
                        "authors": [3]})
    _child(s, m, c, meta=False)
    why = _agent_runs(s, c)
    assert why is not None and HALT in why


def test_what_the_turn_forbids_anyway_stays_a_refusal_of_its_own(s):
    """An agent whose rights are unknown, while an admin's turn runs: a
    command the admin may not run is refused as such (it halts, as before);
    one the admin may run is refused softly, for the unknown agent."""
    fs._telegram(s, "go", "admin", 2)
    assert _agent_runs(s, AGENT) == peer_auth.AGENT_UNKNOWN_REASON
    why = _agent_runs(s, AGENT, ADMIN_REFUSED)
    assert why != peer_auth.AGENT_UNKNOWN_REASON and "safety policy" in why



# ---- review 2 ----------------------------------------------------------------------------

def test_an_unknown_agent_is_held_to_its_stand_in_too(s):
    """Review 2, E1: the peer floor holds no role's own denied paths. A
    member's agent that never settles, during the owner's turn, reading a
    path the member's role denies: refused."""
    fs._telegram(s, "go", "user", 2)
    secret = f"{kit.PROJECT}/payroll/**"
    rules = {**kit.member_rules()}
    rules["deny_paths_no_access"] = sorted({*rules["deny_paths_no_access"], secret})
    ps.write_pin(R, AGENT, {"rules": rules, "at": 1.0, "pending": True})
    _turn(s)
    read = {"file_path": f"{kit.PROJECT}/payroll/2026.csv"}
    assert s.tool("Read", read, written=False, agent_id=AGENT) is not None
    assert s.tool("Read", {"file_path": f"{kit.PROJECT}/README.md"}, written=False,
                  agent_id=AGENT) is None


def test_an_agent_with_no_pin_is_held_to_the_messages_sent_into_it(s, owner_alone):
    """Nothing saved for it, but an admin's message went in: that counts,
    also with the owner alone."""
    fs._telegram(s, "go")
    ps.note_agent_message(R, [ps.message_key(AGENT)], kit.admin_rules(), [2], "toolu_s1")
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None
    assert _agent_runs(s, AGENT) is None


def test_a_settled_agent_takes_its_launch_off_the_stand_in(s, owner_alone):
    """With the owner alone, a stand-in counts the agents' launches whose
    agent has not settled; one that settled no longer holds the next agent."""
    m, c, x = "a0000000000000021", "a0000000000000022", "a0000000000000029"
    fs._telegram(s, "go")
    ps.write_pin(R, m, {"rules": kit.member_rules(), "at": 1.0, "launch": "toolu_old1",
                        "authors": [3]})
    _child(s, m, c)
    assert HALT in _agent_runs(s, c)   # settled from its record: the launch mark goes
    fs._agent_starts(s, x)             # never settles (no record, no link)
    assert _agent_runs(s, x) is None


def test_a_name_without_its_kind_that_is_an_agents_id_counts_for_it(s):
    """Review 2, Q21."""
    _main_agent(s)
    _turn(s, "admin", 2)
    assert _send(s, AGENT, kind=None) is None
    _turn(s)
    assert _agent_runs(s, AGENT, ADMIN_REFUSED) is not None
