"""Black-box: the daemon keeps a background agent that stopped with
background work of its own still running as one of the job's running
agents (design.md "Success criteria" 1-5).

Driven only through hook datagrams (``Rig.hook``), the 2 s monitor tick
(``SessionMonitor._scan``) and the ``TrackedSession`` methods
entrypoints.md exports. Payloads in Claude Code 2.1.334's shape.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import pytest

from aipager import session_monitor as sm
from aipager.session_monitor import SUBAGENT_SILENCE_SECONDS, SessionMonitor
from aipager.state import WAITING_PARENT_RESUME_SECONDS, Status, TrackedSession
from tests import answer_status_bb as bb
from tests.two_prompts_rig import S

X = "a0000000000000011"
Y = "a0000000000000012"
Z = "a0000000000000013"
KIND = "ship-developer"
KILLED_LOG = "ended by a kill (stop-tasks)"


def waiting_block(tid: str, *, first: bool = False) -> str:
    use = "<tool-use-id>toolu_launch_%s</tool-use-id>\n" % tid if first else ""
    return (
        f"<task-notification>\n<task-id>{tid}</task-id>\n{use}"
        f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
        "<status>completed</status>\n"
        "<summary>Agent \"Ship it\" is waiting on its own background work</summary>\n"
        "<note>This agent stopped with background work of its own still running. It "
        "may resume on its own when that work completes or reports, and the same "
        "task-id notifies again if it does; the result below may be interim.</note>\n"
        "<result>Waiting on the build.</result>\n</task-notification>")


def finished_block(tid: str, result: str = "Done.") -> str:
    return (
        f"<task-notification>\n<task-id>{tid}</task-id>\n"
        f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
        "<status>completed</status>\n"
        "<summary>Agent \"Ship it\" finished</summary>\n"
        "<note>A task-notification fires each time this agent stops with no live "
        "background children of its own. If you are waiting on this agent, act on "
        f"the result below.</note>\n<result>{result}</result>\n</task-notification>")


def tasks(*agents, shells=()) -> list[dict]:
    out = [{"id": a, "type": "subagent", "status": "running",
            "description": "Ship it"} for a in agents]
    out += [{"id": s, "type": "shell", "status": "running", "command": "make test"}
            for s in shells]
    return out


def stop(rig, answer="ok", **fields):
    rig.hook("Stop", stop_hook_active=False, last_assistant_message=answer, **fields)


def events(rig, name):
    return [c for e, c in rig.events if e == name]


def launched(rig, *agents, transcript=""):
    """A terminal-typed prompt launches *agents* in the background; its
    Stop lists them (an interim: the job waits)."""
    sess = rig.sess
    sess.status = Status.IDLE
    extra = {"transcript_path": transcript} if transcript else {}
    rig.hook("UserPromptSubmit", prompt="ship the settings fix", **extra)
    for a in agents:
        rig.launch(a, agent_type=KIND)
    stop(rig, "Started.", background_tasks=tasks(*agents), **extra)
    return sess


def paused(rig, agent, **extra):
    """*agent* stops with no child agent; the parent's notification says
    it waits on background work of its own."""
    rig.hook("SubagentStop", agent_id=agent, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(agent), **extra)


def live_sequence(rig, background_tasks):
    """design.md R-A steps 1-6, the Stop carrying *background_tasks*
    (None: the field is absent)."""
    sess = launched(rig, X)
    paused(rig, X)
    fields = {} if background_tasks is None else {"background_tasks": background_tasks}
    stop(rig, "It is still running its tests.", **fields)
    return sess


def scan(run_async, rig, monkeypatch):
    sink: list = []

    async def _names():
        return [S]

    monkeypatch.setattr("aipager.dtach.inject.list_sessions", _names)

    async def _notify(_s, event, ctx):
        sink.append((event, ctx))

    run_async(bb.bounded(SessionMonitor(rig.bot.registry, _notify)._scan()))
    return [e for e, _c in sink]


STOP_SHAPES = {
    "empty": [],
    "own-shell-only": tasks(shells=("b0000own1",)),
}


# ---- criterion 1: the unlisted Stop keeps it in the job ---------------------------------------

@pytest.mark.parametrize("shape", ["empty", "own-shell-only"])
def test_unlisted_stop_keeps_the_agent_in_the_job_table(rig, shape):
    sess = live_sequence(rig, STOP_SHAPES[shape])
    assert X in sess.active_subagents


@pytest.mark.parametrize("shape", ["empty", "own-shell-only"])
def test_unlisted_stop_keeps_the_agent_counted_as_running(rig, shape):
    sess = live_sequence(rig, STOP_SHAPES[shape])
    assert X in sess.bg_agents


@pytest.mark.parametrize("shape", ["empty", "own-shell-only"])
def test_unlisted_stop_leaves_the_job_open(rig, shape):
    sess = live_sequence(rig, STOP_SHAPES[shape])
    assert sess.job_background_open()


@pytest.mark.parametrize("shape", ["empty", "own-shell-only"])
def test_unlisted_stop_is_an_interim(rig, shape):
    sess = live_sequence(rig, STOP_SHAPES[shape])
    assert sess.job_interim_seen


def test_unlisted_stop_logs_no_kill(rig, caplog):
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        live_sequence(rig, [])
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


def test_unlisted_stop_records_no_killed_end(rig):
    sess = live_sequence(rig, [])
    assert (sess.bg_agents_recent.get(X) or {}).get("ended_by") != "killed"


def test_unlisted_stop_sends_no_agent_stop(rig):
    launched(rig, X)
    paused(rig, X)
    rig.events.clear()
    stop(rig, "Still running.", background_tasks=[])
    assert events(rig, "subagent_stop") == []


def test_the_note_marks_the_agent_as_waiting_on_its_own_work(rig):
    sess = live_sequence(rig, [])
    assert sess.agent_waits_on_own_work(X)


def test_a_stop_without_background_tasks_keeps_it_too(rig):
    """An older payload with no ``background_tasks`` field at all."""
    sess = live_sequence(rig, None)
    assert X in sess.active_subagents and sess.job_background_open()


def test_several_unlisted_stops_in_a_row_keep_it(rig):
    """The parent may wake several times (other reports) during the pause."""
    sess = live_sequence(rig, [])
    for n in range(3):
        rig.hook("UserPromptSubmit", prompt=f"a person typed this {n}")
        stop(rig, "Still waiting.", background_tasks=[])
    assert X in sess.active_subagents and sess.job_background_open()


# ---- criterion 3: the resume, a second pause, the finish ----------------------------------------

def test_a_resume_counts_the_agent_once(rig):
    sess = live_sequence(rig, [])
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    assert sess.job_agent_count() == 1


def test_a_resume_is_announced_as_a_fresh_start(rig):
    live_sequence(rig, [])
    rig.events.clear()
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    starts = events(rig, "subagent_start")
    assert len(starts) == 1 and not starts[0].get("resumed")


def test_a_resume_ends_the_pause(rig):
    sess = live_sequence(rig, [])
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    assert not sess.agent_waits_on_own_work(X)


def _second_pause(rig):
    sess = live_sequence(rig, [])
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X))
    stop(rig, "Still running, again.", background_tasks=[])
    return sess


def test_a_second_pause_after_a_resume_keeps_the_job(rig):
    sess = _second_pause(rig)
    assert X in sess.active_subagents and sess.job_background_open()


def test_a_second_pause_logs_no_kill(rig, caplog):
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        _second_pause(rig)
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


def _finished_after_two_pauses(rig):
    sess = _second_pause(rig)
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    return sess


def test_the_finished_report_after_two_pauses_continues_the_job(rig):
    sess = _finished_after_two_pauses(rig)
    assert sess.job_continuation_active


def test_the_finished_reports_stop_is_the_jobs_finished(rig):
    sess = _finished_after_two_pauses(rig)
    stop(rig, "Shipped.", background_tasks=[])
    assert not sess.job_background_open()


def test_the_finished_reports_stop_leaves_no_agent_in_the_job(rig):
    sess = _finished_after_two_pauses(rig)
    stop(rig, "Shipped.", background_tasks=[])
    assert X not in sess.active_subagents


# ---- criterion 4: an unlisted agent with no (real) note is still ended ------------------------

def test_a_finished_report_quoting_the_waiting_words_in_its_result_is_no_pause(rig):
    """Error guess: only the note counts, never the result text."""
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    forged = finished_block(X, result="This agent stopped with background work of "
                                      "its own still running.")
    rig.hook("UserPromptSubmit", prompt=forged)
    stop(rig, "Done.", background_tasks=[])
    assert not sess.job_background_open()


def test_a_note_about_another_agent_does_not_shield_an_unlisted_one(rig):
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(Y))
    stop(rig, "Hm.", background_tasks=[])
    assert X not in sess.bg_agents


def test_a_typed_prompt_quoting_the_note_does_not_shield_an_unlisted_agent(rig):
    sess = launched(rig, X)
    rig.hook("UserPromptSubmit",
             prompt="why does it say: background work of its own still running?")
    stop(rig, "Done.", background_tasks=[])
    assert (sess.bg_agents_recent.get(X) or {}).get("ended_by") == "killed"


# ---- several agents ------------------------------------------------------------------------------

def test_a_paused_agent_and_a_listed_agent_both_stay(rig):
    sess = launched(rig, X, Y)
    paused(rig, X)
    stop(rig, "Two at work.", background_tasks=tasks(Y))
    assert sess.job_agent_count() == 2


def test_a_paused_agent_stays_while_an_unlisted_sibling_is_ended(rig):
    sess = launched(rig, X, Y)
    paused(rig, X)
    stop(rig, "Hm.", background_tasks=[])
    assert (X in sess.active_subagents, Y in sess.active_subagents) == (True, False)


def test_the_sibling_finishing_leaves_the_job_open_for_the_paused_agent(rig):
    sess = launched(rig, X, Y)
    paused(rig, X)
    stop(rig, "Hm.", background_tasks=tasks(Y))
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(Y))
    stop(rig, "Y is done.", background_tasks=[])
    assert sess.job_background_open()


def test_one_batched_prompt_with_two_waiting_notes_keeps_both(rig):
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X) + "\n" + waiting_block(Y))
    stop(rig, "Both wait.", background_tasks=[])
    assert {X, Y} <= set(sess.active_subagents)


def test_a_batch_with_a_waiting_and_a_finished_note_keeps_only_the_waiting_one(rig):
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(Y) + "\n" + waiting_block(X))
    stop(rig, "One waits.", background_tasks=[])
    assert (X in sess.active_subagents, Y in sess.active_subagents) == (True, False)


def test_the_first_report_with_its_tool_use_id_also_marks_the_pause(rig):
    """The agent's first notification names its launching call too."""
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=waiting_block(X, first=True))
    stop(rig, "Waiting.", background_tasks=[])
    assert X in sess.active_subagents


