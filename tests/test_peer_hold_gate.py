"""Claude Code's held message from another session, the typing side: a
permission dialog on record that no hook tells of is a terminal dialog
(``term_dialog.PERMISSION_UNKNOWN``), watched while Claude works too, so a
Telegram message is held instead of typed into it (typed, its Enter
answered the dialog as Deny and the message was lost: live, 2026-11-30).
Three looks: the monitor's scan, the look right before typing, and the
record probe under the write lock before the first piece and the Enter."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from aipager import claude_jobs, peer_hold, term_dialog
from aipager.bot import peer_hold_card as card
from aipager.bot import resume_dialog
from aipager.bot.handlers import HELD_PEER_MESSAGE, HELD_TERMINAL
from aipager.dtach import inject
from aipager.state import Status
from tests.peer_hold_kit import EN, ENTER, PeerWorld
from tests.resume_dialog_kit import CHAT_ID, LABEL, NAME


@pytest.fixture
def w(mk_bot, monkeypatch, tmp_path, run_async):
    world = PeerWorld(mk_bot, monkeypatch, tmp_path, run_async)
    yield world
    world.close()


def _texts(w):
    return [s.get("text") for s in w.sent()]


# ---- the kind -------------------------------------------------------------------------

def test_permission_record_is_its_own_kind(w):
    w.perm_waiting(ago=1.0)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN


def test_permission_record_after_write_sends_no_note(w, monkeypatch):
    """A permission dialog no hook tells of, opened right after aipager
    typed (a tool's dialog before its hook): no "waiting on a question in
    its terminal" note (live run 2 sent one for the held message)."""
    monkeypatch.setitem(inject._LAST_WRITE_AT, NAME, w.clock.mono - 4.0)
    w.perm_waiting(ago=1.4)
    w.scan()
    w.clock.advance(5.0)
    w.scan()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN
    assert w.sent() == []
    assert term_dialog.card_due_in(w.sess, w.clock.wall) is None
    # The rule itself, not only what the bot does with it.
    assert not term_dialog.card_due(w.sess, w.clock.wall)


def test_resume_card_never_drawn_for_a_permission_opening(w):
    """Even asked directly, the resume-dialog card module sends nothing for
    a permission dialog no hook tells of (its own card, or none)."""
    w.perm_waiting(ago=1.4)
    w.scan()
    w.run_async(resume_dialog.ensure_card(w.bot, w.sess))
    assert w.sent() == []
    assert not w.sess.term_dialog["told"]


# ---- G7-G10: while Claude works --------------------------------------------------------

def test_busy_permission_record_opens(w):
    w.busy()
    w.perm_waiting(ago=1.0)
    w.scan()
    assert w.sess.terminal_dialog_open()
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN
    assert w.sent() == []


def test_busy_dialog_open_record_ignored(w):
    """A busy session's ``dialog open`` record (a panel open over the
    running turn) holds nothing: only the permission record does."""
    w.busy()
    w.waiting(ago=1.0)
    w.scan()
    assert not w.sess.terminal_dialog_open()


def test_busy_with_pending_permission_no_opening_generic_card_kept(w):
    """A tool's dialog its PermissionRequest told of: the hook's prompt,
    not a terminal dialog."""
    w.busy()
    perm = {"tool_info": {"name": "Bash"}}
    w.sess.pending_permission = perm
    w.perm_waiting(ago=1.0)
    w.scan()
    assert not w.sess.terminal_dialog_open()
    assert w.sess.pending_permission is perm


def test_peer_opening_survives_busy(w):
    """The held message stays open while a turn runs (it was drawn at an
    idle prompt, and Claude starts working on something else)."""
    cur = w.peer_open()
    w.busy()
    w.scan()
    assert w.sess.term_dialog is cur


def test_unknown_opening_survives_busy_and_closes_on_record(w):
    w.busy()
    w.perm_waiting(ago=1.0)
    w.scan()
    cur = w.sess.term_dialog
    w.scan()
    assert w.sess.term_dialog is cur
    w.busy_record()
    w.scan()
    assert not w.sess.terminal_dialog_open()


def test_interactive_closes_peer_as_covered(w):
    w.peer_open()
    w.bot.registry.transition(NAME, Status.INTERACTIVE)
    w.scan()
    assert not w.sess.terminal_dialog_open()
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_COVERED, session=LABEL)


def test_hook_prompt_closes_unknown_silently(w):
    """An ordinary tool's dialog, seen before its hook: the hook's prompt
    takes over and nothing is said about the opening."""
    w.busy()
    w.perm_waiting(ago=1.0)
    w.scan()
    w.sess.pending_permission = {"tool_info": {"name": "Bash"}}
    w.scan()
    assert not w.sess.terminal_dialog_open()
    w.flush()
    assert w.sent() == [] and w.edits() == []


