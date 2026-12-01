"""A held message from another session covered by a prompt a hook told of
(drawn on top of it): its card closes as "covered", and when that prompt
is answered and Claude Code's Notification names the held message again
(a new permission opening of the same claude, with a new status time and
no held line of its own in the transcript), its card carries what the
covered opening knew (sender, preview) (review rev-iter1-002).

What was carried is content only (review rev-iter2-001): it never makes a
dialog a held message on its own. The monitor's late look, a reworded or
tool-naming Notification and a Telegram message meeting the opening go
by a held line timed to that opening alone, so a tool's permission
dialog seen without its hook never gets Deliver (Down, Enter: its second
row, "don't ask again" or a mode switch)."""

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


def test_late_look_never_takes_the_carry_for_a_held_message(w):
    """No Notification for the opening after the cover: the monitor's late
    look finds no held line timed to it and leaves it unrecognised, the
    carry notwithstanding (review rev-iter2-001)."""
    _cover_and_answer(w)
    _back(w)
    before = len(_cards(w))
    for _ in range(peer_hold.PEER_LATE_TRIES + 1):
        w.clock.advance(peer_hold.PEER_LATE_AFTER)
        w.scan()
    assert w.sess.term_dialog_covered is not None        # the carry was there
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN
    assert len(_cards(w)) == before


def test_hookless_tool_dialog_twenty_minutes_later_gets_no_card(w):
    """Reviewer repro (a): the covered held message never came back; twenty
    minutes later a tool's permission dialog is seen without its hook in
    a new turn. No held-message card, and Deliver types nothing."""
    _cover_and_answer(w)
    w.busy_record(ago=0.0)
    w.scan()
    w.bot.registry.transition(NAME, Status.IDLE)
    w.clock.advance(20 * 60)
    w.busy()
    w.busy_record(ago=2.0)
    w.scan()
    assert w.sess.term_dialog_covered is not None        # the carry is alive
    before = len(_cards(w))
    w.perm_waiting(ago=0.5)
    w.scan()
    epoch = w.sess.term_dialog["epoch"]
    for _ in range(peer_hold.PEER_LATE_TRIES + 1):
        w.clock.advance(peer_hold.PEER_LATE_AFTER)
        w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN
    assert len(_cards(w)) == before
    w.writes.clear()
    w.ptap("pdlv", epoch=epoch)
    assert w.writes == []


def test_carry_cleared_once_recognised_again(w):
    _cover_and_answer(w)
    _back(w)
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert w.sess.term_dialog_covered is None


def _notice_card_text(w) -> str:
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    return _cards(w)[-1]["text"]


def test_carry_not_used_after_a_release(w):
    """The transcript shows a message released since the covered one drew:
    the card of the opening now on record does not show its content."""
    _cover_and_answer(w)
    w.released()
    _back(w)
    assert BODY not in _notice_card_text(w)


def test_carry_not_used_for_another_claude(w):
    _cover_and_answer(w)
    w.sess.term_dialog_covered["pid"] = 999_999
    _back(w)
    assert BODY not in _notice_card_text(w)


def test_carry_expires(w):
    _cover_and_answer(w)
    w.clock.advance(term_dialog.COVERED_CARRY_SECONDS + 1.0)
    _back(w)
    assert BODY not in _notice_card_text(w)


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


def test_carry_ended_by_an_ordinary_prompt_before_its_hook(w):
    """A tool's own permission dialog seen before its hook (closed when the
    hook tells of it) was the first opening after the cover: what was
    carried ends with it."""
    _cover_and_answer(w)
    _back(w)
    w.sess.pending_permission = {"tool_info": {"name": "Read"}}
    w.scan()
    assert not w.sess.terminal_dialog_open()
    assert w.sess.term_dialog_covered is None


def test_message_meeting_the_opening_after_cover_sends_no_card(w, mk_update):
    """Review rev-iter2-002: a Telegram message meets the opening after the
    cover (a tool's prompt before its hook): no held-message card from
    the carry; when the hook then tells of the prompt, nothing closes as
    "covered" and the carry does not start over."""
    _cover_and_answer(w)
    _back(w)
    before = len(_cards(w))
    w.send(mk_update, "hello there", msg_id=11)
    assert len(_cards(w)) == before
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN
    w.sess.pending_permission = {"tool_info": {"name": "Read"}}
    w.bot.registry.transition(NAME, Status.INTERACTIVE)
    edits = len(w.edits())
    w.scan()
    w.flush()
    assert len(w.edits()) == edits
    assert w.sess.term_dialog_covered is None
    assert w.typed() == []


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


