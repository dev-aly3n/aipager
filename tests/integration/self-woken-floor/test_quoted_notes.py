"""Black-box: a "still running" note counts only when it is the
notification's OWN note, never one quoted inside its ``<result>``
(iteration 3; review-2 rev-iter2-001; design.md "Success criteria" 1, 3, 4).

Claude Code writes a notification as header, ``<summary>``, ``<note>``,
then ``<result>``. Agents working on aipager routinely quote these notes
in their results. A finished agent whose result quotes the pause note
must not be put back in the job: the finished report's Stop is the job's
Finished. A genuine pause note (before the result) still keeps the job,
and so does a pause block with no result at all. A result that quotes a
whole other notification block lends nothing to the agent it names.

Both entry paths: the UserPromptSubmit prompt (``tests/two_prompts_rig``)
and the mid-turn queue lines the busy card scans
(``tests/agents_line_waiting_bb``). Observed only through the
``TrackedSession`` methods entrypoints.md exports.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

from aipager.state import Status
from tests import agents_line_waiting_bb as h
from tests.agents_line_waiting_bb import dtach_side, vloop, wire  # noqa: F401

X = "a0000000000000041"
Y = "a0000000000000042"
KIND = "ship-developer"
KILLED_LOG = "ended by a kill (stop-tasks)"

PAUSE_NOTE = (
    "<note>This agent stopped with background work of its own still running. It "
    "may resume on its own when that work completes or reports, and the same "
    "task-id notifies again if it does; the result below may be interim.</note>")
FINISHED_NOTE = (
    "<note>A task-notification fires each time this agent stops with no live "
    "background children of its own. If you are waiting on this agent, act on "
    "the result below.</note>")


def _head(tid: str, summary: str) -> str:
    return (f"<task-notification>\n<task-id>{tid}</task-id>\n"
            f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
            "<status>completed</status>\n"
            f"<summary>Agent \"Ship it\" {summary}</summary>\n")


def pause_block(tid: str, result: str | None = "Waiting on the build.") -> str:
    body = _head(tid, "is waiting on its own background work") + PAUSE_NOTE + "\n"
    if result is not None:
        body += f"<result>{result}</result>\n"
    return body + "</task-notification>"


def finished_block(tid: str, result: str = "Shipped.", *, own_note: bool = True) -> str:
    note = FINISHED_NOTE + "\n" if own_note else ""
    return (_head(tid, "finished") + note
            + f"<result>{result}</result>\n</task-notification>")


QUOTING_RESULT = ("Fixed the parser. The report that tripped it read:\n"
                  + PAUSE_NOTE + "\nIt no longer counts.")


def quoting_finished(tid: str, *, own_note: bool) -> str:
    """A finished report whose result quotes the pause note."""
    return finished_block(tid, QUOTING_RESULT, own_note=own_note)


def quoting_whole_block(tid: str, quoted: str) -> str:
    """A finished report for *tid* whose result quotes the whole block
    *quoted* (another agent's notification)."""
    return finished_block(tid, "The notification looked like this:\n" + quoted
                          + "\nThat is handled now.")


NOTE_SHAPES = {"with-own-note": True, "without-own-note": False}


# ---- UserPromptSubmit path -------------------------------------------------------------------

def tasks(*agents) -> list[dict]:
    return [{"id": a, "type": "subagent", "status": "running",
             "description": "Ship it"} for a in agents]


def stop(rig, answer="ok", **fields):
    rig.hook("Stop", stop_hook_active=False, last_assistant_message=answer, **fields)


def launched(rig, *agents):
    sess = rig.sess
    sess.status = Status.IDLE
    rig.hook("UserPromptSubmit", prompt="ship the settings fix")
    for a in agents:
        rig.launch(a, agent_type=KIND)
    stop(rig, "Started.", background_tasks=tasks(*agents))
    return sess


def finished_quoting(rig, shape):
    """X stops for good; its finished report quotes the pause note."""
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=quoting_finished(X, own_note=NOTE_SHAPES[shape]))
    return sess


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_a_quoted_note_does_not_mark_a_finished_agent_waiting(rig, shape):
    sess = finished_quoting(rig, shape)
    assert not sess.agent_waits_on_own_work(X)


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_a_quoted_note_does_not_put_a_finished_agent_back_in_the_job(rig, shape):
    sess = finished_quoting(rig, shape)
    assert X not in sess.active_subagents


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_a_quoted_note_leaves_no_job_work_running(rig, shape):
    sess = finished_quoting(rig, shape)
    assert sess.job_work_running() is False


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_a_quoted_note_does_not_shield_a_finished_agent(rig, shape):
    sess = finished_quoting(rig, shape)
    assert not sess.agent_shielded(X, 10**9)


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_the_quoting_reports_turn_is_a_continuation(rig, shape):
    sess = finished_quoting(rig, shape)
    assert sess.job_continuation_active


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_the_quoting_reports_stop_is_the_jobs_finished(rig, shape):
    sess = finished_quoting(rig, shape)
    stop(rig, "Shipped.", background_tasks=[])
    assert not sess.job_background_open()


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_the_quoting_reports_stop_leaves_no_agent_in_the_job(rig, shape):
    sess = finished_quoting(rig, shape)
    stop(rig, "Shipped.", background_tasks=[])
    assert X not in sess.active_subagents


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_ups_after_a_real_pause_the_quoting_final_report_closes_the_job(rig, shape):
    """The live shape: X pauses on its own shells (unlisted Stop keeps the
    job), resumes, finishes, and its final report quotes the pause note."""
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=pause_block(X))
    stop(rig, "Still running.", background_tasks=[])
    assert sess.job_background_open()
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=quoting_finished(X, own_note=NOTE_SHAPES[shape]))
    stop(rig, "Shipped.", background_tasks=[])
    assert not sess.job_background_open()