# ---- G11: the release ---------------------------------------------------------------------

def test_mid_turn_hold_released_after_close_not_backstop(w, mk_update):
    w.busy()
    w.busy_record(ago=5.0)
    w.perm_waiting(ago=1.0)
    w.scan()
    w.send(mk_update, "racetext", msg_id=41)
    assert w.typed() == []
    assert [e[0] for e in w.sess.pending_queue] == ["racetext"]
    # The dialog closes (answered in the terminal); Claude goes on working.
    w.clock.advance(1.0)
    w.busy_record()
    w.scan()
    assert not w.sess.terminal_dialog_open()
    assert w.bodies() == []
    w.clock.advance(term_dialog.ANSWER_SETTLE_SECONDS + 0.5)
    w.scan()
    assert w.bodies() == ["racetext"]
    assert w.sess.status is Status.BUSY


def _held_mid_turn(w, mk_update) -> float:
    """Claude works; a permission dialog no hook tells of is on record and
    a Telegram message is held for it. Returns the dialog's status time."""
    w.busy()
    w.busy_record(ago=5.0)
    at = w.perm_waiting(ago=1.0)
    w.scan()
    w.send(mk_update, "racetext", msg_id=41)
    assert w.typed() == [] and w.sess.terminal_dialog_open()
    return at


def test_mid_turn_hold_kept_while_record_still_waiting(w, mk_update):
    """G11c: the dialog gave way to a newer one Claude Code's record still
    shows (a panel, which a busy session does not watch): what was held
    stays held, however long, while the record says waiting."""
    _held_mid_turn(w, mk_update)
    w.clock.advance(1.0)
    w.waiting(ago=0.0)                       # "dialog open", a newer status time
    w.scan()
    w.clock.advance(term_dialog.ANSWER_SETTLE_SECONDS + 0.5)
    w.scan()
    assert w.bodies() == []
    # Control: the record moves on and it goes.
    w.clock.advance(1.0)
    w.busy_record()
    w.scan()
    assert w.bodies() == ["racetext"]


def test_mid_turn_hold_kept_while_record_older_than_dialog(w, mk_update):
    """G11d: a record not newer than the dialog (written before it, read
    late) does not say Claude moved past it: nothing is released on it."""
    at = _held_mid_turn(w, mk_update)
    # A hook-told prompt closes the opening; answered, Claude works again.
    w.sess.pending_permission = {"tool_info": {"name": "Bash"}}
    w.scan()
    assert not w.sess.terminal_dialog_open()
    w.sess.pending_permission = None
    w.record(status="busy", statusUpdatedAt=int((at - 2.0) * 1000))
    w.clock.advance(term_dialog.ANSWER_SETTLE_SECONDS + 0.5)
    w.scan()
    assert w.bodies() == []
    w.busy_record()
    w.scan()
    assert w.bodies() == ["racetext"]


def test_busy_panel_after_mid_turn_opening_opens_nothing(w, mk_update):
    """G8b: a mid-turn opening gives way to a busy session's "dialog open"
    record (an open panel): closed, and no opening for the panel (a busy
    session's panel is not a dialog aipager holds messages for)."""
    _held_mid_turn(w, mk_update)
    w.clock.advance(1.0)
    w.waiting(ago=0.0)
    w.scan()
    assert w.sess.term_dialog is None


# ---- the turn ends under the dialog (live, 2.1.328: the record keeps its status time) ----------

def test_turn_end_keeps_the_peer_opening_and_its_card(w):
    """Live (release harness phase 5): the turn's Stop leaves Claude Code's
    record as it was (waiting, "permission prompt", the draw's status
    time). The opening and its card stay; Deliver still works."""
    cur = w.peer_open(busy=True)
    w.bot.registry.transition(NAME, Status.IDLE)
    w.scan()
    w.clock.advance(10.0)
    w.scan()
    assert w.sess.term_dialog is cur
    w.flush()
    assert w.edits() == []
    w.closes_on(ENTER, deliver=True)
    w.ptap("pdlv")
    w.flush()
    assert w.edits()[-1]["text"] == EN.html(card.CLOSED_DELIVERED, session=LABEL)


