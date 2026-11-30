"""A held message from another session covered by a prompt a hook told of
(drawn on top of it): its card closes as "covered", and when that prompt
is answered and the held message's dialog is back (a new permission
opening of the same claude, with a new status time and no held line of
its own in the transcript), it is recognised again, with what the
covered opening knew (sender, preview): by Claude Code's Notification,
by a reworded one, or by the monitor's late look (review rev-iter1-002)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from aipager import peer_hold, term_dialog
from aipager.bot import peer_hold_card as card
from aipager.dtach import hook_receiver as hr
from aipager.state import Status
from tests.peer_hold_kit import EN, PeerWorld
from tests.resume_dialog_kit import LABEL, NAME

BODY = "covered body seven"


@pytest.fixture
def w(mk_bot, monkeypatch, tmp_path, run_async):
    world = PeerWorld(mk_bot, monkeypatch, tmp_path, run_async)
    yield world
    world.close()


def _cover_and_answer(w) -> None:
    """The held message is up with its card; a tool's prompt (told by its
    hook) draws on top; it is answered and the session works again."""
    w.peer_open(busy=True, body=BODY)
    w.sess.pending_permission = {"tool_info": {"name": "Bash"}}
    w.bot.registry.transition(NAME, Status.INTERACTIVE)
    w.scan()
    assert not w.sess.terminal_dialog_open()
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_COVERED, session=LABEL)
    w.sess.pending_permission = None
    w.bot.registry.transition(NAME, Status.BUSY)
    w.clock.advance(5.0)


def _back(w) -> dict:
    """The held message's dialog is back on record (a new status time, no
    new held line): the monitor opens it as an unrecognised permission
    dialog."""
    w.perm_waiting(ago=0.5)
    w.scan()
    cur = w.sess.term_dialog
    assert cur is not None and cur["kind"] == term_dialog.PERMISSION_UNKNOWN
    return cur


def _cards(w) -> list[dict]:
    return [s for s in w.sent() if s.get("reply_markup") is not None]


# ---- G37: what the covered opening knew comes back with it -------------------------------

def test_covered_message_back_notice_card_has_its_content(w):
    _cover_and_answer(w)
    _back(w)
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert w.sess.term_dialog["kind"] == term_dialog.PEER_MESSAGE
    text = _cards(w)[-1]["text"]
    assert BODY in text
    assert "could not read" not in text


def test_covered_message_back_late_look_sends_its_card(w):
    """No Notification for the dialog that came back: the monitor's late
    look recognises it from what the covered opening left."""
    _cover_and_answer(w)
    _back(w)
    before = len(_cards(w))
    w.clock.advance(peer_hold.PEER_LATE_AFTER)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PEER_MESSAGE
    assert len(_cards(w)) == before + 1
    assert BODY in _cards(w)[-1]["text"]


def test_carry_cleared_once_recognised_again(w):
    _cover_and_answer(w)
    _back(w)
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert w.sess.term_dialog_covered is None


def test_carry_not_used_after_a_release(w):
    """The transcript shows a message released since the covered one drew:
    the opening now on record is not taken for it."""
    _cover_and_answer(w)
    w.released()
    _back(w)
    w.clock.advance(peer_hold.PEER_LATE_AFTER)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN


def test_carry_not_used_for_another_claude(w):
    _cover_and_answer(w)
    w.sess.term_dialog_covered["pid"] = 999_999
    _back(w)
    w.clock.advance(peer_hold.PEER_LATE_AFTER)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN


def test_carry_expires(w):
    _cover_and_answer(w)
    w.clock.advance(term_dialog.COVERED_CARRY_SECONDS + 1.0)
    _back(w)
    w.clock.advance(peer_hold.PEER_LATE_AFTER)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN


def test_carry_ended_by_a_close_on_the_record(w):
    """An opening that closes on the record (answered in the terminal)
    ends what was carried: a later permission dialog is not the held
    message."""
    _cover_and_answer(w)
    _back(w)
    w.busy_record(ago=0.0)
    w.scan()
    assert not w.sess.terminal_dialog_open()
    assert w.sess.term_dialog_covered is None


def test_carry_survives_an_ordinary_prompt_before_its_hook(w):
    """A tool's own permission dialog seen before its hook (closed when the
    hook tells of it) does not end what was carried."""
    _cover_and_answer(w)
    _back(w)
    w.sess.pending_permission = {"tool_info": {"name": "Read"}}
    w.scan()
    assert not w.sess.terminal_dialog_open()
    assert w.sess.term_dialog_covered is not None


def test_carry_only_for_a_held_message(w):
    """An unrecognised opening covered by a hook leaves nothing."""
    w.busy()
    w.busy_record(ago=5.0)
    w.perm_waiting(ago=1.0)
    w.scan()
    w.sess.pending_permission = {"tool_info": {"name": "Bash"}}
    w.scan()
    assert w.sess.term_dialog_covered is None


def test_carry_ended_with_the_session(w):
    _cover_and_answer(w)
    w.sess.end_terminal_dialog("ended")
    assert w.sess.term_dialog_covered is None


def test_reworded_notice_recognises_it_back(w, run_async):
    """Claude Code's notice reworded: the hook still takes the held-message
    path for the dialog that came back, never the generic card."""
    _cover_and_answer(w)
    _back(w)
    notify_fn = AsyncMock()
    recv = hr.HookReceiver(w.bot.registry, notify_fn)
    run_async(recv._on_datagram(json.dumps({
        "hook_event_name": "Notification", "notification_type": "permission_prompt",
        "session": NAME, "transcript_path": str(w.tpath),
        "message": "A held message waits for you"}).encode()))
    assert [c.args[1] for c in notify_fn.await_args_list] == ["peer_hold"]
    assert w.sess.status is Status.BUSY


def test_held_or_carried_prefers_its_own_line(tmp_path):
    from tests.peer_hold_kit import held_content, stamp
    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps({"type": "system", "content": held_content(body="own"),
                                "timestamp": stamp(1_800_000_000.0)}) + "\n")
    carried = {"status_at": 1_799_999_000.0, "peer": {"preview": "old"}}
    got = peer_hold.held_or_carried(str(path), 1_800_000_000.0, carried)
    assert got["preview"] == "own"
    assert peer_hold.held_or_carried(str(path), 1_700_000_000.0, carried) == {
        "preview": "old"}
    assert peer_hold.held_or_carried(str(path), 1_700_000_000.0, None) is None


def test_notice_without_carry_still_unreadable(w):
    """Control: the same dialog back with nothing carried gets the bare
    card (what the carry adds is the content)."""
    _cover_and_answer(w)
    w.sess.term_dialog_covered = None
    _back(w)
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert BODY not in _cards(w)[-1]["text"]


def test_carried_only_for_an_unrecognised_permission_opening(w):
    """Only a permission opening no hook told of may be the covered held
    message back; never a resume or other dialog of the same claude."""
    _cover_and_answer(w)
    now = term_dialog._now_mono()
    pid = w.sess.term_dialog_covered["pid"]
    assert term_dialog.carried_peer(
        w.sess, {"kind": term_dialog.PERMISSION_UNKNOWN, "pid": pid}, now) is not None
    for kind in (term_dialog.OTHER, term_dialog.RESUME_UNSURE, term_dialog.PEER_MESSAGE):
        assert term_dialog.carried_peer(w.sess, {"kind": kind, "pid": pid}, now) is None
