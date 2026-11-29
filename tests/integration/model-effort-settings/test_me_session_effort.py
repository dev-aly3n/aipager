"""One session's effort: refusals, the switch, its confirmation, the dialog
guard and the message hold (design.md criteria 1-5, 14, 16).

Driven through ``effort_switch_refusal`` / ``_switch_effort_core``, the Mini
App route ``POST /api/sessions/{label}/effort`` and the chat commands; the
stand-in Claude Code answers through statusline datagrams and session
records (conftest).
"""

from __future__ import annotations

import asyncio
import itertools

import pytest

from aipager.bot import session_ops
from aipager.state import Status

_ids = itertools.count(1)


def _fresh_model():
    """A Claude 5 id no other test used: a cancelled dialog teaches the
    daemon its id for the life of the process."""
    return f"claude-fable-9-{next(_ids)}{id(object()) % 9973}"


def _code(sess, target):
    r = session_ops.effort_switch_refusal(sess, target)
    return None if r is None else r[0]


def _post(rig, run_async, h, label, body, user=None, chat=None, raw=None):
    user = h.ALICE if user is None else user
    chat = h.GROUP if chat is None else chat

    async def fn(c):
        kw = {"data": raw} if raw is not None else {"json": body}
        r = await c.post(f"/api/sessions/{label}/effort", headers=h.hdr(user, chat), **kw)
        try:
            data = await r.json()
        except Exception:
            data = await r.text()
        return r.status, data
    return rig.http(run_async, fn)


# ===== effort_switch_refusal, one test per code (criterion 2) =====================

def test_refusal_none_for_an_idle_claude5_session(rig):
    assert _code(rig.session("x1"), "high") is None


def test_refusal_not_live(rig):
    assert _code(rig.session("x1", status=Status.GONE), "high") == "not_live"


def test_refusal_busy(rig):
    assert _code(rig.session("x1", status=Status.BUSY), "high") == "busy"


def test_refusal_prompt_open(rig):
    assert _code(rig.session("x1", status=Status.INTERACTIVE), "high") == "prompt_open"


def test_refusal_unknown_when_never_heard(rig):
    assert _code(rig.session("x1", report=False), "high") == "unknown"


def test_refusal_unknown_without_a_model_id(rig):
    s = rig.session("x1", report=False)
    s.effort_level = "medium"
    s.model_id = ""
    assert _code(s, "high") == "unknown"


def test_refusal_no_effort(rig):
    assert _code(rig.session("x1", effort=""), "high") == "no_effort"


@pytest.mark.parametrize("model_id", ["claude-opus-4-5", "gpt-5",
                                      "us.anthropic.claude-opus-5-5"])
def test_refusal_needs_reread_for_a_non_claude5_model(rig, model_id):
    assert _code(rig.session("x1", model_id=model_id), "high") == "needs_reread"


def test_refusal_already_on_that_level(rig):
    assert _code(rig.session("x1", effort="high"), "high") == "already"


def test_refusal_auto_is_never_already(rig):
    """``auto`` cannot be compared with the level the model reports."""
    assert _code(rig.session("x1", effort="medium"), "auto") is None


def test_refusal_switch_pending_after_an_effort_switch_was_typed(rig, run_async, h):
    s = rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
    run_async(rig.bot._switch_effort_core(s, "high", driver_user_id=h.ALICE))
    assert _code(s, "low") == "switch_pending"


def test_refusal_switch_pending_after_a_model_switch_was_typed(rig):
    s = rig.session("x1")
    session_ops.mark_model_switch_sent(s, "sonnet")
    assert _code(s, "low") == "switch_pending"


def test_refusal_order_busy_before_no_effort(rig):
    """model_switch_refusal first, then the effort rules (design.md 2)."""
    assert _code(rig.session("x1", status=Status.BUSY, effort=""), "high") == "busy"


# ===== the switch (criterion 1) ======================================================

def test_core_types_exactly_slash_effort_level(rig, run_async, h):
    s = rig.session("x1")
    run_async(rig.bot._switch_effort_core(s, "high", driver_user_id=h.ALICE))
    assert rig.typed_into("claude-x1") == ["/effort high"]


