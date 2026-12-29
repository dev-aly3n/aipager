"""A background task's report never runs with more rights than the call
that started it, whatever turn ended before it and whatever job is open.

Found by the review of Windows batch s3 (2026-12-29, W-A): an admin's turn
starts a background task; the owner's turn runs. When the admin's task
reported less than 10 s after the owner's turn ended
(``SELF_WAKE_SETTLE_SECONDS``), or while the owner's job was still open (it
waited for an agent of its own), the hook kept the owner's snapshot and the
report's turn ran with the owner's rights: a command the admin's own turn
was refused was allowed. The admin chooses the text the task prints.

Now a wake-up inside a job is a turn of its own: the strictest of the job's
own rules and the launch rights of every task it reports, worked out each
time from the job's own rules, so the owner's own next report, a /goal
check-in, or the next job runs with the owner's rights again.

Every step runs through the real hook body on a transcript written as
Claude Code 2.1.358 writes it. Nothing leaves the test's tmp folder.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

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
AGENT, OTHER = "a0000000000000001", "a0000000000000002"
TASK = "b0000002"
MON_TASK = "bmon00001"
#: The owner may run it, an admin may not (the credential floor).
RISKY = {"command": "ls ~/.config/aipager"}
#: An admin may run it, a member may not (no Bash at all).
BASH = {"command": "make test"}
MONITOR = {"command": "tail -F /srv/proj/out.log", "description": "watch",
           "timeout_ms": 1800000}


@pytest.fixture
def s(run_hook, tmp_path, monkeypatch):
    fs._fast(monkeypatch)
    return q.Session(run_hook, tmp_path / "t.jsonl")


# ---- steps -----------------------------------------------------------------------------

def _bg(s, task=TASK):
    """A command that goes on in the background; its call id."""
    return fs._call(s, "Bash", {"command": "make test", "run_in_background": True},
                    {"backgroundTaskId": task})


def _monitor(s, task=MON_TASK):
    assert s.tool("Monitor", dict(MONITOR)) is None
    call = f"toolu_{s.calls:04d}"
    s.hook({"hook_event_name": "PostToolUse", "tool_name": "Monitor",
            "tool_input": dict(MONITOR), "tool_use_id": call, "transcript_path": str(s.path),
            "tool_response": {"taskId": task, "timeoutMs": 1800000, "persistent": False}})
    return call


def _shell_text(call, task=TASK):
    return (f"<task-notification>\n<task-id>{task}</task-id>\n"
            f"<tool-use-id>{call}</tool-use-id>\n<status>completed</status>\n"
            "<summary>Background command \"make test\" completed</summary>\n"
            "</task-notification>")


def _event_text(task=MON_TASK):
    """A Monitor event names only its task id (2.1.345)."""
    return (f"<task-notification>\n<task-id>{task}</task-id>\n"
            "<summary>Monitor event: \"watch\"</summary>\n<event>tick</event>\n"
            "</task-notification>")


def _agent_text(call, agent=AGENT):
    return (f"<task-notification>\n<task-id>{agent}</task-id>\n"
            f"<tool-use-id>{call}</tool-use-id>\n<status>completed</status>\n"
            "<summary>Agent \"Review\" finished</summary>\n<result>Fine.</result>\n"
            "</task-notification>")


def _wake(s, text):
    """A report wakes the session: its prompt hook, then its row."""
    s.submit(text)
    s.rows({"type": "user", "promptSource": "system", "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification", "producer": "session-task"},
            "message": {"role": "user", "content": text}})


def _agent_message(s, agent=AGENT):
    """A background agent's message to the main thread (SendMessage)."""
    text = f'<agent-message from="{agent}">\nstage 2 done\n</agent-message>'
    s.submit(text)
    s.rows({"type": "user", "isMeta": True,
            "origin": {"kind": "peer", "from": agent, "senderTaskId": agent,
                       "body": "stage 2 done"},
            "message": {"role": "user", "content": "Another Claude session sent a message:\n" + text}})


CHECKIN = ("<task-notification>\n<summary>Goal check-in: background work still "
           "running</summary>\n</task-notification>\n<system-reminder>\nGoal check-in: "
           "«ship it» is still active.\n</system-reminder>")


