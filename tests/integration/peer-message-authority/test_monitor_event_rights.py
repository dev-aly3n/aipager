"""A Monitor's event, after the job that started the Monitor closed, keeps
the rights of the turn that started it.

Reported 2026-12-15 (Claude Code 2.1.345): an owner's session watched a load
test with a Monitor. The job ended; a Monitor event then woke the session by
itself, and its first Bash was refused ("Bash is in this role's
deny_tools") and the turn halted. A Monitor's event notification names only
``<task-id>`` (the Monitor's task id), never the ``<tool-use-id>`` of the
Monitor call (only its final notification names that), so the call's launch
pin was not found: the wake-up fell back to the snapshot it found, here the
terminal turn's placeholder (the floor).

The hook now links a Monitor's task id (``tool_response.taskId``) to its
call at PostToolUse, as it links an async agent, and the event's header is
resolved through that link to the call's launch pin.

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
TASK = "bmon00001"
LAUNCH = "toolu_monitor1"
BASH = ("Bash", {"command": "grep -c refused /srv/loadtest/out.log"})
MONITOR_CALL = {"command": "tail -F /srv/loadtest/out.log | grep --line-buffered refused",
                "description": "refused quotes", "timeout_ms": 1800000}

#: The event notification (2.1.345): the task id, a summary, the event line.
EVENT_TEXT = (
    "<task-notification>\n<task-id>{tid}</task-id>\n"
    "<summary>Monitor event: \"refused quotes\"</summary>\n"
    "<event>19:14:02 quote 4411 refused</event>\n</task-notification>")


#: The expiry notice (2.1.346, captured live): the same block, its event the
#: notice. Like every event, it names only the task id.
EXPIRY_TEXT = (
    "<task-notification>\n<task-id>{tid}</task-id>\n"
    "<summary>Monitor event: \"refused quotes\"</summary>\n"
    "<event>[Monitor expired after 30m with 5 events delivered. Re-arm it if you "
    "still need the watch.]</event>\n</task-notification>")


def _wake_row(text):
    """The transcript row of a Monitor event's wake-up (2.1.345)."""
    return {"type": "user", "promptSource": "system", "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification", "producer": "session-task"},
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


def _monitor_pre(run_hook, t, tool_use_id=LAUNCH):
    return _answer(run_hook({"hook_event_name": "PreToolUse", "tool_name": "Monitor",
                             "tool_input": dict(MONITOR_CALL), "tool_use_id": tool_use_id,
                             **_base(t)}))


def _monitor_post(run_hook, t, task_id=TASK, tool_use_id=LAUNCH, *, response=None,
                  **extra):
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Monitor",
              "tool_input": dict(MONITOR_CALL), "tool_use_id": tool_use_id,
              "tool_response": response if response is not None else
              {"taskId": task_id, "timeoutMs": 1800000, "persistent": False},
              **_base(t), **extra})


def _link(task_id=TASK):
    return ps.read_pin(R, ps.agent_launch_key(task_id))