def _notice_events(w, run_async, message: str) -> list[str]:
    notify_fn = AsyncMock()
    recv = hr.HookReceiver(w.bot.registry, notify_fn)
    run_async(recv._on_datagram(json.dumps({
        "hook_event_name": "Notification", "notification_type": "permission_prompt",
        "session": NAME, "transcript_path": str(w.tpath),
        "message": message}).encode()))
    return [c.args[1] for c in notify_fn.await_args_list]


def test_reworded_notice_does_not_take_the_carry(w, run_async):
    """A reworded notice for the opening after the cover, with no held line
    timed to it: the generic prompt, never the held-message path."""
    _cover_and_answer(w)
    _back(w)
    assert w.sess.term_dialog_covered is not None
    events = _notice_events(w, run_async, "A held message waits for you")
    assert "peer_hold" not in events
    assert "permission_prompt" in events


def test_tool_notice_after_cover_takes_the_generic_prompt(w, run_async):
    """Reviewer repro (b): "Claude needs your permission to use Bash" for
    the opening after the cover is a tool's prompt: the generic card."""
    _cover_and_answer(w)
    _back(w)
    assert w.sess.term_dialog_covered is not None
    events = _notice_events(w, run_async, "Claude needs your permission to use Bash")
    assert events == ["permission_prompt"]
    assert w.sess.status is Status.INTERACTIVE


def test_reworded_notice_with_its_own_held_line_still_recognised(w, run_async):
    """Control: a reworded notice for an opening with a held line timed to
    it takes the held-message path."""
    w.busy()
    w.busy_record(ago=5.0)
    at = w.perm_waiting(ago=1.0)
    w.held(at=at + 0.01)
    w.scan()
    assert _notice_events(w, run_async, "A held message waits for you") == ["peer_hold"]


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


# ---- the carry never applies where a hook told of a prompt ---------------------------------

def _first_opening(w) -> dict:
    _cover_and_answer(w)
    return _back(w)


def test_carried_peer_given_to_the_first_opening(w):
    """Control for the three refusals below."""
    cur = _first_opening(w)
    assert term_dialog.carried_peer(w.sess, cur, term_dialog._now_mono()) is not None


def test_carried_peer_refused_when_a_prompt_hook_marked_the_opening(w):
    cur = _first_opening(w)
    term_dialog.note_prompt_hook(w.sess)
    assert term_dialog.carried_peer(w.sess, cur, term_dialog._now_mono()) is None


def test_carried_peer_refused_while_a_permission_is_pending(w):
    cur = _first_opening(w)
    w.sess.pending_permission = {"tool_info": {"name": "Bash"}}
    assert term_dialog.carried_peer(w.sess, cur, term_dialog._now_mono()) is None


def test_carried_peer_refused_while_interactive(w):
    cur = _first_opening(w)
    w.bot.registry.transition(NAME, Status.INTERACTIVE)
    assert term_dialog.carried_peer(w.sess, cur, term_dialog._now_mono()) is None


def test_permission_request_marks_the_opening(w, run_async):
    """A PermissionRequest that arrives while the opening is on record marks
    it as that prompt's own; answered before any look closed the opening,
    the exact notice that follows gets no carried content."""
    cur = _first_opening(w)
    recv = hr.HookReceiver(w.bot.registry, AsyncMock())
    run_async(recv._on_datagram(json.dumps({
        "hook_event_name": "PermissionRequest", "session": NAME,
        "transcript_path": str(w.tpath), "tool_name": "Bash",
        "tool_input": {"command": "make"}}).encode()))
    assert cur.get("prompt_hook") is True
    # Answered from its card at once: the session works again, the
    # opening still on aipager's books.
    w.sess.pending_permission = None
    w.sess.extra_prompts = []
    w.bot.registry.transition(NAME, Status.BUSY)
    assert w.sess.term_dialog is cur
    assert BODY not in _notice_card_text(w)


def test_message_meeting_the_opening_reads_no_carry(w):
    """read_content gives the carried content only when asked to (the
    notice path); a message meeting the opening never asks."""
    cur = _first_opening(w)
    assert w.run_async(card.read_content(w.sess, cur)) is None
    got = w.run_async(card.read_content(w.sess, cur, carry=True))
    assert got is not None and got.get("preview") == BODY
