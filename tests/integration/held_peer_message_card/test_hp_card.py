"""Black-box rows for the held-message card (design.md success criteria 1,
3 and 6): the notice brings the dedicated card, never the generic
permission card; the sender is shown as Claude Code shows it, with
aipager's label only on a verified-pid match with exactly one other live
session; the preview when readable, nothing invented when not; exactly
Deliver and Decline; the session status untouched; no keys typed; an
ordinary permission notice keeps its generic card."""

from __future__ import annotations

from aipager.state import Status
from tests.integration.held_peer_message_card.conftest import SENDER_PID, held_entry
from tests.resume_dialog_kit import CLIENT

SENDER_LINE = "It came from the session"
TITLE = "another Claude session sent a message"
NO_PREVIEW = "aipager could not read the message itself"


def _card_text(pw) -> str:
    return str(pw.cards()[-1].get("text") or "")


def _opened(pw, **kw):
    pw.draw(**kw)
    pw.scan()
    pw.notice()


def _other(pw, name="claude-backend", label="backend", pid=SENDER_PID, status=Status.IDLE):
    other = pw.bot.registry.get_or_create(name)
    other.label = label
    other.claude_pid = pid
    pw.proc.start[pid] = 888
    pw.proc.alive.add(pid)
    pw.bot.registry.transition(name, status)
    return other


# -- the card goes out --------------------------------------------------------------------

def test_notice_sends_one_card(pw):
    _opened(pw)
    assert len(pw.cards()) == 1


def test_card_buttons_exactly_deliver_and_decline(pw):
    _opened(pw)
    assert pw.labels(pw.cards()[-1]) == ["Deliver", "Decline"]


def test_card_title_names_receiving_session(pw):
    _opened(pw)
    assert "frontend" in _card_text(pw) and TITLE in _card_text(pw)


def test_no_generic_permission_card(pw):
    _opened(pw)
    assert not any("Permission needed" in t for t in pw.texts())


def test_no_allow_button_anywhere(pw):
    _opened(pw)
    assert not any("Allow" in lbl for m in pw.msgs for lbl in pw.labels(m))


def test_no_waiting_on_question_note(pw):
    _opened(pw)
    assert not any("is waiting on a question in its terminal" in t for t in pw.texts())


def test_notice_types_no_key(pw):
    _opened(pw)
    assert pw.writes == []


def test_notice_keeps_idle_status(pw):
    _opened(pw)
    assert pw.sess.status == Status.IDLE


def test_notice_mid_turn_keeps_busy_status(pw):
    pw.bot.registry.transition("claude-frontend", Status.BUSY)
    _opened(pw)
    assert pw.sess.status == Status.BUSY


def test_notice_mid_turn_sends_card(pw):
    pw.bot.registry.transition("claude-frontend", Status.BUSY)
    _opened(pw)
    assert len(pw.cards()) == 1


def test_notice_without_prior_scan_sends_card(pw):
    """The record is read when the notice comes (no monitor tick yet)."""
    pw.draw()
    pw.notice()
    assert len(pw.cards()) == 1


def test_second_notice_same_opening_no_second_card(pw):
    _opened(pw)
    pw.notice()
    assert len(pw.cards()) == 1


def test_notice_with_leading_whitespace_takes_peer_path(pw):
    pw.draw()
    pw.scan()
    pw.notice("  A message from another session needs your approval \n")
    assert len(pw.cards()) == 1


def test_notice_without_waiting_record_sends_no_card(pw):
    """A notice whose dialog is not on the record (already answered)."""
    pw.idle()
    pw.scan()
    pw.notice()
    assert pw.cards() == []


# -- content: preview --------------------------------------------------------------------------

def test_card_shows_preview(pw):
    _opened(pw, preview="please review PR 12")
    assert "please review PR 12" in _card_text(pw)


def test_card_preview_escaped(pw):
    _opened(pw, preview="<b>bold</b> & co")
    assert "<b>bold</b> &" not in _card_text(pw)