def test_ups_an_unlisted_agent_whose_result_quotes_the_note_is_still_ended(rig, caplog):
    """X never stopped; a report with X's id and only a quoted note, then
    a Stop that leaves X out: the stop-tasks rule still ends it."""
    sess = launched(rig, X)
    rig.hook("UserPromptSubmit", prompt=quoting_finished(X, own_note=False))
    stop(rig, "Done.", background_tasks=[])
    assert (sess.bg_agents_recent.get(X) or {}).get("ended_by") == "killed"


def genuine_pause_quoting(rig, result):
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=pause_block(X, result))
    stop(rig, "Still running.", background_tasks=[])
    return sess


GENUINE_RESULTS = {
    "plain": "Waiting on the build.",
    "quotes-finished-note": "Earlier the report said " + FINISHED_NOTE,
    "quotes-pause-note": "Earlier the report said " + PAUSE_NOTE,
}


@pytest.mark.parametrize("kind", list(GENUINE_RESULTS))
def test_ups_a_genuine_pause_note_before_the_result_keeps_the_job(rig, kind):
    sess = genuine_pause_quoting(rig, GENUINE_RESULTS[kind])
    assert X in sess.active_subagents


@pytest.mark.parametrize("kind", list(GENUINE_RESULTS))
def test_ups_a_genuine_pause_note_before_the_result_marks_the_pause(rig, kind):
    sess = genuine_pause_quoting(rig, GENUINE_RESULTS[kind])
    assert sess.agent_waits_on_own_work(X)


def test_ups_a_genuine_pause_logs_no_kill(rig, caplog):
    with caplog.at_level(logging.INFO, logger="aipager.dtach.hook_receiver"):
        genuine_pause_quoting(rig, GENUINE_RESULTS["quotes-finished-note"])
    assert not any(KILLED_LOG in r.getMessage() for r in caplog.records)


def no_result_pause(rig):
    sess = launched(rig, X)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=pause_block(X, None))
    stop(rig, "Still running.", background_tasks=[])
    return sess


def test_ups_a_pause_note_in_a_block_with_no_result_keeps_the_job(rig):
    sess = no_result_pause(rig)
    assert X in sess.active_subagents


def test_ups_a_pause_note_in_a_block_with_no_result_marks_the_pause(rig):
    sess = no_result_pause(rig)
    assert sess.agent_waits_on_own_work(X)


def test_ups_a_pause_block_with_no_result_batched_before_a_finished_one(rig):
    """Two agents batched: X's result-less pause block, then Y's finished
    report. X's pause still counts (the later block names another agent)."""
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=pause_block(X, None) + "\n" + finished_block(Y))
    stop(rig, "One waits.", background_tasks=[])
    assert X in sess.active_subagents


# A result quoting a whole other notification block ------------------------------------------

