"""A held member's effort switch changes only that session.

Claude Code 2.1.328 saves a typed ``/effort <level>`` (low..xhigh) as the
model's default for new sessions (``modelSettings[<model id>].effortLevel``
in the sessions' user settings; ``auto`` writes ``{}``; ``max`` is session
only). For a member held to the owner's defaults (the model switch's
``holds_member_to_default``) aipager puts the old entry back, only while
the file still holds what this switch saved; never in a relative config
folder. An owner or admin keeps Claude Code's behaviour and is told.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from aipager import claude_paths
from aipager.bot import session_ops
from aipager.state import Status, TrackedSession

MODEL = "claude-opus-5-5"


async def _fast_sleep(_secs):
    await asyncio.sleep(0)


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(session_ops, "_sleep", _fast_sleep)
    monkeypatch.setattr(session_ops, "EFFORT_DEFAULT_SAVE_SECONDS", 0.05)
    path = claude_paths.DEFAULT_CONFIG_HOME / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    class S:
        def write(self, data):
            path.write_text(json.dumps(data))

        def read(self):
            return json.loads(path.read_text())
    s = S()
    s.path = path
    return s


def _typed(settings, before, target="low"):
    settings.write(before)
    sess = TrackedSession(name="claude-x1", label="x1", status=Status.IDLE)
    sess.model_id = MODEL
    sess.effort_level = "medium"
    session_ops.mark_effort_switch_sent(sess, target)
    return sess


def _held(monkeypatch, held=True):
    monkeypatch.setattr(session_ops, "holds_member_to_default", lambda *a: held)


def test_a_held_members_saved_level_is_put_back(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {"model": "opus", "modelSettings": {MODEL: {"effortLevel": "xhigh"}}})
    settings.write({"model": "opus", "modelSettings": {MODEL: {"effortLevel": "low"}}})
    told = run_async(session_ops.settle_effort_default(None, sess, 2, -1, confirmed=True))
    assert told is None
    assert settings.read()["modelSettings"][MODEL] == {"effortLevel": "xhigh"}


def test_an_absent_entry_is_removed_and_a_new_table_dropped(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {"model": "opus"})
    settings.write({"model": "opus", "modelSettings": {MODEL: {"effortLevel": "low"}}})
    run_async(session_ops.settle_effort_default(None, sess, 2, -1, confirmed=True))
    assert settings.read() == {"model": "opus"}


def test_a_table_that_existed_stays_when_emptied(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {"modelSettings": {}})
    settings.write({"modelSettings": {MODEL: {"effortLevel": "low"}}})
    run_async(session_ops.settle_effort_default(None, sess, 2, -1, confirmed=True))
    assert settings.read() == {"modelSettings": {}}


def test_a_later_change_by_someone_else_is_kept(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {"modelSettings": {MODEL: {"effortLevel": "xhigh"}}})
    settings.write({"modelSettings": {MODEL: {"effortLevel": "low"}}})
    saved = run_async(session_ops.await_effort_default_saved(sess))
    settings.write({"modelSettings": {MODEL: {"effortLevel": "high"}}})
    result = session_ops.restore_default_effort(sess, saved)
    assert result == session_ops.NOT_OURS
    assert settings.read()["modelSettings"][MODEL] == {"effortLevel": "high"}


def test_relative_config_is_not_written(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {"modelSettings": {MODEL: {"effortLevel": "xhigh"}}})
    settings.write({"modelSettings": {MODEL: {"effortLevel": "low"}}})
    real = claude_paths.for_sessions()

    class Rel:
        relative = True
        user_settings = real.user_settings
    monkeypatch.setattr(claude_paths, "for_sessions", lambda: Rel)
    saved = {"effortLevel": "low"}
    assert session_ops.restore_default_effort(sess, saved) == session_ops.RESTORE_FAILED
    assert settings.read()["modelSettings"][MODEL] == {"effortLevel": "low"}


def test_an_unreadable_file_when_typed_is_not_guessed(settings, monkeypatch, run_async):
    _held(monkeypatch)
    settings.path.write_text("{not json")
    sess = TrackedSession(name="claude-x1", label="x1", status=Status.IDLE)
    sess.model_id = MODEL
    session_ops.mark_effort_switch_sent(sess, "low")
    assert sess.effort_default_known is False
    settings.write({"modelSettings": {MODEL: {"effortLevel": "low"}}})
    told = run_async(session_ops.settle_effort_default(None, sess, 2, -1, confirmed=True))
    assert told == "low"     # the restore failed: the member is told
    assert settings.read()["modelSettings"][MODEL] == {"effortLevel": "low"}


def test_max_waits_for_nothing(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {}, target="max")
    reads = {"n": 0}
    real = session_ops._read_effort_default

    def counting(*a, **k):
        reads["n"] += 1
        return real(*a, **k)
    monkeypatch.setattr(session_ops, "_read_effort_default", counting)
    assert run_async(session_ops.await_effort_default_saved(sess)) is None
    assert reads["n"] == 0


def test_auto_counts_as_saved_when_the_entry_empties(settings, monkeypatch, run_async):
    _held(monkeypatch)
    sess = _typed(settings, {"modelSettings": {MODEL: {"effortLevel": "high"}}}, target="auto")
    settings.write({"modelSettings": {MODEL: {}}})
    run_async(session_ops.settle_effort_default(None, sess, 2, -1, confirmed=False))
    assert settings.read()["modelSettings"][MODEL] == {"effortLevel": "high"}


def test_owner_told(settings, monkeypatch, run_async):
    _held(monkeypatch, held=False)
    sess = _typed(settings, {})
    settings.write({"modelSettings": {MODEL: {"effortLevel": "low"}}})
    told = run_async(session_ops.settle_effort_default(None, sess, 1, -1, confirmed=True))
    assert told == "low"
    assert settings.read()["modelSettings"][MODEL] == {"effortLevel": "low"}


def test_owner_not_told_when_unconfirmed(settings, monkeypatch, run_async):
    _held(monkeypatch, held=False)
    sess = _typed(settings, {})
    settings.write({"modelSettings": {MODEL: {"effortLevel": "low"}}})
    assert run_async(session_ops.settle_effort_default(None, sess, 1, -1,
                                                       confirmed=False)) is None


def test_an_unchanged_entry_is_not_a_save(settings, monkeypatch, run_async):
    _held(monkeypatch, held=False)
    sess = _typed(settings, {"modelSettings": {MODEL: {"effortLevel": "low"}}})
    assert run_async(session_ops.await_effort_default_saved(sess)) is None