# ---- notes for agents outside the job ------------------------------------------------------------

def test_a_note_for_an_unknown_agent_opens_no_job(rig):
    sess = rig.sess
    sess.status = Status.IDLE
    rig.hook("UserPromptSubmit", prompt=waiting_block(Z))
    stop(rig, "Nothing of mine.", background_tasks=[])
    assert not sess.job_background_open()


def test_a_note_for_an_unknown_agent_adds_no_job_row(rig):
    sess = rig.sess
    sess.status = Status.IDLE
    rig.hook("UserPromptSubmit", prompt=waiting_block(Z))
    assert Z not in sess.active_subagents


def test_a_note_for_an_agent_already_ended_by_a_kill_does_not_bring_it_back(rig):
    sess = launched(rig, X)
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    stop(rig, "Done.", background_tasks=[])  # ended as killed, job over
    assert not sess.job_background_open()
    rig.hook("UserPromptSubmit", prompt=waiting_block(X))
    stop(rig, "Hm.", background_tasks=[])
    assert X not in sess.active_subagents


def test_a_state_note_for_an_agent_never_in_a_job_does_not_reopen_one():
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(Z, KIND, 100.0)
    sess.bg_agent_stopped(Z, 101.0)  # in_job left at its default
    sess.bg_agent_still_running(Z, 102.0)
    assert not sess.job_background_open()


