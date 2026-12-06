"""Black-box: a "still running" note read mid-turn from the transcript's
queue lines counts only for the agent's latest stop (iteration 2,
review-1 rev-iter1-001; design.md "Success criteria" 1 and 3).

Claude Code writes an ``enqueue`` line when the agent's notification is
queued and a ``remove`` (``absorbed_mid_turn``) line when the main loop
takes it in, which can be minutes later during a long tool call. In that
gap the agent can resume and finish. The late ``remove`` copy must not put
a finished agent back in the job; a fresh note (no resume since) must
still keep it (the original bug must not come back).

Driven through the virtual-loop daemon rig of
``tests/agents_line_waiting_bb.py`` (hook datagrams, the busy card's
queue scan) and the ``TrackedSession`` observers entrypoints.md exports.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from aipager.state import Status
from tests import agents_line_waiting_bb as h
from tests.agents_line_waiting_bb import dtach_side, vloop, wire  # noqa: F401

X = "a0000000000000021"
KIND = "ship-developer"


def pause_note(tid: str, result: str = "Waiting on the build.") -> str:
    return (
        f"<task-notification>\n<task-id>{tid}</task-id>\n"
        f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
        "<status>completed</status>\n"
        "<summary>Agent \"Ship it\" is waiting on its own background work</summary>\n"
        "<note>This agent stopped with background work of its own still running. It "
        "may resume on its own when that work completes or reports, and the same "
        "task-id notifies again if it does; the result below may be interim.</note>\n"
        f"<result>{result}</result>\n</task-notification>")


def finished_note(tid: str) -> str:
    return (
        f"<task-notification>\n<task-id>{tid}</task-id>\n"
        f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
        "<status>completed</status>\n"
        "<summary>Agent \"Ship it\" finished</summary>\n"
        "<note>A task-notification fires each time this agent stops with no live "
        "background children of its own. If you are waiting on this agent, act on "
        "the result below.</note>\n<result>Shipped.</result>\n</task-notification>")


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


@pytest.fixture
def qrig(vloop, wire, mk_bot, dtach_side, tmp_path):  # noqa: F811
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"")
    bot = h.bb.make_wired_bot(mk_bot, wire)
    return h.Rig(vloop, bot, wire, str(transcript))


@pytest.fixture
def busy(qrig):
    """A Telegram turn launches X in the background and runs a long
    foreground tool call: the turn stays BUSY throughout."""
    h.append(qrig.transcript, h.user_line())
    qrig.prompt("[via Telegram · @alice]\nship the settings fix")
    qrig.agent_call(X, KIND)
    qrig.sleep(3)
    assert qrig.sess.status is Status.BUSY
    return qrig


@pytest.fixture
def paused_mid_turn(busy):
    """X stops with work of its own running; its note is queued and the
    card's scan reads it."""
    busy.stop(X, KIND)
    enqueue(busy, pause_note(X))
    busy.sleep(10)
    return busy


@pytest.fixture
def finished_then_stale(paused_mid_turn):
    """X resumes and finishes for good while the main loop is still in its
    tool call; then the main loop takes in both notifications, the pause
    one first (its ``remove`` line is the late copy)."""
    r = paused_mid_turn
    r.sleep(30)
    r.start(X, KIND)
    r.sleep(30)
    r.stop(X, KIND)
    enqueue(r, finished_note(X))
    r.sleep(10)
    absorb(r, pause_note(X))
    absorb(r, finished_note(X))
    r.sleep(10)
    return r


def main_stop(r):
    r.hook("Stop", stop_hook_active=False, last_assistant_message="Shipped.",
           background_tasks=[])


# ---- control: the fresh enqueue copy keeps the paused agent ------------------------------

def test_control_a_fresh_queued_note_marks_the_pause(paused_mid_turn):
    assert paused_mid_turn.sess.agent_waits_on_own_work(X)


def test_control_a_fresh_queued_note_keeps_it_in_the_job(paused_mid_turn):
    assert X in paused_mid_turn.sess.active_subagents


# ---- the stale remove copy after a resume and a final finish -----------------------------

def test_a_stale_absorbed_note_does_not_mark_a_finished_agent_waiting(finished_then_stale):
    assert not finished_then_stale.sess.agent_waits_on_own_work(X)


def test_a_stale_absorbed_note_does_not_put_a_finished_agent_back_in_the_job(
        finished_then_stale):
    assert X not in finished_then_stale.sess.active_subagents


def test_a_stale_absorbed_note_leaves_no_work_running(finished_then_stale):
    assert finished_then_stale.sess.job_work_running() is False


def test_a_stale_absorbed_note_does_not_shield_a_finished_agent(finished_then_stale):
    r = finished_then_stale
    assert not r.sess.agent_shielded(X, r.now())


