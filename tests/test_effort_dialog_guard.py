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
    # aipager's last write to the terminal: its own /effort (100.0, as
    # ``_typed`` records it) unless a test says otherwise.
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 100.0)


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
    # Not taken as the effort dialog, and a waiting record of any kind
    # withholds the timeout's Escape too (tester-iter2-001).
    assert result.code == "unconfirmed"
    assert sent == []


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


# ---- the dialog's Escape carries the timeout's preconditions (rev-iter1-002) ----
#
# A turn can start in the confirmation window with no message from aipager
# (a background agent's <task-notification> wake). A dialog it opens is not
# the effort switch's: no Escape may reach it. Each precondition, alone.

def _attempts(monkeypatch):
    """``inject.press_key_in_dialog`` counting every attempt (before any
    ``still_open`` check): the switch must not even try."""
    tried = []

    async def press(name, key, still_open):
        tried.append(key)
        return bool(await still_open())
    monkeypatch.setattr("aipager.dtach.inject.press_key_in_dialog", press)
    return tried


def _dialog_now(monkeypatch, sess, **fields):
    entry = {**_waiting(sess.effort_typed_wall + 0.2), **fields}
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(entry))
    return entry


def test_dialog_in_a_busy_session_gets_no_escape(monkeypatch, run_async):
    sess = _typed()
    sess.status = Status.BUSY
    _dialog_now(monkeypatch, sess)
    tried = _attempts(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, tried) == ("unconfirmed", [])
    assert "gpt-5" not in session_ops.effort_reread_models


def test_dialog_after_a_hook_since_the_write_gets_no_escape(monkeypatch, run_async):
    sess = _typed()
    sess.last_hook_at = 101.0          # after the write at 100.0
    _dialog_now(monkeypatch, sess)
    tried = _attempts(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, tried) == ("unconfirmed", [])


def test_dialog_after_a_write_since_ours_gets_no_escape(monkeypatch, run_async):
    sess = _typed()
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 105.0)
    _dialog_now(monkeypatch, sess)
    tried = _attempts(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, tried) == ("unconfirmed", [])


def test_dialog_without_a_write_stamp_of_our_own_gets_no_escape(monkeypatch, run_async):
    sess = _typed()
    sess.effort_write_at = 0.0
    sess.last_hook_at = 0.0
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 0.0)
    _dialog_now(monkeypatch, sess)
    tried = _attempts(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, tried) == ("unconfirmed", [])


def test_a_permission_prompt_record_gets_no_escape(monkeypatch, run_async):
    """Claude Code's record of a permission dialog (``permission prompt``)
    before its PermissionRequest hook arrived: never the effort dialog."""
    sess = _typed()
    _dialog_now(monkeypatch, sess, waitingFor=term_dialog.PERMISSION_PROMPT)
    sent = _keys(monkeypatch)
    # Nothing happened since the write, so only a dialog-branch Escape
    # could reach the prompt; the timeout's needs no report yet - here the
    # last hook (the prompt's own hook racing in) blocks it too.
    monkeypatch.setattr(session_ops, "_sleep", _hook_arrives(sess))
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert result.code == "unconfirmed"
    assert sent == []
    assert "gpt-5" not in session_ops.effort_reread_models


def _hook_arrives(sess):
    async def sleep(_secs):
        sess.last_hook_at = 150.0
        await asyncio.sleep(0)
    return sleep


def test_a_permission_prompt_record_is_never_taken_for_the_dialog(monkeypatch, run_async):
    """Pinned on its own: with nothing since the write, a permission-prompt
    record is not the dialog branch's (no learning, no cancelled_dialog)."""
    sess = _typed()
    _dialog_now(monkeypatch, sess, waitingFor=term_dialog.PERMISSION_PROMPT)
    tried = _attempts(monkeypatch)
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: 100.0)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert result.code == "unconfirmed"
    assert "gpt-5" not in session_ops.effort_reread_models
    # Not tried at all: not by the dialog branch, and not by the timeout,
    # whose Escape never goes to a waiting record (tester-iter2-001).
    assert tried == []