def quoting_other_block(rig, quoted_x):
    """X and Y both finished; Y's report quotes a whole X block."""
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    rig.hook("UserPromptSubmit", prompt=quoting_whole_block(Y, quoted_x))
    return sess


QUOTED_X_BLOCKS = {
    "pause-with-result": lambda: pause_block(X),
    "pause-without-result": lambda: pause_block(X, None),
}


def test_ups_control_a_plain_report_from_the_other_agent_leaves_x_out(rig):
    """Control for the quoted-block tests: the same flow with Y's report
    quoting nothing."""
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    rig.hook("UserPromptSubmit", prompt=finished_block(Y))
    assert X not in sess.active_subagents


@pytest.mark.parametrize("quoted", list(QUOTED_X_BLOCKS))
def test_ups_a_quoted_pause_block_does_not_put_the_agent_it_names_back(rig, quoted):
    sess = quoting_other_block(rig, QUOTED_X_BLOCKS[quoted]())
    assert X not in sess.active_subagents


@pytest.mark.parametrize("quoted", list(QUOTED_X_BLOCKS))
def test_ups_a_quoted_pause_block_does_not_mark_the_agent_it_names(rig, quoted):
    sess = quoting_other_block(rig, QUOTED_X_BLOCKS[quoted]())
    assert not sess.agent_waits_on_own_work(X)


@pytest.mark.parametrize("quoted", list(QUOTED_X_BLOCKS))
def test_ups_a_quoted_pause_block_does_not_pause_the_quoting_agent(rig, quoted):
    sess = quoting_other_block(rig, QUOTED_X_BLOCKS[quoted]())
    assert not sess.agent_waits_on_own_work(Y)


@pytest.mark.parametrize("quoted", list(QUOTED_X_BLOCKS))
def test_ups_after_a_quoted_pause_block_the_stop_is_the_jobs_finished(rig, quoted):
    sess = quoting_other_block(rig, QUOTED_X_BLOCKS[quoted]())
    stop(rig, "Both shipped.", background_tasks=[])
    assert not sess.job_background_open()


def test_ups_a_quoted_finished_block_does_not_hide_a_real_pause(rig):
    """One batched prompt: X's genuine pause, then Y's finished report
    whose result quotes a FINISHED block for X. Only a notification's own
    note counts, so X's pause still holds."""
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    prompt = pause_block(X) + "\n" + quoting_whole_block(Y, finished_block(X))
    rig.hook("UserPromptSubmit", prompt=prompt)
    stop(rig, "One waits.", background_tasks=[])
    assert X in sess.active_subagents


# ---- mid-turn queue-line path ----------------------------------------------------------------

def queue(r, content: str, operation: str) -> None:
    stamp = datetime.fromtimestamp(r.loop.wall(), timezone.utc).isoformat()
    entry = {"type": "queue-operation", "operation": operation,
             "content": content, "timestamp": stamp}
    if operation == "remove":
        entry["reason"] = "absorbed_mid_turn"
    h.append(r.transcript, entry)


def enqueue(r, content):
    queue(r, content, "enqueue")


def absorb(r, content):
    queue(r, content, "remove")


def main_stop(r):
    r.hook("Stop", stop_hook_active=False, last_assistant_message="Shipped.",
           background_tasks=[])


@pytest.fixture
def qrig(vloop, wire, mk_bot, dtach_side, tmp_path):  # noqa: F811
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"")
    bot = h.bb.make_wired_bot(mk_bot, wire)
    return h.Rig(vloop, bot, wire, str(transcript))


@pytest.fixture
def busy(qrig):
    """A Telegram turn launches X and Y in the background and stays in a
    long foreground tool call."""
    h.append(qrig.transcript, h.user_line())
    qrig.prompt("[via Telegram · @alice]\nship the settings fix")
    qrig.agent_call(X, KIND)
    qrig.agent_call(Y, KIND)
    qrig.sleep(3)
    assert qrig.sess.status is Status.BUSY
    return qrig


def mid_turn_quoting(r, shape, *, copy="both"):
    r.stop(X, KIND)
    text = quoting_finished(X, own_note=NOTE_SHAPES[shape])
    if copy in ("both", "enqueue"):
        enqueue(r, text)
    r.sleep(10)
    if copy in ("both", "remove"):
        absorb(r, text)
    r.sleep(10)
    return r


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_mid_turn_a_quoted_note_does_not_mark_a_finished_agent_waiting(busy, shape):
    r = mid_turn_quoting(busy, shape)
    assert not r.sess.agent_waits_on_own_work(X)


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_mid_turn_a_quoted_note_does_not_put_a_finished_agent_back_in_the_job(busy, shape):
    r = mid_turn_quoting(busy, shape)
    assert X not in r.sess.active_subagents


