"""English is byte-identical (design.md success criteria "English, byte for
byte"): every route scenario of ``_scenarios.py``, run by an English viewer in
an English group, answers and posts exactly what the base branch did.

``base_english.json`` was recorded by running this same file on a
``git archive`` of the base branch (``feature/multilingual``) with
``P4_RECORD=<dir>``; nothing of the branch under test went into it.

``three_modes_english.json`` holds the scenarios whose answers the three
permission modes (2026-10-11) changed on purpose, and only those: Auto is
the default, the admin gate moved to Full access, the detail payload names
the mode, the perms route takes a target. Every other scenario must still
answer exactly as the base did.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.i18n_surfaces import without_mode_labels


def _load_scenarios():
    """The shared scenario module, loaded by path (the directory name has
    hyphens, so it is not importable as a package)."""
    import importlib.util
    import sys
    name = "p4_scenarios"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).with_name("_scenarios.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


_scenarios = _load_scenarios()

GOLDEN = Path(__file__).with_name("base_english.json")
THREE_MODES = json.loads(Path(__file__).with_name("three_modes_english.json")
                         .read_text(encoding="utf-8"))
RECORD = os.environ.get("P4_RECORD")


def _run(env, name):
    _kind, actor, runner = _scenarios.SCENARIOS[name]
    out = runner(env, actor)
    project = str(env.project)
    return {
        "status": out["status"],
        "body": _scenarios.normalize(out["body"], project),
        "mirrors": [m.replace(project, "<proj>") for m in out["mirrors"]],
    }


@pytest.fixture(scope="module")
def golden():
    if RECORD:
        return {}
    return {**json.loads(GOLDEN.read_text(encoding="utf-8")), **THREE_MODES}


@pytest.mark.parametrize("name", sorted(_scenarios.SCENARIOS))
def test_english_status_is_todays(env, golden, name):
    got = _run(env, name)
    if RECORD:
        Path(RECORD, f"{name}.json").write_text(json.dumps(got, ensure_ascii=False, indent=1))
        return
    assert got["status"] == golden[name]["status"]


#: The scenarios whose body /settings → 🎨 Appearance (2026-10-15) gave an
#: "appearance" entry (the Mini App's Appearance group), and nothing else.
APPEARANCE_BODIES = {"get_preferences"}
#: The scenarios whose body Claude Code background jobs (2026-10-24) gave
#: "parked" and "parked_seconds_ago" (a session whose conversation moved
#: into a background job), and nothing else: none of them is parked.
BG_JOB_BODIES = {"get_detail_busy", "get_detail_idle", "get_detail_viewer"}
#: The scenarios whose body roadmap 8.121 gave "job_agents" (how many
#: agents a session waiting for them waits for), and nothing else: none of
#: them waits, so it is 0.
JOB_WAIT_BODIES = {"get_detail_busy", "get_detail_idle", "get_detail_viewer"}
#: The scenarios whose body Clear conversation (2026-11-13) gave a "clear"
#: action, with exactly this state, and nothing else. A busy session's
#: detail offers no clear (like no kill), so get_detail_busy is unchanged.
CLEAR_ACTION_BODIES = {
    "get_detail_idle": {"available": True, "reason": None},
    "get_detail_viewer": {
        "available": False,
        "reason": "You don't have permission to control this session.",
    },
}


#: The scenarios whose body model and effort (2026-11-28) gave "effort"
#: (none heard yet) and "effort_switch" (why the Effort control is off,
#: by code), and nothing else.
EFFORT_DETAIL_BODIES = {
    "get_detail_busy": ("busy", "Claude is working - change the effort when this turn ends."),
    "get_detail_idle": ("unknown", "aipager doesn't know this session's effort yet - try again "
                                   "after its next answer."),
    "get_detail_viewer": ("forbidden", "You don't have permission to control this session."),
}
#: The scenarios whose body the session page's Settings card (2026-12-07)
#: gave "can_act" (may this viewer change things) and "controls_reason"
#: (why a session that is not live has its controls off: none here).
SESSION_PAGE_BODIES = {"get_detail_busy": True, "get_detail_idle": True,
                       "get_detail_viewer": False}
#: ...and the session options' Claude Code effort levels and the chat's
#: effort for new sessions ("" = Claude Code's default).
EFFORT_OPTION_BODIES = {"get_session_options"}
_EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"]


@pytest.mark.parametrize("name", sorted(_scenarios.SCENARIOS))
def test_english_body_is_todays(env, golden, name):
    if RECORD:
        return
    body = _run(env, name)["body"]
    if name in APPEARANCE_BODIES:
        body = dict(body)
        appearance = body.pop("appearance")
        assert [g["field"] for g in appearance["schema"]] == ["stop", "prompt", "app", "settings"]
    if name in BG_JOB_BODIES:
        body = dict(body)
        assert body.pop("parked") is False
        assert body.pop("parked_seconds_ago", None) is None
    if name in JOB_WAIT_BODIES:
        body = dict(body)
        assert body.pop("job_agents") == 0
    if name in CLEAR_ACTION_BODIES:
        body = dict(body)
        actions = dict(body["actions"])
        assert actions.pop("clear") == CLEAR_ACTION_BODIES[name]
        body["actions"] = actions
    if name in EFFORT_DETAIL_BODIES:
        body = dict(body)
        code, reason = EFFORT_DETAIL_BODIES[name]
        assert body.pop("effort") is None
        assert body.pop("effort_switch") == {"available": False, "code": code,
                                             "reason": reason,
                                             "levels": _EFFORT_LEVELS + ["auto"]}
    if name in SESSION_PAGE_BODIES:
        body = dict(body)
        assert body.pop("can_act") is SESSION_PAGE_BODIES[name]
        assert body.pop("controls_reason") is None
    if name in EFFORT_OPTION_BODIES:
        body = dict(body)
        assert body.pop("efforts") == _EFFORT_LEVELS
        assert body.pop("default_effort") == ""
    assert body == golden[name]["body"]


@pytest.mark.parametrize("name", sorted(_scenarios.SCENARIOS))
def test_english_chat_lines_are_todays(env, golden, name):
    if RECORD:
        return
    # The Mini App's chat lines show the mode label, which names the mode
    # as a mode since 2026-10-10 (operator); nothing else may differ.
    got, want = _run(env, name)["mirrors"], golden[name]["mirrors"]
    if name in THREE_MODES:
        assert got == want
        return
    assert without_mode_labels(got) == without_mode_labels(want)
    assert (got != want) == any("🤖 Auto" in m or "💬 Ask" in m for m in want)


def test_the_three_modes_changes_are_only_these():
    """The scenarios recorded apart are exactly the ones three modes
    changed; a new difference anywhere else fails above, against the base."""
    assert sorted(THREE_MODES) == [
        "create_full_needs_admin", "create_ok", "create_ok_full", "get_detail_busy",
        "get_detail_idle", "get_detail_viewer", "get_session_options",
        "perms_full_needs_admin", "perms_to_ask", "perms_to_full", "resume_full_by_member"]
