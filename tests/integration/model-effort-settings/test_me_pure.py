"""The exported helpers (entrypoints.md "Exported functions"), black-box.

Criteria: 2 (per_turn_effort_model table), 8 (launch flag, version gate,
refusals, never CLAUDE_CODE_EFFORT_LEVEL, preferences validator), 12
(parse_setting_args), 13 (reserved names), 15 (statusline parse + datagram),
19 (hook closure has no aipager.i18n).
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

from aipager import claude_launch, preferences, statusline_file
from aipager.bot import session_ops
from aipager.bot.setting_args import parse_setting_args
from aipager.dtach import inject

LEVELS = ("low", "medium", "high", "xhigh", "max")


def _is_level(word):
    w = word.lower()
    if w == "default":
        return "auto"
    return w if w in LEVELS + ("auto",) else None


def _sessions(*names):
    return lambda w: w in names


# ---- EFFORT_LEVELS -------------------------------------------------------------

def test_effort_levels_are_claude_codes_five_plus_auto():
    assert session_ops.EFFORT_LEVELS == ("low", "medium", "high", "xhigh", "max", "auto")


# ---- per_turn_effort_model (criterion 2) -----------------------------------------

@pytest.mark.parametrize("model_id,want", [
    ("claude-opus-5-5", True),
    ("claude-sonnet-5-5", True),
    ("claude-haiku-5-5", True),
    ("claude-fable-5-2", True),
    ("claude-opus-5-5[1m]", True),            # 1M suffix: delimiter "["
    ("claude-opus-5", True),                  # end of string after the major
    ("CLAUDE-OPUS-5-5", True),                # case-insensitive
    ("claude-opus-9-0", True),                # boundary: highest single digit
    ("claude-opus-10-1", True),               # two-digit major
    ("claude-opus-4-5", False),               # boundary: just below 5
    ("claude-sonnet-4-5-20250929", False),
    ("claude-haiku-4-5", False),
    ("claude-opus-05", False),                # leading zero is not a major
    ("claude-opus-5x", False),                # no delimiter after the major
    ("gpt-5", False),                         # gateway model
    ("us.anthropic.claude-opus-5-5", False),  # Bedrock-style id (risk accepted)
    ("", False),
], ids=lambda v: str(v))
def test_per_turn_effort_family_table(model_id, want):
    assert session_ops.per_turn_effort_model(model_id) is want


# ---- parse_setting_args (criterion 12) ---------------------------------------------

def test_parse_no_words_is_ok_and_empty():
    assert parse_setting_args([], _is_level, _sessions()) == (None, None, False, True)


def test_parse_a_lone_level_is_the_value():
    value, label, new, ok = parse_setting_args(["high"], _is_level, _sessions("x1"))
    assert (value, label, new, ok) == ("high", None, False, True)


def test_parse_a_lone_session_is_the_target():
    value, label, new, ok = parse_setting_args(["x1"], _is_level, _sessions("x1"))
    assert (value, label, new, ok) == (None, "x1", False, True)


def test_parse_session_then_level():
    assert parse_setting_args(["x1", "high"], _is_level, _sessions("x1"))[:2] == ("high", "x1")


def test_parse_a_level_word_wins_over_a_session_of_that_name():
    """A session named ``high`` exists; ``/effort high`` is still the level."""
    value, label, _new, ok = parse_setting_args(["high"], _is_level, _sessions("high"))
    assert (value, label, ok) == ("high", None, True)


def test_parse_high_high_reaches_a_session_named_high():
    value, label, _new, ok = parse_setting_args(["high", "high"], _is_level,
                                                _sessions("high"))
    assert (value, label, ok) == ("high", "high", True)


def test_parse_two_levels_where_the_second_names_the_session():
    value, label, _new, ok = parse_setting_args(["low", "max"], _is_level,
                                                _sessions("max"))
    assert (value, label, ok) == ("low", "max", True)


def test_parse_new_selects_the_chat_default_scope():
    value, label, new, ok = parse_setting_args(["new"], _is_level, _sessions())
    assert (value, new, ok) == (None, True, True)


def test_parse_new_with_a_level():
    value, _label, new, ok = parse_setting_args(["new", "low"], _is_level, _sessions())
    assert (value, new, ok) == ("low", True, True)


def test_parse_new_default_is_a_value():
    value, label, new, ok = parse_setting_args(["new", "default"], _is_level, _sessions())
    assert (bool(value), label, new, ok) == (True, None, True, True)


def test_parse_a_leftover_word_is_not_ok():
    assert parse_setting_args(["x1", "high", "extra"], _is_level, _sessions("x1"))[3] is False


def test_parse_two_session_words_is_not_ok():
    assert parse_setting_args(["x1", "x2"], _is_level, _sessions("x1", "x2"))[3] is False


def test_parse_new_with_a_leftover_is_not_ok():
    assert parse_setting_args(["new", "low", "x"], _is_level, _sessions())[3] is False


# ---- effort_args: the launch flag and its version gate (criterion 8) ----------------

def test_min_effort_flag_version_is_2_1_111():
    assert claude_launch.MIN_EFFORT_FLAG_VERSION == (2, 1, 111)


@pytest.mark.parametrize("level,version,want", [
    ("high", "2.1.111", ("--effort", "high")),     # boundary: exactly the minimum
    ("low", "2.1.328", ("--effort", "low")),
    ("xhigh", "2.2.0", ("--effort", "xhigh")),
    ("max", "3.0.0", ("--effort", "max")),
    ("high", "2.1.110", ()),                       # boundary: one below
    ("high", "2.0.999", ()),
    ("high", None, ()),                            # unknown version
    (None, "2.1.328", ()),                         # no level
    ("", "2.1.328", ()),                           # Claude Code's default
], ids=lambda v: str(v))
def test_effort_args(level, version, want):
    assert claude_launch.effort_args(level, version) == want


@pytest.mark.parametrize("bad", ["-x", "--dangerously-skip-permissions", "ultra",
                                 "HIGHER", "auto", "ultracode"])
def test_launch_session_refuses_a_bad_effort(run_async, tmp_path, monkeypatch, bad):
    spawn = AsyncMock()
    monkeypatch.setattr(inject, "_create_subprocess_exec", spawn)
    result = run_async(inject.launch_session("jim", mode="ask", cwd=str(tmp_path),
                                             effort=bad))
    assert result == (False, "Invalid effort level")


def test_launch_session_refusal_spawns_nothing(run_async, tmp_path, monkeypatch):
    spawn = AsyncMock()
    monkeypatch.setattr(inject, "_create_subprocess_exec", spawn)
    run_async(inject.launch_session("jim", mode="ask", cwd=str(tmp_path), effort="-x"))
    spawn.assert_not_awaited()


def _proc():
    p = AsyncMock()
    p.returncode = 0
    p.communicate = AsyncMock(return_value=(b"", b""))
    return p


@pytest.fixture
def spawn(monkeypatch):
    captured: list[tuple] = []

    async def _fake_exec(*args, **kwargs):
        captured.append((args, kwargs))
        return _proc()

    monkeypatch.setattr(inject, "_create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(inject, "_conversation_exists", lambda sid, projects=None: True)
    calls = {"n": 0}

    def _is_socket(self):
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(inject.Path, "is_socket", _is_socket)
    return captured


@pytest.mark.parametrize("level", list(LEVELS) + [None])
def test_launch_never_sets_claude_code_effort_level(spawn, run_async, tmp_path, level):
    ok, err = run_async(inject.launch_session("jim", mode="ask", cwd=str(tmp_path),
                                              effort=level))
    assert ok, err
    everything = json.dumps([[str(a) for a in args] + [str(kw.get("env", ""))]
                             for args, kw in spawn])
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in everything


def test_launch_without_effort_has_no_effort_flag(spawn, run_async, tmp_path):
    ok, err = run_async(inject.launch_session("jim", mode="ask", cwd=str(tmp_path)))
    assert ok, err
    assert "--effort" not in shlex.split(spawn[-1][0][-1])


# ---- the preferences validator (criterion 8) -----------------------------------------

@pytest.mark.parametrize("level", LEVELS)
def test_effort_default_accepts_each_level(level):
    preferences.set_new_session_default(5001, "effort", level)
    assert preferences.get_new_session_defaults(5001).effort == level


def test_effort_default_empty_clears():
    preferences.set_new_session_default(5002, "effort", "high")
    preferences.set_new_session_default(5002, "effort", "")
    assert preferences.get_new_session_defaults(5002).effort == ""


def test_effort_default_starts_empty():
    assert preferences.get_new_session_defaults(5003).effort == ""


@pytest.mark.parametrize("bad", ["auto", "ultracode", "-x", "HIGHEST", "1", " high"])
def test_effort_default_refuses_anything_else(bad):
    with pytest.raises(ValueError):
        preferences.set_new_session_default(5004, "effort", bad)


def test_effort_default_is_per_chat():
    preferences.set_new_session_default(5005, "effort", "max")
    assert preferences.get_new_session_defaults(5006).effort == ""


def test_effort_default_does_not_touch_the_model_default():
    preferences.set_new_session_default(5007, "model", "Opus")
    preferences.set_new_session_default(5007, "effort", "low")
    assert preferences.get_new_session_defaults(5007).model == "Opus"


# ---- reserved names (criterion 13) -----------------------------------------------------

@pytest.mark.parametrize("word", ["model", "effort"])
def test_model_and_effort_are_reserved(word):
    assert word in inject._RESERVED


@pytest.mark.parametrize("word", ["model", "effort"])
def test_the_mini_app_refuses_a_session_named_like_the_command(word):
    from aipager.miniapp.launch import validate_session_name
    name, error = validate_session_name(word)
    assert (name, bool(error)) == ("", True)


def test_model_and_effort_are_in_the_bot_command_list():
    from aipager.bot.lifecycle import LifecycleMixin
    commands = {c.command for c in LifecycleMixin._command_list(set())}
    assert {"model", "effort"} <= commands


# ---- statusline (criterion 15) ---------------------------------------------------------

def _payload(effort=None, model_id="claude-opus-5-5"):
    data = {"session_id": "s", "model": {"id": model_id, "display_name": "Opus 5.5"}}
    if effort is not None:
        data["effort"] = {"level": effort}
    return data


def test_statusline_parse_reads_the_effort_level():
    assert statusline_file.parse(_payload("high")).effort == "high"


def test_statusline_parse_effort_absent_is_none():
    assert statusline_file.parse(_payload()).effort is None


def test_statusline_parse_reads_the_model_id():
    assert statusline_file.parse(_payload("low")).model_id == "claude-opus-5-5"


def test_datagram_stores_the_effort_level(rig):
    s = rig.session("x1", effort="xhigh")
    assert s.effort_level == "xhigh"


def test_datagram_stores_the_model_id(rig):
    s = rig.session("x1", model_id="claude-sonnet-5-5")
    assert s.model_id == "claude-sonnet-5-5"


def test_datagram_empty_effort_means_no_effort_setting(rig):
    s = rig.session("x1", effort="")
    assert s.effort_level == ""


def test_datagram_without_the_effort_key_keeps_the_last_value(rig):
    s = rig.session("x1", effort="max")
    rig.statusline("claude-x1", model_id="claude-opus-5-5", effort=None)
    assert s.effort_level == "max"


def test_a_session_never_heard_has_no_effort_reading(rig):
    s = rig.session("x1", report=False)
    assert s.effort_level is None


# ---- hook closure (criterion 19) ---------------------------------------------------------

def test_statusline_hook_imports_no_i18n():
    code = ("import sys, aipager.dtach.statusline_notify, aipager.dtach.notify_hook; "
            "print(any(m == 'aipager.i18n' or m.startswith('aipager.i18n.') "
            "for m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60)
    assert out.stdout.strip() == "False", out.stderr
