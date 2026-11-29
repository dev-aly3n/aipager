"""``/model`` and ``/effort`` words: ``[session] [value]`` in either order,
the ``/mode`` rule for names that equal value words, and ``new`` first for
the chat's default for new sessions."""

from __future__ import annotations

import pytest

from aipager.bot import setting_args
from aipager.bot.setting_args import effort_value, model_label_for_word, model_value, \
    parse_setting_args


def _eff(words, live=()):
    return parse_setting_args(words, effort_value, lambda n: n in live)


def test_level_word_is_the_level():
    assert _eff(["high"]) == ("high", None, False, True)


def test_level_word_wins_even_when_a_session_has_that_name():
    assert _eff(["high"], live={"high"}) == ("high", None, False, True)


def test_a_session_named_high_is_reached_with_high_high():
    assert _eff(["high", "high"], live={"high"}) == ("high", "high", False, True)


def test_two_level_words_the_one_naming_a_live_session_is_the_session():
    assert _eff(["high", "low"], live={"high"}) == ("low", "high", False, True)
    assert _eff(["low", "high"], live={"high"}) == ("low", "high", False, True)


def test_name_and_level_in_either_order():
    assert _eff(["x1", "max"]) == ("max", "x1", False, True)
    assert _eff(["max", "x1"]) == ("max", "x1", False, True)


def test_a_slash_name_loses_its_slash():
    assert _eff(["/x1", "low"]) == ("low", "x1", False, True)


def test_name_only():
    assert _eff(["x1"]) == (None, "x1", False, True)


def test_nothing():
    assert _eff([]) == (None, None, False, True)


def test_leftover_is_usage():
    assert _eff(["x1", "x2", "low"])[3] is False
    assert _eff(["x1", "low", "high"])[3] is False


def test_new_scope():
    assert _eff(["new"]) == (None, None, True, True)
    assert _eff(["new", "xhigh"]) == ("xhigh", None, True, True)
    assert _eff(["NEW", "default"]) == ("default", None, True, True)


def test_new_scope_takes_only_one_value():
    assert _eff(["new", "x1"])[3] is False
    assert _eff(["new", "low", "high"])[3] is False


@pytest.mark.parametrize("word,level", [
    ("low", "low"), ("MEDIUM", "medium"), ("xhigh", "xhigh"), ("max", "max"),
    ("auto", "auto"), ("default", "auto"), ("ultracode", None), ("x1", None),
])
def test_effort_value(word, level):
    assert effort_value(word) == level


CHOICES = [("Sonnet", "/model sonnet"), ("Opus", "/model opus"), ("Opus 1M", "/model opus[1m]")]


@pytest.mark.parametrize("word,label", [
    ("opus", "Opus"), ("Opus", "Opus"), ("opus[1m]", "Opus 1M"), ("opus1m", "Opus 1M"),
    ("sonnet", "Sonnet"), ("x1", None), ("claude-opus-5-5", None),
])
def test_model_label_for_word(word, label):
    assert model_label_for_word(word, CHOICES) == label


@pytest.mark.parametrize("word,model", [
    ("opus", "opus"), ("OPUS", "opus"), ("opus[1m]", "opus[1m]"),
    ("claude-opus-5-5", "claude-opus-5-5"), ("claude-haiku-4-5", "claude-haiku-4-5"),
    ("x1", None), ("high", None),
])
def test_model_value(word, model):
    assert model_value(word, CHOICES) == model


def test_model_words_from_the_real_list():
    assert model_value("fable") == "fable"
    assert model_value("opusplan") == "opusplan"


def test_model_parse_with_a_session():
    words = ["x1", "opus"]
    out = parse_setting_args(words, lambda w: model_value(w, CHOICES), lambda n: False)
    assert out == ("opus", "x1", False, True)


def test_new_is_reserved_as_a_word():
    assert setting_args.NEW_SCOPE_WORD == "new"
    from aipager.dtach.inject import _RESERVED
    assert "new" in _RESERVED