def test_core_types_auto_for_the_default(rig, run_async, h):
    s = rig.session("x1")
    run_async(rig.bot._switch_effort_core(s, "auto", driver_user_id=h.ALICE))
    assert rig.typed_into("claude-x1") == ["/effort auto"]


@pytest.mark.parametrize("status", [Status.BUSY, Status.GONE, Status.INTERACTIVE])
def test_core_types_nothing_for_a_refused_session(rig, run_async, h, status):
    s = rig.session("x1", status=status)
    run_async(rig.bot._switch_effort_core(s, "high", driver_user_id=h.ALICE))
    assert rig.typed == []


def test_core_rechecks_after_the_liveness_await(rig, run_async, h, monkeypatch):
    """The session turns BUSY while aipager asks whether it is alive."""
    s = rig.session("x1")

    async def alive_then_busy(name):
        rig.bot.registry.transition(name, Status.BUSY)
        return True
    monkeypatch.setattr("aipager.dtach.inject.is_alive", alive_then_busy)
    run_async(rig.bot._switch_effort_core(s, "high", driver_user_id=h.ALICE))
    assert rig.typed == []


def test_core_types_nothing_into_a_dead_session(rig, run_async, h, monkeypatch):
    from unittest.mock import AsyncMock
    s = rig.session("x1")
    monkeypatch.setattr("aipager.dtach.inject.is_alive", AsyncMock(return_value=False))
    run_async(rig.bot._switch_effort_core(s, "high", driver_user_id=h.ALICE))
    assert rig.typed == []


def test_chat_effort_label_level_types_the_command(rig, run_async, h):
    rig.session("x1")
    rig.cmd(run_async, "_handle_effort_cmd", "/effort x1 high", user_id=h.ALICE,
            chat_id=h.GROUP)
    assert rig.typed_into("claude-x1") == ["/effort high"]


def test_chat_effort_reply_names_the_confirmed_level(rig, run_async, h):
    rig.session("x1")
    u = rig.cmd(run_async, "_handle_effort_cmd", "/effort x1 high", user_id=h.ALICE,
                chat_id=h.GROUP)
    shown = " ".join(h.replies(u) + h.every_text(rig.bot._app.bot))
    assert "high" in shown and "x1" in shown


def test_chat_effort_default_types_auto(rig, run_async, h):
    rig.session("x1")
    rig.cmd(run_async, "_handle_effort_cmd", "/effort x1 default", user_id=h.ALICE,
            chat_id=h.GROUP)
    assert rig.typed_into("claude-x1") == ["/effort auto"]


def test_confirmed_switch_updates_the_session_reading(rig, run_async, h):
    s = rig.session("x1")
    _post(rig, run_async, h, "x1", {"level": "xhigh"})
    assert s.effort_level == "xhigh"


def test_confirmed_switch_is_kept_for_restarts(rig, run_async, h):
    s = rig.session("x1")
    _post(rig, run_async, h, "x1", {"level": "xhigh"})
    assert s.launch_effort == "xhigh"


def test_confirmed_auto_is_kept_for_restarts_as_empty(rig, run_async, h):
    s = rig.session("x1")
    s.launch_effort = "low"
    _post(rig, run_async, h, "x1", {"level": "auto"})
    assert s.launch_effort == ""


# ===== Mini App route statuses (criterion 16) ==========================================

def test_route_switched(rig, run_async, h):
    rig.session("x1")
    status, body = _post(rig, run_async, h, "x1", {"level": "high"})
    assert (status, body["status"], body["effort"], body["previous_effort"]) == \
        (200, "switched", "high", "medium")


def test_route_downgraded_reports_the_level_in_force(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="cap", cap_to="high")
    status, body = _post(rig, run_async, h, "x1", {"level": "max"})
    assert (status, body["status"], body["effort"], body["requested"]) == \
        (200, "downgraded", "high", "max")


def test_route_kept(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="keep")
    status, body = _post(rig, run_async, h, "x1", {"level": "xhigh"})
    assert (status, body["status"], body["effort"]) == (200, "kept", "medium")


