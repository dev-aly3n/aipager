"""The Mini App and Claude Code's held message from another session: the
session shows as waiting on a "peer_message" (idle or working), "Answer in
chat" re-sends the held message's own card (same opening's Deliver and
Decline), and every copy closes with the card. A permission dialog no
hook tells of and not recognised as the held message is not shown as
waiting: nothing in the chat could answer it."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import i18n, term_dialog
from aipager.bot import peer_hold_card
from aipager.miniapp.server import MiniAppServer
from aipager.miniapp.sessions import _derive_status
from aipager.policy import load_policy
from aipager.scope import Member, Scope
from aipager.state import SessionRegistry, Status
from tests.test_miniapp_answer_api import ADMIN_ID, BOT_TOKEN, SCOPE_CHAT_ID, _mk_session, _post

EN = i18n.get("en")


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


@pytest.fixture
def server(mk_bot):
    """The Mini App server of tests/test_miniapp_answer_api.py: one group
    whose admin may answer."""
    registry = SessionRegistry()
    scope = Scope(chat_id=SCOPE_CHAT_ID, kind="group", label="team",
                  members=(Member(id=ADMIN_ID, label="ada", role="admin"),))
    bot = mk_bot(registry, scopes=[scope])
    bot.policy = load_policy(Path("/nonexistent/policy.yaml"), Path("/nonexistent/policy.d"))
    bot._app.bot.username = "aipager_test_bot"
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=4242))
    return MiniAppServer(bot, registry, port=8767)


def _peer(sess, *, kind=term_dialog.PEER_MESSAGE, card=(SCOPE_CHAT_ID, 77)):
    sess.term_dialog_epoch += 1
    sess.term_dialog = {"epoch": sess.term_dialog_epoch, "pid": 4100, "status_at": 1.0,
                        "waiting_for": term_dialog.PERMISSION_PROMPT, "kind": kind,
                        "seen_at": 1.0, "seen_wall": 1.0, "told": True, "card": card,
                        "card_kind": "card", "answering": False, "answer": "",
                        "peer": {"claimed_name": "proj-fb", "preview": "hi"},
                        "copies": []}
    return sess.term_dialog


@pytest.mark.parametrize("status", [Status.IDLE, Status.BUSY])
def test_derive_status_peer(server, status):
    sess = _mk_session(server, status=status, prompt=False)
    _peer(sess)
    assert _derive_status(sess) == ("waiting", "peer_message", None)


def test_grid_row_summary_null(server):
    """entrypoints.md: a held message's grid row has no summary (null),
    while an ordinary wait with nothing recorded keeps ""."""
    import time

    from aipager.miniapp.sessions import session_summary
    sess = _mk_session(server, status=Status.IDLE, prompt=False)
    _peer(sess)
    row = session_summary(sess, time.monotonic())
    assert row["waiting_kind"] == "peer_message"
    assert row["waiting_summary"] is None


def test_unknown_not_waiting(server):
    sess = _mk_session(server, status=Status.IDLE, prompt=False)
    _peer(sess, kind=term_dialog.PERMISSION_UNKNOWN)
    assert _derive_status(sess) == ("idle", None, None)
    sess.term_dialog = None
    assert _derive_status(sess) == ("idle", None, None)


def test_answer_route_resends_card(server, run_async):
    sess = _mk_session(server, status=Status.IDLE, prompt=False)
    cur = _peer(sess)
    status, body, send = _post(server, run_async)
    assert status == 200, body
    assert body == {"status": "sent", "label": "alpha"}
    kwargs = send.await_args.kwargs
    args = send.await_args.args
    text = kwargs.get("text") or args[1]
    assert text.startswith(EN.html(peer_hold_card.CARD_TITLE, session="alpha"))
    verbs = [b.callback_data.rsplit(":", 1)[-1]
             for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert verbs == [f"pdlv{cur['epoch']}", f"pdcl{cur['epoch']}"]
    assert cur["copies"] == [(SCOPE_CHAT_ID, 4242)]


def test_answer_route_still_refuses_an_unknown_opening(server, run_async):
    sess = _mk_session(server, status=Status.IDLE, prompt=False)
    _peer(sess, kind=term_dialog.PERMISSION_UNKNOWN)
    status, body, send = _post(server, run_async)
    assert status == 409
    assert body["error"] == "not_waiting"
    assert send.await_count == 0


def test_copies_closed(server, run_async):
    sess = _mk_session(server, status=Status.IDLE, prompt=False)
    cur = _peer(sess)
    cur["copies"].append((SCOPE_CHAT_ID, 4242))
    cur["answer"] = "decline"
    term_dialog.close(sess, 10.0)
    [rec] = sess.term_dialog_closing
    bot = server.bot
    bot._app.bot.edit_message_text = AsyncMock(return_value=MagicMock())
    run_async(peer_hold_card.close_record(bot, sess, rec))
    edits = [c.kwargs for c in bot._app.bot.edit_message_text.await_args_list]
    assert sorted(e["message_id"] for e in edits) == [77, 4242]
    want = EN.html(peer_hold_card.CLOSED_DECLINED, session="alpha")
    assert all(e["text"] == want and e["reply_markup"] is None for e in edits)
