"""When aipager may type ``/effort <level>`` into a running session.

The model switch's allow-list (an IDLE session, no dialog open, no switch
pending), then the effort's own: an effort switch pending, no reading yet,
a model with no effort setting, a model on which Claude Code would re-read
the whole conversation (anything but Claude 5 and later, or a model that
opened that dialog before), and the level already in force (never typed).
Each refusal is chosen by its code, one test per code.
"""

from __future__ import annotations

import time

import pytest

from aipager.bot import session_ops
from aipager.bot.session_ops import effort_switch_refusal, per_turn_effort_model
from aipager.state import Status, TrackedSession


def _ready(**kw):
    sess = TrackedSession(name="claude-x1", label="x1", status=Status.IDLE,
                          model_name="Opus 5.5")
    sess.model_id = kw.pop("model_id", "claude-opus-5-5")
    sess.effort_level = kw.pop("effort_level", "medium")
    for k, v in kw.items():
        setattr(sess, k, v)
    return sess


@pytest.fixture(autouse=True)
def _no_learned(monkeypatch):
    monkeypatch.setattr(session_ops, "effort_reread_models", set())


def _code(sess, target="high"):
    refusal = effort_switch_refusal(sess, target)
    return refusal[0] if refusal else None


def test_a_ready_claude_5_session_may_switch():
    assert effort_switch_refusal(_ready(), "high") is None


def test_not_live():
    assert _code(_ready(status=Status.GONE)) == "not_live"


def test_busy():
    assert _code(_ready(status=Status.BUSY)) == "busy"


def test_prompt_open():
    assert _code(_ready(status=Status.INTERACTIVE)) == "prompt_open"


def test_unknown_status():
    assert _code(_ready(status=Status.UNKNOWN)) == "unknown"


def test_unknown_when_no_effort_reading_yet():
    assert _code(_ready(effort_level=None)) == "unknown"


def test_unknown_when_no_model_id_yet():
    assert _code(_ready(model_id="")) == "unknown"


def test_switch_pending_for_an_effort_switch():
    sess = _ready()
    sess.effort_switch_pending_until = time.monotonic() + 30
    assert _code(sess) == "switch_pending"


def test_switch_pending_for_a_model_switch():
    sess = _ready()
    sess.model_switch_pending_until = time.monotonic() + 30
    sess.model_switch_pending_from = "Opus 5.5"
    assert _code(sess) == "switch_pending"


def test_no_effort_on_a_model_without_one():
    assert _code(_ready(model_id="claude-haiku-4-5", effort_level="")) == "no_effort"


def test_needs_reread_on_a_model_without_per_turn_effort():
    assert _code(_ready(model_id="gpt-5", effort_level="high")) == "needs_reread"


def test_needs_reread_on_a_learned_model(monkeypatch):
    monkeypatch.setattr(session_ops, "effort_reread_models", {"claude-opus-5-5"})
    assert _code(_ready()) == "needs_reread"


def test_already_on_that_level_is_not_typed():
    assert _code(_ready(effort_level="high"), "high") == "already"


def test_auto_is_never_already():
    """``auto`` resets to the model's own default, which the statusline
    reports as a level: it may equal the current one and is still typed."""
    assert _code(_ready(effort_level="medium"), "auto") is None


def test_every_code_has_its_own_words():
    for code in ("not_live", "busy", "prompt_open", "unknown", "switch_pending",
                 "no_effort", "needs_reread", "already"):
        assert session_ops.EFFORT_REFUSAL_MSGS[code].key


@pytest.mark.parametrize("model_id,expected", [
    ("claude-opus-5-5", True),
    ("claude-sonnet-5-5", True),
    ("claude-haiku-5-5", True),
    ("claude-fable-5-2", True),
    ("claude-sonnet-5", True),
    ("claude-opus-5-5[1m]", True),
    ("CLAUDE-OPUS-5-5", True),
    ("claude-opus-12", True),
    ("claude-haiku-4-5", False),
    ("claude-sonnet-4-5-20250929", False),
    ("claude-3-5-sonnet", False),
    ("claude-opus-50x", False),
    ("gpt-5", False),
    ("us.anthropic.claude-opus-5-5", False),
    ("", False),
])
def test_per_turn_family_table(model_id, expected):
    assert per_turn_effort_model(model_id) is expected