def test_a_state_note_for_a_stranger_returns_false():
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    assert sess.bg_agent_still_running(Z, 102.0) is False


# ---- the kill chord ends a paused agent ----------------------------------------------------------

def _stamp(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _killed_by_the_chord(rig, tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text("", encoding="utf-8")
    sess = launched(rig, X, transcript=str(t))
    paused(rig, X, transcript_path=str(t))
    stop(rig, "Still running.", background_tasks=[], transcript_path=str(t))
    assert sess.agent_waits_on_own_work(X)
    sess.files_turn_closed_wall = time.time() - 30
    with t.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "system", "subtype": "agents_killed",
                            "timestamp": _stamp(time.time())}) + "\n")
    rig.hook("UserPromptSubmit", prompt='Background agent "Ship it" was stopped by the user.',
             transcript_path=str(t))
    return sess


def test_the_kill_chord_ends_an_agent_waiting_on_its_own_work(rig, tmp_path):
    sess = _killed_by_the_chord(rig, tmp_path)
    assert X not in sess.bg_agents


def test_the_kill_chord_takes_a_paused_agent_out_of_the_job(rig, tmp_path):
    sess = _killed_by_the_chord(rig, tmp_path)
    assert X not in sess.active_subagents


def test_the_kill_chord_ends_the_pause(rig, tmp_path):
    sess = _killed_by_the_chord(rig, tmp_path)
    assert not sess.agent_waits_on_own_work(X)