def test_turn_end_before_notice_still_sends_the_card(w):
    """Live, the other order: Stop came before the Notification. The
    opening seen mid-turn is the one the notice names."""
    w.busy()
    w.busy_record(ago=5.0)
    at = w.perm_waiting(ago=1.0)
    w.held(at=at + 0.01)
    w.scan()
    cur = w.sess.term_dialog
    w.bot.registry.transition(NAME, Status.IDLE)
    w.scan()
    assert w.sess.term_dialog is cur
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert w.sess.term_dialog is cur and cur["kind"] == term_dialog.PEER_MESSAGE
    assert len([m for m in w.sent() if m.get("reply_markup") is not None]) == 1


# ---- G12, G32: the look right before typing ---------------------------------------------------

def _count_fresh(monkeypatch):
    reads = []
    real = term_dialog.fresh_record

    async def counted(sess):
        reads.append(sess.name)
        return await real(sess)
    monkeypatch.setattr(term_dialog, "fresh_record", counted)
    return reads


def test_busy_message_held_when_record_waiting(w, mk_update, monkeypatch):
    """The dialog drew after the monitor's last scan: the look right before
    typing reads the record (the record probe is off here, so this look
    alone holds it)."""
    monkeypatch.setattr(inject, "_record_probe", inject._never_on_record)
    reads = _count_fresh(monkeypatch)
    w.busy()
    w.perm_waiting(ago=0.5)
    w.send(mk_update, "racetext", msg_id=41)
    assert w.typed() == []
    assert w.sess.terminal_dialog_open()
    assert [e[0] for e in w.sess.pending_queue] == ["racetext"]
    assert reads == [NAME]


def test_busy_message_typed_when_record_busy(w, mk_update, monkeypatch):
    """An ordinary message while Claude works: typed as before, after one
    read of the claude's own record in the look, with no wait added."""
    reads = _count_fresh(monkeypatch)
    registry_reads = []
    monkeypatch.setattr(claude_jobs, "read_registry_async",
                        AsyncMock(side_effect=lambda: registry_reads.append(1) or []))
    w.busy()
    w.busy_record(ago=1.0)
    w.send(mk_update, "hello", msg_id=41)
    assert w.bodies() == ["hello"]
    assert reads == [NAME]
    assert registry_reads == []
    assert w.sleeps == []
    assert not w.sess.terminal_dialog_open()


def test_busy_look_needs_a_known_pid(w, mk_update, monkeypatch):
    reads = _count_fresh(monkeypatch)
    w.sess.claude_pid = 0
    w.busy()
    w.perm_waiting(ago=0.5)
    w.send(mk_update, "hello", msg_id=41)
    assert reads == []


# ---- G13-G15: the record probe ------------------------------------------------------------------

def _probe(monkeypatch, answers):
    calls = []

    async def probe(name):
        calls.append(name)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(inject, "_record_probe", probe)
    return calls


def test_record_probe_true_before_enter_no_cr_written(w, monkeypatch):
    calls = _probe(monkeypatch, [False, True])
    got = w.run_async(inject.send_text_and_enter(NAME, "hello there"))
    assert got is inject.DIALOG_WHILE_TYPING
    assert w.writes == [b"hello there"]
    assert ENTER not in w.writes
    assert calls == [NAME, NAME]
    assert inject._PENDING_WIPE[NAME] == len("hello there")


def test_record_probe_true_before_first_piece_types_nothing(w, monkeypatch):
    _probe(monkeypatch, [True])
    got = w.run_async(inject.send_text_and_enter(NAME, "hello there"))
    assert got is inject.DIALOG_BEFORE_TYPING
    assert w.writes == []


def test_record_probe_before_any_write_no_wipe_no_write_stamp(w, monkeypatch):
    """G13d: the record is read before anything is written: a pending wipe
    is not typed into the dialog, and no write is stamped (so the dialog
    is not taken for one aipager's own write opened)."""
    _probe(monkeypatch, [True])
    inject.request_wipe(NAME, 5)
    before = inject.last_write_at(NAME)
    got = w.run_async(inject.send_text_and_enter(NAME, "hello there"))
    assert got is inject.DIALOG_BEFORE_TYPING
    assert w.writes == []
    assert inject.last_write_at(NAME) == before
    assert inject._PENDING_WIPE.get(NAME) == 5


def test_record_probe_raising_writes_no_enter(w, monkeypatch):
    _probe(monkeypatch, [RuntimeError("unreadable")])
    got = w.run_async(inject.send_text_and_enter(NAME, "hello there"))
    assert not got
    assert w.writes == []


def test_record_probe_before_the_held_back_enter(w, monkeypatch):
    _probe(monkeypatch, [True])
    assert w.run_async(inject.press_enter_gated(NAME)) is inject.DIALOG_BEFORE_TYPING
    assert w.writes == []


