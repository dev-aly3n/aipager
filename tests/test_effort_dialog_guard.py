"""The guard against Claude Code's "Change effort level?" dialog.

On a model without per-turn effort a typed ``/effort`` opens that dialog
(no hook tells of it) and the next typed text would answer it. Probed on
Claude Code 2.1.328 (developer probe P1): the session's record then says
``status: waiting`` / ``waitingFor: "dialog open"``, and Escape closes it
with the effort unchanged. So a waiting record that opened after the
write, with no hook to explain it, gets one Escape (only while that same
opening is still up), and the model is learned. With nothing heard by the
deadline, one Escape goes out only while nothing was written and no hook
came since the write (probe P2: one Escape on an idle empty prompt
changes nothing). While the switch owns an opening, no "waiting on a
question" note goes out; when its key could not go out, the note does.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from aipager import term_dialog
from aipager.bot import session_ops
from aipager.state import Status, TrackedSession


async def _fast_sleep(_secs):
    await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def _seams(monkeypatch):
    monkeypatch.setattr(session_ops, "_sleep", _fast_sleep)
    monkeypatch.setattr(term_dialog, "ANSWER_CLOSE_WAIT", 0.05)
    monkeypatch.setattr(session_ops, "effort_reread_models", set())


def _typed(target="low", before="high", model_id="gpt-5"):
    sess = TrackedSession(name="claude-x1", label="x1", status=Status.IDLE,
                          model_name="gpt-5")
    sess.model_id = model_id
    sess.effort_level = before
    session_ops.mark_effort_switch_sent(sess, target)
    sess.effort_write_at = 100.0
    sess.last_hook_at = 50.0
    return sess


class _Records:
    """``term_dialog.fresh_record`` answering from a list (the last one
    repeats), counting reads."""

    def __init__(self, *entries):
        self.entries = list(entries)
        self.reads = 0

    async def __call__(self, _sess):
        self.reads += 1
        if len(self.entries) > 1:
            return self.entries.pop(0)
        return self.entries[0] if self.entries else None


def _waiting(at, pid=4242):
    return {"pid": pid, "status": "waiting", "waitingFor": "dialog open", "statusAt": at}


def _keys(monkeypatch):
    """``inject.press_key_in_dialog`` that, like the real one, sends only
    when ``still_open`` says so. Returns the list of keys sent."""
    sent = []

    async def press(name, key, still_open):
        if await still_open():
            sent.append(key)
            return True
        return False
    monkeypatch.setattr("aipager.dtach.inject.press_key_in_dialog", press)
    return sent


def test_waiting_record_after_write_gets_escape_and_is_learned(monkeypatch, run_async):
    sess = _typed()
    entry = _waiting(sess.effort_typed_wall + 0.2)
    closed = {"pid": 4242, "status": "idle", "statusAt": entry["statusAt"] + 1}
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(entry, entry, closed))
    sent = _keys(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.5))
    assert result.code == "cancelled_dialog"
    assert sent == ["Escape"]
    assert "gpt-5" in session_ops.effort_reread_models


def test_a_record_waiting_from_before_the_write_is_not_ours(monkeypatch, run_async):
    sess = _typed()
    monkeypatch.setattr(term_dialog, "fresh_record",
                        _Records(_waiting(sess.effort_typed_wall - 30)))
    sent = _keys(monkeypatch)
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 100.0)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert "gpt-5" not in session_ops.effort_reread_models
    # Not taken as the effort dialog: only the timeout's Escape, which is
    # guarded by "nothing since" (idle, no write, no hook, no report).
    assert result.code == "unconfirmed"
    assert sent == ["Escape"]


def test_a_prompt_known_by_hook_explains_the_record(monkeypatch, run_async):
    sess = _typed()
    sess.extra_prompts = [object()]
    monkeypatch.setattr(term_dialog, "fresh_record",
                        _Records(_waiting(sess.effort_typed_wall + 0.1)))
    sent = _keys(monkeypatch)
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 999.0)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert result.code == "unconfirmed"
    assert sent == []


def test_record_closed_before_press_sends_no_key(monkeypatch, run_async):
    sess = _typed()
    entry = _waiting(sess.effort_typed_wall + 0.2)
    # Seen waiting once, then gone by the time the key would go out.
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(entry, None))
    sent = _keys(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.5))
    assert sent == []
    assert result.code == "unconfirmed"
    assert "gpt-5" not in session_ops.effort_reread_models


def test_no_report_in_time_escape_only_while_nothing_since(monkeypatch, run_async):
    sess = _typed(model_id="claude-opus-5-5")
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 100.0)
    sent = _keys(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert result.code == "unconfirmed"
    assert sent == ["Escape"]


def test_a_write_since_means_no_escape(monkeypatch, run_async):
    sess = _typed(model_id="claude-opus-5-5")
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 101.0)
    sent = _keys(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert result.code == "unconfirmed"
    assert sent == []


def test_a_hook_since_means_no_escape(monkeypatch, run_async):
    sess = _typed(model_id="claude-opus-5-5")
    sess.last_hook_at = 150.0
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 100.0)
    sent = _keys(monkeypatch)
    run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert sent == []


def test_a_busy_session_gets_no_escape(monkeypatch, run_async):
    sess = _typed(model_id="claude-opus-5-5")
    sess.status = Status.BUSY
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 100.0)
    sent = _keys(monkeypatch)
    run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert sent == []


def test_report_of_the_target_is_switched(monkeypatch, run_async):
    sess = _typed(model_id="claude-opus-5-5")
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    sent = _keys(monkeypatch)
    sess.effort_level = "low"
    sess.effort_reported_at = time.monotonic()
    result = run_async(session_ops.await_effort_change(sess, timeout=0.5))
    assert (result.code, result.level) == ("switched", "low")
    assert sent == []


def test_a_third_level_is_downgraded(monkeypatch, run_async):
    sess = _typed(target="max", before="medium", model_id="claude-haiku-5-5")
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    sess.effort_level = "high"
    sess.effort_reported_at = time.monotonic()
    result = run_async(session_ops.await_effort_change(sess, timeout=0.5))
    assert (result.code, result.level) == ("downgraded", "high")


def test_only_the_old_level_is_kept(monkeypatch, run_async):
    sess = _typed(target="xhigh", before="medium", model_id="claude-opus-5-5")
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    sent = _keys(monkeypatch)
    sess.effort_reported_at = time.monotonic()      # a report, still medium
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, result.level) == ("kept", "medium")
    assert sent == []


def test_auto_takes_any_report_after_the_write(monkeypatch, run_async):
    sess = _typed(target="auto", before="medium", model_id="claude-opus-5-5")
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    sess.effort_reported_at = time.monotonic()
    result = run_async(session_ops.await_effort_change(sess, timeout=0.5))
    assert result.code == "switched"


# ---- the terminal-dialog note while the switch owns the opening ----------------

def _opening(sess, at):
    sess.term_dialog = {"kind": term_dialog.OTHER, "status_at": at, "seen_wall": at,
                        "write_wall": at - 0.1, "told": False}


def test_no_note_while_owned():
    sess = _typed(model_id="claude-opus-5-5")
    at = sess.effort_typed_wall + 0.2
    _opening(sess, at)
    assert term_dialog.card_due(sess, at + 5) is False
    assert term_dialog.card_due_in(sess, at + 0.5) is None


def test_note_after_press_failed():
    """Once the switch is accounted for (its Escape could not go out), the
    note's own rule applies again."""
    sess = _typed(model_id="claude-opus-5-5")
    at = sess.effort_typed_wall + 0.2
    _opening(sess, at)
    session_ops.clear_effort_switch_pending(sess)
    assert term_dialog.card_due(sess, at + 5) is True


def test_an_opening_before_the_write_is_not_owned():
    sess = _typed(model_id="claude-opus-5-5")
    at = sess.effort_typed_wall - 5
    _opening(sess, at)
    sess.term_dialog["write_wall"] = at - 0.1
    assert term_dialog.card_due(sess, at + 5) is True
