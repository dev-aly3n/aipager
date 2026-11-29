"""The "waiting on a question in its terminal" note and an effort switch
(design.md criterion 5): an opening the effort switch owns gets no note;
when aipager could not press Escape, the note does come.

The session monitor runs for real; its dialog clocks are moved forward
through ``term_dialog``'s clock seams so a note would be due."""

from __future__ import annotations

import itertools
import time

import pytest

from aipager import term_dialog
from aipager.cli.daemon import _wire_dialog_probe
from aipager.dtach import hook_receiver as hr
from aipager.session_monitor import SessionMonitor

_ids = itertools.count(1)
NOTE = "waiting on a question in its terminal"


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


def _notes(rig):
    return [c.kwargs.get("text", "") for c in rig.bot._app.bot.send_message.await_args_list
            if NOTE in (c.kwargs.get("text") or "")]


def _post(rig, run_async, h):
    async def fn(c):
        r = await c.post("/api/sessions/x1/effort", headers=h.hdr(h.ALICE, h.GROUP),
                         json={"level": "low"})
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _model():
    return f"claude-fable-8-{next(_ids)}{id(object()) % 997}"


def test_no_note_for_an_opening_the_effort_switch_owns(rig, run_async, h, monitor):
    rig.real_typing = True
    rig.session("x1", model_id=_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="silent")

    async def open_then_scan():
        rig.dialog_open("claude-x1")
        await monitor()
    rig.on_sleep = open_then_scan
    status, body = _post(rig, run_async, h)
    assert (status, body["status"], _notes(rig)) == (200, "cancelled_dialog", [])


def test_note_comes_when_escape_could_not_be_pressed(rig, run_async, h, monitor,
                                                     monkeypatch):
    rig.real_typing = True
    rig.session("x1", model_id=_model())
    rig.behaviour["claude-x1"] = h.Behaviour(kind="dialog")
    from aipager.dtach import inject
    typed = inject._run

    async def refuse(args, stdin=b"", timeout=5):
        # The /effort itself is typed; only the dialog's Escape fails.
        if bytes(stdin) != h.ESC:
            return await typed(args, stdin=stdin, timeout=timeout)
        rig.keys.append(bytes(stdin))
        return False, "write failed"
    monkeypatch.setattr("aipager.dtach.inject._run", refuse)
    _post(rig, run_async, h)
    run_async(monitor())
    assert len(_notes(rig)) == 1


def test_control_an_opening_with_no_switch_gets_the_note(rig, run_async, h, monitor):
    """Without an effort switch the same opening is noted: the test above
    is not passing because the monitor never notes anything here."""
    rig.real_typing = True
    rig.session("x1", model_id=_model())
    from aipager.dtach import inject
    run_async(inject.send_text_and_enter("claude-x1", "hello"))
    rig.dialog_open("claude-x1")
    run_async(monitor())
    assert len(_notes(rig)) == 1