def test_card_without_held_line_says_unreadable(pw):
    _opened(pw, held=False)
    assert NO_PREVIEW in _card_text(pw)


def test_card_without_held_line_has_no_sender_line(pw):
    _opened(pw, held=False)
    text = _card_text(pw)
    assert SENDER_LINE not in text and "calls itself" not in text and "address is" not in text


def test_card_ignores_old_held_line(pw):
    """A Held line from long before this opening is another message."""
    at = pw.draw(held=False)
    pw.lines(held_entry(at - 300, preview="stale old body"))
    pw.scan()
    pw.notice()
    assert "stale old body" not in _card_text(pw)


# -- content: sender ----------------------------------------------------------------------------

def test_sender_claimed_name_shown(pw):
    _opened(pw)
    assert "proj-fb" in _card_text(pw)


def test_sender_aipager_label_on_pid_match(pw):
    _other(pw)
    _opened(pw)
    assert "backend" in _card_text(pw)


def test_sender_label_line_on_pid_match(pw):
    _other(pw)
    _opened(pw)
    assert SENDER_LINE in _card_text(pw)


def test_sender_label_not_shown_for_gone_session(pw):
    _other(pw, status=Status.GONE)
    _opened(pw)
    assert "backend" not in _card_text(pw)


def test_sender_label_not_shown_for_other_pid(pw):
    _other(pw, pid=SENDER_PID + 1)
    _opened(pw)
    assert "backend" not in _card_text(pw)


def test_sender_label_not_shown_when_two_sessions_match(pw):
    _other(pw)
    _other(pw, name="claude-docs", label="docs")
    _opened(pw)
    assert SENDER_LINE not in _card_text(pw)


def test_sender_label_not_shown_for_receiver_itself(pw):
    """The verified pid is the receiving session's own claude."""
    _opened(pw, pid=CLIENT)
    assert SENDER_LINE not in _card_text(pw)


def test_sender_address_shown_without_name(pw):
    _opened(pw, name=None)
    assert f"{SENDER_PID}.sock" in _card_text(pw)


# -- the transcript fallback (a reworded notice) --------------------------------------------

def test_reworded_permission_notice_with_held_line_sends_card(pw):
    pw.draw()
    pw.scan()
    pw.notice("A held message from a peer awaits review")
    assert len(pw.cards()) == 1


def test_reworded_notice_without_held_line_no_peer_card(pw):
    pw.draw(held=False)
    pw.scan()
    pw.notice("Claude needs your permission to use Bash")
    assert pw.cards() == []


# -- a trailing finished tool call is not attached ------------------------------------------

def test_finished_tool_in_transcript_not_on_card(pw):
    pw.lines({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t9", "name": "Bash",
         "input": {"command": "rm -rf build/"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t9", "content": "ok"}]}})
    _opened(pw)
    assert not any("rm -rf build/" in t for t in pw.texts())


def test_unfinished_tool_in_transcript_still_no_generic_card(pw):
    """Even a trailing unfinished call does not turn this into a tool prompt."""
    pw.lines({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t9", "name": "Bash",
         "input": {"command": "rm -rf build/"}}]}})
    _opened(pw)
    assert pw.sess.pending_permission is None


# -- ordinary permission prompts unchanged -------------------------------------------------

def test_ordinary_permission_request_gets_no_peer_card(pw):
    pw.bot.registry.transition("claude-frontend", Status.BUSY)
    pw.hook("PermissionRequest", tool_name="Bash",
            tool_input={"command": "make", "description": "make"}, tool_use_id="toolu_1")
    assert pw.cards() == []


def test_ordinary_permission_request_still_offers_allow(pw):
    pw.bot.registry.transition("claude-frontend", Status.BUSY)
    pw.hook("PermissionRequest", tool_name="Bash",
            tool_input={"command": "make", "description": "make"}, tool_use_id="toolu_1")
    assert any("Allow" in lbl for m in pw.msgs for lbl in pw.labels(m))
