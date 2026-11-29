"""The Mini App's New sessions section: ``GET /api/new-session-defaults``,
``PUT /api/new-session-defaults/{field}`` (stores, never switches) and
``POST /api/new-session-defaults/apply`` (the model needs ``confirm_reread``;
the value must still be the stored default; one apply per chat)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aipager import preferences
from aipager.bot import model_effort
from aipager.bot.session_ops import ApplyResult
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




def _running(server, *labels):
    for label in labels:
        _mk_session(server, label)


@pytest.fixture
def switches(server):
    calls = []

    async def apply(chat_id, user_id, field, value, expected=None):
        calls.append((chat_id, user_id, field, value))
        return [ApplyResult("x1", "switched", now="Opus 5.5"),
                ApplyResult("x2", "skipped", "busy")]
    server.bot._apply_default_to_running = apply
    server.bot._switch_model_core = AsyncMock()
    server.bot._switch_effort_core = AsyncMock()
    return calls


def _call(server, run_async, method, path, user_id=ADMIN_ID, body=None):
    async def _run():
        client = await _client_for(server)
        try:
            resp = await client.request(method, path, headers=_hdr(user_id), json=body)
            return resp.status, await resp.json()
        finally:
            await client.close()
    return run_async(_run())


def test_get_shows_the_defaults(server, run_async):
    _running(server, "x1")
    preferences.set_new_session_default(SCOPE_CHAT_ID, "effort", "high")
    status, body = _call(server, run_async, "GET", "/api/new-session-defaults")
    assert status == 200
    assert body["effort"] == "high" and body["model"] == ""
    assert body["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert body["running"] == 1 and body["can_change"] is True
    assert [m["label"] for m in body["models"]][0]


def test_new_only_never_switches(server, run_async, switches):
    _running(server, "x1", "x2")
    status, body = _call(server, run_async, "PUT", "/api/new-session-defaults/model",
                         body={"value": "Opus"})
    assert status == 200 and body["offer_running"] is True and body["running"] == 2
    status, body = _call(server, run_async, "PUT", "/api/new-session-defaults/effort",
                         body={"value": "auto"})
    assert status == 200
    assert preferences.get_new_session_defaults(SCOPE_CHAT_ID).model == "Opus"
    assert switches == []
    server.bot._switch_model_core.assert_not_awaited()
    server.bot._switch_effort_core.assert_not_awaited()


def test_put_needs_the_chat_settings_rule(server, run_async):
    status, _ = _call(server, run_async, "PUT", "/api/new-session-defaults/effort",
                      user_id=DEVELOPER_ID, body={"value": "low"})
    assert status == 403
    assert preferences.get_new_session_defaults(SCOPE_CHAT_ID).effort == ""


@pytest.mark.parametrize("field,value", [("effort", "ultracode"), ("model", "Nope"),
                                         ("cwd", "/x"), ("effort", 3)])
def test_put_bad_values(server, run_async, field, value):
    status, _ = _call(server, run_async, "PUT", f"/api/new-session-defaults/{field}",
                      body={"value": value})
    assert status == 400


def test_no_offer_for_default_model_or_without_running(server, run_async):
    status, body = _call(server, run_async, "PUT", "/api/new-session-defaults/model",
                         body={"value": "Opus"})
    assert body["offer_running"] is False
    _running(server, "x1")
    status, body = _call(server, run_async, "PUT", "/api/new-session-defaults/model",
                         body={"value": ""})
    assert body["offer_running"] is False


def test_apply_model_without_confirm_is_400(server, run_async, switches):
    _running(server, "x1")
    preferences.set_new_session_default(SCOPE_CHAT_ID, "model", "Opus")
    status, body = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                         body={"field": "model", "value": "Opus"})
    assert (status, body["error"]) == (400, "confirm_required")
    assert switches == []


def test_apply_model_with_confirm(server, run_async, switches):
    _running(server, "x1", "x2")
    preferences.set_new_session_default(SCOPE_CHAT_ID, "model", "Opus")
    status, body = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                         body={"field": "model", "value": "Opus", "confirm_reread": True})
    assert status == 200
    assert switches == [(SCOPE_CHAT_ID, ADMIN_ID, "model", "Opus")]
    assert body["results"][0] == {"label": "x1", "result": "switched", "now": "Opus 5.5",
                                  "detail": ""}
    assert body["results"][1]["reason"] == "busy" and body["results"][1]["detail"]
    # The report is mirrored to the chat.
    server.bot._app.bot.send_message.assert_awaited()


def test_apply_effort_needs_no_confirm(server, run_async, switches):
    _running(server, "x1")
    preferences.set_new_session_default(SCOPE_CHAT_ID, "effort", "high")
    status, _ = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                      body={"field": "effort", "value": "high"})
    assert status == 200 and switches[0][2:] == ("effort", "high")


def test_apply_a_stale_value_is_400(server, run_async, switches):
    _running(server, "x1")
    preferences.set_new_session_default(SCOPE_CHAT_ID, "model", "Sonnet")
    status, body = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                         body={"field": "model", "value": "Opus", "confirm_reread": True})
    assert (status, body["error"]) == (400, "stale")
    status, body = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                         body={"field": "model", "value": "", "confirm_reread": True})
    assert status == 400
    assert switches == []


def test_apply_needs_the_chat_settings_rule(server, run_async, switches):
    preferences.set_new_session_default(SCOPE_CHAT_ID, "effort", "high")
    status, _ = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                      user_id=DEVELOPER_ID, body={"field": "effort", "value": "high"})
    assert status == 403 and switches == []


def test_apply_running_is_409(server, run_async, switches):
    preferences.set_new_session_default(SCOPE_CHAT_ID, "effort", "high")
    model_effort._applying(server.bot).add(SCOPE_CHAT_ID)
    status, body = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                         body={"field": "effort", "value": "high"})
    assert (status, body["error"]) == (409, "apply_running")
    assert switches == []


def test_session_options_and_create_carry_effort(server, run_async, monkeypatch):
    preferences.set_new_session_default(SCOPE_CHAT_ID, "effort", "low")
    status, body = _call(server, run_async, "GET", "/api/session-options")
    assert body["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert body["default_effort"] == "low"
    got = {}

    async def create(label, **kw):
        got.update(kw)
        return f"claude-{label}", ""
    server.bot.create_session = create
    status, body = _call(server, run_async, "POST", "/api/sessions",
                         body={"name": "x9", "mode": "ask"})
    assert status == 200 and got.get("effort") == "low"
    got.clear()
    status, _ = _call(server, run_async, "POST", "/api/sessions",
                      body={"name": "x8", "mode": "ask", "effort": "max"})
    assert got.get("effort") == "max"
    status, _ = _call(server, run_async, "POST", "/api/sessions",
                      body={"name": "x7", "mode": "ask", "effort": "-x"})
    assert status == 400


def test_apply_passes_the_offered_sessions_and_says_what_claude_code_saved(
        server, run_async):
    """rev-iter1-009: the labels the page's offer named reach the apply (one
    that ended since is reported). rev-iter1-006: the 📌 line comes back for
    the page, once per model."""
    _running(server, "x1", "x2")
    preferences.set_new_session_default(SCOPE_CHAT_ID, "effort", "high")
    got = []

    async def apply(chat_id, user_id, field, value, expected=None):
        got.append(expected)
        return [ApplyResult("x1", "switched", now="high", saved="high",
                            saved_model="Opus 5.5"),
                ApplyResult("x2", "switched", now="high", saved="high",
                            saved_model="Opus 5.5"),
                ApplyResult("x3", "skipped", "not_live")]
    server.bot._apply_default_to_running = apply
    status, body = _call(server, run_async, "POST", "/api/new-session-defaults/apply",
                         body={"field": "effort", "value": "high",
                               "sessions": ["x1", "x2", "x3", 7]})
    assert status == 200
    assert got == [["x1", "x2", "x3"]]
    assert body["saved_notes"] == [
        "📌 Claude Code made high the default effort for Opus 5.5 in new sessions too."]
    assert body["results"][2]["result"] == "skipped" and body["results"][2]["detail"]


def test_put_names_the_running_sessions(server, run_async):
    _running(server, "x2", "x1")
    status, body = _call(server, run_async, "PUT", "/api/new-session-defaults/effort",
                         body={"value": "low"})
    assert status == 200
    assert body["running_labels"] == ["x1", "x2"]
