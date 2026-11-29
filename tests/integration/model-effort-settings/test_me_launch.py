"""The chat's effort default reaching a new session, and the session's
effort kept across restarts (design.md criterion 8, 18's ``/new x3``
step; entrypoints.md "Side effects")."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from aipager import claude_launch, preferences
from aipager.cli import resume as cli_resume
from aipager.state import SessionRegistry, Status


def _new(rig, run_async, text, user, chat):
    return rig.cmd(run_async, "_handle_new_cmd", text, user_id=user, chat_id=chat)


def _efforts(launched):
    return [kw.get("effort") for _short, kw in launched]


# ===== /new ==================================================================================

def test_new_session_starts_on_the_chats_effort_default(rig, run_async, h, launched):
    preferences.set_new_session_default(h.BOB_DM, "effort", "low")
    _new(rig, run_async, "/new x3", h.BOB, h.BOB_DM)
    assert _efforts(launched) == ["low"]


def test_new_session_without_a_default_passes_no_effort(rig, run_async, h, launched):
    _new(rig, run_async, "/new x3", h.BOB, h.BOB_DM)
    assert [bool(e) for e in _efforts(launched)] == [False]


def test_new_session_remembers_its_launch_effort(rig, run_async, h, launched):
    preferences.set_new_session_default(h.BOB_DM, "effort", "xhigh")
    _new(rig, run_async, "/new x3", h.BOB, h.BOB_DM)
    sess = next(s for s in rig.bot.registry.all_sessions().values() if s.label == "x3")
    assert sess.launch_effort == "xhigh"


def test_the_group_default_does_not_reach_a_private_chat(rig, run_async, h, launched):
    preferences.set_new_session_default(h.GROUP, "effort", "max")
    _new(rig, run_async, "/new x3", h.BOB, h.BOB_DM)
    assert [bool(e) for e in _efforts(launched)] == [False]


def test_saving_a_default_never_restarts_a_running_session(rig, run_async, h, launched):
    rig.session("x1")
    rig.tap(run_async, "_:set:ns:effort:low", user_id=h.ALICE, chat_id=h.GROUP)
    assert launched == []


@pytest.mark.parametrize("word", ["model", "effort"])
def test_new_with_a_reserved_name_is_refused(rig, run_async, h, launched, word):
    _new(rig, run_async, f"/new {word}", h.BOB, h.BOB_DM)
    assert launched == []


# ===== Mini App create ==========================================================================

def _create(rig, run_async, h, body, user=None, chat=None):
    async def fn(c):
        r = await c.post("/api/sessions", headers=h.hdr(user or h.BOB, chat or h.BOB_DM),
                         json=body)
        try:
            return r.status, await r.json()
        except Exception:
            return r.status, None
    return rig.http(run_async, fn)


def test_create_with_an_effort_launches_with_it(rig, run_async, h, launched):
    status, body = _create(rig, run_async, h, {"name": "web1", "effort": "high"})
    assert (status, _efforts(launched)) == (200, ["high"])


def test_create_without_effort_takes_the_chats_default(rig, run_async, h, launched):
    preferences.set_new_session_default(h.BOB_DM, "effort", "medium")
    status, body = _create(rig, run_async, h, {"name": "web1"})
    assert (status, _efforts(launched)) == (200, ["medium"])


def test_create_with_empty_effort_is_claude_codes_default(rig, run_async, h, launched):
    preferences.set_new_session_default(h.BOB_DM, "effort", "max")
    status, body = _create(rig, run_async, h, {"name": "web1", "effort": ""})
    assert (status, [bool(e) for e in _efforts(launched)]) == (200, [False])


@pytest.mark.parametrize("bad", ["ultra", "-x", "auto-ish", 3])
def test_create_with_a_bad_effort_is_400_and_launches_nothing(rig, run_async, h,
                                                              launched, bad):
    status, body = _create(rig, run_async, h, {"name": "web1", "effort": bad})
    assert (status, launched) == (400, [])


# ===== persistence and relaunch ==================================================================

def test_launch_effort_survives_a_daemon_restart(tmp_state_file):
    reg = SessionRegistry()
    s = reg.get_or_create("claude-x1")
    s.label = "x1"
    s.launch_effort = "high"
    reg.mark_dirty()
    reg.save()
    again = SessionRegistry()
    again.load()
    assert again.get("claude-x1").launch_effort == "high"


def test_launch_effort_is_written_to_the_state_file(tmp_state_file):
    reg = SessionRegistry()
    s = reg.get_or_create("claude-x1")
    s.label = "x1"
    s.launch_effort = "low"
    reg.mark_dirty()
    reg.save()
    from aipager import state
    text = state.SESSION_STATE_FILE.read_text()
    assert "launch_effort" in text and "low" in text


def test_an_old_record_without_launch_effort_loads_as_empty(tmp_state_file):
    reg = SessionRegistry()
    s = reg.get_or_create("claude-x1")
    s.label = "x1"
    reg.mark_dirty()
    reg.save()
    from aipager import state
    data = json.loads(state.SESSION_STATE_FILE.read_text())

    def strip(obj):
        if isinstance(obj, dict):
            return {k: strip(v) for k, v in obj.items() if k != "launch_effort"}
        if isinstance(obj, list):
            return [strip(v) for v in obj]
        return obj
    state.SESSION_STATE_FILE.write_text(json.dumps(strip(data)))
    again = SessionRegistry()
    again.load()
    assert again.get("claude-x1").launch_effort == ""


def test_mini_app_resume_relaunches_at_the_sessions_effort(rig, run_async, h, launched):
    s = rig.session("x1", status=Status.GONE, report=False)
    s.launch_effort = "high"
    s.claude_session_id = "e4f739a9-e19a-4d17-a8c2-12ba1b288907"
    if hasattr(s, "gone_at"):
        import time
        s.gone_at = time.monotonic()

    async def fn(c):
        r = await c.post("/api/sessions/x1/resume", headers=h.hdr(h.ALICE, h.GROUP))
        return r.status
    status = rig.http(run_async, fn)
    assert (status, _efforts(launched)) == (200, ["high"])


def _cli_resume(monkeypatch, record):
    monkeypatch.setattr(cli_resume, "_gone_history", lambda: [record])
    launched = {}

    async def mock_launch(label, **kw):
        launched.update(kw)
        return True, ""

    with patch("aipager.dtach.inject.launch_session", side_effect=mock_launch), \
            patch("pathlib.Path.is_socket", return_value=False), \
            patch("aipager.ui.ok"):
        assert cli_resume._resume_one("dev") == 0
    return launched


def _record(**fields):
    return {"name": "claude-dev", "label": "dev", "claude_session_id": "some-uuid-1234",
            "cwd": "/home/alice/project", "gone_at": 1234567890.0,
            "perm_mode": "auto", **fields}


def test_cli_resume_relaunches_at_the_saved_effort(monkeypatch):
    assert claude_launch.EFFORT_ON_RESUME is True
    assert _cli_resume(monkeypatch, _record(launch_effort="xhigh")).get("effort") == "xhigh"


def test_cli_resume_of_an_old_record_passes_no_effort(monkeypatch):
    assert not _cli_resume(monkeypatch, _record()).get("effort")


@pytest.mark.parametrize("saved", ["-x", "ultra", 5, ["low"]])
def test_cli_resume_ignores_a_damaged_saved_effort(monkeypatch, saved):
    assert not _cli_resume(monkeypatch, _record(launch_effort=saved)).get("effort")


def test_cli_resume_passes_no_effort_when_resume_effort_is_off(monkeypatch):
    monkeypatch.setattr(claude_launch, "EFFORT_ON_RESUME", False)
    assert not _cli_resume(monkeypatch, _record(launch_effort="xhigh")).get("effort")

