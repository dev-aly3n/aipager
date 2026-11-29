""""Also switch the running sessions": what review-1 found and fixes-2
changed (design.md criteria 6, 10, 11; docs/commands.md "New sessions and
the running sessions").

- each session's confirmation starts from its own write (rev-iter1-003);
- the report carries a 📌 line when Claude Code saved a default (-006);
- "New sessions only" / Cancel belong to the offer's person (-007);
- two offers confirmed at once switch once, the second card untouched (-008);
- a session the offer named that ended since is reported (-009);
- the confirm expires after 10 minutes (clock seam ``model_effort._now``);
- parked and other-sender sessions are skipped with their reason.
"""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import preferences
from aipager.bot import model_effort
from aipager.dtach import inject
from aipager.state import Status

SONNET = "claude-sonnet-5-5"


def _bot_edits(rig):
    """(message_id, text) of every edit the bot made through the API."""
    out = []
    for c in rig.bot._app.bot.edit_message_text.await_args_list:
        out.append((c.kwargs.get("message_id"),
                    c.kwargs.get("text", c.args[0] if c.args else "")))
    return out


def _last_edit(rig):
    return _bot_edits(rig)[-1][1]


def _callbacks(rig, h, *extra):
    out = []
    for m in h.every_markup(rig.bot._app.bot, *extra):
        out += [b[1] for b in h.buttons(m) if b[1]]
    return out


def _tokens(rig, h, kind):
    return [d for d in _callbacks(rig, h) if d.startswith(f"_:set:ns:{kind}:")]


def _save_effort(rig, run_async, h, level="low", user=None, chat=None):
    rig.tap(run_async, f"_:set:ns:effort:{level}", user_id=user or h.ALICE,
            chat_id=chat or h.GROUP)


def _model_offer(rig, run_async, h, value="opus"):
    u = rig.cmd(run_async, "_handle_model_cmd", f"/model new {value}",
                user_id=h.ALICE, chat_id=h.GROUP)
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m) if b[1]]
    return {d.split(":")[3]: d for d in datas if d.startswith("_:set:ns:")}


def _warned(rig, run_async, h):
    offer = _model_offer(rig, run_async, h)
    rig.tap(run_async, offer["run"], user_id=h.ALICE, chat_id=h.GROUP)
    return offer, _tokens(rig, h, "runok")[-1]


def _sonnets(rig, *labels, **kw):
    return [rig.session(lb, model_id=SONNET, model_name="Sonnet 5.5", **kw)
            for lb in labels]


def _apply(rig, run_async, h, body, user=None, chat=None):
    async def fn(c):
        r = await c.post("/api/new-session-defaults/apply",
                         headers=h.hdr(user or h.ALICE, chat or h.GROUP), json=body)
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _put(rig, run_async, h, field, value, user=None, chat=None):
    async def fn(c):
        r = await c.put(f"/api/new-session-defaults/{field}",
                        headers=h.hdr(user or h.ALICE, chat or h.GROUP),
                        json={"value": value})
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _results(body):
    return {r["label"]: (r["result"], r.get("reason")) for r in body["results"]}


def _tap_obj(chat_id, user_id, data, *, msg_id):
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


def _saves_model(rig, monkeypatch):
    """The stand-in also saves a typed /model as Claude Code's default
    for new sessions (2.1.303 behaviour)."""
    inner = inject.send_text_and_enter

    async def send(name, body, *a, **kw):
        ok = await inner(name, body, *a, **kw)
        if body.startswith("/model "):
            data = rig.read_settings() or {}
            data["model"] = body.split(" ", 1)[1].strip()
            rig.write_settings(data)
        return ok
    monkeypatch.setattr(inject, "send_text_and_enter", send)


# ===== each confirmation from its own write (rev-iter1-003) ==================================