def test_after_a_stale_absorbed_note_the_turns_stop_closes_the_job(finished_then_stale):
    r = finished_then_stale
    main_stop(r)
    r.sleep(120)  # past any continuation grace the final stop armed
    assert r.sess.job_background_open() is False


def test_a_stale_absorbed_note_alone_does_not_revive_a_finished_agent(paused_mid_turn):
    """Only the late pause copy arrives (the finished report is not taken
    in yet)."""
    r = paused_mid_turn
    r.sleep(30)
    r.start(X, KIND)
    r.sleep(30)
    r.stop(X, KIND)
    absorb(r, pause_note(X))
    r.sleep(10)
    assert X not in r.sess.active_subagents


def test_a_stale_absorbed_note_in_the_same_scan_as_the_finished_report(paused_mid_turn):
    """The resume, the finish and both late lines all land before the next
    scan."""
    r = paused_mid_turn
    r.start(X, KIND)
    r.stop(X, KIND)
    enqueue(r, finished_note(X))
    absorb(r, pause_note(X))
    absorb(r, finished_note(X))
    r.sleep(10)
    assert not r.sess.agent_waits_on_own_work(X)


# ---- error guessing: the fresh note must still keep the job ------------------------------

def test_a_note_absorbed_long_after_the_stop_with_no_resume_keeps_the_job(busy):
    """Enqueue and remove land together, minutes after the stop, and X never
    resumed in between: this is the original bug's shape."""
    busy.stop(X, KIND)
    busy.sleep(240)
    enqueue(busy, pause_note(X))
    absorb(busy, pause_note(X))
    busy.sleep(10)
    assert X in busy.sess.active_subagents


def test_a_late_absorbed_copy_of_a_fresh_note_keeps_the_pause(paused_mid_turn):
    """The remove copy of the CURRENT pause (no resume since) changes
    nothing: X stays paused."""
    r = paused_mid_turn
    r.sleep(200)
    absorb(r, pause_note(X))
    r.sleep(10)
    assert r.sess.agent_waits_on_own_work(X)


def test_only_the_absorbed_line_of_a_fresh_note_keeps_the_job(busy):
    """The queue scan saw only the remove line."""
    busy.stop(X, KIND)
    busy.sleep(60)
    absorb(busy, pause_note(X))
    busy.sleep(10)
    assert X in busy.sess.active_subagents


@pytest.mark.parametrize("second_result", ["Waiting on the build.", "Waiting on the tests."],
                         ids=["identical-text", "new-text"])
def test_a_second_genuine_pause_after_a_resume_keeps_the_job(paused_mid_turn, second_result):
    """Two real pauses in a row: the second note may even be byte-identical
    to the first (same task id, same summary, same interim result)."""
    r = paused_mid_turn
    r.sleep(30)
    r.start(X, KIND)
    r.sleep(30)
    r.stop(X, KIND)
    enqueue(r, pause_note(X, second_result))
    r.sleep(10)
    assert X in r.sess.active_subagents


@pytest.mark.parametrize("second_result", ["Waiting on the build.", "Waiting on the tests."],
                         ids=["identical-text", "new-text"])
def test_a_second_genuine_pause_marks_the_agent_waiting(paused_mid_turn, second_result):
    r = paused_mid_turn
    r.sleep(30)
    r.start(X, KIND)
    r.sleep(30)
    r.stop(X, KIND)
    enqueue(r, pause_note(X, second_result))
    r.sleep(10)
    assert r.sess.agent_waits_on_own_work(X)


def test_the_first_pauses_late_copy_then_the_second_pauses_note_keep_the_job(paused_mid_turn):
    """X paused, resumed and paused again; the first pause's late remove
    line lands before the second pause's note. The second pause still
    counts."""
    r = paused_mid_turn
    r.start(X, KIND)
    r.sleep(30)
    r.stop(X, KIND)
    absorb(r, pause_note(X))
    r.sleep(10)
    enqueue(r, pause_note(X, "Waiting on the tests."))
    r.sleep(10)
    assert r.sess.agent_waits_on_own_work(X)


def test_the_agents_final_finish_after_two_pauses_leaves_no_work(paused_mid_turn):
    r = paused_mid_turn
    r.start(X, KIND)
    r.stop(X, KIND)
    enqueue(r, pause_note(X, "Waiting on the tests."))
    r.sleep(10)
    r.start(X, KIND)
    r.stop(X, KIND)
    enqueue(r, finished_note(X))
    absorb(r, pause_note(X, "Waiting on the tests."))
    r.sleep(10)
    assert r.sess.job_work_running() is False