def test_record_probe_false_types_as_before(w, monkeypatch):
    calls = _probe(monkeypatch, [False])
    assert w.run_async(inject.send_text_and_enter(NAME, "hello")) is True
    assert w.writes == [b"hello", ENTER]
    assert calls == [NAME, NAME]


def test_record_probe_opens_a_mid_turn_dialog(w):
    """The daemon's probe (wired by the kit): a busy session's record shows
    the permission dialog: open now, the Enter is not written."""
    w.busy()
    w.perm_waiting(ago=0.2)
    assert w.run_async(inject._record_probe(NAME)) is True
    assert w.sess.term_dialog["kind"] == term_dialog.PERMISSION_UNKNOWN


def test_record_probe_pid_unknown_no_registry_read(w, monkeypatch):
    reads = []
    monkeypatch.setattr(claude_jobs, "read_registry",
                        lambda *a, **k: reads.append("all") or [])
    monkeypatch.setattr(claude_jobs, "read_registry_async",
                        AsyncMock(side_effect=lambda: reads.append("all") or []))
    real_own = term_dialog._own_entry_by_pid
    monkeypatch.setattr(term_dialog, "_own_entry_by_pid",
                        lambda pid: reads.append(pid) or real_own(pid))
    w.busy()
    w.perm_waiting(ago=0.2)
    w.sess.claude_pid = 0
    assert w.run_async(inject._record_probe(NAME)) is False
    assert reads == []
    assert not w.sess.terminal_dialog_open()
    # Known: its own file, once.
    w.sess.claude_pid = 4100
    assert w.run_async(inject._record_probe(NAME)) is True
    assert reads == [4100]


# ---- G30: the held notice ----------------------------------------------------------------------

def test_held_notice_terminal_for_unknown_peer_for_peer(w, mk_update):
    # A permission dialog not known as the held message: the terminal notice.
    w.perm_waiting(ago=1.0)
    w.scan()
    w.send(mk_update, "first", msg_id=41)
    assert _texts(w) == [EN.text(HELD_TERMINAL)]
    assert w.sent()[0]["reply_to_message_id"] == 41
    # Its held line shows up: the next message (another person) gets the
    # card, and the held-message notice under it.
    w.held(at=w.status_at())
    w.send(mk_update, "second", msg_id=42, user_id=777)
    texts = _texts(w)
    assert texts[1].startswith(EN.html(card.CARD_TITLE, session=LABEL))
    assert w.sent()[1]["reply_to_message_id"] == 42
    assert texts[2] == EN.text(HELD_PEER_MESSAGE)
    assert w.sent()[2]["reply_to_message_id"] == 900 + 1
    assert w.sess.term_dialog["kind"] == term_dialog.PEER_MESSAGE
    assert w.typed() == []


def test_message_meeting_the_dialog_sends_the_card_before_the_notification(w, mk_update):
    w.perm_waiting(ago=1.0)
    w.held(at=w.clock.wall - 1.0)
    w.scan()
    w.send(mk_update, "hello", msg_id=41)
    texts = _texts(w)
    assert texts[0].startswith(EN.html(card.CARD_TITLE, session=LABEL))
    assert texts[1] == EN.text(HELD_PEER_MESSAGE)
    # The Notification six seconds later sends no second card.
    w.run_async(w.bot.notify(w.sess, "peer_hold", {}))
    assert len(w.sent()) == 2


def test_resume_card_path_untouched(w):
    """A resume question still gets its own card, not the held message's."""
    w.after_resume()
    w.scan()
    assert w.sent()[0]["text"].startswith(
        EN.html(resume_dialog.UNSURE_QUESTION, session=LABEL))


# ---- G33: late recognition ----------------------------------------------------------------------

def test_late_recognition_tries_capped(w, monkeypatch):
    looks = []
    real = peer_hold.find_held
    monkeypatch.setattr(peer_hold, "find_held",
                        lambda path, at: looks.append(at) or real(path, at))
    w.perm_waiting(ago=1.0)
    w.scan()
    for _ in range(6):
        w.clock.advance(peer_hold.PEER_LATE_AFTER)
        w.scan()
    assert len(looks) == peer_hold.PEER_LATE_TRIES
    assert w.sent() == []


def test_late_recognition_sends_the_card(w):
    """No Notification named it (the daemon restarted after the draw): its
    transcript line does, once the opening is old enough."""
    at = w.perm_waiting(ago=1.0)
    w.held(at=at)
    w.scan()
    assert w.sent() == []
    w.clock.advance(peer_hold.PEER_LATE_AFTER)
    w.scan()
    assert len(w.sent()) == 1
    assert w.sent()[0]["chat_id"] == CHAT_ID
    assert w.sess.term_dialog["kind"] == term_dialog.PEER_MESSAGE