def test_route_already_types_nothing(rig, run_async, h):
    rig.session("x1", effort="high")
    status, body = _post(rig, run_async, h, "x1", {"level": "high"})
    assert (status, body["status"], rig.typed) == (200, "already", [])


def test_route_auto_switched(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(auto_to="high")
    status, body = _post(rig, run_async, h, "x1", {"level": "auto"})
    assert (status, body["status"]) == (200, "switched")


@pytest.mark.parametrize("body", [{"level": "ultra"}, {"level": ""}, {"level": None},
                                  {"level": "ultracode"}, {}, {"lvl": "high"},
                                  {"level": "-x"}])
def test_route_bad_level_is_400(rig, run_async, h, body):
    rig.session("x1")
    status, data = _post(rig, run_async, h, "x1", body)
    assert (status, rig.typed) == (400, [])


def test_route_non_json_body_is_400(rig, run_async, h):
    rig.session("x1")
    status, _ = _post(rig, run_async, h, "x1", None, raw=b"not json")
    assert status == 400


def test_route_read_only_member_is_403(rig, run_async, h):
    rig.session("x1")
    status, data = _post(rig, run_async, h, "x1", {"level": "high"}, user=h.RO)
    assert (status, rig.typed) == (403, [])


def test_route_user_member_may_switch(rig, run_async, h):
    rig.session("x1")
    status, data = _post(rig, run_async, h, "x1", {"level": "high"}, user=h.BOB)
    assert (status, data["status"]) == (200, "switched")


def test_route_rate_limited_is_429(rig, run_async, h, monkeypatch):
    rig.session("x1")
    from aipager.miniapp.server import MiniAppServer
    monkeypatch.setattr(MiniAppServer, "_allow_write", lambda self, uid: False)
    status, _ = _post(rig, run_async, h, "x1", {"level": "high"})
    assert (status, rig.typed) == (429, [])


def test_route_unknown_session_is_404_on_detail(rig, run_async, h):
    async def fn(c):
        r = await c.get("/api/sessions/nosuch", headers=h.hdr(h.ALICE, h.GROUP))
        return r.status
    assert rig.http(run_async, fn) == 404


@pytest.mark.parametrize("make,code", [
    (dict(status=Status.BUSY), "busy"),
    (dict(status=Status.INTERACTIVE), "prompt_open"),
    (dict(status=Status.GONE), "not_live"),
    (dict(report=False), "unknown"),
    (dict(effort=""), "no_effort"),
    (dict(model_id="claude-sonnet-4-5"), "needs_reread"),
], ids=["busy", "prompt_open", "not_live", "unknown", "no_effort", "needs_reread"])
def test_route_refusal_is_409_with_its_code(rig, run_async, h, make, code):
    rig.session("x1", **make)
    status, body = _post(rig, run_async, h, "x1", {"level": "high"})
    assert (status, body.get("error"), rig.typed) == (409, code, [])


def test_route_switch_pending_is_409(rig, run_async, h):
    s = rig.session("x1")
    session_ops.mark_model_switch_sent(s, "sonnet")
    status, body = _post(rig, run_async, h, "x1", {"level": "high"})
    assert (status, body.get("error")) == (409, "switch_pending")


def test_detail_carries_effort_and_switch_availability(rig, run_async, h):
    rig.session("x1", effort="low")

    async def fn(c):
        r = await c.get("/api/sessions/x1", headers=h.hdr(h.ALICE, h.GROUP))
        return await r.json()
    body = rig.http(run_async, fn)
    assert (body["effort"], body["effort_switch"]["available"],
            body["effort_switch"]["levels"]) == \
        ("low", True, ["low", "medium", "high", "xhigh", "max", "auto"])


def test_detail_unavailable_switch_names_its_code(rig, run_async, h):
    rig.session("x1", status=Status.BUSY)

    async def fn(c):
        r = await c.get("/api/sessions/x1", headers=h.hdr(h.ALICE, h.GROUP))
        return await r.json()
    sw = rig.http(run_async, fn)["effort_switch"]
    assert (sw["available"], sw["code"], bool(sw["reason"])) == (False, "busy", True)


def test_detail_never_heard_effort_is_null(rig, run_async, h):
    rig.session("x1", report=False)

    async def fn(c):
        r = await c.get("/api/sessions/x1", headers=h.hdr(h.ALICE, h.GROUP))
        return await r.json()
    assert rig.http(run_async, fn)["effort"] is None


def test_session_options_lists_the_five_efforts(rig, run_async, h):
    async def fn(c):
        r = await c.get("/api/session-options", headers=h.hdr(h.ALICE, h.GROUP))
        return await r.json()
    assert rig.http(run_async, fn)["efforts"] == ["low", "medium", "high", "xhigh", "max"]


# ===== the dialog guard (criterion 3) ====================================================

def test_dialog_after_the_write_is_cancelled_with_escape(rig, run_async, h):
    # The real typing path: the dialog's Escape needs aipager's own write
    # stamp (nothing written or hooked since it), as the timeout's does.
    rig.real_typing = True
    rig.session("x1", model_id=_fresh_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    status, body = _post(rig, run_async, h, "x1", {"level": "low"})
    assert (status, body["status"]) == (200, "cancelled_dialog")


def test_dialog_gets_exactly_one_escape(rig, run_async, h):
    # The real typing path: the dialog's Escape needs aipager's own write
    # stamp (nothing written or hooked since it), as the timeout's does.
    rig.real_typing = True
    rig.session("x1", model_id=_fresh_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    _post(rig, run_async, h, "x1", {"level": "low"})
    assert len(rig.escapes()) == 1


def test_dialog_teaches_the_model_id(rig, run_async, h):
    # The real typing path: the dialog's Escape needs aipager's own write
    # stamp (nothing written or hooked since it), as the timeout's does.
    rig.real_typing = True
    model = _fresh_model()
    rig.session("x1", model_id=model)
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    _post(rig, run_async, h, "x1", {"level": "low"})
    other = rig.session("x2", model_id=model)
    assert _code(other, "low") == "needs_reread"


def test_dialog_learning_does_not_spread_to_other_models(rig, run_async, h):
    # The real typing path: the dialog's Escape needs aipager's own write
    # stamp (nothing written or hooked since it), as the timeout's does.
    rig.real_typing = True
    rig.session("x1", model_id=_fresh_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    _post(rig, run_async, h, "x1", {"level": "low"})
    other = rig.session("x2", model_id=_fresh_model())
    assert _code(other, "low") is None


def test_dialog_effort_unchanged(rig, run_async, h):
    # The real typing path: the dialog's Escape needs aipager's own write
    # stamp (nothing written or hooked since it), as the timeout's does.
    rig.real_typing = True
    s = rig.session("x1", model_id=_fresh_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    _post(rig, run_async, h, "x1", {"level": "low"})
    assert (s.effort_level, s.launch_effort) == ("medium", "")


def test_no_escape_after_a_confirmed_switch(rig, run_async, h):
    rig.session("x1")
    _post(rig, run_async, h, "x1", {"level": "high"})
    assert rig.escapes() == []


def test_no_report_is_unconfirmed(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
    status, body = _post(rig, run_async, h, "x1", {"level": "low"})
    assert (status, body["status"]) == (200, "unconfirmed")


def test_a_settled_switch_releases_the_pending_mark(rig, run_async, h):
    s = rig.session("x1")
    _post(rig, run_async, h, "x1", {"level": "high"})
    assert _code(s, "low") is None


# ===== the hold (criterion 4) ===============================================================

def test_message_sent_during_the_switch_waits_until_confirmed(rig, run_async, h, mk_update):
    """A message typed into an effort dialog would answer it: it is held
    until the session reports the new level, then typed after /effort."""
    rig.session("x1")
    rig.bot.registry.last_active_session = "claude-x1"
    slow = h.Behaviour(kind="silent")
    rig.behaviour["claude-x1"] = slow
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
            for _ in range(200):
                if rig.effort_typed("claude-x1"):
                    break
                await asyncio.sleep(0.01)
            upd = mk_update("please continue", message_id=4242, user_id=h.ALICE,
                            chat_id=h.GROUP)
            from unittest.mock import MagicMock
            await rig.bot._handle_message(upd, MagicMock(bot=MagicMock(id=87654321)))
            await asyncio.sleep(0.2)
            seen["during"] = list(rig.typed_into("claude-x1"))
            await rig.astatusline("claude-x1", effort="high", delay=0)
            resp = await post
            seen["status"] = resp.status
            for _ in range(300):
                if any("please continue" in t for t in rig.typed_into("claude-x1")):
                    break
                await asyncio.sleep(0.02)
            seen["after"] = list(rig.typed_into("claude-x1"))
        finally:
            await client.close()
    run_async(go())
    assert not any("please continue" in t for t in seen["during"]), seen
    assert any("please continue" in t for t in seen["after"]), seen


def test_held_message_follows_the_effort_command(rig, run_async, h, mk_update):
    rig.session("x1")
    rig.bot.registry.last_active_session = "claude-x1"

    async def go():
        from unittest.mock import MagicMock
        rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
        await rig.bot._switch_effort_core(rig.bot.registry.get("claude-x1"), "high",
                                          driver_user_id=h.ALICE)
        upd = mk_update("next step", message_id=4243, user_id=h.ALICE, chat_id=h.GROUP)
        await rig.bot._handle_message(upd, MagicMock(bot=MagicMock(id=87654321)))
        await asyncio.sleep(0.2)
    run_async(go())
    texts = rig.typed_into("claude-x1")
    assert texts[:1] == ["/effort high"] and not any("next step" in t for t in texts)


def test_unconfirmed_presses_one_escape_through_the_real_typing_path(rig, run_async, h):
    """The same as above with aipager's own typing path (its write stamps
    real), so a missing Escape is not an artefact of the stand-in."""
    rig.real_typing = True
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
    _post(rig, run_async, h, "x1", {"level": "low"})
    assert len(rig.escapes()) == 1, rig.keys


def test_no_unconfirmed_escape_after_another_write_since_ours(rig, run_async, h):
    """Something else was typed into the session after aipager's /effort:
    the Escape could land on that, so none is pressed."""
    rig.real_typing = True
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")

    async def go():
        from aiohttp.test_utils import TestClient, TestServer
        from aipager.dtach import inject
        from aipager.miniapp.server import MiniAppServer
        srv = MiniAppServer(rig.bot, rig.bot.registry, port=8765)
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            post = asyncio.ensure_future(client.post(
                "/api/sessions/x1/effort", headers=h.hdr(h.ALICE, h.GROUP),
                json={"level": "low"}))
            for _ in range(200):
                if rig.effort_typed("claude-x1"):
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.3)
            await inject.send_text_and_enter("claude-x1", "typed by someone else")
            resp = await post
            return resp.status, (await resp.json())["status"]
        finally:
            await client.close()
    result = run_async(go())
    assert (result, rig.escapes()) == ((200, "unconfirmed"), []), rig.keys


def test_dialog_closed_just_before_the_escape_gets_no_key(rig, run_async, h, monkeypatch):
    """tester-iter1-004: the dialog is seen once, then closes (answered in the
    terminal) before the key would go out: no key reaches the session. The
    record read is the seam: the read right before the key sees it closed."""
    from aipager import term_dialog

    rig.real_typing = True
    rig.session("x1", model_id=_fresh_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    real_read = term_dialog.fresh_record
    seen = {"waiting": 0}

    async def read(sess):
        entry = await real_read(sess)
        if term_dialog.record_waiting(entry):
            seen["waiting"] += 1
            if seen["waiting"] == 1:
                # Answered in the terminal right after this look.
                rig.dialog_closed(sess.name)
        return entry
    monkeypatch.setattr(term_dialog, "fresh_record", read)
    status, body = _post(rig, run_async, h, "x1", {"level": "low"})
    assert (status, body["status"], rig.escapes()) == (200, "unconfirmed", [])
