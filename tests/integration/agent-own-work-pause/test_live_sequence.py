"""A background agent that stops with background work of its OWN still
running (shells, not agents) has paused, not finished.

Reproduced live (Claude Code 2.1.334, 2026-12-06): the agent's
SubagentStop came with no child agent running, so aipager took it for a
finish. The parent's ``<task-notification>`` said, in its ``<note>``, that
the agent "stopped with background work of its own still running", which
put it back among the running agents but not in the job's table. The
parent's Stop then no longer listed it (Claude Code lists only running
runs), so aipager ended it as killed (``stop-tasks``) and closed the job.
The agent resumed by itself 16 minutes later; its last report then
started a turn of its own, outside any job.

Now that note puts an agent of the job back in the job, a Stop that does
not list it leaves it alone, and it counts until it resumes (a fresh row),
stops for good, is killed, or is past the background-shell age bound.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import pytest

from aipager import policy_snapshot as ps
from aipager import session_monitor as sm
from aipager.bot import animation
from aipager.session_monitor import SUBAGENT_SILENCE_SECONDS, SessionMonitor
from aipager.state import Status, TrackedSession
from tests import answer_status_bb as bb
from tests.two_prompts_rig import S

X = "a0000000000000001"
X_TYPE = "ship-developer"
Y = "a0000000000000002"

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

KILLED_LOG = "ended by a kill (stop-tasks)"


def tasks(*agents, shells=()) -> list[dict]:
    """A Stop payload's ``background_tasks`` (2.1.334)."""
    out = [{"id": a, "type": "subagent", "status": "running",
            "description": "Ship the fix"} for a in agents]
    out += [{"id": s, "type": "shell", "status": "running", "command": "sleep 600"}
            for s in shells]
    return out


def _stop(rig, answer="Started.", **fields):
    rig.hook("Stop", stop_hook_active=False, last_assistant_message=answer, **fields)


def _events(rig, name):
    return [ctx for event, ctx in rig.events if event == name]


def _launched(rig, agent=X):
    """A terminal-typed prompt launches *agent* in the background; the
    turn's Stop lists it: an interim, the job waits on it."""
    sess = rig.sess
    sess.status = Status.IDLE
    rig.hook("UserPromptSubmit", prompt="ship the settings fix")
    assert sess.status is Status.BUSY
    rig.launch(agent, agent_type=X_TYPE)
    _stop(rig, background_tasks=tasks(agent))
    assert sess.status is Status.IDLE
    assert sess.job_background_open()
    assert sess.job_interim_seen
    return sess


def _paused_on_its_own_shells(rig, agent=X):
    """The agent stops with shells of its own running (no child agent), then
    the parent's notification says so in its note."""
    sess = _launched(rig, agent)
    rig.hook("SubagentStop", agent_id=agent, agent_type=X_TYPE)
    rig.hook("UserPromptSubmit", prompt=WAITING_TEXT.format(tid=agent))
    return sess


def _scan(run_async, bot, monkeypatch, sink):
    async def _names():
        return [S]

    monkeypatch.setattr("aipager.dtach.inject.list_sessions", _names)

    async def _notify(_s, event, ctx):
        sink.append((event, ctx))

    run_async(bb.bounded(SessionMonitor(bot.registry, _notify)._scan()))


# ---- the regression ------------------------------------------------------------------------