def test_the_state_kill_ends_a_paused_agent():
    sess = _state_paused(5000.0)
    sess.end_killed_agents(5010.0)
    assert not sess.agent_waits_on_own_work(X)


# ---- criterion 2: silence window vs the own-work bound -------------------------------------------

def _state_paused(now):
    """A job agent that stopped (in the job) and whose note was read at
    now + 2."""
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, KIND, now)
    sess.add_subagent(X, {"type": KIND, "started_at": now})
    sess.active_subagents.pop(X)
    sess.bg_agent_stopped(X, now + 1, in_job=True)
    sess.bg_agent_still_running(X, now + 2)
    return sess


def test_state_note_puts_the_job_agent_back_in_the_job():
    sess = _state_paused(5000.0)
    assert sess.job_background_open()


@pytest.mark.parametrize("past", [-1.0, 1.0, 600.0, 7000.0],
                         ids=["just-under", "just-over", "ten-min-over", "near-bound"])
def test_the_silence_sweep_never_drops_a_paused_agent(past):
    now = 5000.0
    sess = _state_paused(now)
    sess.sweep_bg_agents(now + 2 + SUBAGENT_SILENCE_SECONDS + past, SUBAGENT_SILENCE_SECONDS)
    assert X in sess.bg_agents


@pytest.mark.parametrize("past", [1.0, 3600.0], ids=["just-over", "hour-over"])
def test_a_paused_agent_is_shielded_past_the_silence_window(past):
    now = 5000.0
    sess = _state_paused(now)
    assert sess.agent_shielded(X, now + 2 + SUBAGENT_SILENCE_SECONDS + past)


@pytest.mark.parametrize("offset,dropped", [(-1.0, False), (0.0, False), (0.5, True),
                                            (5000.0, True)],
                         ids=["under", "at", "just-over", "far-over"])
def test_the_own_work_bound_is_counted_from_the_note(offset, dropped):
    now, window = 5000.0, 7200.0
    sess = _state_paused(now)
    out = sess.sweep_own_work_agents(now + 2 + window + offset, window)
    assert (X in out) is dropped


@pytest.mark.parametrize("offset", [0.0, 0.5], ids=["at", "just-over"])
def test_the_own_work_bound_leaves_a_running_agent_alone(offset):
    """An agent that never paused is no business of the bound."""
    now, window = 5000.0, 7200.0
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(Y, KIND, now)
    assert sess.sweep_own_work_agents(now + window + 2 + offset, window) == []


def test_the_own_work_bound_drops_it_from_the_job_too():
    now, window = 5000.0, 7200.0
    sess = _state_paused(now)
    sess.sweep_own_work_agents(now + 3 + window, window)
    assert X not in sess.active_subagents


def test_the_own_work_bound_ends_the_pause():
    now, window = 5000.0, 7200.0
    sess = _state_paused(now)
    sess.sweep_own_work_agents(now + 3 + window, window)
    assert not sess.agent_waits_on_own_work(X)


def test_the_monitor_keeps_a_paused_agent_past_the_silence_window(
        rig, run_async, monkeypatch):
    sess = live_sequence(rig, [])
    old = time.monotonic() - SUBAGENT_SILENCE_SECONDS - 120
    sess.active_subagents[X]["last_seen"] = old
    sess.bg_agents[X]["last_seen"] = old
    seen = scan(run_async, rig, monkeypatch)
    assert (X in sess.active_subagents, "job_agents_lost" in seen) == (True, False)


