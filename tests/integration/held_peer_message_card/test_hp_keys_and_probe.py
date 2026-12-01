"""Black-box rows for the key paths (entrypoints.md): ``press_keys_in_dialog``
writes its keys in order, checking before each key, and stops at the first
closed or failing check; ``set_record_probe`` stops typing before the first
piece and before the Enter, and fails closed when it raises (design.md
success criteria 2, 4, 6)."""

from __future__ import annotations

import asyncio

from aipager.dtach import inject
from aipager.state import Status
from tests.integration.held_peer_message_card.conftest import DOWN, ENTER
from tests.resume_dialog_kit import NAME


def _press(pw, still_open, keys=("Down", "Enter")):
    return pw.run(inject.press_keys_in_dialog(NAME, keys, still_open, gap=0.0))


async def _yes():
    return True


async def _no():
    return False


async def _boom():
    raise RuntimeError("record unreadable")


def _open_for(n):
    calls = {"n": 0}

    async def still_open():
        calls["n"] += 1
        return calls["n"] <= n
    return still_open, calls


# -- press_keys_in_dialog ---------------------------------------------------------------

def test_press_keys_writes_down_then_enter(pw):
    _press(pw, _yes)
    assert pw.writes == [DOWN, ENTER]


def test_press_keys_returns_count_two(pw):
    assert _press(pw, _yes) == 2


def test_press_keys_checks_before_each_key(pw):
    check, calls = _open_for(5)
    _press(pw, check)
    assert calls["n"] == 2


def test_press_keys_closed_after_first_writes_only_down(pw):
    check, _ = _open_for(1)
    _press(pw, check)
    assert pw.writes == [DOWN]


def test_press_keys_closed_after_first_returns_one(pw):
    check, _ = _open_for(1)
    assert _press(pw, check) == 1


def test_press_keys_closed_from_start_writes_nothing(pw):
    _press(pw, _no)
    assert pw.writes == []


def test_press_keys_closed_from_start_returns_zero(pw):
    assert _press(pw, _no) == 0


def test_press_keys_check_raising_writes_nothing(pw):
    _press(pw, _boom)
    assert pw.writes == []


def test_press_keys_unknown_key_refused_whole(pw):
    _press(pw, _yes, keys=("Down", "NoSuchKey"))
    assert pw.writes == []


def test_press_keys_empty_returns_zero(pw):
    assert _press(pw, _yes, keys=()) == 0


def test_press_keys_failed_write_stops(pw, monkeypatch):
    async def run(args, stdin=b"", timeout=5):
        pw.writes.append(bytes(stdin))
        return False, "dtach gone"
    monkeypatch.setattr(inject, "_run", run)
    _press(pw, _yes)
    assert pw.writes == [DOWN]


def test_press_keys_no_write_between_keys(pw):
    """A typed prompt started meanwhile lands after both keys (one lock hold)."""
    async def slow_gap(_s):
        for _ in range(5):
            await asyncio.sleep(0)
    pw.mp.setattr(inject, "_key_gap_sleep", slow_gap)

    async def both():
        keys = asyncio.ensure_future(
            inject.press_keys_in_dialog(NAME, ("Down", "Enter"), _yes))
        await asyncio.sleep(0)
        text = asyncio.ensure_future(inject.send_text_and_enter(NAME, "hello"))
        await keys
        await text
    pw.run(both())
    assert pw.writes[:2] == [DOWN, ENTER]


# -- set_record_probe --------------------------------------------------------------------

def _probe(*answers, raise_at=None):
    seen = {"n": 0}

    async def probe(session):
        seen["n"] += 1
        if raise_at is not None and seen["n"] == raise_at:
            raise RuntimeError("cannot read")
        idx = seen["n"] - 1
        return answers[idx] if idx < len(answers) else answers[-1]
    return probe, seen


def test_probe_true_before_typing_writes_nothing(pw):
    probe, _ = _probe(True)
    inject.set_record_probe(probe)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert pw.writes == []


def test_probe_true_before_typing_returns_dialog_before_typing(pw):
    probe, _ = _probe(True)
    inject.set_record_probe(probe)
    assert pw.run(inject.send_text_and_enter(NAME, "hello")) is inject.DIALOG_BEFORE_TYPING


def test_probe_true_before_enter_writes_no_enter(pw):
    probe, _ = _probe(False, True)
    inject.set_record_probe(probe)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert ENTER not in pw.writes


def test_probe_true_before_enter_returns_while_typing(pw):
    probe, _ = _probe(False, True)
    inject.set_record_probe(probe)
    assert pw.run(inject.send_text_and_enter(NAME, "hello")) is inject.DIALOG_WHILE_TYPING


def test_probe_raising_before_typing_writes_nothing(pw):
    probe, _ = _probe(False, raise_at=1)
    inject.set_record_probe(probe)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert pw.writes == []


def test_probe_raising_before_enter_writes_no_enter(pw):
    probe, _ = _probe(False, raise_at=2)
    inject.set_record_probe(probe)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert ENTER not in pw.writes


def test_probe_false_types_text_and_enter(pw):
    probe, _ = _probe(False)
    inject.set_record_probe(probe)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert pw.writes[-1] == ENTER


def test_probe_none_restores_default_typing(pw):
    probe, _ = _probe(True)
    inject.set_record_probe(probe)
    inject.set_record_probe(None)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert pw.writes[-1] == ENTER


def test_probe_true_gated_enter_writes_nothing(pw):
    probe, _ = _probe(True)
    inject.set_record_probe(probe)
    pw.run(inject.press_enter_gated(NAME))
    assert pw.writes == []


# -- the daemon's probe (wired by the kit through _wire_dialog_probe) -----------------

def test_daemon_probe_busy_waiting_record_stops_typing(pw):
    """Mid-turn, the record shows the dialog: nothing typed (the live race)."""
    pw.bot.registry.transition(NAME, Status.BUSY)
    pw.draw(held=False)
    pw.run(inject.send_text_and_enter(NAME, "racetext"))
    assert pw.writes == []


def test_daemon_probe_busy_record_types(pw):
    pw.bot.registry.transition(NAME, Status.BUSY)
    pw.record(status="busy", statusUpdatedAt=int(pw.clock.wall * 1000))
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert pw.writes[-1] == ENTER


def test_daemon_probe_record_drawn_while_typing_stops_enter(pw):
    """The dialog draws after the first piece went out: no Enter."""
    pw.bot.registry.transition(NAME, Status.BUSY)
    pw.record(status="busy", statusUpdatedAt=int(pw.clock.wall * 1000))

    def on_write(data):
        if b"hello" in data:
            pw.draw(held=False, ago=0.1)
            pw.on_write = None
    pw.on_write = on_write
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert ENTER not in pw.writes


def test_daemon_probe_pid_unknown_types(pw):
    """No pid, no record to read: the hook-based gate alone (types)."""
    pw.bot.registry.transition(NAME, Status.BUSY)
    pw.sess.claude_pid = None
    pw.draw(held=False)
    pw.run(inject.send_text_and_enter(NAME, "hello"))
    assert pw.writes[-1] == ENTER