def test_an_agent_waiting_on_its_own_shells_keeps_the_job_through_its_resume(
        rig, run_async, monkeypatch, caplog):
    sess = _launched(rig)
    # 4. The interim stop: no agent of its own runs, so it reads as a finish.
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    # 5. The parent's notification: the agent waits on work of its own.
    text = WAITING_TEXT.format(tid=X)
    assert "<tool-use-id>" not in text
    rig.hook("UserPromptSubmit", prompt=text)
    assert sess.status is Status.BUSY
    assert sess.job_continuation_active
    # 6. The continuation's Stop no longer lists it (it has no running run).
    # The turn-open mark is cleared first, so its presence after the Stop
    # proves the interim marked it again.
    ps.clear_turn_open(S)
    assert not ps.turn_is_open(S)
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        _stop(rig, "It is still running its tests.", background_tasks=[])
    assert X in sess.active_subagents
    assert X in sess.bg_agents
    assert (sess.bg_agents_recent.get(X) or {}).get("ended_by") != "killed"
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)
    assert sess.status is Status.IDLE
    assert sess.job_background_open()
    assert sess.job_interim_seen  # an interim, not the job's Finished
    assert ps.turn_is_open(S)
    assert sess.job_agent_count() == 1
    # 7. A pause longer than the silence window: still counted.
    old = time.monotonic() - SUBAGENT_SILENCE_SECONDS - 60
    sess.active_subagents[X]["last_seen"] = old
    sess.bg_agents[X]["last_seen"] = old
    sink: list = []
    _scan(run_async, rig.bot, monkeypatch, sink)
    assert X in sess.active_subagents and X in sess.bg_agents
    assert "job_agents_lost" not in [e for e, _c in sink]
    assert sess.job_background_open()
    # 8. It resumes by itself: a fresh row.
    rig.events.clear()
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    starts = _events(rig, "subagent_start")
    assert len(starts) == 1 and not starts[0].get("resumed")
    assert not sess.agent_waits_on_own_work(X)
    # 9. Its final stop: a finish, the grace window armed.
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    assert X not in sess.active_subagents
    assert sess.job_grace_until > 0.0
    # 10. Its "finished" report continues the job.
    rig.hook("UserPromptSubmit", prompt=FINISHED_TEXT.format(tid=X))
    assert sess.job_continuation_active
    # 11. That turn's Stop is the job's Finished.
    _stop(rig, "Shipped.", background_tasks=[])
    assert sess.status is Status.IDLE
    assert not sess.job_background_open()
    assert not sess.job_interim_seen
    assert not sess.job_continuation_active


# ---- rev-iter2-001: a note quoted inside a finished agent's own result ---------------------

@pytest.mark.parametrize("own_note", [True, False], ids=["own-note", "no-own-note"])
def test_a_finished_report_quoting_the_note_in_its_result_is_the_jobs_finished(
        rig, own_note):
    """The agent finished for good, and its result quotes Claude Code's
    still-running note (an agent working on aipager does). Only the
    notification's own note, before its <result>, counts: its report's Stop
    is the Finished. Without a note of its own (a notification that carries
    none) the quoted one used to be read as the pause."""
    sess = _launched(rig)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    assert X not in sess.active_subagents
    quoting = FINISHED_TEXT.format(tid=X).replace(
        "<result>Shipped.</result>",
        "<result>Shipped. The bug was this note: <note>This agent stopped with "
        "background work of its own still running.</note></result>")
    if not own_note:
        start = quoting.index("<note>A task-notification")
        quoting = quoting[:start] + quoting[quoting.index("</note>\n", start) + 8:]
        assert quoting.count("<note>") == 1
    rig.hook("UserPromptSubmit", prompt=quoting)
    assert X not in sess.active_subagents
    assert not sess.agent_waits_on_own_work(X)
    assert not sess.job_work_running()
    assert sess.job_continuation_active
    _stop(rig, "Shipped.", background_tasks=[])
    assert sess.status is Status.IDLE
    assert not sess.job_background_open()
    assert not sess.job_interim_seen
    assert not sess.job_continuation_active


# ---- G1/G2: the note puts an agent of the job back in the job ------------------------------

def test_a_note_puts_a_job_agent_back_in_the_job(rig):
    sess = _launched(rig)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    assert X not in sess.active_subagents
    rig.hook("UserPromptSubmit", prompt=WAITING_TEXT.format(tid=X))
    entry = sess.active_subagents[X]
    assert entry["type"] == X_TYPE
    assert entry["history_idx"] is None
    assert sess.agent_waits_on_own_work(X)
    assert sess.job_work_running()
    assert sess.job_agent_count() == 1
    # The continuation's Stop keeps the job waiting on it, drawn as a
    # count with no row, with no error.
    _stop(rig, "Still running.", background_tasks=[])
    assert sess.job_interim_seen
    shown = sess.shown_state()
    assert shown.state == "tasks" and shown.agents == 1