def test_first_sessions_dialog_is_cancelled_before_the_next_session_is_typed(
        rig, run_async, h, monkeypatch):
    """a1's typed /effort opens the dialog; typing b2 takes long. a1's
    guard must run from a1's own write, not after b2 is typed: its Escape
    goes out while b2's typing still waits."""
    rig.real_typing = True
    rig.session("a1", model_id="claude-fable-6-3001")
    rig.session("b2")
    rig.behaviour["claude-a1"] = h.Behaviour(kind="dialog")
    inner = inject.send_text_and_enter
    seen = {}

    async def send(name, body, *a, **kw):
        if name == "claude-b2" and body.startswith("/effort"):
            end = time.monotonic() + 2.0
            while time.monotonic() < end and not rig.escapes():
                await asyncio.sleep(0.01)
            seen["escape_before_b2"] = bool(rig.escapes())
        return await inner(name, body, *a, **kw)
    monkeypatch.setattr(inject, "send_text_and_enter", send)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert seen == {"escape_before_b2": True}


def test_a_slow_apply_still_confirms_each_session(rig, run_async, h, monkeypatch):
    rig.session("a1")
    rig.session("b2")
    rig.session("c3")
    inner = inject.send_text_and_enter

    async def slow(name, body, *a, **kw):
        await asyncio.sleep(0.3)
        return await inner(name, body, *a, **kw)
    monkeypatch.setattr(inject, "send_text_and_enter", slow)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert {k: v[0] for k, v in _results(body).items()} == \
        {"a1": "switched", "b2": "switched", "c3": "switched"}


# ===== the 📌 saved-default line (rev-iter1-006) =============================================

