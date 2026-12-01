"""Black-box rows for the Mini App (design.md success criterion 8,
entrypoints.md HTTP routes): a session with a recognised held message is
"waiting" on a "peer_message"; one whose permission record is not
recognised yet is not reported waiting; Answer in chat sends a fresh card
with Deliver and Decline, and that copy is closed with the outcome too."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aipager.miniapp.server import MiniAppServer
from tests.integration.held_peer_message_card.conftest import RO_USER
from tests.resume_dialog_kit import ESC, LABEL, USER

BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
OUTSIDER = 99999


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


def _hdr(user_id):
    fields = {"auth_date": str(int(time.time())),
              "user": json.dumps({"id": user_id, "first_name": "Test"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return {"X-Telegram-Init-Data": urlencode(fields)}


def _call(w, method, path, user_id=USER):
    server = MiniAppServer(w.bot, w.bot.registry, port=8767)
    w.bot._app.bot.username = "aipager_test_bot"

    async def go():
        client = TestClient(TestServer(server._build_app()))
        await client.start_server()
        try:
            resp = await getattr(client, method)(path, headers=_hdr(user_id))
            try:
                body = await resp.json()
            except Exception:  # noqa: BLE001 - a non-JSON body is the answer
                body = None
            return resp.status, body
        finally:
            await client.close()
    return w.run(go())


def _row(w):
    status, body = _call(w, "get", "/api/sessions")
    rows = body if isinstance(body, list) else (body or {}).get("sessions", [])
    return next(r for r in rows if r.get("label") == LABEL)


def _carded(w):
    w.draw()
    w.scan()
    w.notice()


def test_list_shows_waiting(spw):
    _carded(spw)
    assert _row(spw).get("status") == "waiting"


def test_list_waiting_kind_peer_message(spw):
    _carded(spw)
    assert _row(spw).get("waiting_kind") == "peer_message"


def test_list_waiting_summary_null(spw):
    _carded(spw)
    assert _row(spw).get("waiting_summary") is None


def test_unrecognised_permission_record_not_waiting(spw):
    spw.draw(held=False)
    spw.scan()
    assert _row(spw).get("status") != "waiting"


def test_detail_answer_available_for_owner(spw):
    _carded(spw)
    _status, body = _call(spw, "get", f"/api/sessions/{LABEL}")
    assert (body.get("answer") or {}).get("available") is True


def test_detail_unknown_label_404(spw):
    status, _ = _call(spw, "get", "/api/sessions/nosuchsession")
    assert status == 404


def test_answer_route_sent(spw):
    _carded(spw)
    status, body = _call(spw, "post", f"/api/sessions/{LABEL}/answer")
    assert (status, (body or {}).get("status")) == (200, "sent")


def test_answer_route_sends_fresh_card(spw):
    _carded(spw)
    _call(spw, "post", f"/api/sessions/{LABEL}/answer")
    assert len(spw.cards()) == 2


def test_answer_route_copy_has_only_deliver_and_decline(spw):
    _carded(spw)
    _call(spw, "post", f"/api/sessions/{LABEL}/answer")
    assert spw.labels(spw.cards()[-1]) == ["Deliver", "Decline"]


def test_answer_route_copy_decline_types_escape(spw):
    _carded(spw)
    _call(spw, "post", f"/api/sessions/{LABEL}/answer")
    spw.close_on(ESC)
    spw.tap("Decline", card=spw.cards()[-1])
    assert spw.keys() == [ESC]


def test_answer_route_copies_all_closed(spw):
    _carded(spw)
    _call(spw, "post", f"/api/sessions/{LABEL}/answer")
    spw.close_on(ESC)
    spw.tap("Decline", card=spw.cards()[0])
    declined = [t for t in spw.edits() if "was declined, and the sender was told" in t]
    assert len(declined) >= 2


def test_answer_route_not_waiting_409(spw):
    spw.idle()
    spw.scan()
    status, _ = _call(spw, "post", f"/api/sessions/{LABEL}/answer")
    assert status == 409


def test_answer_route_read_only_refused(spw):
    _carded(spw)
    status, _ = _call(spw, "post", f"/api/sessions/{LABEL}/answer", user_id=RO_USER)
    assert status == 403


def test_answer_route_outsider_refused(spw):
    _carded(spw)
    status, _ = _call(spw, "post", f"/api/sessions/{LABEL}/answer", user_id=OUTSIDER)
    assert status in (403, 404)


def test_answer_route_read_only_sends_no_card(spw):
    _carded(spw)
    _call(spw, "post", f"/api/sessions/{LABEL}/answer", user_id=RO_USER)
    assert len(spw.cards()) == 1