def test_a_note_for_an_agent_outside_the_job_does_not_reopen_it(rig):
    """An agent that outlived an earlier job (its table emptied since) is
    counted as running again, never as the job's."""
    sess = rig.sess
    sess.status = Status.IDLE
    rig.hook("UserPromptSubmit", prompt="ship the settings fix")
    rig.launch(X, agent_type=X_TYPE)
    _stop(rig, background_tasks=tasks(X))
    # The earlier job is over; the agent runs on outside it.
    sess.active_subagents.clear()
    sess.job_interim_seen = False
    sess.job_continuation_active = False
    sess.job_grace_until = 0.0
    assert not sess.job_background_open()
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    sess.bg_agent_still_running(X, time.monotonic())
    assert X in sess.bg_agents
    assert X not in sess.active_subagents
    assert not sess.job_background_open()


def test_a_note_for_an_agent_outside_the_job_does_not_reopen_it_in_state():
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, X_TYPE, 100.0)
    sess.bg_agent_stopped(X, 101.0)
    assert sess.bg_agent_still_running(X, 102.0)
    assert X not in sess.active_subagents
    assert not sess.job_background_open()


def test_a_note_for_a_running_agent_marks_no_pause():
    """A note read late (its queue line after the agent resumed) changes
    nothing for an agent that runs."""
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, X_TYPE, 100.0)
    assert sess.bg_agent_still_running(X, 102.0)
    assert not sess.agent_waits_on_own_work(X)


# ---- G3: a waiting parent keeps its own bound ------------------------------------------------

def test_a_waiting_parent_keeps_its_own_resume_bound():
    from aipager.state import WAITING_PARENT_RESUME_SECONDS
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    now = 5000.0
    sess.bg_agent_started(X, "pipeline-runner", now)
    sess.add_subagent(X, {"type": "pipeline-runner", "started_at": now})
    sess.bg_agent_started(Y, "ship-reviewer", now)
    sess.agent_launched_child(X, Y, now)
    assert sess.bg_agent_pause(X, now) == [Y]
    # Its note says work of its own runs (its child): still the waiting
    # bound, not the shells' one.
    assert sess.bg_agent_still_running(X, now + 1)
    assert not sess.agent_waits_on_own_work(X)
    sess.bg_agent_stopped(Y, now + 2)
    assert sess.sweep_unresumed_parents(now + 2) == []
    assert sess.sweep_unresumed_parents(now + 3 + WAITING_PARENT_RESUME_SECONDS) == [X]
    assert X not in sess.bg_agents and X not in sess.active_subagents


# ---- G4: a Stop that leaves it out does not end it -------------------------------------------

def test_an_agent_waiting_on_its_own_work_is_not_ended_by_an_unlisted_stop(rig, caplog):
    sess = _paused_on_its_own_shells(rig)
    rig.events.clear()
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        _stop(rig, "Still running.", background_tasks=tasks(shells=("b0000shel",)))
    assert X in sess.bg_agents and X in sess.active_subagents
    assert "subagent_stop" not in [e for e, _c in rig.events]
    assert sess.job_interim_seen
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


def test_an_unlisted_agent_with_no_note_is_still_ended(rig):
    sess = _launched(rig)
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    _stop(rig, "Done.", background_tasks=[])
    assert X not in sess.bg_agents and X not in sess.active_subagents
    assert sess.bg_agents_recent[X]["ended_by"] == "killed"


def test_a_resumed_agent_no_longer_listed_is_ended(rig):
    """The pause ends at its resume: from then on a Stop that no longer
    lists it ends it, as any agent."""
    sess = _paused_on_its_own_shells(rig)
    _stop(rig, "Still running.", background_tasks=[])
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    _stop(rig, "Listed.", background_tasks=tasks(X))
    rig.hook("UserPromptSubmit", prompt="a person typed this too")
    _stop(rig, "Done.", background_tasks=[])
    assert X not in sess.bg_agents and X not in sess.active_subagents


# ---- G5/G6: shield and bound -----------------------------------------------------------------

def _own_work_state(now):
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, X_TYPE, now)
    sess.add_subagent(X, {"type": X_TYPE, "started_at": now})
    sess.bg_agent_stopped(X, now + 1, in_job=True)
    sess.active_subagents.pop(X)
    assert sess.bg_agent_still_running(X, now + 2)
    assert sess.agent_waits_on_own_work(X)
    return sess