def _checkin(s):
    s.submit(CHECKIN)
    s.rows({"type": "user", "promptSource": "system", "origin": {"kind": "task-notification"},
            "turnOrigin": "task_notification", "queuePriority": "later",
            "queueOrigin": {"kind": "task-notification", "source": "goal-checkin"},
            "message": {"role": "user", "content": CHECKIN}})


def _end(s, how):
    """The turn ends: *how* ``window`` (a report comes at once), ``job``
    (the daemon keeps the job open: a task of its own runs), ``settled``."""
    if how == "window":
        s.stop()
    else:
        fs._stop(s, job=how == "job")


def _admin_task(s, kind="shell"):
    """An admin's turn starts a background task of *kind* and ends. Returns
    the text its report wakes the session with (a callable for an agent's
    message)."""
    fs._telegram(s, "start it", "admin", 2)
    if kind == "shell":
        text = _shell_text(_bg(s))
    elif kind == "monitor":
        _monitor(s)
        text = _event_text()
    else:
        call = fs._launch(s)
        fs._agent_starts(s)
        text = _agent_text(call)
    assert s.tool("Bash", RISKY) is not None  # the admin's own turn may not
    fs._stop(s)
    return text


def _report(s, kind, text):
    if kind == "agent-message":
        _agent_message(s)
    else:
        _wake(s, text)


def _owner_job(s, *, typed=False, agent=OTHER):
    """The owner's turn starts an agent of its own and runs RISKY; returns
    that agent's report."""
    if typed:
        fs._typed(s, "status?")
    else:
        fs._telegram(s, "status?")
    call = fs._launch(s, agent)
    fs._agent_starts(s, agent)
    assert s.tool("Bash", RISKY) is None
    s.says()
    return _agent_text(call, agent)


# ---- the hole ----------------------------------------------------------------------------

KINDS = ["shell", "monitor", "agent", "agent-message"]


@pytest.mark.parametrize("how", ["window", "job"])
@pytest.mark.parametrize("kind", KINDS)
def test_an_admins_report_never_gets_the_owners_rights(s, kind, how):
    """W-A: right after the owner's turn, or while the owner's job is open."""
    text = _admin_task(s, "agent" if kind == "agent-message" else kind)
    _owner_job(s)
    _end(s, how)
    _report(s, kind, text)
    assert s.tool("Bash", RISKY) is not None


@pytest.mark.parametrize("how", ["window", "job"])
def test_an_admins_report_after_a_typed_turn_never_gets_its_rights(s, how):
    """A turn typed in the terminal has no rules; the admin's report has the
    admin's."""
    text = _admin_task(s)
    _owner_job(s, typed=True)
    _end(s, how)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None


@pytest.mark.parametrize("how", ["window", "job", "settled"])
def test_an_admins_report_still_runs_with_the_admins_rights(s, how):
    """Held, not halted: what the admin may do still runs."""
    text = _admin_task(s)
    _owner_job(s)
    _end(s, how)
    _wake(s, text)
    assert s.tool("Bash", BASH) is None


# ---- the owner's own work goes on --------------------------------------------------------

@pytest.mark.parametrize("typed", [False, True], ids=["telegram", "typed"])
@pytest.mark.parametrize("how", ["window", "job"])
def test_the_owners_own_agent_reports_with_the_owners_rights_after_an_admins_report(
        s, how, typed):
    text = _admin_task(s)
    mine = _owner_job(s, typed=typed)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    _end(s, how)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None


def test_a_task_the_job_itself_started_narrows_nothing(s):
    fs._telegram(s, "status?")
    text = _shell_text(_bg(s))
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is None
    assert ps.JOB_RULES_FIELD not in ps.read_snapshot(R)


def test_several_reports_in_one_wake_up_count_each(s):
    """The strictest of them for that turn; the next wake-up starts over."""
    text = _admin_task(s)
    mine = _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, mine + "\n" + text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None


def test_two_jobs_in_a_row(s):
    text = _admin_task(s)
    mine = _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    fs._stop(s)
    # The next job: the owner's fresh turn, a Monitor of the admin's ticks.
    second = _owner_job(s, agent="a0000000000000003")
    assert ps.JOB_RULES_FIELD not in ps.read_snapshot(R)
    s.stop()
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    fs._stop(s, job=True)
    _wake(s, second)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None


