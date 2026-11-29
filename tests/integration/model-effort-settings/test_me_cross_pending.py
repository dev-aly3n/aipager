"""A model switch and an effort switch never overlap in one session
(review-1 rev-iter1-001; design.md criteria 2 and 4, docs/commands.md
"While an effort change is being checked the session's model cannot be
switched, and the other way round").

While aipager waits for Claude Code to report a typed ``/effort <level>``
(which may have opened "Change effort level?"), no surface may type
``/model ...`` into that session; while a ``/model`` is being confirmed,
no surface may type ``/effort``. Each surface is tried, each with a control
showing that the same action types when nothing is pending.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from aipager import preferences
from aipager.state import Status

SONNET = "claude-sonnet-5-5"


def _model_typed(rig, name="claude-x1"):
    return [t for t in rig.typed_into(name) if t.startswith("/model")]


def _effort_pending(rig, run_async, h, label="x1"):
    """An effort switch typed and not yet reported (the stand-in stays
    silent), through the exported core."""
    s = rig.bot.registry.get(f"claude-{label}")
    rig.behaviour[s.name] = h.Behaviour(kind="silent")
    run_async(rig.bot._switch_effort_core(s, "high", driver_user_id=h.ALICE))
    assert rig.effort_typed(s.name) == [(s.name, "/effort high")]
    return s


def _upd(text, user, chat):
    u = MagicMock()
    u.effective_chat = MagicMock(id=chat, type="private" if chat > 0 else "supergroup")
    u.effective_user = MagicMock(id=user, username=f"u{user}", first_name="U",
                                 last_name="")
    m = MagicMock()
    m.text = text
    m.caption = None
    m.message_id = 778
    m.reply_to_message = None
    m.quote = None
    m.external_reply = None
    m.forward_origin = None
    m.via_bot = None
    m.media_group_id = None
    m.chat = u.effective_chat
    m.from_user = u.effective_user
    m.reply_text = AsyncMock(return_value=MagicMock(message_id=903))
    u.message = m
    u.effective_message = m
    u.callback_query = None
    return u


def _tap(chat_id, user_id, data, *, msg_id=50):
    q = MagicMock()
    q.data = data
    q.from_user = MagicMock(id=user_id)
    q.message = MagicMock()
    q.message.chat = MagicMock(id=chat_id)
    q.message.chat_id = chat_id
    q.message.message_id = msg_id
    q.message.text = "card"
    q.message.edit_text = AsyncMock()
    q.answer = AsyncMock()
    q.edit_message_text = AsyncMock()
    q.edit_message_reply_markup = AsyncMock()
    u = MagicMock()
    u.callback_query = q
    u.effective_chat = q.message.chat
    u.effective_user = q.from_user
    u.message = None
    return u, q


def _message(rig, run_async, text, user, chat):
    run_async(rig.bot._handle_message(_upd(text, user, chat),
                                      MagicMock(bot=MagicMock(id=87654321))))


def _card_buttons(u, h):
    out = []
    for m in h.reply_markups(u):
        out += h.buttons(m)
    return out


def _model_button(rig, run_async, h, want="sonnet"):
    """The callback data of the model card's button for *want*."""
    u = rig.cmd(run_async, "_handle_model_cmd", "/model x1", user_id=h.ALICE,
                chat_id=h.GROUP)
    found = [b[1] for b in _card_buttons(u, h) if want in b[0].lower()]
    assert found, _card_buttons(u, h)
    return found[0]


def _effort_button(rig, run_async, h, level="high"):
    u = rig.cmd(run_async, "_handle_effort_cmd", "/effort x1", user_id=h.ALICE,
                chat_id=h.GROUP)
    found = [b[1] for b in _card_buttons(u, h)
             if b[0].replace("✅", "").strip() == level]
    assert found, _card_buttons(u, h)
    return found[0]


def _mini_model(rig, run_async, h, model="sonnet"):
    async def fn(c):
        r = await c.post("/api/sessions/x1/model", headers=h.hdr(h.ALICE, h.GROUP),
                         json={"model": model})
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _detail(rig, run_async, h):
    async def fn(c):
        r = await c.get("/api/sessions/x1", headers=h.hdr(h.ALICE, h.GROUP))
        return await r.json()
    return rig.http(run_async, fn)


def _apply(rig, run_async, h, body):
    async def fn(c):
        r = await c.post("/api/new-session-defaults/apply",
                         headers=h.hdr(h.ALICE, h.GROUP), json=body)
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _results(body):
    return {r["label"]: (r["result"], r.get("reason")) for r in body["results"]}


# ===== a model switch while an effort switch is pending ==============================

def test_model_command_types_nothing_during_an_effort_switch(rig, run_async, h):
    rig.session("x1")
    _effort_pending(rig, run_async, h)
    rig.cmd(run_async, "_handle_model_cmd", "/model x1 sonnet", user_id=h.ALICE,
            chat_id=h.GROUP)
    assert _model_typed(rig) == []