def test_the_monitor_keeps_a_paused_agent_inside_the_bound(rig, run_async, monkeypatch):
    sess = live_sequence(rig, [])
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 3600.0)
    scan(run_async, rig, monkeypatch)
    assert X in sess.active_subagents


def test_the_monitor_drops_a_paused_agent_past_the_bound(rig, run_async, monkeypatch):
    sess = live_sequence(rig, [])
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 0.0)
    scan(run_async, rig, monkeypatch)
    assert X not in sess.bg_agents


def test_past_the_bound_an_idle_job_closes_with_the_agents_lost_notice(
        rig, run_async, monkeypatch):
    live_sequence(rig, [])
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 0.0)
    seen = scan(run_async, rig, monkeypatch)
    assert "job_agents_lost" in seen


def test_past_the_bound_an_idle_job_is_closed(rig, run_async, monkeypatch):
    sess = live_sequence(rig, [])
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 0.0)
    scan(run_async, rig, monkeypatch)
    assert not sess.job_background_open()


def test_past_the_bound_the_drop_is_logged(rig, run_async, monkeypatch, caplog):
    live_sequence(rig, [])
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 0.0)
    with caplog.at_level(logging.INFO, logger="aipager.session_monitor"):
        scan(run_async, rig, monkeypatch)
    assert any("waiting on its own background work did not resume" in r.getMessage()
               for r in caplog.records)


def test_past_the_bound_a_job_with_another_running_agent_stays_open(
        rig, run_async, monkeypatch):
    sess = launched(rig, X, Y)
    paused(rig, X)
    stop(rig, "Two at work.", background_tasks=tasks(Y))
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 0.0)
    seen = scan(run_async, rig, monkeypatch)
    assert (sess.job_background_open(), "job_agents_lost" in seen) == (True, False)


def test_past_the_bound_a_busy_session_gets_no_agents_lost_notice(
        rig, run_async, monkeypatch):
    sess = live_sequence(rig, [])
    rig.hook("UserPromptSubmit", prompt="a person typed this")
    assert sess.status is Status.BUSY
    monkeypatch.setattr(sm, "BG_SHELL_MAX_TRACK_SECONDS", 0.0)
    seen = scan(run_async, rig, monkeypatch)
    assert "job_agents_lost" not in seen


# ---- criterion 5: a waiting parent keeps today's 120 s bound ------------------------------------

def _waiting_parent(now):
    sess = TrackedSession(name="claude-frontend", label="frontend", status=Status.IDLE)
    sess.bg_agent_started(X, "pipeline-runner", now)
    sess.add_subagent(X, {"type": "pipeline-runner", "started_at": now})
    sess.bg_agent_started(Y, KIND, now)
    sess.agent_launched_child(X, Y, now)
    sess.bg_agent_pause(X, now)
    sess.bg_agent_still_running(X, now + 1)  # its note: work of its own runs
    sess.bg_agent_stopped(Y, now + 2)
    sess.sweep_unresumed_parents(now + 2)  # stamps: its children are gone
    return sess


def test_a_waiting_parent_is_not_marked_as_waiting_on_its_own_work():
    sess = _waiting_parent(5000.0)
    assert not sess.agent_waits_on_own_work(X)


@pytest.mark.parametrize("offset,dropped", [(-1.0, False), (1.0, True)],
                         ids=["just-under", "just-over"])
def test_a_waiting_parent_keeps_the_120s_bound(offset, dropped):
    now = 5000.0
    sess = _waiting_parent(now)
    out = sess.sweep_unresumed_parents(now + 2 + WAITING_PARENT_RESUME_SECONDS + offset)
    assert (X in out) is dropped


def test_the_waiting_parent_bound_is_still_120_seconds():
    assert WAITING_PARENT_RESUME_SECONDS == 120


def test_the_unlisted_stop_leaves_the_hooks_turn_open_mark(rig):
    """The agent's later report must find the turn open (a plain
    continuation for the hook), not a closed job."""
    from aipager import policy_snapshot as ps
    launched(rig, X)
    paused(rig, X)
    ps.clear_turn_open(S)  # the hook's own Stop clears it; the daemon re-marks
    stop(rig, "It is still running its tests.", background_tasks=[])
    assert ps.turn_is_open(S)