def test_silence_sweeps_leave_an_agent_waiting_on_its_own_work(
        rig, run_async, monkeypatch):
    now = 5000.0
    sess = _own_work_state(now)
    later = now + SUBAGENT_SILENCE_SECONDS + 600
    assert sess.agent_shielded(X, later)
    assert sess.sweep_bg_agents(later, SUBAGENT_SILENCE_SECONDS) == []
    assert X in sess.bg_agents
    # The monitor's two silence sweeps, on a live session.
    live = _paused_on_its_own_shells(rig)
    old = time.monotonic() - SUBAGENT_SILENCE_SECONDS - 60
    live.active_subagents[X]["last_seen"] = old
    live.bg_agents[X]["last_seen"] = old
    sink: list = []
    _scan(run_async, rig.bot, monkeypatch, sink)
    assert X in live.active_subagents and X in live.bg_agents
    assert live.job_background_open()


def test_an_agent_waiting_on_its_own_work_past_the_bound_is_dropped_and_the_job_closes(
        rig, run_async, monkeypatch, caplog):
    sess = _paused_on_its_own_shells(rig)
    _stop(rig, "Still running.", background_tasks=[])
    assert sess.status is Status.IDLE and sess.job_background_open()
    sess.bg_agents[X]["own_work"] = time.monotonic() - sm.BG_SHELL_MAX_TRACK_SECONDS - 5
    sink: list = []
    with caplog.at_level(logging.INFO, logger="aipager.session_monitor"):
        _scan(run_async, rig.bot, monkeypatch, sink)
    assert X not in sess.bg_agents and X not in sess.active_subagents
    assert ("job_agents_lost", {}) in sink
    assert not sess.job_interim_seen
    assert not sess.job_background_open()
    assert any("waiting on its own background work did not resume" in r.getMessage()
               for r in caplog.records)


def test_the_bound_is_counted_from_the_pause():
    now = 5000.0
    sess = _own_work_state(now)
    window = 7200.0
    assert sess.sweep_own_work_agents(now + 2 + window, window) == []
    assert X in sess.bg_agents
    sess.agents_lines.append({"ids": [X], "ends": {}})
    assert sess.sweep_own_work_agents(now + 3 + window, window) == [X]
    assert X not in sess.bg_agents and X not in sess.active_subagents
    assert sess.agents_lines == []


# ---- G7: the resume ----------------------------------------------------------------------------

def test_a_resume_after_own_work_draws_a_new_row_and_clears_the_pause(rig):
    sess = _paused_on_its_own_shells(rig)
    placeholder = sess.active_subagents[X]
    rig.events.clear()
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    starts = _events(rig, "subagent_start")
    assert len(starts) == 1 and "resumed" not in starts[0]
    assert sess.active_subagents[X] is not placeholder
    assert not sess.agent_waits_on_own_work(X)
    assert not sess.agent_shielded(X, time.monotonic())


def test_a_tool_event_of_its_own_ends_the_pause(rig):
    """Its resume start was lost: its own tool call says it works again."""
    sess = _paused_on_its_own_shells(rig)
    rig.hook("PreToolUse", agent_id=X, agent_type=X_TYPE, tool_name="Read",
             tool_input={"file_path": "/home/alice/a.py"}, tool_use_id="toolu_r1")
    assert not sess.agent_waits_on_own_work(X)
    assert X in sess.active_subagents


# ---- G8: a stop or a kill ends it --------------------------------------------------------------

def test_the_kill_chord_ends_an_agent_waiting_on_its_own_work():
    now = 5000.0
    sess = _own_work_state(now)
    ended = sess.end_killed_agents(now + 5)
    assert [a for a, _i in ended] == [X]
    assert X not in sess.bg_agents and X not in sess.active_subagents
    assert not sess.agent_waits_on_own_work(X)
    assert "own_work" not in sess.bg_agents_recent[X]


def test_a_stop_ends_the_pause():
    now = 5000.0
    sess = _own_work_state(now)
    assert sess.bg_agent_stopped(X, now + 5)
    assert "own_work" not in sess.bg_agents_recent[X]
    assert not sess.agent_waits_on_own_work(X)


# ---- G9: the note read mid-turn ----------------------------------------------------------------

