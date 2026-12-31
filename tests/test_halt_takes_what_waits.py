"""A safety halt (and a Stop) takes what waits and returns the session to
IDLE right after the Escapes, before its notice goes out (roadmap 8.158).
The notice can wait seconds for its turn to be sent; a message sent
meanwhile was held "behind the running turn" and then dropped with what
waited before the halt, with only a 🤷. Now it finds the session idle and
starts a turn of its own, as its sender; what waited before is dropped as
before, and the stopped turn's card gets the notice, never the new turn's."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from aipager.bot import reactions
from aipager.state import Status, TrackedSession

OLD_CARD, NEW_CARD = 42, 77


@pytest.fixture
def setup(mk_bot, monkeypatch):
    bot = mk_bot()
    sess = TrackedSession(name="claude-web", label="web", status=Status.BUSY)
    sess.scope_chat_id = -1
    sess.busy_msg_id = OLD_CARD
    sess.turn_sender_id = 11
    assert sess.queue_prompt("waited before the halt", 5, "", 22)
    bot.registry._sessions[sess.name] = sess
    monkeypatch.setattr("aipager.dtach.inject.send_keys", AsyncMock(return_value=True))
    monkeypatch.setattr("aipager.dtach.inject.discard_queued_input",
                        AsyncMock(return_value=True))
    marked: list = []

    async def mark(_sess, entries):
        marked.extend(e["msg_id"] for e in entries)
    bot._mark_not_delivered = mark
    seen: dict = {}

    async def slow_notice(msg_id, text, chat_id=None):
        """The notice's edit, waiting for its turn: what a message sent now
        meets, and the handler's hold of one while the session is busy."""
        seen.update(card=msg_id, status=sess.status, busy=sess.busy_msg_id,
                    queue=[e[1] for e in sess.pending_queue], sender=sess.turn_sender_id)
        if sess.status is Status.BUSY:
            sess.queue_prompt("sent during the notice", 9, "", 33)
        else:
            # It starts a turn of its own, with a card of its own.
            sess.status, sess.busy_msg_id = Status.BUSY, NEW_CARD
        return True
    bot._edit_busy_raw = slow_notice
    return bot, sess, seen, marked


def _check(sess, seen, marked):
    assert seen["status"] is Status.IDLE, seen
    assert seen["queue"] == [] and seen["busy"] is None and seen["sender"] is None
    assert seen["card"] == OLD_CARD                 # the stopped turn's card
    assert marked == [5]                            # only what waited before
    assert sess.busy_msg_id == NEW_CARD             # the new turn's card is left alone
    assert sess.status is Status.BUSY


def test_a_message_sent_during_the_halts_notice_runs(setup, run_async):
    bot, sess, seen, marked = setup
    run_async(bot._halt_for_safety(sess, "Bash is in this role's deny_tools"))
    _check(sess, seen, marked)


def test_a_message_sent_during_the_stopped_card_runs(setup, run_async):
    bot, sess, seen, marked = setup
    outcome = run_async(bot._stop_session_core(sess))
    assert outcome.ok and outcome.dropped == 1
    _check(sess, seen, marked)


def test_with_no_card_the_notice_is_sent(setup, run_async, monkeypatch):
    bot, sess, seen, marked = setup
    sess.busy_msg_id = None
    sent = AsyncMock()
    monkeypatch.setattr("aipager.bot.session_ops.send_text", sent)
    run_async(bot._halt_for_safety(sess, "Bash is in this role's deny_tools"))
    assert seen == {} and sent.await_count == 1
    assert marked == [5] and sess.status is Status.IDLE and sess.pending_queue == []


def test_held_entries_shape():
    """What the teardown hands to the 🤷 (kept in step with the fixture)."""
    assert reactions.held_entries([("t", 5, 0.0, "", 22)]) == [{"msg_id": 5}]


def test_what_claude_queued_for_the_halted_turn_is_wiped(setup, run_async, monkeypatch, tmp_path):
    """A message Claude Code had queued for the halted turn goes into its
    input box with the Escapes. The session is IDLE before the notice now,
    so it is wiped there and dropped (🤷), as Stop does: typed onto, it
    would run with the next sender's rights."""
    import json
    bot, sess, seen, marked = setup
    t = tmp_path / "transcript.jsonl"
    t.write_text(json.dumps({"type": "queue-operation", "operation": "enqueue",
                             "content": "queued in the turn"}) + "\n")
    sess.transcript_path = str(t)
    sess.queued_targets = [{"msg_id": 6, "chat_id": -1, "raw_text": "queued in the turn"}]
    wiped = AsyncMock(return_value=True)
    monkeypatch.setattr("aipager.dtach.inject.discard_queued_input", wiped)
    run_async(bot._halt_for_safety(sess, "Bash is in this role's deny_tools"))
    assert wiped.await_count == 1 and wiped.await_args.args[1] >= len("queued in the turn")
    assert sorted(marked) == [5, 6] and sess.queued_targets == []


def test_with_nothing_queued_nothing_is_wiped(setup, run_async, monkeypatch):
    bot, sess, seen, marked = setup
    wiped = AsyncMock(return_value=True)
    monkeypatch.setattr("aipager.dtach.inject.discard_queued_input", wiped)
    run_async(bot._halt_for_safety(sess, "Bash is in this role's deny_tools"))
    assert wiped.await_count == 0 and marked == [5]


def test_a_wiped_command_leaves_no_note_behind(setup, run_async, monkeypatch, tmp_path):
    """A command queued behind the halted turn (still a note) is wiped with
    the rest; its note goes with it, so it neither narrows the next turn nor
    comes back as an expired message later."""
    import json

    from aipager import policy_snapshot as ps
    bot, sess, seen, marked = setup
    ps.write_note(sess.name, None, None, None, msg_id=8, chat_id=-1, sender_key=(1, 1),
                  body="/compact", raw_text="/compact")
    t = tmp_path / "transcript.jsonl"
    t.write_text(json.dumps({"type": "queue-operation", "operation": "enqueue",
                             "content": "/compact"}) + "\n")
    sess.transcript_path = str(t)
    monkeypatch.setattr("aipager.dtach.inject.discard_queued_input",
                        AsyncMock(return_value=True))
    run_async(bot._halt_for_safety(sess, "Bash is in this role's deny_tools"))
    assert ps.list_outstanding_notes(sess.name) == []
    assert 8 in marked