@pytest.fixture(autouse=True)
def _no_settle_wait(monkeypatch):
    monkeypatch.setattr(ps, "SELF_WAKE_SETTLE_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(enforce, "_self_row_wait", lambda: None)


def _terminal_job_starting_the_monitor(tmp_path, run_hook):
    """A turn typed at the terminal that ran Bash (own rights recorded as
    the terminal's), started a Monitor, and ended: the job closed with the
    Monitor still watching."""
    entries = [kit.human_entry("watch the load test for refused quotes")]
    _ups(run_hook, _tx(tmp_path, entries), "watch the load test for refused quotes")
    entries += [_tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    entries += [kit.tool_result("0"), _tool_use("Monitor")]
    assert _monitor_pre(run_hook, _tx(tmp_path, entries)) is None
    _monitor_post(run_hook, _tx(tmp_path, entries))
    entries += [kit.tool_result("Monitor started"), _text("watching")]
    _stop(run_hook, _tx(tmp_path, entries))
    assert ps.read_own_rights(R) == {"terminal": True}
    assert not ps.turn_is_open(R)
    snap = ps.read_snapshot(R)
    assert snap.get("turn_origin") == "terminal"
    assert "Bash" in snap["deny_tools"]  # the placeholder: the floor
    return entries


# ---- the regression ------------------------------------------------------------------------

def test_a_monitor_event_after_the_job_closed_keeps_its_launch_rights(tmp_path, run_hook):
    entries = _terminal_job_starting_the_monitor(tmp_path, run_hook)
    text = EVENT_TEXT.format(tid=TASK)
    assert "<tool-use-id>" not in text
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    out = run_hook({"hook_event_name": "PreToolUse", "tool_name": BASH[0],
                    "tool_input": dict(BASH[1]), **_base(_tx(tmp_path, entries))})
    assert _answer(out) is None, out
    snap = ps.read_snapshot(R)
    assert snap["turn_origin"] == "self"
    assert snap.get("bypass_safety") is True
    # And the turn's end does not halt it.
    entries += [kit.tool_result("3"), _text("3 refused")]
    assert "continue" not in _stop(run_hook, _tx(tmp_path, entries))


def test_every_event_of_the_monitor_keeps_its_launch_rights(tmp_path, run_hook):
    entries = _terminal_job_starting_the_monitor(tmp_path, run_hook)
    for n in range(3):
        text = EVENT_TEXT.format(tid=TASK).replace("4411", f"44{n}")
        _ups(run_hook, _tx(tmp_path, entries), text)
        entries += [_wake_row(text), _tool_use()]
        assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None, n
        entries += [kit.tool_result("1"), _text("one more")]
        _stop(run_hook, _tx(tmp_path, entries))


@pytest.mark.parametrize("call", [BASH, ("Monitor", MONITOR_CALL)], ids=["bash", "monitor"])
def test_a_monitor_expiry_after_the_job_closed_may_re_arm_it(tmp_path, run_hook, call):
    """Reported a second time 2026-12-15: the 30-minute expiry notice woke
    the session and its new Monitor call was refused."""
    entries = _terminal_job_starting_the_monitor(tmp_path, run_hook)
    text = EXPIRY_TEXT.format(tid=TASK)
    assert "<tool-use-id>" not in text
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use(call[0])]
    assert _pre(run_hook, _tx(tmp_path, entries), call) is None


def test_an_owner_telegram_job_s_monitor_event_keeps_the_owner_rights(tmp_path, run_hook):
    """Started from Telegram by the owner: the own rights are the owner's,
    the closed job's snapshot too."""
    body = "[via Telegram · @owner]\nwatch the load test"
    ps.write_note(R, kit.builtin_role("owner"), None, None, msg_id=11, chat_id=1,
                  sender_key=(1, 1), author_user_id=1, body=body,
                  raw_text="watch the load test", scope_mode=True)
    entries = [kit.human_entry(body)]
    _ups(run_hook, _tx(tmp_path, entries), body)
    entries += [_tool_use("Monitor")]
    assert _monitor_pre(run_hook, _tx(tmp_path, entries)) is None
    _monitor_post(run_hook, _tx(tmp_path, entries))
    entries += [kit.tool_result("Monitor started"), _text("watching")]
    _stop(run_hook, _tx(tmp_path, entries))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is True
    text = EVENT_TEXT.format(tid=TASK)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None


# ---- the link ------------------------------------------------------------------------------

def test_a_monitor_call_is_linked_to_its_task(tmp_path, run_hook):
    _terminal_job_starting_the_monitor(tmp_path, run_hook)
    assert _link()["tool_use_id"] == LAUNCH
    assert ps.launch_pin_for_agent(R, TASK) == ps.read_pin(R, f"task-{LAUNCH}")
    assert ps.launch_pin_for_agent(R, TASK)["rules"]["bypass_safety"] is True


def test_only_a_main_thread_monitor_is_linked(tmp_path, run_hook):
    t = _tx(tmp_path, [kit.human_entry("go")])
    _monitor_post(run_hook, t, task_id="bnested01", tool_use_id="toolu_nested",
                  agent_id="a0000000000000009", agent_type="pipeline-runner")
    assert _link("bnested01") is None
    _monitor_post(run_hook, t, task_id="bmain0001", tool_use_id="toolu_main")
    assert _link("bmain0001")["tool_use_id"] == "toolu_main"


@pytest.mark.parametrize("response", [
    {"timeoutMs": 1000},
    {"taskId": ""},
    {"taskId": 7},
    {"taskId": "b/../x"},
    {"taskId": "b" * 65},
    "Monitor started (task bmon00001)",
], ids=["no-task-id", "empty", "number", "slash", "too-long", "text"])
def test_a_monitor_response_without_a_usable_task_id_is_not_linked(tmp_path, run_hook,
                                                                   response):
    t = _tx(tmp_path, [kit.human_entry("go")])
    _monitor_post(run_hook, t, response=response)
    links = (list(ps.pins_dir(R).glob("launch-*")) if ps.pins_dir(R).is_dir() else [])
    assert links == []


@pytest.mark.parametrize("tool_use_id", [None, "", "toolu/../x", "t" * 70],
                         ids=["none", "empty", "slash", "too-long"])
def test_a_monitor_call_without_a_usable_tool_use_id_is_not_linked(tmp_path, run_hook,
                                                                  tool_use_id):
    t = _tx(tmp_path, [kit.human_entry("go")])
    _monitor_post(run_hook, t, tool_use_id=tool_use_id)
    assert _link() is None


def test_a_link_whose_launch_pin_is_gone_keeps_the_old_fallback(tmp_path, run_hook):
    """The link is a reference: with the call's launch pin gone the event
    is unpinned (the snapshot it found, here the floor)."""
    entries = _terminal_job_starting_the_monitor(tmp_path, run_hook)
    ps.drop_pin(R, f"task-{LAUNCH}")
    assert _link() is not None and ps.launch_pin_for_agent(R, TASK) is None
    text = EVENT_TEXT.format(tid=TASK)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"


def test_another_tool_s_task_id_is_never_linked(tmp_path, run_hook):
    """Only a Monitor's ``taskId`` (and a background shell's
    ``backgroundTaskId``, test_long_running_task_rights) is linked."""
    t = _tx(tmp_path, [kit.human_entry("go")])
    for tool in ("Read", "TaskOutput", "Agent"):
        run_hook({"hook_event_name": "PostToolUse", "tool_name": tool,
                  "tool_input": {}, "tool_use_id": LAUNCH,
                  "tool_response": {"taskId": TASK, "backgroundTaskId": TASK},
                  **_base(t)})
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash",
              "tool_input": {}, "tool_use_id": LAUNCH,
              "tool_response": {"taskId": TASK}, **_base(t)})
    assert _link() is None


