"""Claude Code's held message from another session, the chat side
(aipager/bot/peer_hold_card.py): one card per opening with who sent it and
a preview as Claude Code shows them, exactly two buttons (Deliver = Down
then Enter under one write-lock hold, Decline = Escape, never "always"),
each key only while the record still shows the dialog, and the card
closing to what happened without touching the session's status. Every
terminal write is captured (exact bytes)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import audit, peer_hold, term_dialog
from aipager.bot import peer_hold_card as card
from aipager.bot import session_parity
from aipager.dtach import inject
from aipager.state import Status
from tests.peer_hold_kit import (
    CHAT_ID, DOWN, EN, ENTER, ESC, SENDER_PID, PeerWorld,
)
from tests.resume_dialog_kit import LABEL, NAME, buttons


@pytest.fixture
def w(mk_bot, monkeypatch, tmp_path, run_async):
    world = PeerWorld(mk_bot, monkeypatch, tmp_path, run_async)
    yield world
    world.close()


@pytest.fixture
def audits(monkeypatch):
    seen = []
    monkeypatch.setattr(audit, "append", lambda **kw: seen.append(kw) or True)
    return seen


def _verbs(markup):
    return [cb.rsplit(":", 1)[-1] for _text, cb in buttons(markup)]


# ---- the card ------------------------------------------------------------------------

def test_card_sent_once_with_sender_and_preview(w):
    w.sender_session()
    w.peer_open(body="please run the tests")
    sent = w.sent()
    assert len(sent) == 1
    text = sent[0]["text"]
    assert text.startswith(EN.html(card.CARD_TITLE, session=LABEL))
    assert EN.html(card.FROM_SESSION_NAMED, sender=card.Command("frontend2"),
                   claimed=card.Command("proj-fb")) in text
    assert EN.html(card.PREVIEW, preview="please run the tests") in text
    assert sent[0]["chat_id"] == CHAT_ID
    # The Notification again, the monitor's scans: nothing more.
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    w.scan()
    assert len(w.sent()) == 1
    assert w.sess.term_dialog["card"] == (CHAT_ID, 900)


def test_keyboard_only_deliver_and_decline(w):
    w.peer_open()
    markup = w.sent()[0]["reply_markup"]
    epoch = w.sess.term_dialog["epoch"]
    assert [t for t, _cb in buttons(markup)] == [EN.text(card.BTN_DELIVER),
                                                 EN.text(card.BTN_DECLINE)]
    assert _verbs(markup) == [f"pdlv{epoch}", f"pdcl{epoch}"]


def test_card_without_held_line(w):
    """Nothing in the transcript: no sender and no preview line are made
    up; the card says the message could not be read."""
    w.perm_waiting(ago=1.0)
    w.scan()
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    text = w.sent()[0]["text"]
    assert text == "\n\n".join([EN.html(card.CARD_TITLE, session=LABEL),
                                EN.html(card.NO_PREVIEW), EN.html(card.HINT)])


def test_card_claimed_name_only_without_a_pid_match(w):
    w.peer_open()                      # verified pid 4200, no such session here
    text = w.sent()[0]["text"]
    assert EN.html(card.FROM_CLAIMED, claimed=card.Command("proj-fb")) in text
    assert "frontend2" not in text


def test_card_address_when_no_name(w):
    w.peer_open(name=None, pid=None)
    text = w.sent()[0]["text"]
    assert EN.html(card.FROM_ADDRESS,
                   address=card.Command(f"uds:/tmp/cc-socks/{SENDER_PID}.sock")) in text


def test_content_found_on_third_read(w):
    """The held line reaches the disk after the Notification looks: read
    again, a bounded number of times."""
    at = w.perm_waiting(ago=1.0)
    w.scan()

    def on_sleep(n):
        if n == 2:
            w.held(at=at, body="late line")
    w.on_sleep = on_sleep
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert len(w.sleeps) == 2
    assert EN.html(card.PREVIEW, preview="late line") in w.sent()[0]["text"]


def test_content_retry_bounded(w):
    w.perm_waiting(ago=1.0)
    w.scan()
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert w.sleeps == [peer_hold.PEER_CONTENT_POLL] * (peer_hold.PEER_CONTENT_TRIES - 1)
    assert len(w.sleeps) <= 3
    assert len(w.sent()) == 1


# ---- what a tap types -------------------------------------------------------------------

def test_deliver_writes_down_then_enter(w, audits):
    """Through the dispatcher, as a real tap: Down, then Enter, the record
    read right before each, under one hold of the write lock."""
    w.peer_open()
    epoch = w.sess.term_dialog["epoch"]
    locked = []
    real = card._still_open

    async def watched(sess, cur):
        locked.append(inject._write_lock(NAME).locked())
        return await real(sess, cur)
    w.mp.setattr(card, "_still_open", watched)
    w.closes_on(ENTER, deliver=True)
    query = w.query()
    update = MagicMock()
    update.effective_chat.id = CHAT_ID
    handled = w.run_async(session_parity.handle_callback(
        w.bot, update, query, NAME, f"pdlv{epoch}"))
    assert handled is True
    assert w.writes == [DOWN, ENTER]
    assert locked[:2] == [True, True]
    assert not w.sess.terminal_dialog_open()
    assert w.toasts(query) == [EN.text(card.TOAST_DELIVERED, session=LABEL)]
    assert [a["action"] for a in audits] == ["deliver_peer_message"]
    assert audits[0]["denied"] is False and audits[0]["via"] == "peer_hold_card"
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_DELIVERED, session=LABEL)
    assert w.edits()[-1]["reply_markup"] is None


def test_record_changes_after_down_no_enter(w):
    """Answered in the terminal right after the Down: the Enter is not
    written (it would land on whatever comes next)."""
    w.peer_open()
    w.closes_on(DOWN)
    query = w.ptap("pdlv")
    assert w.writes == [DOWN]
    assert not w.sess.terminal_dialog_open()
    assert w.toasts(query) == [EN.text(card.TOAST_CLOSED)]


def test_decline_writes_escape_only(w, audits):
    w.peer_open()
    w.closes_on(ESC)
    query = w.ptap("pdcl")
    assert w.writes == [ESC]
    assert w.toasts(query) == [EN.text(card.TOAST_DECLINED, session=LABEL)]
    assert audits[0]["action"] == "decline_peer_message" and audits[0]["denied"] is True
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_DECLINED, session=LABEL)


def test_deliver_refused_when_closed(w):
    w.peer_open()
    w.idle(ago=0.0)                   # answered in the terminal, not seen yet
    query = w.ptap("pdlv")
    assert w.writes == []
    assert w.toasts(query) == [EN.text(card.TOAST_CLOSED)]
    assert not w.sess.terminal_dialog_open()


def test_deliver_refused_when_new_opening(w):
    w.peer_open()
    w.clock.advance(3.0)
    w.perm_waiting(ago=0.2)           # the next dialog, not seen yet
    w.ptap("pdlv")
    assert w.writes == []


def test_deliver_refused_when_interactive(w):
    w.peer_open()
    w.sess.status = Status.INTERACTIVE  # a hook-told prompt on top
    w.ptap("pdlv")
    assert w.writes == []


def test_deliver_refused_when_other_waitingfor(w):
    w.peer_open()
    w.record(status="waiting", waitingFor="dialog open",
             statusUpdatedAt=int(w.status_at() * 1000))
    query = w.ptap("pdlv")
    assert w.writes == []
    assert w.toasts(query) == [EN.text(card.TOAST_FAILED)]


def test_deliver_refused_when_ended(w):
    """The session's claude went (its end not handled yet): no key."""
    w.peer_open()
    w.sess.status = Status.GONE
    w.ptap("pdlv")
    assert w.writes == []


