"""Black-box rows for the card's taps and outcomes (design.md success
criteria 2, 3 and 5): Deliver types Down then Enter, Decline types Escape,
both only while the record still shows the same opening and only for a
role with the Allow/Deny right; stale, repeated or concurrent taps type
nothing more; the card ends in a clear outcome with its buttons gone, the
session's status untouched, and an audit record of the answer."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

from aipager.dtach import inject
from aipager.state import Status
from tests.integration.held_peer_message_card.conftest import DOWN, ENTER, RO_USER, released_entry
from tests.resume_dialog_kit import ESC, NAME

DELIVERED = "the message from another session was delivered to Claude"
DECLINED = "the message from another session was declined, and the sender was told"
UNCONFIRMED = "aipager could not confirm that Claude received the message"
TERMINAL_DELIVERED = "the message from another session was delivered from the terminal"
TERMINAL = "the message from another session was answered in the terminal"
COVERED = "another prompt opened on top of the message from another session"
ENDED = "the session ended before the message from another session was answered"
CLOSED_TOAST = "This message is no longer waiting for an answer."


def _opened(w, **kw):
    w.draw(**kw)
    w.scan()
    w.notice()


def _has(w, needle) -> bool:
    return any(needle in t for t in w.edits())


# -- the keys ------------------------------------------------------------------------------

def test_deliver_types_down_then_enter(pw):
    _opened(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert pw.keys() == [DOWN, ENTER]


def test_decline_types_escape_only(pw):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert pw.keys() == [ESC]


def test_deliver_mid_turn_types_down_then_enter(pw):
    pw.bot.registry.transition(NAME, Status.BUSY)
    _opened(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert pw.keys() == [DOWN, ENTER]


def test_deliver_toast(pw):
    _opened(pw)
    pw.close_on(ENTER, released=True)
    q = pw.tap("Deliver")
    assert "Delivered to frontend." in pw.toasts(q)


def test_decline_toast(pw):
    _opened(pw)
    pw.close_on(ESC)
    q = pw.tap("Decline")
    assert "Declined in frontend." in pw.toasts(q)


# -- outcomes ------------------------------------------------------------------------------

def test_deliver_confirmed_edits_card_delivered(pw):
    _opened(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert _has(pw, DELIVERED)


def test_deliver_unconfirmed_edits_card_unconfirmed(pw):
    _opened(pw)
    pw.close_on(ENTER, released=False)
    pw.tap("Deliver")
    assert _has(pw, UNCONFIRMED)


def test_deliver_unconfirmed_never_claims_delivered(pw):
    _opened(pw)
    pw.close_on(ENTER, released=False)
    pw.tap("Deliver")
    assert not _has(pw, DELIVERED)


def test_decline_edits_card_declined(pw):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert _has(pw, DECLINED)


def test_decline_outcome_has_no_buttons(pw):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    calls = (pw.bot._app.bot.edit_message_text.await_args_list
             + [c for q in pw.queries for c in q.edit_message_text.await_args_list])
    final = [c for c in calls if DECLINED in str(c.kwargs.get("text") or c.args)]
    assert final and final[-1].kwargs.get("reply_markup") is None


def test_answered_in_terminal_edits_card(pw):
    _opened(pw)
    pw.settle()
    assert _has(pw, TERMINAL)


def test_delivered_from_terminal_edits_card(pw):
    _opened(pw)
    pw.lines(released_entry(pw.clock.wall))
    pw.settle()
    assert _has(pw, TERMINAL_DELIVERED)


def test_hook_prompt_on_top_closes_card_as_covered(pw):
    pw.bot.registry.transition(NAME, Status.BUSY)
    _opened(pw)
    pw.hook("PermissionRequest", tool_name="Bash",
            tool_input={"command": "make", "description": "make"}, tool_use_id="toolu_1")
    pw.scan()
    assert _has(pw, COVERED)


def test_session_gone_closes_card_as_ended(pw):
    _opened(pw)

    async def none_live():
        return []
    pw.mp.setattr("aipager.dtach.inject.list_sessions", none_live)
    pw.mp.setattr("aipager.dtach.inject.is_alive", AsyncMock(return_value=False))
    pw.bot.registry.transition(NAME, Status.GONE)
    pw.run(pw.monitor._scan())
    assert _has(pw, ENDED)


# -- status untouched, no stale Working ---------------------------------------------------

def test_decline_on_idle_keeps_idle(pw):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert pw.sess.status == Status.IDLE


def test_deliver_on_idle_keeps_idle(pw):
    _opened(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert pw.sess.status == Status.IDLE


def test_decline_starts_no_busy_card(pw):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert pw.bot._send_busy_and_animate.await_count == 0


def test_decline_mid_turn_keeps_busy(pw):
    pw.bot.registry.transition(NAME, Status.BUSY)
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert pw.sess.status == Status.BUSY


def test_no_working_edit_on_decline(pw):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert not any("(working)" in t for t in pw.edits() + pw.texts())


# -- audit ---------------------------------------------------------------------------------

def _audit(tmp_path):
    p = tmp_path / "audit.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def test_deliver_writes_audit_record(pw, tmp_path):
    _opened(pw)
    pw.close_on(ENTER, released=True)
    pw.tap("Deliver")
    assert any(r.get("action") == "deliver_peer_message" and r.get("via") == "peer_hold_card"
               for r in _audit(tmp_path))


def test_decline_writes_audit_record(pw, tmp_path):
    _opened(pw)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert any(r.get("action") == "decline_peer_message" and r.get("via") == "peer_hold_card"
               for r in _audit(tmp_path))


def test_notice_alone_writes_no_denied_audit(pw, tmp_path):
    """Nothing answers the dialog by itself (no rule auto-deny)."""
    _opened(pw)
    assert not any("den" in str(r.get("action", "")) or "decline" in str(r.get("action", ""))
                   for r in _audit(tmp_path))


# -- the role gate -------------------------------------------------------------------------

def test_owner_deliver_types_keys(spw):
    _opened(spw)
    spw.close_on(ENTER, released=True)
    spw.tap("Deliver")
    assert spw.keys() == [DOWN, ENTER]


def test_read_only_deliver_types_nothing(spw):
    _opened(spw)
    spw.tap("Deliver", user_id=RO_USER)
    assert spw.keys() == []


def test_read_only_decline_types_nothing(spw):
    _opened(spw)
    spw.tap("Decline", user_id=RO_USER)
    assert spw.keys() == []


def test_read_only_tap_leaves_card_open(spw):
    _opened(spw)
    spw.tap("Deliver", user_id=RO_USER)
    assert spw.sess.term_dialog is not None


# -- stale, closed, repeated taps ----------------------------------------------------------

def test_tap_after_terminal_answer_types_nothing(pw):
    _opened(pw)
    card = pw.cards()[-1]
    pw.settle()
    pw.tap("Decline", card=card)
    assert pw.keys() == []


def test_tap_after_terminal_answer_closed_toast(pw):
    _opened(pw)
    card = pw.cards()[-1]
    pw.settle()
    q = pw.tap("Deliver", card=card)
    assert CLOSED_TOAST in pw.toasts(q)


def test_old_card_on_new_opening_types_nothing(pw):
    _opened(pw)
    old = pw.cards()[-1]
    pw.settle()
    pw.clock.advance(5)
    _opened(pw)
    pw.tap("Deliver", card=old)
    assert pw.keys() == []


def test_new_opening_sends_new_card(pw):
    _opened(pw)
    pw.settle()
    pw.clock.advance(5)
    _opened(pw)
    assert len(pw.cards()) == 2


def test_record_changed_before_tap_types_nothing(pw):
    """The record now shows another opening than the card's (new statusAt)."""
    _opened(pw)
    pw.waiting(ago=0.0, waiting_for="permission prompt")
    pw.tap("Deliver")
    assert pw.keys() == []