# ---- what a link can give ------------------------------------------------------------------

def test_an_unlinked_monitor_event_keeps_the_old_fallback(tmp_path, run_hook):
    """A Monitor started before the link existed (or whose link expired):
    the snapshot it found, here the floor, as before."""
    entries = _terminal_job_starting_the_monitor(tmp_path, run_hook)
    (ps.pins_dir(R) / f"{ps.agent_launch_key(TASK)}.json").unlink()
    text = EVENT_TEXT.format(tid=TASK)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"


def test_a_linked_monitor_event_is_held_to_the_own_rights_too():
    """An owner's Monitor, the session's own rights a member's since: the
    strictest wins."""
    ps.write_own_rights(R, {"rules": kit.member_rules(), "authors": [7]})
    ps.write_pin(R, f"task-{LAUNCH}", {"rules": dict(kit.OWNER_RULES), "at": 1.0,
                                       "authors": []})
    assert ps.link_agent_launch(R, TASK, LAUNCH)
    snap = ps.self_woken_snapshot(R, kit.owner_snapshot(), 0, EVENT_TEXT.format(tid=TASK))
    assert snap["bypass_safety"] is False
    assert ps.safety_rules(snap)["deny_tools"] == ps.safety_rules(
        kit.member_rules())["deny_tools"]


def test_a_member_s_monitor_event_gets_the_member_s_launch_rights():
    """Linked to a stricter launch: never wider than the call that started
    the Monitor, whatever the own rights."""
    ps.write_own_rights(R, {"terminal": True})
    ps.write_pin(R, f"task-{LAUNCH}", {"rules": kit.member_rules(), "at": 1.0,
                                       "authors": [7]})
    assert ps.link_agent_launch(R, TASK, LAUNCH)
    snap = ps.self_woken_snapshot(R, kit.owner_snapshot(), 0, EVENT_TEXT.format(tid=TASK))
    assert snap["bypass_safety"] is False
    assert "Bash" in ps.safety_rules(snap)["deny_tools"]