def test_a_mid_turn_note_puts_the_agent_back_in_the_job(tmp_path):
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.BUSY)
    sess.stream_transcript_path = str(tmp_path / "t.jsonl")
    sess.bg_agent_started(X, X_TYPE, 100.0)
    sess.add_subagent(X, {"type": X_TYPE, "started_at": 100.0})
    sess.bg_agent_stopped(X, 101.0, in_job=True)
    sess.active_subagents.pop(X)
    assert not sess.job_work_running()
    with open(sess.stream_transcript_path, "w", encoding="utf-8") as fh:
        for op, reason in (("enqueue", None), ("remove", "absorbed_mid_turn")):
            entry = {"type": "queue-operation", "operation": op,
                     "content": WAITING_TEXT.format(tid=X),
                     "timestamp": datetime.now(timezone.utc).isoformat()}
            if reason:
                entry["reason"] = reason
            fh.write(json.dumps(entry) + "\n")
    animation._scan_queue_operations(sess)
    assert X in sess.active_subagents
    assert sess.job_work_running()
    assert sess.agent_waits_on_own_work(X)


# ---- only the latest stop counts (stale or repeated notes) ----------------------------------
#
# A note can be read again after it no longer holds: its remove queue line
# is written only when the running turn takes the notification in, a
# dequeued copy arrives as a prompt, and one prompt can carry the pause and
# the final report together. The agent may have resumed and finished by
# then: the old note must not put it back in the job.

#: How long ago the agent was launched, and how long before its resume it
#: paused (its shells ran in between).
LAUNCHED_AGO = 600.0
PAUSED_AGO = 300.0


def _stamp(seconds_ago: float) -> str:
    return datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc).isoformat()


def _queue_line(path: str, operation: str, content: str, seconds_ago: float) -> None:
    entry = {"type": "queue-operation", "operation": operation,
             "content": content, "timestamp": _stamp(seconds_ago)}
    if operation == "remove":
        entry["reason"] = "absorbed_mid_turn"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _launched_a_while_ago(rig):
    sess = _launched(rig)
    sess.bg_agents[X]["last_start"] = time.monotonic() - LAUNCHED_AGO
    return sess


def _paused_while_a_turn_runs(rig, tmp_path):
    """A person's turn runs; the agent pauses for its own shells, and the
    notification is queued into that turn (its enqueue line is read)."""
    sess = _launched_a_while_ago(rig)
    rig.hook("UserPromptSubmit", prompt="and check the docs meanwhile")
    assert sess.status is Status.BUSY
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("")
    sess.stream_transcript_path = str(transcript)
    sess.queue_scan_offset = 0
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    _queue_line(str(transcript), "enqueue", WAITING_TEXT.format(tid=X), PAUSED_AGO)
    animation._scan_queue_operations(sess)
    assert sess.agent_waits_on_own_work(X)
    assert X in sess.active_subagents
    return sess, str(transcript)


def _resumed_and_finished(rig, sess):
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    assert not sess.agent_waits_on_own_work(X)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    assert X not in sess.active_subagents and X not in sess.bg_agents


# ---- rev-iter1-001: a late copy of the note --------------------------------------------------

def test_a_late_remove_line_after_the_final_stop_puts_nothing_back(rig, tmp_path):
    sess, transcript = _paused_while_a_turn_runs(rig, tmp_path)
    _resumed_and_finished(rig, sess)
    # The running turn takes the pause notification in only now.
    _queue_line(transcript, "remove", WAITING_TEXT.format(tid=X), 0.0)
    animation._scan_queue_operations(sess)
    assert X not in sess.active_subagents
    assert X not in sess.bg_agents
    assert not sess.agent_waits_on_own_work(X)
    assert not sess.job_work_running()
    # Then the finished report, taken in by the same turn: that turn's Stop
    # is the job's Finished.
    _queue_line(transcript, "enqueue", FINISHED_TEXT.format(tid=X), 0.0)
    _queue_line(transcript, "remove", FINISHED_TEXT.format(tid=X), 0.0)
    animation._scan_queue_operations(sess)
    assert X not in sess.active_subagents
    _stop(rig, "Docs checked, and the fix shipped.", background_tasks=[])
    assert sess.status is Status.IDLE
    assert not sess.job_background_open()
    assert not sess.job_interim_seen
    assert not sess.job_continuation_active


