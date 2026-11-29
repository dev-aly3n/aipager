"""When aipager may press Escape after a typed ``/effort`` (review-1
rev-iter1-002 and -004; design.md criteria 3, 4 and 5).

The Escape that cancels Claude Code's "Change effort level?" dialog is
only safe while nothing else happened in the session since aipager's own
``/effort``: the session still idle, nothing written and no hook since,
and the record the terminal left is the dialog ("dialog open"), not a
permission prompt. Anything else could be a turn Claude started by itself
(a background agent waking it), and Escape would deny or interrupt it.

Each case: the stand-in stays silent after the ``/effort``; at aipager's
first poll the session record shows a waiting opening plus one change.
A control with the opening alone gets exactly one Escape.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from unittest.mock import MagicMock

import pytest

from aipager import term_dialog
from aipager.cli.daemon import _wire_dialog_probe
from aipager.dtach import hook_receiver as hr
from aipager.dtach import inject
from aipager.session_monitor import SessionMonitor
from aipager.state import Status

_ids = itertools.count(1)
NOTE = "waiting on a question in its terminal"


def _model():
    """A Claude 5 id no other test used (a cancelled dialog teaches the
    daemon the id for the life of the process)."""
    return f"claude-fable-7-{next(_ids)}{id(object()) % 991}"


def _post(rig, run_async, h, label="x1", level="low"):
    async def fn(c):
        r = await c.post(f"/api/sessions/{label}/effort",
                         headers=h.hdr(h.ALICE, h.GROUP), json={"level": level})
        return r.status, (await r.json()).get("status")
    return rig.http(run_async, fn)


def _armed(rig, h, change):
    """x1 on a fresh Claude 5 id, real typing (aipager's own write stamps),
    the stand-in silent; at the first poll the dialog opens and *change*
    happens."""
    rig.real_typing = True
    rig.session("x1", model_id=_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")

    async def at_first_poll():
        await change()
    rig.on_sleep = at_first_poll


async def _phantom_hook(rig, name="claude-x1"):
    """A hook datagram that changes nothing else: one of the phantom
    SubagentStop events Claude Code sends all the time."""
    rig.recv._recent_fingerprints.clear()
    await rig.recv._on_datagram(json.dumps({
        "session": name, "hook_event_name": "SubagentStop", "agent_id": "",
        "agent_type": "", "transcript_path": "", "_seq": 50_000 + next(_ids),
    }).encode())


def _permission_record(rig, name="claude-x1"):
    rig.record(name, status="waiting", waitingFor="permission prompt",
               statusUpdatedAt=int(time.time() * 1000))


# ===== the control ==========================================================================

def test_control_dialog_alone_gets_one_escape(rig, run_async, h):
    async def change():
        rig.dialog_open("claude-x1")
    _armed(rig, h, change)
    result = _post(rig, run_async, h)
    assert (result, len(rig.escapes())) == ((200, "cancelled_dialog"), 1)


# ===== each change withholds the key ========================================================

def test_no_escape_when_the_session_went_busy(rig, run_async, h):
    async def change():
        rig.dialog_open("claude-x1")
        rig.bot.registry.transition("claude-x1", Status.BUSY)
    _armed(rig, h, change)
    _post(rig, run_async, h)
    assert rig.escapes() == []


def test_busy_session_result_is_not_cancelled_dialog(rig, run_async, h):
    async def change():
        rig.dialog_open("claude-x1")
        rig.bot.registry.transition("claude-x1", Status.BUSY)
    _armed(rig, h, change)
    status, result = _post(rig, run_async, h)
    assert (status, result) == (200, "unconfirmed")


def test_no_escape_when_a_hook_arrived_after_the_write(rig, run_async, h):
    async def change():
        rig.dialog_open("claude-x1")
        await _phantom_hook(rig)
    _armed(rig, h, change)
    _post(rig, run_async, h)
    assert rig.escapes() == []


def test_no_escape_when_a_statusline_without_effort_arrived(rig, run_async, h):
    """A statusline repaint is a hook too (fixes-2): it fails closed."""
    async def change():
        rig.dialog_open("claude-x1")
        sess = rig.bot.registry.get("claude-x1")
        await rig.astatusline("claude-x1", model_id=sess.model_id, effort=None, delay=0)
    _armed(rig, h, change)
    _post(rig, run_async, h)
    assert rig.escapes() == []


def test_no_escape_when_something_was_written_since(rig, run_async, h):
    async def change():
        rig.dialog_open("claude-x1")
        await inject.send_text_and_enter("claude-x1", "typed by someone else")
    _armed(rig, h, change)
    _post(rig, run_async, h)
    assert rig.escapes() == []


def test_no_escape_for_a_permission_prompt_record(rig, run_async, h):
    async def change():
        _permission_record(rig)
    _armed(rig, h, change)
    _post(rig, run_async, h)
    assert rig.escapes() == []


def test_no_escape_for_a_permission_prompt_in_a_busy_session(rig, run_async, h):
    """The usual shape of a turn Claude started by itself: busy, and its
    permission prompt on record."""
    async def change():
        _permission_record(rig)
        rig.bot.registry.transition("claude-x1", Status.BUSY)
    _armed(rig, h, change)
    _post(rig, run_async, h)
    assert rig.escapes() == []


def test_permission_prompt_record_is_not_reported_as_cancelled_dialog(rig, run_async, h):
    async def change():
        _permission_record(rig)
    _armed(rig, h, change)
    status, result = _post(rig, run_async, h)
    assert (status, result) == (200, "unconfirmed")


def test_permission_prompt_record_does_not_teach_the_model_id(rig, run_async, h):
    """Only Claude Code's effort dialog marks a model as needing a re-read."""
    async def change():
        _permission_record(rig)
    _armed(rig, h, change)
    model = rig.bot.registry.get("claude-x1").model_id
    _post(rig, run_async, h)
    rig.record("claude-x1", status="idle", statusUpdatedAt=int(time.time() * 1000))
    from aipager.bot import session_ops
    other = rig.session("x2", model_id=model)
    assert session_ops.effort_switch_refusal(other, "low") is None


def test_dialog_opened_before_the_write_gets_no_escape(rig, run_async, h):
    """An opening older than aipager's /effort is not the effort dialog."""
    rig.real_typing = True
    rig.session("x1", model_id=_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")
    rig.record("claude-x1", status="waiting", waitingFor="dialog open",
               statusUpdatedAt=int((time.time() - 60) * 1000))
    _post(rig, run_async, h)
    assert rig.escapes() == []


# ===== messages stay held while a dialog the switch could not close is open ===============

def _escape_fails(rig, h, monkeypatch):
    typed = inject._run

    async def refuse(args, stdin=b"", timeout=5):
        if bytes(stdin) != h.ESC:
            return await typed(args, stdin=stdin, timeout=timeout)
        rig.keys.append(bytes(stdin))
        return False, "write failed"
    monkeypatch.setattr(inject, "_run", refuse)


def _message_during_switch(rig, h, mk_update, text):
    """At the first poll: a message for x1 arrives, then the dialog opens."""
    rig.real_typing = True
    rig.session("x1", model_id=_model())
    rig.bot.registry.last_active_session = "claude-x1"
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")

    async def at_first_poll():
        upd = mk_update(text, message_id=4300 + next(_ids), user_id=h.ALICE,
                        chat_id=h.GROUP)
        await rig.bot._handle_message(upd, MagicMock(bot=MagicMock(id=87654321)))
        rig.dialog_open("claude-x1")
    rig.on_sleep = at_first_poll


def _wait_typed(rig, run_async, text, seconds=0.6):
    async def wait():
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if any(text in t for t in rig.typed_into("claude-x1")):
                return
            await asyncio.sleep(0.02)
    run_async(wait())
    return [t for t in rig.typed_into("claude-x1") if text in t]


def test_held_message_stays_held_while_the_dialog_is_open(rig, run_async, h, mk_update,
                                                         monkeypatch):
    _escape_fails(rig, h, monkeypatch)
    _message_during_switch(rig, h, mk_update, "carry on please")
    _post(rig, run_async, h)
    assert _wait_typed(rig, run_async, "carry on please") == []


def test_control_held_message_goes_out_when_the_escape_closed_the_dialog(
        rig, run_async, h, mk_update):
    _message_during_switch(rig, h, mk_update, "carry on please")
    result = _post(rig, run_async, h)
    assert (result, len(_wait_typed(rig, run_async, "carry on please", 3.0))) == \
        ((200, "cancelled_dialog"), 1)


@pytest.fixture
def monitor(rig, monkeypatch):
    _wire_dialog_probe(rig.bot.registry, hr)
    mon = SessionMonitor(rig.bot.registry, rig.bot.notify)
    off = [0.0]
    monkeypatch.setattr(term_dialog, "_now_wall", lambda: time.time() + off[0])
    monkeypatch.setattr(term_dialog, "_now_mono", lambda: time.monotonic() + off[0])

    async def live():
        return list(rig.pids)
    monkeypatch.setattr("aipager.dtach.inject.list_sessions", live)

    async def scans():
        for step in (0.0, 2.0, 5.0, 10.0):
            off[0] = step
            await mon._scan()
        off[0] = 0.0
    return scans


def test_held_message_stays_held_through_monitor_scans_while_open(
        rig, run_async, h, mk_update, monkeypatch, monitor):
    _escape_fails(rig, h, monkeypatch)
    _message_during_switch(rig, h, mk_update, "carry on please")
    _post(rig, run_async, h)
    run_async(monitor())
    assert _wait_typed(rig, run_async, "carry on please") == []


def test_dialog_left_open_gets_the_terminal_note(rig, run_async, h, mk_update,
                                                 monkeypatch, monitor):
    _escape_fails(rig, h, monkeypatch)
    _message_during_switch(rig, h, mk_update, "carry on please")
    _post(rig, run_async, h)
    run_async(monitor())
    notes = [c.kwargs.get("text", "")
             for c in rig.bot._app.bot.send_message.await_args_list
             if NOTE in (c.kwargs.get("text") or "")]
    assert len(notes) == 1


def test_held_message_goes_out_after_the_dialog_is_answered_in_the_terminal(
        rig, run_async, h, mk_update, monkeypatch, monitor):
    _escape_fails(rig, h, monkeypatch)
    _message_during_switch(rig, h, mk_update, "carry on please")
    _post(rig, run_async, h)
    run_async(monitor())
    rig.dialog_closed("claude-x1")
    run_async(monitor())
    assert len(_wait_typed(rig, run_async, "carry on please", 3.0)) == 1