@pytest.mark.parametrize("copy", ["enqueue", "remove"])
def test_mid_turn_a_single_copy_of_a_quoted_note_does_not_revive(busy, copy):
    r = mid_turn_quoting(busy, "without-own-note", copy=copy)
    assert X not in r.sess.active_subagents


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_mid_turn_a_quoted_note_does_not_shield_a_finished_agent(busy, shape):
    r = mid_turn_quoting(busy, shape)
    assert not r.sess.agent_shielded(X, r.now())


@pytest.mark.parametrize("shape", list(NOTE_SHAPES))
def test_mid_turn_after_a_quoted_note_the_turns_stop_closes_the_job(busy, shape):
    r = mid_turn_quoting(busy, shape)
    r.stop(Y, KIND)
    enqueue(r, finished_block(Y))
    absorb(r, finished_block(Y))
    r.sleep(10)
    main_stop(r)
    r.sleep(120)  # past any continuation grace the final stops armed
    assert r.sess.job_background_open() is False


@pytest.mark.parametrize("kind", list(GENUINE_RESULTS))
def test_mid_turn_a_genuine_pause_note_before_the_result_keeps_the_job(busy, kind):
    busy.stop(X, KIND)
    enqueue(busy, pause_block(X, GENUINE_RESULTS[kind]))
    busy.sleep(10)
    assert X in busy.sess.active_subagents


@pytest.mark.parametrize("kind", list(GENUINE_RESULTS))
def test_mid_turn_a_genuine_pause_note_before_the_result_marks_the_pause(busy, kind):
    busy.stop(X, KIND)
    enqueue(busy, pause_block(X, GENUINE_RESULTS[kind]))
    busy.sleep(10)
    assert busy.sess.agent_waits_on_own_work(X)


def test_mid_turn_a_pause_note_in_a_block_with_no_result_keeps_the_job(busy):
    busy.stop(X, KIND)
    enqueue(busy, pause_block(X, None))
    busy.sleep(10)
    assert X in busy.sess.active_subagents


def test_mid_turn_a_pause_note_in_a_block_with_no_result_marks_the_pause(busy):
    busy.stop(X, KIND)
    enqueue(busy, pause_block(X, None))
    busy.sleep(10)
    assert busy.sess.agent_waits_on_own_work(X)


def test_mid_turn_control_a_plain_report_from_the_other_agent_leaves_x_out(busy):
    r = busy
    r.stop(X, KIND)
    r.stop(Y, KIND)
    enqueue(r, finished_block(X))
    r.sleep(10)
    enqueue(r, finished_block(Y))
    r.sleep(10)
    assert X not in r.sess.active_subagents


@pytest.mark.parametrize("quoted", list(QUOTED_X_BLOCKS))
def test_mid_turn_a_quoted_pause_block_does_not_put_the_agent_it_names_back(busy, quoted):
    r = busy
    r.stop(X, KIND)
    r.stop(Y, KIND)
    enqueue(r, finished_block(X))
    r.sleep(10)
    enqueue(r, quoting_whole_block(Y, QUOTED_X_BLOCKS[quoted]()))
    r.sleep(10)
    assert X not in r.sess.active_subagents


@pytest.mark.parametrize("quoted", list(QUOTED_X_BLOCKS))
def test_mid_turn_a_quoted_pause_block_does_not_pause_the_quoting_agent(busy, quoted):
    r = busy
    r.stop(X, KIND)
    r.stop(Y, KIND)
    enqueue(r, finished_block(X))
    r.sleep(10)
    enqueue(r, quoting_whole_block(Y, QUOTED_X_BLOCKS[quoted]()))
    r.sleep(10)
    assert not r.sess.agent_waits_on_own_work(Y)


def test_mid_turn_a_quoted_finished_block_does_not_hide_a_real_pause(busy):
    r = busy
    r.stop(X, KIND)
    r.stop(Y, KIND)
    enqueue(r, pause_block(X) + "\n" + quoting_whole_block(Y, finished_block(X)))
    r.sleep(10)
    assert r.sess.agent_waits_on_own_work(X)
