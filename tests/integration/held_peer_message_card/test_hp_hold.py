"""Black-box rows for messages sent while the held-message dialog is up
(design.md success criterion 4, plus 6's "a message in the pre-hook window
is held"): nothing is typed into the dialog, idle or mid-turn, from the
moment the record shows it; the message gets 👀 and one notice per person;
it reaches Claude after the dialog closes; a busy record (no dialog) still
types at once."""

from __future__ import annotations

from aipager.state import Status
from tests.integration.held_peer_message_card.conftest import ENTER
from tests.resume_dialog_kit import NAME, USER

PEER_HELD_NOTICE = "A message from another session is waiting for your answer."
TERMINAL_NOTICE = "Claude is waiting for an answer in the terminal."


def _eyes(w) -> bool:
    return any("👀" in repr(c) for c in w.bot._react.await_args_list)


def _busy(w):
    w.bot.registry.transition(NAME, Status.BUSY)


def _busy_record(w):
    w.record(status="busy", statusUpdatedAt=int(w.clock.wall * 1000))


def _carded(w):
    w.draw()
    w.scan()
    w.notice()


def _settle_busy(w):
    """Mid-turn: the dialog closed, the record is busy again."""
    from aipager import term_dialog
    _busy_record(w)
    w.scan()
    w.clock.advance(term_dialog.ANSWER_SETTLE_SECONDS + 0.5)
    _busy_record(w)
    w.scan()


# -- idle -----------------------------------------------------------------------------------

def test_idle_message_with_card_types_nothing(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    assert pw.writes == []


def test_idle_message_with_card_gets_eyes(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    assert _eyes(pw)


def test_idle_message_with_card_peer_notice(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    assert any(PEER_HELD_NOTICE in t for t in pw.texts())


def test_idle_two_messages_one_notice(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "one", msg_id=10)
    pw.send(mk_update, "two", msg_id=11)
    assert sum(PEER_HELD_NOTICE in t for t in pw.texts()) == 1


def test_idle_message_released_after_close(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    pw.settle()
    assert pw.bodies() == ["hello there"]


def test_idle_message_not_released_while_open(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    for _ in range(3):
        pw.clock.advance(5)
        pw.scan()
    assert pw.writes == []


def test_idle_message_released_after_decline(pw, mk_update):
    _carded(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    from tests.resume_dialog_kit import ESC
    pw.close_on(ESC)
    pw.tap("Decline")
    pw.settle()
    assert pw.bodies() == ["hello there"]


def test_idle_message_before_notice_types_nothing(pw, mk_update):
    """The pre-hook window: the record shows the dialog, no Notification yet."""
    pw.draw(held=False)
    pw.scan()
    pw.send(mk_update, "hello there", msg_id=10)
    assert pw.writes == []


def test_idle_message_before_notice_terminal_notice(pw, mk_update):
    pw.draw(held=False)
    pw.scan()
    pw.send(mk_update, "hello there", msg_id=10)
    assert any(TERMINAL_NOTICE in t for t in pw.texts())


def test_message_with_held_line_before_notice_sends_card(pw, mk_update):
    """The transcript already names the dialog: the card goes out with the hold."""
    pw.draw(held=True)
    pw.scan()
    pw.send(mk_update, "hello there", msg_id=10)
    assert len(pw.cards()) == 1


def test_message_before_any_scan_types_nothing(pw, mk_update):
    """The dialog drew just now: no monitor tick has seen it yet."""
    pw.draw(held=False, ago=0.2)
    pw.send(mk_update, "hello there", msg_id=10)
    assert pw.writes == []


# -- mid-turn (the live race) ---------------------------------------------------------------

def test_busy_message_with_waiting_record_types_nothing(pw, mk_update):
    _busy(pw)
    pw.draw(held=False)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    assert pw.writes == []


def test_busy_message_with_waiting_record_no_enter(pw, mk_update):
    _busy(pw)
    pw.draw(held=False)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    assert ENTER not in pw.writes


def test_busy_message_with_waiting_record_gets_eyes(pw, mk_update):
    _busy(pw)
    pw.draw(held=False)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    assert _eyes(pw)


def test_busy_message_with_card_peer_notice(pw, mk_update):
    _busy(pw)
    _carded(pw)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    assert any(PEER_HELD_NOTICE in t for t in pw.texts())


def test_busy_held_message_released_after_close(pw, mk_update):
    _busy(pw)
    _carded(pw)
    pw.send(mk_update, "racetext: reply OK", msg_id=10)
    _settle_busy(pw)
    assert "racetext: reply OK" in pw.bodies()


def test_busy_message_with_busy_record_typed(pw, mk_update):
    """No dialog: a mid-turn message is typed as before."""
    _busy(pw)
    _busy_record(pw)
    pw.send(mk_update, "hello there", msg_id=10)
    assert pw.bodies() == ["hello there"]


def test_busy_dialog_open_record_does_not_hold(pw, mk_update):
    """A mid-turn "dialog open" record (a panel) is not this dialog."""
    _busy(pw)
    pw.waiting(ago=1.5, waiting_for="dialog open")
    pw.send(mk_update, "hello there", msg_id=10)
    assert pw.bodies() == ["hello there"]


def test_idle_dialog_drawn_while_typing_no_enter(pw, mk_update):
    """The dialog draws between the first piece and the Enter."""
    pw.idle()

    def on_write(data):
        if b"hello there" in data:
            pw.draw(held=False, ago=0.05)
            pw.on_write = None
    pw.on_write = on_write
    pw.send(mk_update, "hello there", msg_id=10)
    assert ENTER not in pw.writes


def test_other_user_message_gets_own_notice(spw, mk_update):
    from aipager.scope import Member, Scope
    from tests.resume_dialog_kit import CHAT_ID
    spw.bot.scopes = [Scope(chat_id=CHAT_ID, kind="group", label="team", members=(
        Member(id=USER, label="alice", role="owner"),
        Member(id=777001, label="bob", role="owner"),
    ))]
    _carded(spw)
    spw.send(mk_update, "one", msg_id=10)
    spw.send(mk_update, "two", msg_id=11, user_id=777001)
    assert sum(PEER_HELD_NOTICE in t for t in spw.texts()) == 2