# ---- the timeout's Escape never goes to a waiting record (tester-iter2-001) ----
#
# Claude Code can put a permission prompt (or another opening) on record
# before any hook tells of it. With nothing else since the write, only the
# record shows it; Escape would deny it.

@pytest.mark.parametrize("waiting_for", [term_dialog.PERMISSION_PROMPT, "question", ""])
def test_the_timeout_sends_no_escape_onto_a_waiting_record(monkeypatch, run_async,
                                                          waiting_for):
    sess = _typed(model_id="claude-opus-5-5")
    _dialog_now(monkeypatch, sess, waitingFor=waiting_for)
    sent = _keys(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, sent) == ("unconfirmed", [])


def test_control_the_timeout_escape_goes_to_an_idle_record(monkeypatch, run_async):
    sess = _typed(model_id="claude-opus-5-5")
    _dialog_now(monkeypatch, sess, status="idle", waitingFor=None)
    sent = _keys(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, sent) == ("unconfirmed", ["Escape"])


def test_a_record_turning_waiting_just_before_the_timeout_key_stops_it(
        monkeypatch, run_async):
    """Idle on every poll, then a permission prompt on record by the time
    the key would go out (the re-check under the write lock reads afresh)."""
    sess = _typed(model_id="claude-opus-5-5")
    idle = {"pid": 4242, "status": "idle", "statusAt": sess.effort_typed_wall}
    prompt = {**_waiting(sess.effort_typed_wall + 0.2),
              "waitingFor": term_dialog.PERMISSION_PROMPT}
    records = _Records(idle)
    monkeypatch.setattr(term_dialog, "fresh_record", records)
    sent = _press_after(monkeypatch, lambda: records.entries.__setitem__(0, prompt))
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, sent) == ("unconfirmed", [])


# The same preconditions again, right before the key, under the write lock:
# something that happens between the record read and the key stops it.

def _press_after(monkeypatch, change):
    """``press_key_in_dialog`` that lets *change* happen first (another
    coroutine got in before the lock), then asks ``still_open``."""
    sent = []

    async def press(name, key, still_open):
        change()
        if await still_open():
            sent.append(key)
            return True
        return False
    monkeypatch.setattr("aipager.dtach.inject.press_key_in_dialog", press)
    return sent


@pytest.mark.parametrize("what", ["turn", "hook", "write", "permission"])
def test_a_change_just_before_the_key_sends_none(monkeypatch, run_async, what):
    sess = _typed()
    entry = _waiting(sess.effort_typed_wall + 0.2)
    records = _Records(entry)
    monkeypatch.setattr(term_dialog, "fresh_record", records)
    writes = {"at": 100.0}
    monkeypatch.setattr("aipager.dtach.inject.last_write_at", lambda n: writes["at"])

    def change():
        if what == "turn":
            sess.status = Status.BUSY
        elif what == "hook":
            sess.last_hook_at = 120.0
        elif what == "write":
            writes["at"] = 130.0
        else:
            records.entries = [{**entry, "waitingFor": term_dialog.PERMISSION_PROMPT}]
    sent = _press_after(monkeypatch, change)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert sent == []
    assert result.code == "unconfirmed"
    assert "gpt-5" not in session_ops.effort_reread_models


def test_control_nothing_just_before_the_key_sends_it(monkeypatch, run_async):
    """The tests above fail for their own reason: with no change, the same
    press sends the Escape."""
    sess = _typed()
    entry = _waiting(sess.effort_typed_wall + 0.2)
    closed = {"pid": 4242, "status": "idle", "statusAt": entry["statusAt"] + 1}
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(entry, entry, closed))
    sent = _press_after(monkeypatch, lambda: None)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.5))
    assert (result.code, sent) == ("cancelled_dialog", ["Escape"])


def test_the_timeout_tries_no_key_when_something_happened(monkeypatch, run_async):
    """The timeout's Escape is not even attempted (no wait for the typing
    chord) once a turn started."""
    sess = _typed(model_id="claude-opus-5-5")
    sess.status = Status.BUSY
    monkeypatch.setattr(term_dialog, "fresh_record", _Records(None))
    tried = _attempts(monkeypatch)
    result = run_async(session_ops.await_effort_change(sess, timeout=0.05))
    assert (result.code, tried) == ("unconfirmed", [])