def test_deliver_works_mid_turn(w):
    """The dialog draws while Claude works: the card answers it all the
    same, and the session stays busy."""
    w.peer_open(busy=True)
    w.closes_on(ENTER, deliver=True)
    w.ptap("pdlv")
    assert w.writes == [DOWN, ENTER]
    assert w.sess.status is Status.BUSY


def test_second_deliver_after_partial_refused_decline_works(w, monkeypatch):
    """Down went in, the Enter's write failed: focus may be on Deliver or
    not. Deliver is not tried again; Decline (Escape) still works."""
    w.peer_open()
    calls = []

    async def run(args, stdin=b"", timeout=5):
        calls.append(bytes(stdin))
        w.writes.append(bytes(stdin))
        return (bytes(stdin) != ENTER), ""
    monkeypatch.setattr(inject, "_run", run)
    query = w.ptap("pdlv")
    assert w.writes == [DOWN, ENTER]
    assert w.toasts(query) == [EN.text(card.TOAST_DELIVER_TERMINAL)]
    assert w.sess.term_dialog["deliver_partial"] is True
    query = w.ptap("pdlv")
    assert w.writes == [DOWN, ENTER]
    assert w.toasts(query) == [EN.text(card.TOAST_DELIVER_TERMINAL)]
    w.closes_on(ESC)
    monkeypatch.setattr(inject, "_run", lambda *a, **k: _ok(w, k.get("stdin", b"")))
    w.ptap("pdcl")
    assert w.writes == [DOWN, ENTER, ESC]


async def _ok(w, stdin):
    w.writes.append(bytes(stdin))
    if w.on_write is not None:
        w.on_write(bytes(stdin))
    return True, ""


def test_old_epoch_tap_no_keys(w):
    w.peer_open()
    epoch = w.sess.term_dialog["epoch"]
    query = w.ptap("pdlv", epoch=epoch - 1)
    assert w.writes == []
    assert w.toasts(query) == [EN.text(card.TOAST_CLOSED)]
    query.edit_message_reply_markup.assert_awaited()


