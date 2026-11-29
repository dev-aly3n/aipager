"""``POST /api/sessions/{label}/effort`` and the detail payload's effort.

The route types ``/effort <level>`` through the chat's own core: the same
refusals (409 by code), the dialog guard and the hold, then answers with
what happened. Every PTY seam is stubbed: no test touches a dtach socket."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aipager.bot import session_ops
from aipager.miniapp.server import MiniAppServer
from aipager.scope import Member, Scope
from aipager.state import SessionRegistry, Status
from aipager.policy import load_policy
from pathlib import Path

BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"

SCOPE_CHAT_ID = -100
FOREIGN_SCOPE_CHAT_ID = -200

ADMIN_ID = 555
DEVELOPER_ID = 777
READONLY_ID = 888
OUTSIDER_ID = 999
FOREIGN_MEMBER_ID = 321


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


def _sign(fields, bot_token):
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    return hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()


def _init_data(user_id, *, bot_token=BOT_TOKEN):
    fields = {
        "auth_date": str(int(time.time())),
        "user": json.dumps({"id": user_id, "first_name": "Test"}),
    }
    fields["hash"] = _sign(fields, bot_token)
    return urlencode(fields)


def _hdr(user_id):
    return {"X-Telegram-Init-Data": _init_data(user_id)}


@pytest.fixture
def server(mk_bot):
    registry = SessionRegistry()
    scope = Scope(
        chat_id=SCOPE_CHAT_ID, kind="group", label="team",
        members=(
            Member(id=ADMIN_ID, label="ada", role="admin"),
            Member(id=DEVELOPER_ID, label="bob", role="user"),
            Member(id=READONLY_ID, label="cleo", role="read_only"),
        ),
    )
    foreign_scope = Scope(
        chat_id=FOREIGN_SCOPE_CHAT_ID, kind="group", label="other-team",
        members=(Member(id=FOREIGN_MEMBER_ID, label="zed", role="admin"),),
    )
    bot = mk_bot(registry, scopes=[scope, foreign_scope])
    bot.policy = load_policy(Path("/nonexistent/policy.yaml"), Path("/nonexistent/policy.d"))
    bot._app.bot.username = "aipager_test_bot"
    bot._update_bot_commands = AsyncMock()
    bot._maybe_update_bot_name = AsyncMock()
    srv = MiniAppServer(bot, registry, port=8769)
    # Every test that does not care about the confirmation wait keeps it
    # short; the two that do set their own.
    srv.model_confirm_seconds = 0.05
    return srv


def _mk_session(server, label, *, scope_chat_id=SCOPE_CHAT_ID,
                status=Status.IDLE, model_name="Sonnet 5"):
    sess = server.registry.get_or_create(f"claude-{label}")
    sess.label = label
    sess.scope_chat_id = scope_chat_id
    sess.status = status
    sess.model_name = model_name
    if status == Status.GONE:
        sess.gone_at = time.monotonic()
    return sess


async def _client_for(srv):
    client = TestClient(TestServer(srv._build_app()))
    await client.start_server()
    return client


def _pty(monkeypatch, *, alive=True, sent=True):
    """Stub both PTY seams; return the send mock."""
    monkeypatch.setattr("aipager.dtach.inject.is_alive",
                        AsyncMock(return_value=alive))
    send = AsyncMock(return_value=sent)
    monkeypatch.setattr("aipager.dtach.inject.send_text_and_enter", send)
    return send


async def _post(client, label, body, user_id=ADMIN_ID):
    return await client.post(
        f"/api/sessions/{label}/model", headers=_hdr(user_id), json=body,
    )




@pytest.fixture(autouse=True)
def _effort_seams(monkeypatch, server):
    monkeypatch.setattr(session_ops, "effort_reread_models", set())
    monkeypatch.setattr("aipager.term_dialog.fresh_record", AsyncMock(return_value=None))
    monkeypatch.setattr("aipager.dtach.inject.press_key_in_dialog", AsyncMock(return_value=False))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 1.0)
    server.effort_confirm_seconds = 0.05


def _eff_session(server, label="dev", **kw):
    sess = _mk_session(server, label, **kw)
    sess.model_id = "claude-opus-5-5"
    sess.effort_level = "medium"
    return sess


async def _post_effort(client, label, body, user_id=ADMIN_ID):
    return await client.post(f"/api/sessions/{label}/effort", headers=_hdr(user_id), json=body)


def test_injects_exactly_slash_effort(server, run_async, monkeypatch):
    async def _run():
        _eff_session(server)
        send = _pty(monkeypatch)
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "high"})
            body = await resp.json()
        finally:
            await client.close()
        return resp.status, body, send
    status, body, send = run_async(_run())
    assert status == 200 and body["status"] == "unconfirmed"
    typed = [c.args[1] for c in send.await_args_list]
    assert typed == ["/effort high"]


def test_switched_when_the_statusline_reports_it(server, run_async, monkeypatch):
    async def _run():
        sess = _eff_session(server)
        _pty(monkeypatch)

        async def report(*a, **k):
            sess.effort_level = "high"
            sess.effort_reported_at = time.monotonic()
            return True
        monkeypatch.setattr("aipager.dtach.inject.send_text_and_enter", report)
        server.effort_confirm_seconds = 1.0
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "high"})
            return resp.status, await resp.json(), sess
        finally:
            await client.close()
    status, body, sess = run_async(_run())
    assert status == 200 and body["status"] == "switched" and body["effort"] == "high"
    assert sess.launch_effort == "high"


def test_already_is_200_and_types_nothing(server, run_async, monkeypatch):
    async def _run():
        _eff_session(server)
        send = _pty(monkeypatch)
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "medium"})
            return resp.status, await resp.json(), send
        finally:
            await client.close()
    status, body, send = run_async(_run())
    assert status == 200 and body["status"] == "already"
    send.assert_not_awaited()


def test_403_for_someone_who_cannot_prompt(server, run_async, monkeypatch):
    async def _run():
        _eff_session(server)
        send = _pty(monkeypatch)
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "high"}, user_id=READONLY_ID)
            return resp.status, send
        finally:
            await client.close()
    status, send = run_async(_run())
    assert status == 403
    send.assert_not_awaited()


@pytest.mark.parametrize("body", [{"level": "ultracode"}, {"level": "-x"}, {}, {"level": 3}])
def test_400_bad_level(server, run_async, monkeypatch, body):
    async def _run():
        _eff_session(server)
        send = _pty(monkeypatch)
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", body)
            return resp.status, send
        finally:
            await client.close()
    status, send = run_async(_run())
    assert status == 400
    send.assert_not_awaited()


def test_429_when_rate_limited(server, run_async, monkeypatch):
    async def _run():
        _eff_session(server)
        _pty(monkeypatch)
        server._allow_write = lambda uid: False
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "high"})
            return resp.status
        finally:
            await client.close()
    assert run_async(_run()) == 429


@pytest.mark.parametrize("setup,code", [
    (lambda s: setattr(s, "status", Status.BUSY), "busy"),
    (lambda s: setattr(s, "status", Status.INTERACTIVE), "prompt_open"),
    (lambda s: setattr(s, "effort_level", None), "unknown"),
    (lambda s: setattr(s, "effort_level", ""), "no_effort"),
    (lambda s: setattr(s, "model_id", "gpt-5"), "needs_reread"),
])
def test_409_per_refusal_code(server, run_async, monkeypatch, setup, code):
    async def _run():
        sess = _eff_session(server)
        setup(sess)
        send = _pty(monkeypatch)
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "high"})
            return resp.status, await resp.json(), send
        finally:
            await client.close()
    status, body, send = run_async(_run())
    assert status == 409 and body["error"] == code and body["detail"]
    send.assert_not_awaited()


def test_cancelled_dialog_is_reported(server, run_async, monkeypatch):
    async def _run():
        sess = _eff_session(server)
        sess.model_id = "claude-opus-5-5"
        typed = {"done": False, "pressed": False}

        async def send(*a, **k):
            typed["done"] = True
            return True
        monkeypatch.setattr("aipager.dtach.inject.is_alive", AsyncMock(return_value=True))
        monkeypatch.setattr("aipager.dtach.inject.send_text_and_enter", send)
        entry = {"pid": 9, "status": "waiting", "waitingFor": "dialog open",
                 "statusAt": time.time() + 1}

        async def record(_sess):
            # The dialog opens once /effort was typed, and closes on Escape.
            if typed["done"] and not typed["pressed"]:
                return entry
            return {"pid": 9, "status": "idle"}
        monkeypatch.setattr("aipager.term_dialog.fresh_record", record)

        async def press(name, key, still):
            ok = await still()
            typed["pressed"] = ok
            return ok
        monkeypatch.setattr("aipager.dtach.inject.press_key_in_dialog", press)
        server.effort_confirm_seconds = 1.0
        client = await _client_for(server)
        try:
            resp = await _post_effort(client, "dev", {"level": "high"})
            return resp.status, await resp.json()
        finally:
            await client.close()
    status, body = run_async(_run())
    assert status == 200 and body["status"] == "cancelled_dialog"


def test_detail_payload_carries_effort(server):
    from aipager.miniapp.sessions import session_detail
    sess = _eff_session(server)
    detail = session_detail(sess, time.monotonic())
    assert detail["effort"] == "medium"
    assert detail["effort_switch"]["available"] is True
    assert detail["effort_switch"]["levels"] == ["low", "medium", "high", "xhigh", "max", "auto"]
    sess.model_id = "gpt-5"
    detail = session_detail(sess, time.monotonic())
    assert detail["effort_switch"] == {
        "available": False, "code": "needs_reread",
        "reason": detail["effort_switch"]["reason"], "levels": detail["effort_switch"]["levels"]}
    assert session_detail(sess, time.monotonic(), can_act=False)["effort_switch"]["code"] \
        == "forbidden"