def test_a_late_prompt_copy_after_the_final_stop_puts_nothing_back(rig, tmp_path):
    """Its copy as a prompt (dequeued as the next turn) is dated by its
    enqueue line too."""
    sess, _transcript = _paused_while_a_turn_runs(rig, tmp_path)
    _resumed_and_finished(rig, sess)
    _stop(rig, "Docs checked.", background_tasks=[])
    rig.hook("UserPromptSubmit", prompt=WAITING_TEXT.format(tid=X))
    assert X not in sess.active_subagents
    assert X not in sess.bg_agents
    assert not sess.agent_waits_on_own_work(X)
    _stop(rig, "Noted.", background_tasks=[])
    assert sess.status is Status.IDLE
    assert not sess.job_background_open()
    assert not sess.job_interim_seen


def test_the_remove_line_while_it_still_waits_keeps_it_waiting(rig, tmp_path):
    """The same remove line before any resume: the agent still waits, and
    the job still waits on it."""
    sess, transcript = _paused_while_a_turn_runs(rig, tmp_path)
    _queue_line(transcript, "remove", WAITING_TEXT.format(tid=X), 0.0)
    animation._scan_queue_operations(sess)
    assert sess.agent_waits_on_own_work(X)
    assert X in sess.active_subagents
    _stop(rig, "Docs checked.", background_tasks=[])
    assert sess.job_background_open() and sess.job_interim_seen


def test_a_note_queued_after_a_resume_counts(rig, tmp_path):
    """A second pause after a resume: its own enqueue line is newer than
    the resume, so it puts the agent back."""
    sess, transcript = _paused_while_a_turn_runs(rig, tmp_path)
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    sess.bg_agents[X]["last_start"] = time.monotonic() - 120.0
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    second = WAITING_TEXT.format(tid=X).replace("Waiting on the test run.",
                                                "Waiting on the lint run.")
    _queue_line(transcript, "enqueue", second, 60.0)
    animation._scan_queue_operations(sess)
    assert sess.agent_waits_on_own_work(X)
    assert X in sess.active_subagents


def test_a_batched_prompt_with_the_pause_then_the_finish_puts_nothing_back(rig):
    """Both stops came before Claude took either notification: one prompt
    carries the pause and then the final report."""
    sess = _launched(rig)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    rig.hook("UserPromptSubmit",
             prompt=WAITING_TEXT.format(tid=X) + "\n" + FINISHED_TEXT.format(tid=X))
    assert X not in sess.active_subagents
    assert not sess.agent_waits_on_own_work(X)
    assert sess.job_continuation_active
    _stop(rig, "Shipped.", background_tasks=[])
    assert not sess.job_background_open()
    assert not sess.job_interim_seen


def test_a_batched_prompt_ending_on_the_pause_puts_it_back(rig):
    """The other order: its last notification there is the pause."""
    sess = _launched(rig)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    rig.hook("SubagentStart", agent_id=X, agent_type=X_TYPE)
    rig.hook("SubagentStop", agent_id=X, agent_type=X_TYPE)
    rig.hook("UserPromptSubmit",
             prompt=FINISHED_TEXT.format(tid=X) + "\n" + WAITING_TEXT.format(tid=X))
    assert X in sess.active_subagents
    assert sess.agent_waits_on_own_work(X)


def test_a_note_dated_before_the_latest_start_changes_nothing_in_state():
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    note = WAITING_TEXT.format(tid=X)
    sess.bg_agent_started(X, X_TYPE, 100.0)
    sess.add_subagent(X, {"type": X_TYPE, "started_at": 100.0})
    sess.bg_agent_stopped(X, 200.0, in_job=True)
    sess.active_subagents.pop(X)
    sess.bg_agent_started(X, X_TYPE, 500.0)
    sess.bg_agent_stopped(X, 600.0, in_job=True)
    assert not sess.bg_agent_still_running(X, 700.0, note=note, noted_at=201.0)
    assert X not in sess.bg_agents and X not in sess.active_subagents
    # Within the slack of its start, or after it: it counts.
    assert sess.bg_agent_still_running(X, 700.0, note=note, noted_at=499.0)
    assert sess.agent_waits_on_own_work(X)


# ---- rev-iter1-002: a late end of its last tool call -----------------------------------------

