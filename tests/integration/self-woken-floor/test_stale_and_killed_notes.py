"""Black-box: a stale or duplicate "still running" note on the
UserPromptSubmit path, a late tool end of a paused agent, and a note
about a killed agent (iteration 2; review-1 rev-iter1-001/002/003;
design.md "Success criteria" 1, 3, 4).

- A prompt batching a pause block and a LATER finished block for the
  same agent must not put the finished agent back in the job; the later
  block decides.
- A late PostToolUse or Notification of the paused agent is not new work
  and must not end its pause.
- A note about an agent aipager ended as killed gives no own-work pause
  and no job revival.
- Error guessing: two genuine successive pauses still keep the job.

Driven through ``tests/two_prompts_rig.Rig`` hook datagrams and the
``TrackedSession`` observers entrypoints.md exports.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import pytest

from aipager.state import Status, TrackedSession

X = "a0000000000000031"
Y = "a0000000000000032"
KIND = "ship-developer"
KILLED_LOG = "ended by a kill (stop-tasks)"


def waiting_block(tid: str, result: str = "Waiting on the build.") -> str:
    return (
        f"<task-notification>\n<task-id>{tid}</task-id>\n"
        f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
        "<status>completed</status>\n"
        "<summary>Agent \"Ship it\" is waiting on its own background work</summary>\n"
        "<note>This agent stopped with background work of its own still running. It "
        "may resume on its own when that work completes or reports, and the same "
        "task-id notifies again if it does; the result below may be interim.</note>\n"
        f"<result>{result}</result>\n</task-notification>")


def finished_block(tid: str) -> str:
    return (
        f"<task-notification>\n<task-id>{tid}</task-id>\n"
        f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
        "<status>completed</status>\n"
        "<summary>Agent \"Ship it\" finished</summary>\n"
        "<note>A task-notification fires each time this agent stops with no live "
        "background children of its own. If you are waiting on this agent, act on "
        "the result below.</note>\n<result>Shipped.</result>\n</task-notification>")


def tasks(*agents) -> list[dict]:
    return [{"id": a, "type": "subagent", "status": "running",
             "description": "Ship it"} for a in agents]


def stop(rig, answer="ok", **fields):
    rig.hook("Stop", stop_hook_active=False, last_assistant_message=answer, **fields)


def launched(rig, *agents, transcript=""):
    sess = rig.sess
    sess.status = Status.IDLE
    extra = {"transcript_path": transcript} if transcript else {}
    rig.hook("UserPromptSubmit", prompt="ship the settings fix", **extra)
    for a in agents:
        rig.launch(a, agent_type=KIND)
    stop(rig, "Started.", background_tasks=tasks(*agents), **extra)
    return sess


def paused(rig, agent=X, result="Waiting on the build."):
    """The live sequence: interim stop, the pause note, an unlisted Stop."""
    rig.hook("SubagentStop", agent_id=agent, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(agent, result))
    stop(rig, "It is still running its tests.", background_tasks=[])


def resumed_and_stopped(rig, agent=X):
    rig.hook("SubagentStart", agent_id=agent, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=agent, agent_type=KIND)


# ---- a batch: pause block then a later finished block for the same agent -----------------

@pytest.fixture
def batched_pause_then_finish(rig):
    """X paused (the pause note not yet delivered as a prompt), resumed and
    finished; then ONE prompt carries both notifications in queue order."""
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    resumed_and_stopped(rig)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X) + "\n" + finished_block(X))
    return sess


def test_a_batched_pause_then_finish_does_not_mark_the_agent_waiting(
        batched_pause_then_finish):
    assert not batched_pause_then_finish.agent_waits_on_own_work(X)


def test_a_batched_pause_then_finish_does_not_put_it_back_in_the_job(
        batched_pause_then_finish):
    assert X not in batched_pause_then_finish.active_subagents


def test_a_batched_pause_then_finish_leaves_no_work_running(batched_pause_then_finish):
    assert batched_pause_then_finish.job_work_running() is False


def test_a_batched_pause_then_finish_continues_the_job(batched_pause_then_finish):
    assert batched_pause_then_finish.job_continuation_active


def test_after_a_batched_pause_then_finish_the_stop_is_the_finished(
        rig, batched_pause_then_finish):
    stop(rig, "Shipped.", background_tasks=[])
    assert not batched_pause_then_finish.job_background_open()


def test_a_batched_pause_then_finish_with_another_block_between(rig):
    """Block order across agents: X pause, Y finished, X finished."""
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    resumed_and_stopped(rig, X)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit",
             prompt="\n".join([waiting_block(X), finished_block(Y), finished_block(X)]))
    stop(rig, "Both done.", background_tasks=[])
    assert not sess.job_background_open()


def test_a_batched_finish_then_a_later_pause_keeps_the_agent(rig):
    """The reverse order: the LATER block is the pause (the agent stopped
    again with work of its own after an earlier report), so it waits."""
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    resumed_and_stopped(rig)
    rig.hook("UserPromptSubmit", prompt=finished_block(X) + "\n" + waiting_block(X))
    stop(rig, "It waits again.", background_tasks=[])
    assert X in sess.active_subagents


@pytest.mark.parametrize("order", ["finished-first", "waiting-first"])
def test_another_agents_finished_block_in_either_order_keeps_the_paused_one(rig, order):
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    blocks = [finished_block(Y), waiting_block(X)]
    if order == "waiting-first":
        blocks.reverse()
    rig.hook("UserPromptSubmit", prompt="\n".join(blocks))
    stop(rig, "One waits.", background_tasks=[])
    assert (X in sess.active_subagents, Y in sess.active_subagents) == (True, False)


# ---- a duplicate note after the agent resumed and finished --------------------------------

def test_a_repeated_pause_prompt_after_the_finish_does_not_revive_the_agent(rig):
    """The same pause text reaches the parent again after X resumed and
    finished and its finished report was taken in: a stale duplicate."""
    sess = launched(rig, X)
    paused(rig)
    resumed_and_stopped(rig)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    stop(rig, "Shipped.", background_tasks=[])
    rig.hook("UserPromptSubmit", prompt=waiting_block(X) + "\n" + finished_block(X))
    stop(rig, "Already handled.", background_tasks=[])
    assert X not in sess.active_subagents


# ---- error guessing: genuine successive pauses still keep the job -------------------------

@pytest.mark.parametrize("second_result", ["Waiting on the build.", "Waiting on the tests."],
                         ids=["identical-text", "new-text"])
def test_a_second_genuine_pause_keeps_the_job(rig, second_result):
    sess = launched(rig, X)
    paused(rig)
    resumed_and_stopped(rig)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X, second_result))
    stop(rig, "Waiting again.", background_tasks=[])
    assert X in sess.active_subagents and sess.job_background_open()


@pytest.mark.parametrize("second_result", ["Waiting on the build.", "Waiting on the tests."],
                         ids=["identical-text", "new-text"])
def test_a_second_genuine_pause_logs_no_kill(rig, caplog, second_result):
    launched(rig, X)
    paused(rig)
    resumed_and_stopped(rig)
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        rig.hook("UserPromptSubmit", prompt=waiting_block(X, second_result))
        stop(rig, "Waiting again.", background_tasks=[])
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


def test_three_genuine_pauses_then_a_finish_close_the_job(rig):
    sess = launched(rig, X)
    paused(rig)
    for n in range(2):
        resumed_and_stopped(rig)
        rig.hook("UserPromptSubmit", prompt=waiting_block(X, f"Waiting, round {n}."))
        stop(rig, "Waiting again.", background_tasks=[])
    assert X in sess.active_subagents
    resumed_and_stopped(rig)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    stop(rig, "Shipped.", background_tasks=[])
    assert not sess.job_background_open()


# ---- a late PostToolUse / Notification of the paused agent --------------------------------

def _late_event(rig, event):
    if event == "PostToolUse":
        rig.hook("PostToolUse", tool_name="Bash",
                 tool_input={"command": "make test", "run_in_background": True},
                 tool_response={"backgroundTaskId": "b0000own1"},
                 tool_use_id="toolu_late1", agent_id=X, agent_type=KIND)
    else:
        rig.hook("Notification", message="Claude is waiting for your input",
                 notification_type="idle_prompt", agent_id=X, agent_type=KIND)


@pytest.mark.parametrize("event", ["PostToolUse", "Notification"])
def test_a_late_tool_end_of_a_paused_agent_keeps_its_pause(rig, event):
    sess = launched(rig, X)
    paused(rig)
    _late_event(rig, event)
    assert sess.agent_waits_on_own_work(X)


@pytest.mark.parametrize("event", ["PostToolUse", "Notification"])
def test_a_late_tool_end_keeps_it_shielded(rig, event):
    sess = launched(rig, X)
    paused(rig)
    _late_event(rig, event)
    assert sess.agent_shielded(X, time.monotonic() + 3600)


@pytest.mark.parametrize("event", ["PostToolUse", "Notification"])
def test_after_a_late_tool_end_an_unlisted_stop_still_keeps_the_agent(rig, event):
    sess = launched(rig, X)
    paused(rig)
    _late_event(rig, event)
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    stop(rig, "Still waiting.", background_tasks=[])
    assert X in sess.active_subagents and sess.job_background_open()


@pytest.mark.parametrize("event", ["PostToolUse", "Notification"])
def test_after_a_late_tool_end_an_unlisted_stop_logs_no_kill(rig, caplog, event):
    launched(rig, X)
    paused(rig)
    _late_event(rig, event)
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        rig.hook("UserPromptSubmit", prompt="a person typed this")
        stop(rig, "Still waiting.", background_tasks=[])
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("event", ["PostToolUse", "Notification"])
def test_a_late_tool_end_between_the_stop_and_the_note_does_not_cancel_the_pause(rig, event):
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    _late_event(rig, event)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X))
    stop(rig, "Still waiting.", background_tasks=[])
    assert X in sess.active_subagents


def test_control_a_real_resume_after_a_late_tool_end_still_ends_the_pause(rig):
    sess = launched(rig, X)
    paused(rig)
    _late_event(rig, "PostToolUse")
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    assert not sess.agent_waits_on_own_work(X)


# ---- a note about a killed agent ----------------------------------------------------------

@pytest.fixture
def killed_by_stop_tasks(rig):
    """X is ended as killed by an unlisted Stop (no note came first); then a
    pause note about X arrives."""
    sess = launched(rig, X)
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    stop(rig, "Done.", background_tasks=[])
    assert (sess.bg_agents_recent.get(X) or {}).get("ended_by") == "killed"
    rig.hook("UserPromptSubmit", prompt=waiting_block(X))
    return sess


def test_a_note_about_a_killed_agent_gives_no_own_work_pause(killed_by_stop_tasks):
    assert not killed_by_stop_tasks.agent_waits_on_own_work(X)


def test_a_note_about_a_killed_agent_gives_no_shield(killed_by_stop_tasks):
    assert not killed_by_stop_tasks.agent_shielded(X, time.monotonic() + 3600)


def test_a_note_about_a_killed_agent_does_not_revive_the_job(rig, killed_by_stop_tasks):
    stop(rig, "Hm.", background_tasks=[])
    assert not killed_by_stop_tasks.job_background_open()


def _stamp(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture
def killed_by_the_chord_then_noted(rig, tmp_path):
    """X paused (counted), then the kill chord (Claude's agents_killed line
    and its stopped-by-the-user prompt); then a pause note about X."""
    t = tmp_path / "t.jsonl"
    t.write_text("", encoding="utf-8")
    sess = launched(rig, X, transcript=str(t))
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X), transcript_path=str(t))
    stop(rig, "Still running.", background_tasks=[], transcript_path=str(t))
    assert sess.agent_waits_on_own_work(X)
    sess.files_turn_closed_wall = time.time() - 30
    with t.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "system", "subtype": "agents_killed",
                            "timestamp": _stamp(time.time())}) + "\n")
    rig.hook("UserPromptSubmit", prompt='Background agent "Ship it" was stopped by the user.',
             transcript_path=str(t))
    assert X not in sess.bg_agents
    rig.hook("UserPromptSubmit", prompt=waiting_block(X, "Interrupted."),
             transcript_path=str(t))
    return sess


def test_a_note_after_the_kill_chord_gives_no_own_work_pause(killed_by_the_chord_then_noted):
    assert not killed_by_the_chord_then_noted.agent_waits_on_own_work(X)


def test_a_note_after_the_kill_chord_does_not_put_it_back_in_the_job(
        killed_by_the_chord_then_noted):
    assert X not in killed_by_the_chord_then_noted.active_subagents


def _state_killed_then_noted():
    now = 5000.0
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, KIND, now)
    sess.add_subagent(X, {"type": KIND, "started_at": now})
    sess.end_killed_agents(now + 1)
    sess.bg_agent_still_running(X, now + 2)
    return sess


def test_a_state_note_after_a_kill_gives_no_own_work_pause():
    assert not _state_killed_then_noted().agent_waits_on_own_work(X)


def test_a_state_note_after_a_kill_does_not_reopen_the_job():
    assert not _state_killed_then_noted().job_background_open()


def test_a_state_note_after_a_kill_gives_no_shield():
    assert not _state_killed_then_noted().agent_shielded(X, 5000.0 + 3600)