def test_a_goal_checkin_after_an_admins_report_has_the_jobs_rights(s):
    text = _admin_task(s, "monitor")
    _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    s.stop()
    _checkin(s)
    assert s.tool("Bash", RISKY) is None
    s.says()
    s.stop()
    _wake(s, text)  # the admin's Monitor ticks again
    assert s.tool("Bash", RISKY) is not None


def test_after_a_restart_of_the_daemon_each_report_has_its_own_rights(s):
    """The daemon no longer keeps the job open: each report is a turn with
    no job running (``self_woken_snapshot``), whatever the job's snapshot
    kept."""
    text = _admin_task(s)
    mine = _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    s.stop()
    ps.clear_turn_open(R)
    fs._settled()
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None


def test_the_owners_report_right_after_an_admins_self_woken_report(s):
    """No job ran when the admin's report woke the session; the owner's own
    task reports seconds after that turn ended."""
    text = _admin_task(s)
    fs._telegram(s, "status?")
    mine = _shell_text(_bg(s, "b0000009"), "b0000009")
    s.says()
    fs._stop(s)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    s.stop()  # within the window
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None


def test_a_queued_messages_own_turn_is_held_to_an_admins_report(s):
    """``earlier_turns`` keeps its own rule: the admin's task is pinned."""
    fs._telegram(s, "start it", "admin", 2)
    text = _shell_text(_bg(s))
    body = s.telegram("and then fix it")
    s.says()
    s.stop()
    s.own_row(body)
    mine = _shell_text(_bg(s, "b0000009"), "b0000009")
    assert isinstance(ps.read_snapshot(R).get("earlier_turns"), dict)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None


def test_a_queued_messages_own_turn_is_held_to_its_turns_before_for_an_unknown_task(s):
    """A task whose launch is not known may be one of the turns before:
    ``earlier_turns`` (the admin's), as before."""
    fs._telegram(s, "start it", "admin", 2)
    body = s.telegram("and then fix it")
    s.says()
    s.stop()
    s.own_row(body)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _wake(s, _shell_text("toolu_unknown", "b0000077"))
    # Held at the prompt hook already, as before: an agent's call does not
    # read the transcript for it.
    assert ps.read_snapshot(R)["bypass_safety"] is False
    assert s.tool("Bash", RISKY) is not None


@pytest.mark.parametrize("how", ["window", "job"])
def test_owner_alone_reports_keep_the_owners_rights(s, owner_alone, how):
    fs._telegram(s, "start it")
    text = _shell_text(_bg(s))
    fs._stop(s)
    mine = _owner_job(s)
    _end(s, how)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None


def test_a_typed_job_gets_the_terminals_rights_back(s):
    text = _admin_task(s)
    mine = _owner_job(s, typed=True)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _checkin(s)
    assert s.tool("Bash", RISKY) is None


def test_the_owners_agent_keeps_its_rights_while_an_admins_report_runs(s):
    """An agent of the job is no part of the turn a report woke."""
    text = _admin_task(s)
    _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    assert s.tool("Bash", RISKY, written=False, agent_id=OTHER) is None


def test_an_agent_the_admins_report_starts_has_the_admins_rights(s):
    text = _admin_task(s)
    _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    fs._launch(s, "a0000000000000004")
    fs._agent_starts(s, "a0000000000000004")
    assert s.tool("Bash", RISKY, written=False, agent_id="a0000000000000004") is not None


# ---- a launch nobody knows ----------------------------------------------------------------

def test_an_unknown_launch_keeps_the_jobs_snapshot(s):
    """Today's treatment: the job's snapshot as it stands."""
    _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, _shell_text("toolu_unknown", "b0000077"))
    assert s.tool("Bash", RISKY) is None


def test_an_unknown_launch_after_an_admins_report_gives_nothing_back(s):
    text = _admin_task(s)
    _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    fs._stop(s, job=True)
    _wake(s, _shell_text("toolu_unknown", "b0000077"))
    assert s.tool("Bash", RISKY) is not None


def test_a_link_that_cannot_be_trusted_counts_the_peer_floor(s):
    _owner_job(s)
    fs._stop(s, job=True)
    ps.write_pin(R, ps.agent_launch_key("b0000055"), {"tool_use_id": "bad id!"})
    _wake(s, _event_text("b0000055"))
    assert s.tool("Bash", BASH) is not None


