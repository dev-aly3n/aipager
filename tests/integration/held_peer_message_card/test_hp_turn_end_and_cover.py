"""Black-box rows added in iteration 2 (design.md success criteria 2, 4
and 5, "Risks"): the turn ends while the dialog is still up (Claude Code
keeps the record's waiting status and status time through Stop, so the
card, its buttons and the hold survive); a held message covered by a hook
prompt comes back as a new opening and gets a new card when Claude Code's
Notification names it (never from what the covered one left alone,
iteration 3); a Held line with no fields still parses to every documented
key."""

from __future__ import annotations

from aipager import peer_hold
from aipager.state import Status
from tests.integration.held_peer_message_card.conftest import DOWN, ENTER
from tests.resume_dialog_kit import NAME

DELIVERED = "the message from another session was delivered to Claude"
TERMINAL = "the message from another session was answered in the terminal"
ENDED = "the session ended before the message from another session was answered"
COVERED = "another prompt opened on top of the message from another session"
CLOSED_TOAST = "This message is no longer waiting for an answer."


def _busy(w):
    w.bot.registry.transition(NAME, Status.BUSY)


def _keep_record(w):
    """Claude Code rewrites the same record (still waiting, same statusAt)."""
    w.record(status="waiting", waitingFor="permission prompt",
             statusUpdatedAt=int(w.status_at * 1000))


def _turn_ends(w):
    w.hook("Stop", stop_hook_active=False, last_assistant_message="done")
    _keep_record(w)
    w.scan()


def _carded_mid_turn(w):
    _busy(w)
    w.draw()
    w.scan()
    w.notice()


def _has(w, needle) -> bool:
    return any(needle in t for t in w.edits())


# -- the turn ends while the dialog is up ---------------------------------------------------

def test_turn_end_leaves_session_idle(pw):
    """Control: the Stop really ended the turn in this setup."""
    _carded_mid_turn(pw)
    _turn_ends(pw)
    assert pw.sess.status == Status.IDLE


def test_turn_end_does_not_close_card_as_terminal(pw):
    _carded_mid_turn(pw)
    _turn_ends(pw)
    pw.clock.advance(5)
    pw.scan()
    assert not _has(pw, TERMINAL)


def test_turn_end_does_not_close_card_as_ended(pw):
    _carded_mid_turn(pw)
    _turn_ends(pw)
    assert not _has(pw, ENDED)


def test_turn_end_then_deliver_types_down_then_enter(pw):
    _carded_mid_turn(pw)
    _turn_ends(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert pw.keys() == [DOWN, ENTER]


def test_turn_end_then_deliver_edits_card_delivered(pw):
    _carded_mid_turn(pw)
    _turn_ends(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert _has(pw, DELIVERED)


def test_turn_end_then_deliver_no_closed_toast(pw):
    _carded_mid_turn(pw)
    _turn_ends(pw)
    pw.close_on(ENTER, released=True)
    q = pw.tap("Deliver")
    assert CLOSED_TOAST not in pw.toasts(q)


def test_turn_end_before_notice_still_sends_card(pw):
    _busy(pw)
    pw.draw()
    pw.scan()
    _turn_ends(pw)
    pw.notice()
    assert len(pw.cards()) == 1


def test_turn_end_before_notice_card_has_two_buttons(pw):
    _busy(pw)
    pw.draw()
    pw.scan()
    _turn_ends(pw)
    pw.notice()
    assert pw.labels(pw.cards()[-1]) == ["Deliver", "Decline"]


def test_message_held_mid_turn_stays_held_after_turn_end(pw, mk_update):
    _carded_mid_turn(pw)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    _turn_ends(pw)
    pw.clock.advance(5)
    _keep_record(pw)
    pw.scan()
    assert pw.writes == []


def test_message_after_turn_end_with_dialog_up_types_nothing(pw, mk_update):
    _carded_mid_turn(pw)
    _turn_ends(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    assert pw.writes == []


def test_message_held_mid_turn_released_after_deliver_past_turn_end(pw, mk_update):
    _carded_mid_turn(pw)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    _turn_ends(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    pw.settle()
    assert "racetext: reply OK" in pw.bodies()


# -- covered by a hook prompt, then back ----------------------------------------------------

def _covered_then_back(w, *, notice: bool):
    """A held message is covered by an ordinary permission prompt; that
    prompt is answered; Claude Code redraws the held message (a new
    opening: waiting / permission prompt, a newer statusAt)."""
    _carded_mid_turn(w)
    w.hook("PermissionRequest", tool_name="Bash",
           tool_input={"command": "make", "description": "make"}, tool_use_id="toolu_9")
    w.scan()
    w.hook("PostToolUse", tool_name="Bash",
           tool_input={"command": "make", "description": "make"},
           tool_response={"stdout": "ok"}, tool_use_id="toolu_9")
    w.clock.advance(3)
    w.status_at = w.waiting(ago=0.5, waiting_for="permission prompt")
    w.scan()
    if notice:
        w.clock.advance(6)
        w.notice()


def test_covered_first_card_closed_as_covered(pw):
    _covered_then_back(pw, notice=True)
    assert _has(pw, COVERED)


def test_covered_message_back_with_notice_gets_new_card(pw):
    _covered_then_back(pw, notice=True)
    assert len(pw.cards()) == 2


def test_covered_message_back_new_card_has_two_buttons(pw):
    _covered_then_back(pw, notice=True)
    assert pw.labels(pw.cards()[-1]) == ["Deliver", "Decline"]


def test_covered_message_back_new_card_deliver_types_keys(pw):
    _covered_then_back(pw, notice=True)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert pw.keys() == [DOWN, ENTER]


def test_covered_message_back_old_card_types_nothing(pw):
    _covered_then_back(pw, notice=True)
    first = pw.cards()[0]
    pw.tap("Deliver", card=first)
    assert pw.keys() == []


def test_covered_message_back_without_notice_sends_no_card(pw):
    """design.md Risks (iteration 3): a covered message that reappears
    without a fresh recognisable notice and no held line timed to it is
    not recognised: what the covered one left is no evidence."""
    _covered_then_back(pw, notice=False)
    for _ in range(8):
        pw.clock.advance(2)
        _keep_record(pw)
        pw.scan()
    assert len(pw.cards()) == 1
    assert pw.keys() == []


def test_covered_message_back_session_status_not_interactive(pw):
    _covered_then_back(pw, notice=True)
    assert pw.sess.status is not Status.INTERACTIVE


# -- parse_held_line: every documented key ---------------------------------------------------

def test_parse_bare_held_line_has_all_four_keys():
    parsed = peer_hold.parse_held_line("Held peer message")
    assert set(parsed or {}) >= {"address", "verified_pid", "claimed_name", "preview"}


def test_parse_bare_held_line_pid_none():
    assert peer_hold.parse_held_line("Held peer message")["verified_pid"] is None


def test_parse_bare_held_line_preview_empty_string():
    assert peer_hold.parse_held_line("Held peer message")["preview"] == ""
