"""New sessions defaults and "Also switch the running sessions", in chat
(/settings -> New sessions) and in the Mini App (design.md criteria 9, 10,
11; entrypoints.md routes and callback prefixes)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from aipager import preferences
from aipager.state import Status

LEVELS = ["low", "medium", "high", "xhigh", "max"]


def _edits(rig):
    """(text, markup) of every edit the bot made, in order."""
    out = []
    for c in rig.bot._app.bot.edit_message_text.await_args_list:
        out.append((c.kwargs.get("text", c.args[0] if c.args else ""),
                    c.kwargs.get("reply_markup")))
    return out


def _all_callbacks(rig, h, *extra):
    datas = []
    for m in h.every_markup(rig.bot._app.bot, *extra):
        datas += [b[1] for b in h.buttons(m) if b[1]]
    return datas


def _token(rig, h, kind, *extra):
    found = [d for d in _all_callbacks(rig, h, *extra) if d.startswith(f"_:set:ns:{kind}:")]
    assert found, f"no _:set:ns:{kind}: button shown"
    return found[-1]


def _save_model(rig, run_async, h, user=None, chat=None, value="opus"):
    """``/model new <value>`` (a surface that stores first, then offers)."""
    return rig.cmd(run_async, "_handle_model_cmd", f"/model new {value}",
                   user_id=user or h.ALICE, chat_id=chat or h.GROUP)


def _offer_from(u, h):
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m) if b[1]]
    return {d.split(":")[3]: d for d in datas if d.startswith("_:set:ns:")}


def _sessions(rig, h, *labels, **kw):
    return [rig.session(lb, model_name="Sonnet 5.5", model_id="claude-sonnet-5-5", **kw)
            for lb in labels]


# ===== chat: storing never switches (criterion 9) ===========================================

def test_settings_effort_tap_saves_the_default(rig, run_async, h):
    rig.tap(run_async, "_:set:ns:effort:high", user_id=h.ALICE, chat_id=h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == "high"


def test_settings_effort_default_tap_clears(rig, run_async, h):
    preferences.set_new_session_default(h.GROUP, "effort", "max")
    rig.tap(run_async, "_:set:ns:effort:default", user_id=h.ALICE, chat_id=h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == ""


def test_settings_effort_tap_never_switches_running_sessions(rig, run_async, h):
    _sessions(rig, h, "x1", "x2")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_settings_effort_tap_by_a_group_user_changes_nothing(rig, run_async, h):
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.BOB, chat_id=h.GROUP)
    assert preferences.get_new_session_defaults(h.GROUP).effort == ""


def test_settings_effort_view_is_one_row_of_five_plus_default(rig, run_async, h):
    rig.tap(run_async, "_:set:ns:effort", user_id=h.ALICE, chat_id=h.GROUP)
    markup = _edits(rig)[-1][1]
    rows = h.rows(markup)
    assert [f"_:set:ns:effort:{lv}" for lv in LEVELS] in rows and \
        any("_:set:ns:effort:default" in r for r in rows)


def test_offer_follows_a_save_with_running_sessions(rig, run_async, h):
    _sessions(rig, h, "x1")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    kinds = {d.split(":")[3] for d in _all_callbacks(rig, h) if d.startswith("_:set:ns:")}
    assert {"only", "run"} <= kinds


def test_no_offer_without_running_sessions(rig, run_async, h):
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    assert not any(d.startswith("_:set:ns:run:") for d in _all_callbacks(rig, h))


def test_only_switches_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "only"), user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


# ===== chat: effort "run" applies at once ================================================

def test_effort_run_switches_each_running_session_of_the_chat(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    assert sorted(rig.effort_typed()) == [("claude-x1", "/effort low"),
                                          ("claude-x2", "/effort low")]


def test_effort_run_never_touches_another_chats_session(rig, run_async, h):
    rig.session("x1")
    rig.session("far", h.OTHER)
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed("claude-far") == []


def test_effort_run_shows_no_warning(rig, run_async, h):
    rig.session("x1")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    assert not any(d.startswith("_:set:ns:runok:") for d in _all_callbacks(rig, h))


def test_effort_default_run_types_auto(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "high")
    rig.tap(run_async, "_:set:ns:effort:default", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort auto")]


def test_effort_run_report_lists_every_session(rig, run_async, h):
    rig.session("x1")
    rig.session("x2", status=Status.BUSY)
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    report = _edits(rig)[-1][0]
    assert "x1" in report and "x2" in report


def test_effort_run_skips_busy_and_continues(rig, run_async, h):
    rig.session("a1")
    rig.session("b2", status=Status.BUSY)
    rig.session("c3")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    assert sorted(n for n, _t in rig.effort_typed()) == ["claude-a1", "claude-c3"]


# ===== chat: model "run" needs the warning (criterion 10) =================================

def test_model_run_only_shows_the_warning(rig, run_async, h):
    _sessions(rig, h, "x1", "x2")
    u = _save_model(rig, run_async, h)
    rig.tap(run_async, _offer_from(u, h)["run"], user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_warning_starts_with_the_warning_sign(rig, run_async, h):
    _sessions(rig, h, "x1")
    u = _save_model(rig, run_async, h)
    rig.tap(run_async, _offer_from(u, h)["run"], user_id=h.ALICE, chat_id=h.GROUP)
    assert _edits(rig)[-1][0].startswith("⚠️")


def test_model_warning_says_the_cache_is_reread_and_advises_compact(rig, run_async, h):
    _sessions(rig, h, "x1")
    u = _save_model(rig, run_async, h)
    rig.tap(run_async, _offer_from(u, h)["run"], user_id=h.ALICE, chat_id=h.GROUP)
    text = _edits(rig)[-1][0]
    assert "prompt cache" in text and "/compact" in text


def test_model_warning_confirm_button_is_danger_styled(rig, run_async, h):
    _sessions(rig, h, "x1", "x2")
    u = _save_model(rig, run_async, h)
    rig.tap(run_async, _offer_from(u, h)["run"], user_id=h.ALICE, chat_id=h.GROUP)
    confirm = [b for b in h.buttons(_edits(rig)[-1][1]) if b[1].startswith("_:set:ns:runok:")]
    assert [(b[2], "2" in b[0]) for b in confirm] == [("danger", True)]


def _warned(rig, run_async, h):
    u = _save_model(rig, run_async, h)
    rig.tap(run_async, _offer_from(u, h)["run"], user_id=h.ALICE, chat_id=h.GROUP)
    return _token(rig, h, "runok")


def test_model_runok_after_the_warning_switches_each_session(rig, run_async, h):
    _sessions(rig, h, "x1", "x2")
    ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert sorted(rig.typed) == [("claude-x1", "/model opus"), ("claude-x2", "/model opus")]


def test_model_runok_report_names_each_session(rig, run_async, h):
    _sessions(rig, h, "x1", "x2")
    ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    report = _edits(rig)[-1][0]
    assert "x1" in report and "x2" in report


def test_model_runok_without_the_warning_switches_nothing(rig, run_async, h):
    """The runok token forged from the offer's own token, before ``run``."""
    _sessions(rig, h, "x1")
    u = _save_model(rig, run_async, h)
    token = _offer_from(u, h)["run"].rsplit(":", 1)[1]
    rig.tap(run_async, f"_:set:ns:runok:{token}", user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_runok_by_another_admin_switches_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.DAVE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_runok_after_losing_admin_switches_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    ok = _warned(rig, run_async, h)
    group = rig.bot.scopes[0]
    members = tuple(replace(m, role="user") if m.id == h.ALICE else m
                    for m in group.members)
    rig.bot.scopes = [replace(group, members=members)] + list(rig.bot.scopes[1:])
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_runok_after_the_default_changed_switches_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    ok = _warned(rig, run_async, h)
    preferences.set_new_session_default(h.GROUP, "model", "Haiku")
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_runok_with_an_unknown_token_switches_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    _warned(rig, run_async, h)
    rig.tap(run_async, "_:set:ns:runok:deadbeef", user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_runok_toasts_when_out_of_date(rig, run_async, h):
    _sessions(rig, h, "x1")
    ok = _warned(rig, run_async, h)
    q = rig.tap(run_async, ok, user_id=h.DAVE, chat_id=h.GROUP)
    assert any(a for a in h.answers(q))


def test_model_cancel_on_the_warning_switches_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    _warned(rig, run_async, h)
    rig.tap(run_async, _token(rig, h, "only"), user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_runok_twice_switches_once(rig, run_async, h):
    _sessions(rig, h, "x1")
    ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == [("claude-x1", "/model opus")]


def test_model_default_save_offers_nothing(rig, run_async, h):
    _sessions(rig, h, "x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    u = _save_model(rig, run_async, h, value="default")
    assert "run" not in _offer_from(u, h)


# ===== Mini App: GET / PUT (criterion 9) ======================================================

def _get(rig, run_async, h, user, chat):
    async def fn(c):
        r = await c.get("/api/new-session-defaults", headers=h.hdr(user, chat))
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _put(rig, run_async, h, field, value, user=None, chat=None, body=None):
    async def fn(c):
        r = await c.put(f"/api/new-session-defaults/{field}",
                        headers=h.hdr(user or h.ALICE, chat or h.GROUP),
                        json=body if body is not None else {"value": value})
        try:
            return r.status, await r.json()
        except Exception:
            return r.status, None
    return rig.http(run_async, fn)


def _apply(rig, run_async, h, body, user=None, chat=None):
    async def fn(c):
        r = await c.post("/api/new-session-defaults/apply",
                         headers=h.hdr(user or h.ALICE, chat or h.GROUP), json=body)
        try:
            return r.status, await r.json()
        except Exception:
            return r.status, None
    return rig.http(run_async, fn)


def test_get_defaults_shape(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "high")
    status, body = _get(rig, run_async, h, h.ALICE, h.GROUP)
    assert (status, body["effort"], body["model"], body["can_change"], body["running"]) == \
        (200, "high", "", True, 1)


def test_get_defaults_group_user_cannot_change(rig, run_async, h):
    status, body = _get(rig, run_async, h, h.BOB, h.GROUP)
    assert (status, body["can_change"]) == (200, False)


def test_get_defaults_own_private_chat_can_change(rig, run_async, h):
    status, body = _get(rig, run_async, h, h.BOB, h.BOB_DM)
    assert (status, body["can_change"]) == (200, True)


def test_put_effort_saves(rig, run_async, h):
    status, body = _put(rig, run_async, h, "effort", "xhigh")
    assert (status, body["values"]["effort"],
            preferences.get_new_session_defaults(h.GROUP).effort) == (200, "xhigh", "xhigh")


def test_put_effort_never_switches_running_sessions(rig, run_async, h):
    rig.session("x1")
    _put(rig, run_async, h, "effort", "low")
    assert rig.typed == []


def test_put_model_never_switches_running_sessions(rig, run_async, h):
    _sessions(rig, h, "x1")
    _put(rig, run_async, h, "model", "Opus")
    assert rig.typed == []


def test_put_offers_running_when_sessions_run(rig, run_async, h):
    rig.session("x1")
    status, body = _put(rig, run_async, h, "effort", "low")
    assert (status, body["offer_running"], body["running"], body["changed"]) == \
        (200, True, 1, True)


def test_put_offers_nothing_without_sessions(rig, run_async, h):
    status, body = _put(rig, run_async, h, "effort", "low")
    assert (status, body["offer_running"]) == (200, False)


def test_put_model_default_offers_nothing(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _put(rig, run_async, h, "model", "")
    assert (status, body["offer_running"], body["values"]["model"]) == (200, False, "")


def test_put_same_value_is_not_a_change(rig, run_async, h):
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _put(rig, run_async, h, "effort", "low")
    assert (status, body["changed"]) == (200, False)


def test_put_effort_auto_is_claude_codes_default(rig, run_async, h):
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _put(rig, run_async, h, "effort", "auto")
    assert (status, preferences.get_new_session_defaults(h.GROUP).effort) == (200, "")


def test_put_by_a_group_user_is_403(rig, run_async, h):
    status, _ = _put(rig, run_async, h, "effort", "low", user=h.BOB)
    assert (status, preferences.get_new_session_defaults(h.GROUP).effort) == (403, "")


def test_put_by_read_only_is_403(rig, run_async, h):
    status, _ = _put(rig, run_async, h, "effort", "low", user=h.RO)
    assert status == 403


def test_put_in_own_private_chat_is_allowed(rig, run_async, h):
    status, _ = _put(rig, run_async, h, "effort", "max", user=h.BOB, chat=h.BOB_DM)
    assert (status, preferences.get_new_session_defaults(h.BOB_DM).effort) == (200, "max")


@pytest.mark.parametrize("field,value", [("effort", "ultra"), ("effort", "-x"),
                                         ("colour", "low"), ("model", "-x"),
                                         ("effort", 5)],
                         ids=["bad-level", "dash", "bad-field", "dash-model", "number"])
def test_put_bad_field_or_value_is_400(rig, run_async, h, field, value):
    status, _ = _put(rig, run_async, h, field, value)
    assert (status, preferences.get_new_session_defaults(h.GROUP).effort) == (400, "")


def test_put_rate_limited_is_429(rig, run_async, h, monkeypatch):
    from aipager.miniapp.server import MiniAppServer
    monkeypatch.setattr(MiniAppServer, "_allow_write", lambda self, uid: False)
    status, _ = _put(rig, run_async, h, "effort", "low")
    assert status == 429


# ===== Mini App: apply (criteria 10, 11) =========================================================

def test_apply_model_without_confirm_is_400_confirm_required(rig, run_async, h):
    _sessions(rig, h, "x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus"})
    assert (status, body.get("error"), rig.typed) == (400, "confirm_required", [])


def test_apply_model_with_confirm_false_is_400(rig, run_async, h):
    _sessions(rig, h, "x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": False})
    assert (status, body.get("error"), rig.typed) == (400, "confirm_required", [])


def test_apply_model_with_confirm_switches(rig, run_async, h):
    _sessions(rig, h, "x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": True})
    assert (status, [r["label"] for r in body["results"]],
            [t for _n, t in rig.typed]) == (200, ["x1"], ["/model opus"])


def test_apply_stale_value_is_400(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "high"})
    assert (status, body.get("error"), rig.typed) == (400, "stale", [])


def test_apply_model_when_default_is_default_model_is_stale(rig, run_async, h):
    _sessions(rig, h, "x1")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "",
                                              "confirm_reread": True})
    assert (status, body.get("error"), rig.typed) == (400, "stale", [])


