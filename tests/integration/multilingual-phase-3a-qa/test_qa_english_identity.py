"""Success criterion 2 (and the "English byte-identical" hard requirement):
every scenario, run in an English chat, shows exactly the bytes the base
tree showed. The base's outputs are recorded in ``golden_base.json``
(re-record with ``AIPAGER_RECORD_QA_GOLDEN=1``, see conftest.py); the
integration branch was checked equal to the base when the file was
recorded, so one golden stands for both."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import qa_p3a_scenarios as S

NAMES = sorted(S.SCENARIOS)
MODE_LABEL_SCENARIOS = {"mode_replies", "new_flow_cards"}
#: What those two show since the three permission modes (2026-10-11): a
#: third mode on every card, Auto the default, every mode named as a mode
#: (recorded on this branch and reviewed; the base golden stays as it was).
THREE_MODES = json.loads(Path(__file__).with_name("three_modes_scenarios.json")
                         .read_text(encoding="utf-8"))
#: The scenario whose live session's ⋮ menu gained one "🧹 Clear
#: conversation" row (2026-11-13), above Rename, and nothing else.
CLEAR_ROW_SCENARIOS = {"session_commands"}
CLEAR_ROW = "[btn] 🧹 Clear conversation"
#: ...and one "🧠 Model and effort" row right after it (2026-11-28).
MODEL_EFFORT_ROW = "[btn] 🧠 Model and effort"
#: /help's admin line names /usage too since 2026-11-16 (roadmap 8.131),
#: and nothing else in /help changed.
ADMIN_OLD = "<b>Admin:</b> /update (aipager and Claude Code)\n"
ADMIN_NEW = ("<b>Admin:</b> /update (aipager and Claude Code) · /usage (plan limits and "
             "tokens)\n")
HELP_SCENARIOS = {"help_dm", "help_group", "help_group_unnamed"}


def _without_usage_line(text: str) -> str:
    """*text* with /help's new admin line put back to the base's."""
    assert text.count(ADMIN_NEW) == 1, text
    return text.replace(ADMIN_NEW, ADMIN_OLD)


def test_the_golden_has_every_scenario(golden):
    assert golden["base"] == S.BASE
    assert sorted(golden["scenarios"]) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_an_english_chat_reads_what_it_read_before(golden, scenario_out, name):
    """Byte for byte, but for the mode labels, which name the mode as a
    mode since 2026-10-10 (operator): ``mode_replies`` and
    ``new_flow_cards`` show them; and for the one Clear conversation row
    the live session's ⋮ menu in ``session_commands`` has since
    2026-11-13."""
    got, want = scenario_out(name, "en"), golden["scenarios"][name]
    assert CLEAR_ROW not in want and MODEL_EFFORT_ROW not in want
    if name in CLEAR_ROW_SCENARIOS:
        assert got.count(CLEAR_ROW) == 1 and got.count(MODEL_EFFORT_ROW) == 1
        at = got.index(CLEAR_ROW)
        assert got[at + 1] == MODEL_EFFORT_ROW
        assert got[at + 2] == "[btn] ✏️ Rename"
        got = got[:at] + got[at + 2:]
    else:
        assert CLEAR_ROW not in got and MODEL_EFFORT_ROW not in got
    if name in HELP_SCENARIOS:
        assert sum(ADMIN_NEW in line for line in got) == 1
        got = [_without_usage_line(line) if ADMIN_NEW in line else line for line in got]
        assert sum(ADMIN_OLD in line for line in got) == 1
    else:
        assert not any(ADMIN_NEW in str(line) for line in got)
    if name in MODE_LABEL_SCENARIOS:
        assert got != want
        assert sorted(THREE_MODES) == sorted(MODE_LABEL_SCENARIOS)
        want = THREE_MODES[name]
    assert got == want


def test_the_exported_constants_are_the_same_set(golden):
    assert sorted(S.constants()) == sorted(golden["constants"])


@pytest.mark.parametrize("name", sorted(S.constants()))
def test_an_exported_constant_equals_todays_english(golden, name):
    value = S.constants()[name]
    if name == "handlers.HELP_TEXT":
        value = _without_usage_line(value)
    assert value == golden["constants"][name]
    assert str(value) == golden["constants"][name]