def test_record_other_waiting_kind_types_nothing(pw):
    _opened(pw)
    at = pw.status_at
    pw.record(status="waiting", waitingFor="dialog open", statusUpdatedAt=int(at * 1000))
    pw.tap("Deliver")
    assert pw.keys() == []


def test_record_closes_after_down_no_enter(pw):
    _opened(pw)

    def on_write(data):
        if data == DOWN:
            pw.idle(ago=0.0)
            pw.on_write = None
    pw.on_write = on_write
    pw.tap("Deliver")
    assert pw.keys() == [DOWN]


def test_second_deliver_after_partial_types_nothing(pw):
    _opened(pw)

    async def run(args, stdin=b"", timeout=5):
        pw.writes.append(bytes(stdin))
        return (bytes(stdin) != ENTER), ""
    pw.mp.setattr(inject, "_run", run)
    pw.tap("Deliver")
    pw.writes.clear()
    pw.tap("Deliver")
    assert pw.keys() == []


def test_second_deliver_after_partial_toast(pw):
    _opened(pw)

    async def run(args, stdin=b"", timeout=5):
        pw.writes.append(bytes(stdin))
        return (bytes(stdin) != ENTER), ""
    pw.mp.setattr(inject, "_run", run)
    pw.tap("Deliver")
    q = pw.tap("Deliver")
    assert "Couldn't deliver it from here. Deliver it in the terminal, or tap Decline." \
        in pw.toasts(q)


def test_decline_after_partial_deliver_types_escape(pw):
    _opened(pw)

    async def run(args, stdin=b"", timeout=5):
        pw.writes.append(bytes(stdin))
        return (bytes(stdin) != ENTER), ""
    pw.mp.setattr(inject, "_run", run)
    pw.tap("Deliver")
    pw.writes.clear()
    pw.close_on(ESC)
    pw.tap("Decline")
    assert pw.keys() == [ESC]


def test_concurrent_deliver_taps_type_once(pw):
    _opened(pw)
    pw.close_on(ENTER, released=True)

    async def slow_run(args, stdin=b"", timeout=5):
        for _ in range(3):
            await asyncio.sleep(0)
        pw.writes.append(bytes(stdin))
        if pw.on_write is not None:
            pw.on_write(bytes(stdin))
        return True, ""
    pw.mp.setattr(inject, "_run", slow_run)
    card = pw.cards()[-1]
    data = pw.callback(card, "Deliver")
    def update():
        q = MagicMock()
        q.data = data
        q.from_user = MagicMock(id=12345)
        q.message = MagicMock()
        q.message.chat = MagicMock(id=-1001)
        q.message.chat_id = -1001
        q.message.message_id = card["message_id"]
        q.message.text = str(card.get("text"))
        q.answer = AsyncMock()
        q.edit_message_text = AsyncMock()
        q.edit_message_reply_markup = AsyncMock()
        u = MagicMock()
        u.callback_query = q
        u.effective_chat = q.message.chat
        u.effective_user = q.from_user
        u.message = None
        return u

    async def both():
        await asyncio.gather(pw.bot._handle_callback(update(), MagicMock()),
                             pw.bot._handle_callback(update(), MagicMock()))
    pw.run(both())
    assert pw.keys() == [DOWN, ENTER]


def test_card_without_preview_still_answers(pw):
    _opened(pw, held=False)
    pw.close_on(ESC)
    pw.tap("Decline")
    assert pw.keys() == [ESC]
