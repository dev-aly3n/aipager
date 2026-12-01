"""Black-box rows for review rev-iter2-001/002: what a held message covered
by a hook prompt left (sender, preview) never makes a later dialog a held
message. A tool's permission dialog seen without its hook, a Notification
naming a tool, or a Telegram message meeting a tool's prompt before its
hook gets no held-message card, and no Down/Enter is ever typed for it."""

from __future__ import annotations

from aipager.state import Status
from tests.integration.held_peer_message_card.conftest import ENTER
from tests.resume_dialog_kit import NAME

COVERED = "another prompt opened on top of the message from another session"
TERMINAL = "the message from another session was answered in the terminal"
BASH_NOTICE = "Claude needs your permission to use Bash"
BASH = {"command": "make", "description": "make"}


def _covered(w):
    """A held message drawn mid-turn with its card; a Bash prompt (told by
    its hook) draws on top and is answered; the turn ends; the held
    message never came back."""
    w.bot.registry.transition(NAME, Status.BUSY)
    w.draw()
    w.scan()
    w.notice()
    w.hook("PermissionRequest", tool_name="Bash", tool_input=BASH, tool_use_id="toolu_1")
    w.scan()
    w.hook("PostToolUse", tool_name="Bash", tool_input=BASH,
           tool_response={"stdout": "ok"}, tool_use_id="toolu_1")
    w.record(status="busy", statusUpdatedAt=int(w.clock.wall * 1000))
    w.scan()
    w.hook("Stop", stop_hook_active=False, last_assistant_message="done")
    w.idle(ago=0.0)
    w.scan()


def _tool_dialog_later(w, minutes: float = 20.0):
    """*minutes* later a new turn shows a tool's permission dialog, seen by
    the monitor before (or without) its PermissionRequest."""
    w.clock.advance(minutes * 60)
    w.hook("UserPromptSubmit", prompt="build it")
    w.record(status="busy", statusUpdatedAt=int((w.clock.wall - 2) * 1000))
    w.scan()
    w.status_at = w.waiting(ago=0.5, waiting_for="permission prompt")
    w.scan()


def _late_looks(w):
    for _ in range(8):
        w.clock.advance(2)
        w.record(status="waiting", waitingFor="permission prompt",
                 statusUpdatedAt=int(w.status_at * 1000))
        w.scan()


def test_setup_covered_card_closed_and_carry_alive(pw):
    """Control: the setup really leaves a covered card and a live carry."""
    _covered(pw)
    _tool_dialog_later(pw)
    assert any(COVERED in t for t in pw.edits())
    assert pw.sess.term_dialog_covered is not None
    assert pw.sess.term_dialog is not None


def test_hookless_tool_dialog_later_gets_no_held_card(pw):
    _covered(pw)
    _tool_dialog_later(pw)
    _late_looks(pw)
    assert len(pw.cards()) == 1


def test_hookless_tool_dialog_later_old_card_types_nothing(pw):
    _covered(pw)
    _tool_dialog_later(pw)
    _late_looks(pw)
    pw.tap("Deliver", card=pw.cards()[-1])
    assert pw.keys() == []


def test_tool_notice_after_cover_gets_no_held_card(pw):
    _covered(pw)
    _tool_dialog_later(pw)
    pw.notice(BASH_NOTICE)
    assert len(pw.cards()) == 1


def test_tool_notice_after_cover_takes_the_generic_prompt(pw):
    _covered(pw)
    _tool_dialog_later(pw)
    pw.notice(BASH_NOTICE)
    assert pw.sess.status is Status.INTERACTIVE


def test_tool_notice_after_cover_types_no_keys(pw):
    _covered(pw)
    _tool_dialog_later(pw)
    pw.notice(BASH_NOTICE)
    _late_looks(pw)
    pw.tap("Deliver", card=pw.cards()[-1])
    assert ENTER not in pw.keys()
    assert pw.keys() == []


def test_message_at_tool_prompt_before_its_hook_gets_no_held_card(pw, mk_update):
    """rev-iter2-002: a Telegram message meets the tool's prompt before its
    PermissionRequest: no held-message card, nothing typed."""
    _covered(pw)
    _tool_dialog_later(pw)
    pw.send(mk_update, "hello there", msg_id=21)
    assert len(pw.cards()) == 1
    assert pw.writes == []


def test_message_at_tool_prompt_then_hook_no_fake_outcome(pw, mk_update):
    """...and when the hook then tells of the prompt, no card closes as
    "covered" or "answered in the terminal" a second time."""
    _covered(pw)
    _tool_dialog_later(pw)
    pw.send(mk_update, "hello there", msg_id=21)
    pw.hook("PermissionRequest", tool_name="Bash", tool_input=BASH, tool_use_id="toolu_2")
    pw.scan()
    assert sum(COVERED in t for t in pw.edits()) == 1
    assert not any(TERMINAL in t for t in pw.edits())


def test_message_at_tool_prompt_then_hook_ends_the_carry(pw, mk_update):
    _covered(pw)
    _tool_dialog_later(pw)
    pw.send(mk_update, "hello there", msg_id=21)
    pw.hook("PermissionRequest", tool_name="Bash", tool_input=BASH, tool_use_id="toolu_2")
    pw.scan()
    assert pw.sess.term_dialog_covered is None