def test_an_agents_message_with_no_launch_link_counts_its_own_pin(s):
    """An admin's agent whose call never got its PostToolUse."""
    fs._telegram(s, "review it", "admin", 2)
    assert s.tool("Agent", {"description": "Review", "prompt": "Review it"}) is None
    fs._agent_starts(s)
    fs._stop(s)
    _owner_job(s)
    fs._stop(s, job=True)
    assert ps.launch_pin_for_agent(R, AGENT) is None
    _agent_message(s)
    assert s.tool("Bash", RISKY) is not None


def test_an_agents_message_counts_the_messages_sent_into_it(s):
    """The owner's agent an admin sent a message to."""
    _owner_job(s, agent=AGENT)
    fs._stop(s)
    fs._telegram(s, "and the docs", "admin", 2)
    tool_input = {"to": AGENT, "message": "and the docs", "summary": "docs", "type": "message",
                  "recipient": AGENT, "recipient_kind": "agent"}
    assert s.tool("SendMessage", tool_input) is None
    s.says()
    fs._stop(s)
    fs._telegram(s, "status?")
    s.says()
    fs._stop(s, job=True)
    _agent_message(s)
    assert s.tool("Bash", RISKY) is not None


# ---- whatever narrows the job narrows its own rules too ------------------------------------

def _admin_report_in_owner_job(s):
    text = _admin_task(s)
    mine = _owner_job(s)
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None
    s.says()
    return mine


def test_live_reload_narrows_the_jobs_own_rules(s):
    """The owner loses the owner role (admin now) while the admin's report
    runs: already as strict as the turn, but not the job's own rules."""
    mine = _admin_report_in_owner_job(s)
    assert ps.narrow_snapshot(R, [kit.admin_rules()]) is True
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is not None


def test_a_member_joining_narrows_the_jobs_own_rules(s):
    mine = _admin_report_in_owner_job(s)
    body = s.note("me too", "user", 3)
    s.submit(body)
    s.own_row(body, dequeue=False)
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", BASH) is not None


def test_a_failed_pick_up_narrows_the_jobs_own_rules(s):
    mine = _admin_report_in_owner_job(s)
    ps.write_merged_snapshot(R, ps.snapshot_after_failure(R, "x", turn_open=True))
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", BASH) is not None


def test_a_message_from_another_session_narrows_the_jobs_own_rules(s):
    mine = _admin_report_in_owner_job(s)
    s.rows(kit.enqueue(kit.BODY))
    assert ps.narrow_for_peer_join(R, kit.envelope_text(kit.BODY)) is True
    s.absorb(kit.envelope_text(kit.BODY), ("queue",))
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", BASH) is not None


def test_an_adopted_loop_starts_the_jobs_own_rules_over():
    """A bare /loop's fire takes its scheduler's rights: the job's rules
    kept before are no longer its own."""
    owner = ps.safety_rules(kit.OWNER_RULES)
    member = ps.safety_rules(kit.member_rules())
    ps.write_merged_snapshot(R, {**member, "turn_origin": "telegram", "loop_rules": member,
                                 ps.JOB_RULES_FIELD: owner})
    adopted = ps.adopt_loop_rules(R)
    assert ps.JOB_RULES_FIELD not in adopted
    after = ps.wake_in_job_snapshot(adopted, [owner], False)
    assert ps.safety_rules(after) == ps.safety_rules(member)


def test_a_wake_up_before_a_loop_is_adopted_still_counts_after():
    owner = ps.safety_rules(kit.OWNER_RULES)
    admin = kit.admin_rules()
    ps.write_merged_snapshot(R, {**owner, "turn_origin": "telegram", "loop_rules": owner})
    ps.write_merged_snapshot(R, ps.wake_in_job_snapshot(ps.read_snapshot(R), [admin], False))
    assert ps.adopt_loop_rules(R)["bypass_safety"] is False