def test_model_command_during_an_effort_switch_gets_a_reply(rig, run_async, h):
    rig.session("x1")
    _effort_pending(rig, run_async, h)
    u = rig.cmd(run_async, "_handle_model_cmd", "/model x1 sonnet", user_id=h.ALICE,
                chat_id=h.GROUP)
    shown = h.replies(u) + h.every_text(rig.bot._app.bot)
    assert any(t.strip() for t in shown)


def test_control_model_command_types_without_a_pending_switch(rig, run_async, h):
    rig.session("x1")
    rig.cmd(run_async, "_handle_model_cmd", "/model x1 sonnet", user_id=h.ALICE,
            chat_id=h.GROUP)
    assert _model_typed(rig) == ["/model sonnet"]


def test_model_card_tap_types_nothing_during_an_effort_switch(rig, run_async, h):
    rig.session("x1")
    data = _model_button(rig, run_async, h)
    _effort_pending(rig, run_async, h)
    rig.tap(run_async, data, user_id=h.ALICE, chat_id=h.GROUP)
    assert _model_typed(rig) == []


def test_control_model_card_tap_types_without_a_pending_switch(rig, run_async, h):
    rig.session("x1")
    data = _model_button(rig, run_async, h)
    rig.tap(run_async, data, user_id=h.ALICE, chat_id=h.GROUP)
    assert _model_typed(rig) == ["/model sonnet"]


def test_mini_app_model_route_is_409_switch_pending_during_an_effort_switch(
        rig, run_async, h):
    rig.session("x1")
    _effort_pending(rig, run_async, h)
    status, body = _mini_model(rig, run_async, h)
    assert (status, body.get("error"), _model_typed(rig)) == (409, "switch_pending", [])


def test_mini_app_model_refusal_during_an_effort_switch_has_a_reason(rig, run_async, h):
    rig.session("x1")
    _effort_pending(rig, run_async, h)
    _status, body = _mini_model(rig, run_async, h)
    assert bool(body.get("detail"))


def test_mini_app_detail_disables_the_model_picker_during_an_effort_switch(
        rig, run_async, h):
    rig.session("x1")
    _effort_pending(rig, run_async, h)
    sw = _detail(rig, run_async, h)["model_switch"]
    assert (sw["available"], bool(sw["reason"])) == (False, True)


def test_control_mini_app_detail_model_picker_available_when_idle(rig, run_async, h):
    rig.session("x1")
    assert _detail(rig, run_async, h)["model_switch"]["available"] is True


def test_model_apply_skips_a_session_with_an_effort_switch_pending(rig, run_async, h):
    rig.session("x1", model_id=SONNET, model_name="Sonnet 5.5")
    _effort_pending(rig, run_async, h)
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": True})
    assert (status, _results(body)["x1"], _model_typed(rig)) == \
        (200, ("skipped", "switch_pending"), [])


