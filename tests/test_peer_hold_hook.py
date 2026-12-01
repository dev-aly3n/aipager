"""Claude Code's held message from another session, at the hook receiver:
its ``permission_prompt`` Notification (Claude Code's own text, compared
never shown) takes the held-message path, never the generic permission
prompt. No tool from the transcript, no INTERACTIVE, no turn rule, no
Allow. Any other permission notice keeps the generic card."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from aipager import term_dialog
from aipager.dtach import hook_receiver as hr
from aipager.state import SessionRegistry, Status
from tests.peer_hold_kit import NOTICE, PeerWorld, held_content, stamp

S = "claude-backend"


@pytest.fixture
def receiver():
    registry = SessionRegistry()
    notify_fn = AsyncMock()
    recv = hr.HookReceiver(registry, notify_fn)
    sess = registry.get_or_create(S)
    registry.transition(S, Status.IDLE)
    return registry, recv, notify_fn, sess


def _send(recv, run_async, **fields):
    run_async(recv._on_datagram(json.dumps(fields).encode()))


def _events(notify_fn):
    return [c.args[1] for c in notify_fn.await_args_list]


def _transcript(tmp_path, *entries):
    path = tmp_path / "t.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return str(path)


def _pending_call():
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "rm -rf x"}},
    ]}}


def test_peer_notice_does_not_raise_prompt(receiver, run_async, tmp_path):
    registry, recv, notify_fn, sess = receiver
    path = _transcript(tmp_path, _pending_call())
    _send(recv, run_async, notification_type="permission_prompt", session=S,
          transcript_path=path, message=NOTICE)
    assert sess.status is Status.IDLE
    assert sess.pending_permission is None
    assert sess.extra_prompts == []
    assert _events(notify_fn) == ["peer_hold"]
    assert notify_fn.await_args.args[2] == {"transcript_path": path}


def test_peer_notice_mid_turn_keeps_busy(receiver, run_async):
    registry, recv, notify_fn, sess = receiver
    registry.transition(S, Status.BUSY)
    _send(recv, run_async, notification_type="permission_prompt", session=S, message=NOTICE)
    assert sess.status is Status.BUSY
    assert _events(notify_fn) == ["peer_hold"]


def test_other_permission_notice_keeps_generic_card(receiver, run_async, tmp_path):
    registry, recv, notify_fn, sess = receiver
    path = _transcript(tmp_path, _pending_call())
    _send(recv, run_async, notification_type="permission_prompt", session=S,
          transcript_path=path, message="Claude needs your permission to use Bash")
    assert sess.status is Status.INTERACTIVE
    assert _events(notify_fn) == ["permission_prompt"]
    assert notify_fn.await_args.args[2]["tool_info"]["name"] == "Bash"


@pytest.mark.parametrize("message", [
    "A message from another session needs your approval now",
    "Claude needs your approval",
])
def test_near_miss_notices_keep_generic_card(receiver, run_async, message):
    registry, recv, notify_fn, sess = receiver
    _send(recv, run_async, notification_type="permission_prompt", session=S, message=message)
    assert sess.status is Status.INTERACTIVE
    assert "peer_hold" not in _events(notify_fn)


def _unknown_opening(sess, at):
    sess.term_dialog_epoch += 1
    sess.term_dialog = {"epoch": sess.term_dialog_epoch, "pid": 4100, "status_at": at,
                        "waiting_for": term_dialog.PERMISSION_PROMPT,
                        "kind": term_dialog.PERMISSION_UNKNOWN, "seen_at": 1.0,
                        "seen_wall": at, "told": False, "card": None}


def _held_line(at):
    return {"type": "system", "subtype": "informational", "content": held_content(),
            "timestamp": stamp(at)}


def test_reworded_notice_recognised_by_held_line(receiver, run_async, tmp_path):
    """Should Claude Code reword its notice: an open permission dialog no
    hook told of, whose time matches a held line, is still the held
    message."""
    registry, recv, notify_fn, sess = receiver
    at = 1_796_053_032.968
    _unknown_opening(sess, at)
    path = _transcript(tmp_path, _held_line(at + 0.03))
    _send(recv, run_async, notification_type="permission_prompt", session=S,
          transcript_path=path, message="Another session wants to talk to you")
    assert _events(notify_fn) == ["peer_hold"]
    assert sess.status is Status.IDLE


def test_old_held_line_not_recognised(receiver, run_async, tmp_path):
    registry, recv, notify_fn, sess = receiver
    at = 1_796_053_032.968
    _unknown_opening(sess, at)
    path = _transcript(tmp_path, _held_line(at - 120))
    _send(recv, run_async, notification_type="permission_prompt", session=S,
          transcript_path=path, message="Another session wants to talk to you")
    assert _events(notify_fn) == ["permission_prompt"]


def test_held_line_needs_an_unknown_opening(receiver, run_async, tmp_path):
    """The same line, but the opening on record is another kind (a resume
    question): the generic path."""
    registry, recv, notify_fn, sess = receiver
    at = 1_796_053_032.968
    _unknown_opening(sess, at)
    sess.term_dialog["kind"] = term_dialog.OTHER
    path = _transcript(tmp_path, _held_line(at))
    _send(recv, run_async, notification_type="permission_prompt", session=S,
          transcript_path=path, message="Another session wants to talk to you")
    assert _events(notify_fn) == ["permission_prompt"]


# ---- G4: no tool, no rule, through the real bot -------------------------------------------

@pytest.fixture
def w(mk_bot, monkeypatch, tmp_path, run_async):
    world = PeerWorld(mk_bot, monkeypatch, tmp_path, run_async)
    yield world
    world.close()


def _deny_all(w):
    """Scope mode with a turn rule that denies every tool."""
    w.bot.scopes = object()
    w.bot._auto_deny_decision = lambda sess, tool: (True, None)
    w.bot._auto_deny = AsyncMock()


def test_peer_notice_with_trailing_tool_use_no_tool_no_autodeny(w):
    _deny_all(w)
    w.add(_pending_call())
    at = w.perm_waiting(ago=1.0)
    w.held(at=at)
    w.scan()
    recv = hr.HookReceiver(w.bot.registry, w.bot.notify)
    w.run_async(recv._on_datagram(json.dumps({
        "notification_type": "permission_prompt", "session": w.sess.name,
        "transcript_path": w.sess.transcript_path, "message": NOTICE}).encode()))
    w.bot._auto_deny.assert_not_awaited()
    assert w.writes == []
    assert w.sess.status is Status.IDLE
    assert w.sess.pending_permission is None
    assert w.sess.term_dialog["kind"] == term_dialog.PEER_MESSAGE
    assert len(w.sent()) == 1


def test_generic_notice_with_the_same_setup_is_auto_denied(w):
    """Control for the test above: the rule does deny a generic notice's
    tool, so its silence there is the peer path's doing."""
    _deny_all(w)
    w.add(_pending_call())
    recv = hr.HookReceiver(w.bot.registry, w.bot.notify)
    w.run_async(recv._on_datagram(json.dumps({
        "notification_type": "permission_prompt", "session": w.sess.name,
        "transcript_path": w.sess.transcript_path,
        "message": "Claude needs your permission to use Bash"}).encode()))
    w.bot._auto_deny.assert_awaited()