def test_effort_report_has_a_pin_line_when_claude_code_saved_the_default(
        rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(save=True)
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert "📌" in _last_edit(rig)


def test_control_effort_report_has_no_pin_line_without_a_save(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert "📌" not in _last_edit(rig)


def test_effort_report_pin_line_after_max_is_absent(rig, run_async, h):
    """``max`` is never saved as a default (research r1)."""
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(save=True)
    _save_effort(rig, run_async, h, "max")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert "📌" not in _last_edit(rig)


def test_effort_report_one_pin_line_for_two_sessions_on_one_model(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    rig.behaviour["claude-x1"] = h.Behaviour(save=True)
    rig.behaviour["claude-x2"] = h.Behaviour(save=True)
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert _last_edit(rig).count("📌") == 1


def test_model_report_has_a_pin_line_when_claude_code_saved_the_default(
        rig, run_async, h, monkeypatch):
    _sonnets(rig, "x1")
    rig.write_settings({"model": "sonnet"})
    _saves_model(rig, monkeypatch)
    _offer, ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert "📌" in _last_edit(rig)


def test_control_model_report_has_no_pin_line_without_a_save(rig, run_async, h):
    _sonnets(rig, "x1")
    rig.write_settings({"model": "sonnet"})
    _offer, ok = _warned(rig, run_async, h)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert "📌" not in _last_edit(rig)


def test_mini_app_apply_says_what_claude_code_saved(rig, run_async, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(save=True)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert (status, len(body.get("saved_notes") or [])) == (200, 1)


def test_control_mini_app_apply_without_a_save_has_no_saved_note(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert (status, body.get("saved_notes") or []) == (200, [])


def test_held_members_apply_has_no_pin_line_and_the_default_is_put_back(
        rig, run_async, h):
    """Bob (a ``user``) in his own private chat: Claude Code saved his
    effort as the default, aipager put the owner's default back, so the
    report has no 📌 line (fixes-2: a restored default produces no line)."""
    before = {"theme": "dark"}
    rig.write_settings(before)
    rig.session("mine", h.BOB_DM)
    rig.behaviour["claude-mine"] = h.Behaviour(save=True)
    preferences.set_new_session_default(h.BOB_DM, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"},
                          user=h.BOB, chat=h.BOB_DM)

    async def settle():
        end = time.monotonic() + 3.0
        while time.monotonic() < end and rig.read_settings() != before:
            await asyncio.sleep(0.05)
    run_async(settle())
    assert (status, body.get("saved_notes") or [], rig.read_settings()) == \
        (200, [], before)


# ===== "New sessions only" / Cancel belong to the offer's person (rev-iter1-007) ===========

def test_new_sessions_only_by_another_admin_leaves_the_offer(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.DAVE, chat_id=h.GROUP)
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_new_sessions_only_by_another_admin_is_told_with_a_toast(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    q = rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.DAVE, chat_id=h.GROUP)
    assert any(a for a in h.answers(q))


def test_new_sessions_only_by_another_admin_does_not_edit_the_card(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    before = len(_bot_edits(rig))
    q = rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.DAVE, chat_id=h.GROUP,
                msg_id=61)
    assert (len(_bot_edits(rig)), h.edited(q)) == (before, [])


def test_new_sessions_only_by_a_group_user_leaves_the_offer(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.BOB, chat_id=h.GROUP)
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_new_sessions_only_by_read_only_leaves_the_offer(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.RO, chat_id=h.GROUP)
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_control_new_sessions_only_by_the_offers_person_ends_it(rig, run_async, h):
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    run = _tokens(rig, h, "run")[-1]
    rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, run, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_cancel_on_the_warning_by_another_admin_leaves_the_confirm(rig, run_async, h):
    _sonnets(rig, "x1")
    _offer, ok = _warned(rig, run_async, h)
    cancel = _tokens(rig, h, "only")[-1]
    rig.tap(run_async, cancel, user_id=h.DAVE, chat_id=h.GROUP)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == [("claude-x1", "/model opus")]


def test_cancel_on_the_warning_by_a_group_user_leaves_the_confirm(rig, run_async, h):
    _sonnets(rig, "x1")
    _offer, ok = _warned(rig, run_async, h)
    rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.BOB, chat_id=h.GROUP)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == [("claude-x1", "/model opus")]


def test_control_cancel_on_the_warning_by_its_person_ends_the_confirm(rig, run_async, h):
    _sonnets(rig, "x1")
    _offer, ok = _warned(rig, run_async, h)
    rig.tap(run_async, _tokens(rig, h, "only")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


# ===== two offers confirmed at once (rev-iter1-008) ===========================================

def _two_live_offers(rig, run_async, h):
    """Two offers for the same stored value: low, high, low again (the
    first one is still valid: the stored default equals its value)."""
    rig.session("x1")
    _save_effort(rig, run_async, h, "low")
    first = _tokens(rig, h, "run")[-1]
    _save_effort(rig, run_async, h, "high")
    _save_effort(rig, run_async, h, "low")
    second = _tokens(rig, h, "run")[-1]
    assert first != second
    return first, second


def _both_at_once(rig, run_async, first, second, user):
    u1, q1 = _tap_obj(-1001, user, first, msg_id=71)
    u2, q2 = _tap_obj(-1001, user, second, msg_id=72)

    async def go():
        await asyncio.wait_for(asyncio.gather(
            rig.bot._handle_callback(u1, MagicMock()),
            rig.bot._handle_callback(u2, MagicMock())), timeout=20)
    run_async(go())
    return q1, q2


def test_two_offers_confirmed_at_once_switch_once(rig, run_async, h):
    first, second = _two_live_offers(rig, run_async, h)
    _both_at_once(rig, run_async, first, second, h.ALICE)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_two_offers_confirmed_at_once_the_second_is_told(rig, run_async, h):
    first, second = _two_live_offers(rig, run_async, h)
    _q1, q2 = _both_at_once(rig, run_async, first, second, h.ALICE)
    assert any(a for a in h.answers(q2))


def test_two_offers_confirmed_at_once_the_second_card_is_untouched(rig, run_async, h):
    first, second = _two_live_offers(rig, run_async, h)
    before = len(_bot_edits(rig))
    _q1, q2 = _both_at_once(rig, run_async, first, second, h.ALICE)
    edited_ids = {mid for mid, _t in _bot_edits(rig)[before:]}
    assert (72 in edited_ids, h.edited(q2)) == (False, [])


def test_two_offers_confirmed_at_once_the_second_offer_still_works(rig, run_async, h):
    first, second = _two_live_offers(rig, run_async, h)
    _both_at_once(rig, run_async, first, second, h.ALICE)
    rig.tap(run_async, second, user_id=h.ALICE, chat_id=h.GROUP, msg_id=72)
    texts = [t for mid, t in _bot_edits(rig) if mid == 72]
    assert texts and "x1" in texts[-1]


# ===== a session the offer named that ended since (rev-iter1-009) ============================

def test_chat_effort_report_lists_a_session_that_ended_after_the_offer(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    _save_effort(rig, run_async, h, "low")
    rig.bot.registry.transition("claude-x2", Status.GONE)
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    report = _last_edit(rig)
    line = [ln for ln in report.splitlines() if "x2" in ln]
    assert len(line) == 1 and "⏭" in line[0]


def test_chat_effort_report_types_nothing_into_the_ended_session(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    _save_effort(rig, run_async, h, "low")
    rig.bot.registry.transition("claude-x2", Status.GONE)
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.effort_typed() == [("claude-x1", "/effort low")]


def test_chat_effort_report_leaves_out_a_session_that_ended_before_the_offer(
        rig, run_async, h):
    rig.session("x1")
    rig.session("old", status=Status.GONE)
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    assert "old" not in _last_edit(rig)


def test_chat_model_report_lists_a_session_that_ended_after_the_warning(
        rig, run_async, h):
    _sonnets(rig, "x1", "x2")
    _offer, ok = _warned(rig, run_async, h)
    rig.bot.registry.transition("claude-x2", Status.GONE)
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    line = [ln for ln in _last_edit(rig).splitlines() if "x2" in ln]
    assert len(line) == 1 and "⏭" in line[0]


def test_mini_app_put_names_the_running_sessions(rig, run_async, h):
    rig.session("x2")
    rig.session("x1")
    rig.session("gone", status=Status.GONE)
    rig.session("far", h.OTHER)
    status, body = _put(rig, run_async, h, "effort", "low")
    assert (status, sorted(body.get("running_labels") or [])) == (200, ["x1", "x2"])


def test_mini_app_apply_with_the_put_labels_reports_one_ended_since(rig, run_async, h):
    rig.session("x1")
    rig.session("x2")
    _status, put = _put(rig, run_async, h, "effort", "low")
    rig.bot.registry.transition("claude-x2", Status.GONE)
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low",
                                              "sessions": put["running_labels"]})
    got = _results(body)
    assert (status, got["x1"][0], got["x2"]) == (200, "switched", ("skipped", "not_live"))


def test_mini_app_apply_never_reports_another_chats_session_named_in_the_list(
        rig, run_async, h):
    """A label the page sends that is a session of another chat is not
    touched (and never switched)."""
    rig.session("x1")
    rig.session("far", h.OTHER)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low",
                                              "sessions": ["x1", "far"]})
    got = _results(body)
    assert (status, got.get("far", ("skipped",))[0], rig.effort_typed("claude-far")) == \
        (200, "skipped", [])


@pytest.mark.parametrize("sessions", [["x" * 65], ["a"] * 201, "x1", [5]],
                         ids=["label-too-long", "too-many", "not-a-list", "not-strings"])
def test_mini_app_apply_bad_sessions_list_switches_nothing_unexpected(
        rig, run_async, h, sessions):
    """Out-of-range ``sessions`` (fixes-2: at most 200 strings of at most
    64 characters) is refused or ignored; it never makes the apply touch a
    session outside the chat."""
    rig.session("far", h.OTHER)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, _body = _apply(rig, run_async, h, {"field": "effort", "value": "low",
                                               "sessions": sessions})
    assert (status in (200, 400), rig.effort_typed("claude-far")) == (True, [])


# ===== the 10-minute confirm, through the clock seam ===================================

@pytest.fixture
def clock(monkeypatch):
    now = [10_000.0]
    monkeypatch.setattr(model_effort, "_now", lambda: now[0])
    return now


def test_model_confirm_older_than_ten_minutes_switches_nothing(rig, run_async, h, clock):
    _sonnets(rig, "x1")
    _offer, ok = _warned(rig, run_async, h)
    clock[0] += 601
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


def test_model_confirm_older_than_ten_minutes_is_told(rig, run_async, h, clock):
    _sonnets(rig, "x1")
    _offer, ok = _warned(rig, run_async, h)
    clock[0] += 601
    q = rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert any(a for a in h.answers(q))


def test_control_model_confirm_just_under_ten_minutes_switches(rig, run_async, h, clock):
    _sonnets(rig, "x1")
    _offer, ok = _warned(rig, run_async, h)
    clock[0] += 599
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == [("claude-x1", "/model opus")]


def test_model_confirm_age_counts_from_the_offer_not_the_warning(rig, run_async, h, clock):
    """The offer is 9 minutes old when the warning is shown and 11 when it
    is confirmed: too old (design.md: the offer's age)."""
    _sonnets(rig, "x1")
    offer = _model_offer(rig, run_async, h)
    clock[0] += 540
    rig.tap(run_async, offer["run"], user_id=h.ALICE, chat_id=h.GROUP)
    ok = _tokens(rig, h, "runok")[-1]
    clock[0] += 120
    rig.tap(run_async, ok, user_id=h.ALICE, chat_id=h.GROUP)
    assert rig.typed == []


# ===== parked and other-sender skips, every surface ========================================

def _write_note(label, sender):
    from aipager.policy_snapshot import write_note
    write_note(f"claude-{label}", None, None, None, msg_id=1, chat_id=-1001,
               sender_key=(-1001, sender), body="hello", raw_text="hello")


def test_chat_effort_report_marks_a_parked_session_skipped(rig, run_async, h):
    rig.session("a-ok")
    rig.session("b-parked").parked_job = "job-1"
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    line = [ln for ln in _last_edit(rig).splitlines() if "b-parked" in ln]
    assert (len(line), "⏭" in line[0], rig.effort_typed("claude-b-parked")) == \
        (1, True, [])


def test_mini_app_model_apply_skips_a_parked_session(rig, run_async, h):
    _sonnets(rig, "a-ok", "b-parked")
    rig.bot.registry.get("claude-b-parked").parked_job = "job-1"
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": True})
    got = _results(body)
    assert (status, got["a-ok"][0], got["b-parked"], rig.typed_into("claude-b-parked")) == \
        (200, "switched", ("skipped", "parked"), [])


def test_mini_app_model_apply_skips_another_members_waiting_message(rig, run_async, h):
    _sonnets(rig, "a-ok", "b-other")
    _write_note("b-other", h.BOB)
    preferences.set_new_session_default(h.GROUP, "model", "Opus")
    status, body = _apply(rig, run_async, h, {"field": "model", "value": "Opus",
                                              "confirm_reread": True})
    got = _results(body)
    assert (status, got["b-other"], rig.typed_into("claude-b-other")) == \
        (200, ("skipped", "other_sender"), [])


def test_chat_effort_report_marks_another_members_waiting_message(rig, run_async, h):
    rig.session("a-ok")
    rig.session("b-other")
    _write_note("b-other", h.BOB)
    _save_effort(rig, run_async, h, "low")
    rig.tap(run_async, _tokens(rig, h, "run")[-1], user_id=h.ALICE, chat_id=h.GROUP)
    line = [ln for ln in _last_edit(rig).splitlines() if "b-other" in ln]
    assert (len(line), "⏭" in line[0], rig.effort_typed("claude-b-other")) == \
        (1, True, [])


def test_own_waiting_message_is_not_an_other_sender_skip(rig, run_async, h):
    """Equivalence: the person's own message waiting is not another
    member's (the skip is for other senders only)."""
    rig.session("x1")
    _write_note("x1", h.ALICE)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    status, body = _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert _results(body)["x1"] != ("skipped", "other_sender")


# ===== `claude-...` model ids typed in chat are validated (rev-iter1-005) ===================

def _model_cmd(rig, run_async, h, text):
    return rig.cmd(run_async, "_handle_model_cmd", text, user_id=h.ALICE, chat_id=h.GROUP)


@pytest.mark.parametrize("word", [
    "claude-" + "a" * 122,          # 129 characters
    "claude-opus;rm",
    "claude-opus$(x)",
    "claude-opus'5",
    "claude-opus[2m]",
    "claude-op[1m]us",
], ids=["129-chars", "semicolon", "dollar", "quote", "bad-suffix", "inner-bracket"])
def test_bad_claude_model_id_types_nothing(rig, run_async, h, word):
    _sonnets(rig, "x1")
    _model_cmd(rig, run_async, h, f"/model x1 {word}")
    assert rig.typed == []


def test_bad_claude_model_id_gets_a_reason(rig, run_async, h):
    _sonnets(rig, "x1")
    u = _model_cmd(rig, run_async, h, "/model x1 claude-" + "a" * 122)
    assert any(t.strip() for t in h.replies(u))


@pytest.mark.parametrize("word", [
    "claude-" + "a" * 121,          # 128 characters, the limit
    "claude-opus-5-5[1m]",
    "claude-x.y_z:1/2@3~4,5",
], ids=["128-chars", "1m-suffix", "allowed-punctuation"])
def test_valid_claude_model_id_is_typed_as_given(rig, run_async, h, word):
    _sonnets(rig, "x1")
    _model_cmd(rig, run_async, h, f"/model x1 {word}")
    assert rig.typed_into("claude-x1") == [f"/model {word}"]


# ===== two nits review-1 named ==============================================================

def test_effort_new_with_the_same_value_offers_nothing(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "high")
    u = rig.cmd(run_async, "_handle_effort_cmd", "/effort new high", user_id=h.ALICE,
                chat_id=h.GROUP)
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m) if b[1]]
    assert not any(d.startswith("_:set:ns:run:") for d in datas)


def test_control_effort_new_with_a_new_value_offers(rig, run_async, h):
    rig.session("x1")
    preferences.set_new_session_default(h.GROUP, "effort", "high")
    u = rig.cmd(run_async, "_handle_effort_cmd", "/effort new low", user_id=h.ALICE,
                chat_id=h.GROUP)
    datas = [b[1] for m in h.reply_markups(u) for b in h.buttons(m) if b[1]]
    assert any(d.startswith("_:set:ns:run:") for d in datas)


def test_effort_for_an_ended_named_session_names_it(rig, run_async, h):
    rig.session("x1")
    rig.session("x2", status=Status.GONE)
    u = rig.cmd(run_async, "_handle_effort_cmd", "/effort x2 high", user_id=h.ALICE,
                chat_id=h.GROUP)
    assert (rig.typed, any("x2" in t for t in h.replies(u))) == ([], True)


def test_settings_json_is_valid_json_after_the_apply(rig, run_async, h):
    """Error guessing: concurrent confirmations never leave Claude Code's
    settings half-written."""
    rig.write_settings({"theme": "dark"})
    for lb in ("a1", "b2", "c3"):
        rig.session(lb)
        rig.behaviour[f"claude-{lb}"] = h.Behaviour(save=True)
    preferences.set_new_session_default(h.GROUP, "effort", "low")
    _apply(rig, run_async, h, {"field": "effort", "value": "low"})
    assert isinstance(json.loads(rig.settings_path().read_text()), dict)