def test_a_wake_up_while_a_sender_is_checked_outlives_the_check():
    """A message from another session whose check is pending: the report's
    rules are merged with the check's result (``pending_joins``)."""
    owner = ps.safety_rules(kit.OWNER_RULES)
    cur = {**owner, "turn_origin": "peer", "peer": {"status": "pending", "body_sha256": "x"}}
    new = ps.wake_in_job_snapshot(cur, [kit.admin_rules()], False)
    final = ps.safety_rules(ps.merge_snapshots(
        [{**owner, "queued_at": float("-inf")},
         *({**j, "queued_at": float("-inf")} for j in new["pending_joins"])]))
    assert final["bypass_safety"] is False


# ---- the hook's own steps -------------------------------------------------------------------

def test_a_prompt_naming_a_task_with_no_block_is_not_known():
    assert ps.wake_report_rules(R, "x <task-id>b1</task-id>") == ([], True)


def test_a_pin_without_the_floor_lists_still_gets_them():
    """A pin written by an older aipager, its lists empty."""
    owner = ps.safety_rules(kit.OWNER_RULES)
    bare = {**ps.safety_rules(kit.admin_rules()), "deny_paths_no_access": []}
    new = ps.wake_in_job_snapshot({**owner, "turn_origin": "telegram"}, [bare], False)
    floor = ps.safety_floor_lists()["deny_paths_no_access"]
    assert set(floor) <= set(new["deny_paths_no_access"])


def test_a_lost_write_is_written_again(monkeypatch):
    owner = ps.safety_rules(kit.OWNER_RULES)
    ps.write_merged_snapshot(R, {**owner, "turn_origin": "telegram"})
    ps.write_pin(R, ps.task_pin_key("toolu_a1"), {"rules": kit.admin_rules(), "authors": [2]})
    real, calls = ps.write_merged_snapshot, []

    def lossy(session, snap):
        calls.append(1)
        if len(calls) > 1:
            real(session, snap)
    monkeypatch.setattr(ps, "write_merged_snapshot", lossy)
    ps.hold_wake_in_job(R, _shell_text("toolu_a1"))
    assert len(calls) == 2
    assert ps.read_snapshot(R)["bypass_safety"] is False


def test_a_queued_turn_written_meanwhile_is_left_to_enforce(monkeypatch):
    """Between the first read and the lock a queued message's own turn was
    written: its own rule reads the report again at the next call."""
    owner = ps.safety_rules(kit.OWNER_RULES)
    own_turn = {**owner, "turn_origin": "telegram", "earlier_turns": owner, "reports_from": 0}
    ps.write_pin(R, ps.task_pin_key("toolu_a1"), {"rules": kit.admin_rules(), "authors": [2]})
    reads = iter([{**owner, "turn_origin": "telegram"}])
    real = ps.read_snapshot
    monkeypatch.setattr(ps, "read_snapshot", lambda n: next(reads, None) or real(n))
    ps.write_merged_snapshot(R, own_turn)
    ps.hold_wake_in_job(R, _shell_text("toolu_a1"))
    assert real(R) == own_turn


def test_a_report_the_hook_cannot_read_a_snapshot_for_writes_nothing():
    ps.hold_wake_in_job(R, _shell_text("toolu_a1"))
    assert ps.read_snapshot(R) is None




def test_a_report_after_the_owner_typed_into_an_admins_job(s):
    """Typed while the admin's job is open, the prompt runs as a queued
    message's own turn: the admin's report is held by its own rule."""
    fs._telegram(s, "start it", "admin", 2)
    text = _shell_text(_bg(s))
    fs._stop(s, job=True)
    fs._typed(s, "status?")
    assert s.tool("Bash", RISKY) is None
    s.says()
    fs._stop(s, job=True)
    _wake(s, text)
    assert s.tool("Bash", RISKY) is not None


def test_a_report_that_cannot_be_read_holds_its_turn_only(s, monkeypatch):
    mine = _owner_job(s)
    fs._stop(s, job=True)

    def broken(*_a, **_k):
        raise OSError("unreadable")
    real = ps.wake_report_rules
    monkeypatch.setattr(ps, "wake_report_rules", broken)
    _wake(s, _shell_text("toolu_x1", "b0000071"))
    assert s.tool("Bash", BASH) is not None
    monkeypatch.setattr(ps, "wake_report_rules", real)
    s.says()
    fs._stop(s, job=True)
    _wake(s, mine)
    assert s.tool("Bash", RISKY) is None