def test_apply_by_a_group_user_is_403(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, _ = _apply(rig, run_async, h, {"field": "effort", "value": "low"}, user=h.BOB)
    assert (status, rig.typed) == (403, [])


def test_apply_rate_limited_is_429(rig, run_async, h, monkeypatch):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    from aipager.miniapp.server import MiniAppServer
    monkeypatch.setattr(MiniAppServer, "_allow_write", lambda self, uid: False)
    status, _ = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert (status, rig.typed) == (429, [])


def test_apply_effort_needs_no_confirm(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert (status, body["results"][0]["result"]) == (200, "switched")


def _results(body):
    return {r["label"]: (r["result"], r.get("reason")) for r in body["results"]}


def test_apply_effort_reports_each_skip_with_its_reason(rig, run_async, h):
    rig.session("a-ok")
    rig.session("b-busy", status=Status.BUSY)
    rig.session("c-prompt", status=Status.INTERACTIVE)
    rig.session("d-noeffort", effort="")
    rig.session("e-old", model_id="claude-opus-4-5")
    rig.session("f-already", effort="low")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    got = _results(body)
    assert (status, got["a-ok"][0], got["b-busy"], got["c-prompt"], got["d-noeffort"],
            got["e-old"], got["f-already"][0]) == (
        200, "switched", ("skipped", "busy"), ("skipped", "prompt_open"),
        ("skipped", "no_effort"), ("skipped", "needs_reread"), "already")


def test_apply_types_nothing_into_skipped_sessions(rig, run_async, h):
    rig.session("a-ok")
    rig.session("b-busy", status=Status.BUSY)
    rig.session("f-already", effort="low")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert [n for n, _t in rig.effort_typed()] == ["claude-a-ok"]


def test_apply_ended_session_is_not_switched(rig, run_async, h):
    rig.session("a-ok")
    rig.session("z-gone", status=Status.GONE)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    got = _results(body)
    assert (rig.effort_typed("claude-z-gone"),
            "z-gone" not in got or got["z-gone"][0] == "skipped") == ([], True)


def test_apply_skips_sessions_when_the_person_may_not_prompt(rig, run_async, h, tmp_path):
    """A custom role that may change the chat's settings but not prompt:
    every session is skipped with ``no_permission``, nothing is typed."""
    from aipager.policy import load_policy
    from aipager.scope import Member
    (tmp_path / "policy.yaml").write_text(
        "roles:\n  steward:\n    can_manage: true\n    can_prompt: false\n")
    rig.bot.policy = load_policy(tmp_path / "policy.yaml", tmp_path / "policy.d")
    group = rig.bot.scopes[0]
    rig.bot.scopes = [replace(group, members=group.members + (
        Member(id=77, label="sam", role="steward"),))] + list(rig.bot.scopes[1:])
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"}, user=77)
    assert (status, _results(body)["x1"], rig.typed) == \
        (200, ("skipped", "no_permission"), [])


def test_apply_never_reaches_another_chat(rig, run_async, h):
    rig.session("x1")
    rig.session("far", h.OTHER)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert ("far" in _results(body), rig.effort_typed("claude-far")) == (False, [])


def test_apply_continues_after_a_failed_send(rig, run_async, h, monkeypatch):
    rig.session("a1")
    rig.session("b2")
    rig.session("c3")
    from aipager.dtach import inject
    inner = inject.send_text_and_enter

    async def fail_b2(name, body, *a, **kw):
        if name == "claude-b2":
            rig.typed.append((name, body))
            return False
        return await inner(name, body, *a, **kw)
    monkeypatch.setattr(inject, "send_text_and_enter", fail_b2)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    got = _results(body)
    assert (status, got["a1"][0], got["b2"][0] != "switched", got["c3"][0]) == \
        (200, "switched", True, "switched")


def test_apply_in_label_order(rig, run_async, h):
    rig.session("c3")
    rig.session("a1")
    rig.session("b2")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert [n for n, _t in rig.effort_typed()] == ["claude-a1", "claude-b2", "claude-c3"]


def test_second_concurrent_apply_is_409(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")   # the first one waits
    preferences.set_new_session_default(h.GROUP, "effort", "low")

    async def fn(c):
        body = {"field": "effort", "value": "low"}
        first = asyncio.ensure_future(c.post("/api/new-session-defaults/apply",
                                             headers=h.hdr(h.ALICE, h.GROUP), json=body))
        for _ in range(300):
            if rig.effort_typed():
                break
            await asyncio.sleep(0.01)
        second = await c.post("/api/new-session-defaults/apply",
                              headers=h.hdr(h.ALICE, h.GROUP), json=body)
        s2 = second.status
        e2 = (await second.json()).get("error")
        await first
        return s2, e2
    assert rig.http(run_async, fn) == (409, "apply_running")


def test_apply_running_in_one_chat_does_not_block_another(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
    rig.session("mine", h.BOB_DM)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    preferences.set_new_session_default(h.BOB_DM, "effort", "low")

    async def fn(c):
        first = asyncio.ensure_future(c.post(
            "/api/new-session-defaults/apply", headers=h.hdr(h.ALICE, h.GROUP),
            json={"field": "effort", "value": "low"}))
        for _ in range(300):
            if rig.effort_typed():
                break
            await asyncio.sleep(0.01)
        second = await c.post("/api/new-session-defaults/apply",
                              headers=h.hdr(h.BOB, h.BOB_DM),
                              json={"field": "effort", "value": "low"})
        await first
        return second.status
    assert rig.http(run_async, fn) == 200


def test_apply_model_result_is_switched_with_the_model_now(rig, run_async, h):
    _sessions(rig, h, "x1")
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": True})
    r = body["results"][0]
    assert (status, r["result"], "Opus" in (r.get("now") or "")) == (200, "switched", True)


def test_apply_model_skips_a_session_already_on_it(rig, run_async, h):
    """A session started on the chat's default model is already there."""
    s = rig.session("x1")
    s.launch_model = "opus"
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": True})
    assert (status, body["results"][0]["result"], rig.typed) == (200, "already", [])


def test_model_runok_report_marks_a_switched_session(rig, run_async, h):
    _sessions(rig, h, "x1")
    ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    report = _edits(rig)[-1][0]
    assert "✅" in report and "x1" in report


def test_effort_run_report_marks_a_skipped_session(rig, run_async, h):
    rig.session("x1", status=Status.BUSY)
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, _token(rig, h, "run"), user_id=h.ALICE, chat_id=h.GROUP)
    assert "⏭" in _edits(rig)[-1][0]


# ===== the parked and other-sender skips (tester-iter1-002) ===================================

def test_apply_skips_a_parked_session(rig, run_async, h):
    rig.session("a-ok")
    parked = rig.session("b-parked")
    parked.parked_job = "job-1"       # parked on a Claude Code background job
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    got = _results(body)
    assert (status, got["a-ok"][0], got["b-parked"]) == (200, "switched",
                                                          ("skipped", "parked"))
    assert rig.effort_typed("claude-b-parked") == []


def test_apply_skips_a_session_with_another_members_message_waiting(rig, run_async, h):
    from aipager.policy_snapshot import write_note

    rig.session("a-ok")
    rig.session("b-other")
    # Bob's message to b-other is typed and not taken yet.
    write_note("claude-b-other", None, None, None, msg_id=1, chat_id=h.GROUP,
               sender_key=(h.GROUP, h.BOB), body="hello", raw_text="hello")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    got = _results(body)
    assert (status, got["a-ok"][0], got["b-other"]) == (200, "switched",
                                                         ("skipped", "other_sender"))
    assert rig.effort_typed("claude-b-other") == []


def test_apply_reports_an_offered_session_that_ended(rig, run_async, h):
    """rev-iter1-009: the page sends the sessions its offer named; one that
    ended since is in the report as ended, not left out."""
    rig.session("a-ok")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low",
                                              "sessions": ["a-ok", "b-gone"]})
    got = _results(body)
    assert (status, got["b-gone"]) == (200, ("skipped", "not_live"))