@pytest.mark.parametrize("event", ["PostToolUse", "PostToolUseFailure", "Notification"])
def test_a_late_end_of_its_last_tool_keeps_the_pause(rig, caplog, event):
    sess = _paused_on_its_own_shells(rig)
    fields = {"tool_name": "Bash", "tool_input": {"command": "pytest -q"},
              "tool_use_id": "toolu_late1"}
    if event == "PostToolUse":
        fields["tool_response"] = {"stdout": "", "stderr": ""}
    elif event == "PostToolUseFailure":
        fields["error"] = "interrupted"
    else:
        fields = {"message": "Claude is waiting for your input"}
    rig.hook(event, agent_id=X, agent_type=X_TYPE, **fields)
    assert sess.agent_waits_on_own_work(X)
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        _stop(rig, "Still running.", background_tasks=[])
    assert X in sess.bg_agents and X in sess.active_subagents
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


def test_only_new_work_ends_the_pause_in_state():
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, X_TYPE, 100.0)
    sess.bg_agent_stopped(X, 101.0)
    assert sess.bg_agent_still_running(X, 102.0)
    assert not sess.agent_resumed(X, new_work=False)
    assert sess.agent_waits_on_own_work(X)
    assert sess.agent_resumed(X, new_work=True)
    assert not sess.agent_waits_on_own_work(X)


# ---- rev-iter1-003: a killed agent ---------------------------------------------------------

def test_a_note_for_a_killed_agent_gives_no_pause():
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    now = 5000.0
    sess.bg_agent_started(X, X_TYPE, now)
    sess.add_subagent(X, {"type": X_TYPE, "started_at": now})
    assert [a for a, _i in sess.end_killed_agents(now + 1)] == [X]
    assert sess.bg_agent_still_running(X, now + 2, note=WAITING_TEXT.format(tid=X))
    assert X in sess.bg_agents  # counted as running again, as before
    assert not sess.agent_waits_on_own_work(X)
    assert X not in sess.active_subagents
    later = now + 2 + SUBAGENT_SILENCE_SECONDS + 60
    assert not sess.agent_shielded(X, later)
    assert sess.sweep_bg_agents(later, SUBAGENT_SILENCE_SECONDS) == [X]


def test_a_killed_agents_note_does_not_spare_it_from_an_unlisted_stop(rig):
    sess = _launched(rig)
    sess.end_killed_agents(time.monotonic())
    rig.hook("UserPromptSubmit", prompt=WAITING_TEXT.format(tid=X))
    assert not sess.agent_waits_on_own_work(X)
    _stop(rig, "Done.", background_tasks=tasks(X))
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    _stop(rig, "Done.", background_tasks=[])
    assert X not in sess.bg_agents


# ---- rev-iter1-004: the kill chord at the daemon -----------------------------------------------

def _waiting_on_a_count_only_entry(rig):
    sess = _paused_on_its_own_shells(rig)
    _stop(rig, "Still running.", background_tasks=[])
    assert sess.status is Status.IDLE and sess.job_background_open()
    assert sess.active_subagents[X]["history_idx"] is None
    return sess


def _ended_by_the_kill(sess):
    assert X not in sess.active_subagents and X not in sess.bg_agents
    assert sess.bg_agents_recent[X]["ended_by"] == "killed"
    assert "own_work" not in sess.bg_agents_recent[X]
    assert not sess.agent_waits_on_own_work(X)
    assert not sess.job_work_running()


def test_aipagers_stop_ends_an_agent_put_back_by_its_note(rig):
    sess = _waiting_on_a_count_only_entry(rig)
    outcome = rig.run_async(rig.bot._stop_session_core(sess))
    assert outcome.ok
    _ended_by_the_kill(sess)
    assert not sess.job_background_open()


def test_a_terminal_kill_wake_ends_an_agent_put_back_by_its_note(rig, tmp_path):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("")
    sess = _waiting_on_a_count_only_entry(rig)
    sess.files_turn_closed_wall = time.time() - 30
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "system", "subtype": "agents_killed",
                             "timestamp": _stamp(0.0)}) + "\n")
    rig.hook("UserPromptSubmit", prompt='Background agent "Ship the fix" was stopped by the user.',
             transcript_path=str(transcript))
    _ended_by_the_kill(sess)
