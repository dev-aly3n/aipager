"""An agent's <task-notification> taken mid-turn fires no UserPromptSubmit:
the card's queue scan reads its still-running note from the transcript's
queue-operation lines (agents-line-waiting design.md S2)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import pytest

from aipager.bot import animation
from aipager.state import TrackedSession

P = "a505c081ca3926ed5"

_NOTE = (
    "<task-notification>\n<task-id>{tid}</task-id>\n<status>completed"
    "</status>\n<summary>Agent \"Run the pipeline\" finished</summary>\n"
    "<note>This agent stopped with background work of its own still "
    "running. It may resume on its own when that work completes or "
    "reports, and the same task-id notifies again if it does; the result "
    "below may be interim.</note>\n<result>Waiting.</result>\n"
    "</task-notification>")
_DONE = (
    "<task-notification>\n<task-id>{tid}</task-id>\n<status>completed"
    "</status>\n<note>A task-notification fires each time this agent stops "
    "with no live background children of its own.</note>\n"
    "</task-notification>")


def _queue_lines(path, content: str) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        for op, reason in (("enqueue", None), ("remove", "absorbed_mid_turn")):
            entry = {"type": "queue-operation", "operation": op,
                     "content": content,
                     # Queued now: after the agent's start (a note queued
                     # before it is about an older stop).
                     "timestamp": datetime.now(timezone.utc).isoformat()}
            if reason:
                entry["reason"] = reason
            fh.write(json.dumps(entry) + "\n")


def _stopped_agent(tmp_path) -> tuple[TrackedSession, dict]:
    sess = TrackedSession(name="claude-frontend", label="frontend")
    sess.stream_transcript_path = str(tmp_path / "t.jsonl")
    (tmp_path / "t.jsonl").write_text("")
    sess.bg_agent_started(P, "pipeline-runner", 100.0)
    rec = {"chat_id": 1, "msg_id": 2, "ids": [P], "ends": {}}
    sess.add_agents_line(rec)
    sess.bg_agent_stopped(P, 101.0)
    assert rec["ends"][P]["outcome"] == "done"
    return sess, rec


def test_a_mid_turn_still_running_note_revives_the_agent(tmp_path):
    sess, rec = _stopped_agent(tmp_path)
    _queue_lines(sess.stream_transcript_path, _NOTE.format(tid=P))
    animation._scan_queue_operations(sess)
    assert sess.bg_agent_labels() == ["pipeline-runner"]
    assert rec["ends"] == {}


_REVIVED = "counted as running again"


def test_a_revival_is_logged_once(tmp_path, caplog):
    sess, _rec = _stopped_agent(tmp_path)
    _queue_lines(sess.stream_transcript_path, _NOTE.format(tid=P))
    with caplog.at_level(logging.INFO, logger="aipager.bot.animation"):
        animation._scan_queue_operations(sess)
    assert sum(_REVIVED in m for m in caplog.messages) == 1


def test_a_note_for_an_agent_already_running_logs_nothing(tmp_path, caplog):
    """A waiting parent is still running: the note changes nothing, so the
    journal does not say it was revived."""
    sess, _rec = _stopped_agent(tmp_path)
    sess.bg_agent_started(P, "pipeline-runner", 102.0)
    _queue_lines(sess.stream_transcript_path, _NOTE.format(tid=P))
    with caplog.at_level(logging.INFO, logger="aipager.bot.animation"):
        animation._scan_queue_operations(sess)
    assert sess.bg_agent_labels() == ["pipeline-runner"]
    assert not any(_REVIVED in m for m in caplog.messages)


def test_a_mid_turn_final_note_revives_nothing(tmp_path):
    sess, rec = _stopped_agent(tmp_path)
    _queue_lines(sess.stream_transcript_path, _DONE.format(tid=P))
    animation._scan_queue_operations(sess)
    assert sess.bg_agent_labels() == []
    assert P in rec["ends"]


def test_a_note_for_an_unknown_id_adds_nothing(tmp_path):
    sess, _rec = _stopped_agent(tmp_path)
    _queue_lines(sess.stream_transcript_path, _NOTE.format(tid="bhvkhjl4x"))
    animation._scan_queue_operations(sess)
    assert sess.bg_agent_labels() == []


@pytest.mark.parametrize("stamp", [None, "", "not a time", 17],
                         ids=["none", "empty", "garbage", "number"])
def test_an_unreadable_queue_stamp_dates_nothing(stamp):
    assert animation._queue_line_mono(stamp, 1000.0) is None


def test_a_queue_stamp_is_read_on_the_monotonic_clock():
    wall = datetime.now(timezone.utc).timestamp() - 60.0
    stamp = datetime.fromtimestamp(wall, timezone.utc).isoformat().replace("+00:00", "Z")
    got = animation._queue_line_mono(stamp, 1000.0)
    assert got is not None and 939.0 < got < 941.0


def test_a_note_queued_before_the_agents_latest_start_revives_nothing(tmp_path):
    """It resumed after that note was queued: the note is about an older
    stop, and the remove line read later is dated by its enqueue line."""
    sess, rec = _stopped_agent(tmp_path)
    sess.bg_agents_recent[P]["last_start"] = 10.0 ** 12  # started after any stamp
    _queue_lines(sess.stream_transcript_path, _NOTE.format(tid=P))
    animation._scan_queue_operations(sess)
    assert sess.bg_agent_labels() == []
    assert P in rec["ends"]