def test_chat_model_runok_types_nothing_into_a_session_switching_effort(
        rig, run_async, h):
    rig.session("x1", model_id=SONNET, model_name="Sonnet 5.5")
    u = rig.cmd(run_async, "_handle_model_cmd", "/model new opus", user_id=h.ALICE,
                chat_id=h.GROUP)
    run = [b[1] for m in h.reply_markups(u) for b in h.buttons(m)
           if b[1] and b[1].startswith("_:set:ns:run:")]
    rig.tap(run_async, run[0], user_id=h.ALICE, chat_id=h.GROUP)
    ok = [b[1] for m in h.every_markup(rig.bot._app.bot) for b in h.buttons(m)
          if b[1] and b[1].startswith("_:set:ns:runok:")]
    _effort_pending(rig, run_async, h)
    rig.tap(run_async, ok[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert _model_typed(rig) == []


def test_raw_label_model_is_not_typed_while_the_effort_switch_is_checked(
        rig, run_async, h):
    """``/x1 /model sonnet`` is Claude Code's own command, typed raw: it is
    held like any message while the effort change is being checked."""
    rig.session("x1")
    _effort_pending(rig, run_async, h)
    _message(rig, run_async, "/x1 /model sonnet", h.ALICE, h.GROUP)
    assert _model_typed(rig) == []


def test_model_switch_during_a_live_effort_switch_is_refused_then_allowed(
        rig, run_async, h):
    """The race as it happens: the effort switch is in flight through the
    Mini App; the model card is tapped meanwhile (refused); after the
    session reports the new effort the same tap types."""
    rig.session("x1")
    data = _model_button(rig, run_async, h)
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
    seen = {}

    async def go():
        from aiohttp.test_utils import TestClient, TestServer

        from aipager.miniapp.server import MiniAppServer
        srv = MiniAppServer(rig.bot, rig.bot.registry, port=8765)
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            post = asyncio.ensure_future(client.post(
                "/api/sessions/x1/effort", headers=h.hdr(h.ALICE, h.GROUP),
                json={"level": "high"}))
            for _ in range(300):
                if rig.effort_typed("claude-x1"):
                    break
                await asyncio.sleep(0.01)
            u, _q = _tap(h.GROUP, h.ALICE, data)
            await rig.bot._handle_callback(u, MagicMock())
            seen["during"] = _model_typed(rig)
            await rig.astatusline("claude-x1", effort="high", delay=0)
            await post
            u, _q = _tap(h.GROUP, h.ALICE, data, msg_id=51)
            await rig.bot._handle_callback(u, MagicMock())
            seen["after"] = _model_typed(rig)
        finally:
            await client.close()
    run_async(go())
    assert (seen["during"], seen["after"]) == ([], ["/model sonnet"])


# ===== an effort switch while a model switch is pending ==============================

def _during_model_switch(rig, run_async, h, action):
    """Run ``await action()`` while a Mini App ``/model sonnet`` waits for
    its confirmation, then let Claude Code report the new model."""
    b = rig.behaviour["claude-x1"]
    b.model_reply = False
    out = {}

    async def go():
        from aiohttp.test_utils import TestClient, TestServer

        from aipager.miniapp.server import MiniAppServer
        srv = MiniAppServer(rig.bot, rig.bot.registry, port=8765)
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            post = asyncio.ensure_future(client.post(
                "/api/sessions/x1/model", headers=h.hdr(h.ALICE, h.GROUP),
                json={"model": "sonnet"}))
            for _ in range(300):
                if _model_typed(rig):
                    break
                await asyncio.sleep(0.01)
            out["result"] = await action(client)
            b.model_reply = True
            rig._react("claude-x1", "/model sonnet")
            await post
        finally:
            await client.close()
    run_async(go())
    return out["result"]


def test_effort_command_types_nothing_during_a_model_switch(rig, run_async, h):
    rig.session("x1")

    async def act(_c):
        u = _upd("/effort x1 low", h.ALICE, h.GROUP)
        ctx = MagicMock()
        ctx.args = ["x1", "low"]
        await rig.bot._handle_effort_cmd(u, ctx)
        return rig.effort_typed()
    assert _during_model_switch(rig, run_async, h, act) == []


def test_effort_card_tap_types_nothing_during_a_model_switch(rig, run_async, h):
    rig.session("x1")
    data = _effort_button(rig, run_async, h, "low")

    async def act(_c):
        u, _q = _tap(h.GROUP, h.ALICE, data)
        await rig.bot._handle_callback(u, MagicMock())
        return rig.effort_typed()
    assert _during_model_switch(rig, run_async, h, act) == []


def test_control_effort_card_tap_types_when_nothing_is_pending(rig, run_async, h):
    rig.session("x1")
    data = _effort_button(rig, run_async, h, "low")
    rig.tap(run_async, data, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_label_route_effort_types_nothing_during_a_model_switch(rig, run_async, h):
    rig.session("x1")

    async def act(_c):
        await rig.bot._handle_message(_upd("/x1 /effort low", h.ALICE, h.GROUP),
                                      MagicMock(bot=MagicMock(id=87654321)))
        return rig.effort_typed()
    assert _during_model_switch(rig, run_async, h, act) == []


def test_mini_app_effort_route_is_409_during_a_live_model_switch(rig, run_async, h):
    rig.session("x1")

    async def act(c):
        r = await c.post("/api/sessions/x1/effort", headers=h.hdr(h.ALICE, h.GROUP),
                         json={"level": "low"})
        return r.status, (await r.json()).get("error"), rig.effort_typed()
    assert _during_model_switch(rig, run_async, h, act) == (409, "switch_pending", [])


def test_effort_apply_skips_a_session_with_a_model_switch_pending(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")

    async def act(c):
        r = await c.post("/api/new-session-defaults/apply",
                         headers=h.hdr(h.ALICE, h.GROUP),
                         json={"field": "effort", "value": "low"})
        return _results(await r.json())["x1"], rig.effort_typed()
    assert _during_model_switch(rig, run_async, h, act) == \
        (("skipped", "switch_pending"), [])


def test_control_effort_allowed_after_the_model_switch_settles(rig, run_async, h):
    rig.session("x1")

    async def act(_c):
        return None
    _during_model_switch(rig, run_async, h, act)
    rig.cmd(run_async, "_handle_effort_cmd", "/effort x1 low", user_id=h.ALICE,
            chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_busy_model_session_stays_busy_refusal_not_pending(rig, run_async, h):
    """Equivalence check: a BUSY session is refused as busy, not as a
    pending switch (the pending rule does not swallow the others)."""
    rig.session("x1", status=Status.BUSY)
    status, body = _mini_model(rig, run_async, h)
    assert (status, body.get("error")) == (409, "busy")