def test_tap_on_unrecognised_opening_types_nothing(w):
    """A permission dialog no hook tells of, not known as the held message
    (an ordinary prompt before its hook): a forged tap does nothing."""
    w.perm_waiting(ago=1.0)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN
    pressed = []

    async def press(*a, **k):
        pressed.append(a)
        return 0
    w.mp.setattr(inject, "press_keys_in_dialog", press)
    query = w.ptap("pdlv")
    assert pressed == [], "refused before any key was tried"
    assert w.writes == []
    assert w.toasts(query) == [EN.text(card.TOAST_CLOSED)]


def test_still_open_needs_the_held_message_kind(w):
    """The check under the write lock: the same opening on record, but not
    recognised as the held message, is not open for its keys."""
    cur = w.peer_open()
    assert w.run_async(card._still_open(w.sess, cur)) is True
    cur["kind"] = term_dialog.PERMISSION_UNKNOWN
    assert w.run_async(card._still_open(w.sess, cur)) is False


def test_concurrent_taps_one_press(w):
    w.peer_open()
    epoch = w.sess.term_dialog["epoch"]
    q1, q2 = w.query(), w.query()

    async def both():
        await asyncio.gather(
            card.handle_tap(w.bot, MagicMock(), q1, w.sess, "pdcl", epoch, CHAT_ID, 1, EN, EN),
            card.handle_tap(w.bot, MagicMock(), q2, w.sess, "pdcl", epoch, CHAT_ID, 1, EN, EN))
    w.run_async(both())
    assert w.writes == [ESC]
    assert EN.text(card.TOAST_ANSWERING) in w.toasts(q2)


def test_press_keys_in_dialog_refuses_gated_and_unknown(w):
    async def yes():
        return True
    for keys in (("Down", "KillAgents"), ("Down", "1"), ()):
        assert w.run_async(inject.press_keys_in_dialog(NAME, keys, yes)) == 0
    assert w.writes == []
    assert w.run_async(inject.press_keys_in_dialog(NAME, ("Down", "Enter"), yes)) == 2
    assert w.writes == [DOWN, ENTER]


def test_deliver_waits_the_gap_between_down_and_enter(w):
    """Live: Claude Code needs the redraw after the Down before the Enter
    picks the focused row. The gap (through the ``_key_gap_sleep`` seam)
    sits between the two writes, once."""
    events = []

    async def gap(seconds):
        events.append(("gap", seconds))
    w.mp.setattr(inject, "_key_gap_sleep", gap)
    w.on_write = lambda data: events.append(("write", data))

    async def yes():
        return True
    assert w.run_async(inject.press_keys_in_dialog(NAME, ("Down", "Enter"), yes)) == 2
    assert events == [("write", DOWN), ("gap", inject.DIALOG_KEY_GAP), ("write", ENTER)]
    assert inject.DIALOG_KEY_GAP == 0.2


def test_press_keys_in_dialog_check_raising_is_closed(w):
    async def boom():
        raise RuntimeError("record unreadable")
    assert w.run_async(inject.press_keys_in_dialog(NAME, ("Down", "Enter"), boom)) == 0
    assert w.writes == []


# ---- outcomes -------------------------------------------------------------------------

def test_delivered_unconfirmed_without_released_line(w):
    """Deliver closed the dialog, but nothing in the transcript shows the
    message reached Claude: the card does not claim it did."""
    w.peer_open()
    w.closes_on(ENTER)                # no released line
    w.ptap("pdlv")
    w.sleeps.clear()
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_UNCONFIRMED, session=LABEL)
    assert len(w.sleeps) == peer_hold.PEER_CONFIRM_TRIES - 1


def test_terminal_close_delivered_vs_answered(w):
    w.peer_open()
    w.idle(ago=0.0)
    w.released()
    w.scan()
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_TERMINAL_DELIVERED, session=LABEL)
    # The next one, declined in the terminal: no released line after it.
    w.clock.advance(30.0)
    w.peer_open()
    w.idle(ago=0.0)
    w.scan()
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_TERMINAL, session=LABEL)


def test_decline_on_idle_keeps_idle_no_busy_edit(w):
    """The answer never moves the session's status, and no busy card is
    edited or started (the generic card's Allow left a stale Working)."""
    w.peer_open()
    w.closes_on(ESC)
    w.bot._inline_prompt_answered = AsyncMock()
    w.ptap("pdcl")
    w.flush()
    assert w.sess.status is Status.IDLE
    w.bot._inline_prompt_answered.assert_not_awaited()
    w.bot._edit_busy_rich.assert_not_awaited()
    w.bot._send_busy_and_animate.assert_not_awaited()
    assert all(e["text"] == EN.html(card.CLOSED_DECLINED, session=LABEL) for e in w.edits())


def test_card_closed_on_session_end(w):
    w.peer_open()
    w.bot.registry.transition(NAME, Status.GONE)
    w.run_async(w.bot.notify(w.sess, "dialog_hold_settle", {}))
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_ENDED, session=LABEL)
    assert w.edits()[-1]["reply_markup"] is None
