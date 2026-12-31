"""A damaged sessions file is kept when aipager starts without it: the first
save after that would otherwise write a nearly empty list over the sessions,
the held messages and all the rest that could still be read out of it by hand
(roadmap 8.163)."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import pytest

from aipager import state, updater
from aipager.state import SessionRegistry

GOOD = b'{"version": 1, "sessions": {"claude-app": {"label": "app"}}, "a": "x"}'
DAMAGED = {"bytes that are no text": GOOD.replace(b'"x"', b'"\xff"'), "cut short": GOOD[:-9],
           "empty": b"", "not an object": b"[1, 2]"}


@pytest.fixture
def state_file():
    path = Path(state.SESSION_STATE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _load() -> SessionRegistry:
    registry = SessionRegistry()
    registry.load()
    return registry


@pytest.mark.parametrize("damage", DAMAGED)
def test_the_next_save_does_not_wipe_it_out(state_file, damage, caplog):
    caplog.set_level(logging.WARNING)
    state_file.write_bytes(DAMAGED[damage])
    os.chmod(state_file, 0o600)
    registry = _load()
    assert registry.button_tables_lost and not registry._sessions
    registry.save()
    assert json.loads(state_file.read_text())["sessions"] == {}
    (kept,) = state.damaged_copies(state_file)
    assert kept.read_bytes() == DAMAGED[damage]
    assert str(kept) in caplog.text
    assert os.stat(kept).st_mode & 0o777 == 0o600


def test_the_last_three_are_kept(state_file):
    """Also when a copy of this very second is there already."""
    beside = [state_file.with_name(state_file.name + end)
              for end in (".damaged", ".damaged-old", ".tmp")]
    for path in beside:
        path.write_text("not one of them")
    now = int(time.time())
    for n, at in enumerate((5, now, now + 1, now + 2)):
        state_file.with_name(f"{state_file.name}.damaged-{at}").write_text(f"old {n}")
    state_file.write_text("damaged")
    _load()
    assert [p.read_text() for p in state.damaged_copies(state_file)] == [
        "old 2", "old 3", "damaged"]
    assert all(p.exists() for p in beside)


def test_one_that_cannot_be_moved_is_said_and_stops_nothing(state_file, monkeypatch, caplog):
    def no(*_a, **_k):
        raise PermissionError(13, "no")
    state_file.write_bytes(b"{")
    monkeypatch.setattr(state, "_move_aside", no)
    assert _load().button_tables_lost
    assert "could not be set aside" in caplog.text and state_file.read_bytes() == b"{"


@pytest.mark.parametrize("what", ["good", "missing", "a folder"])
def test_nothing_else_is_moved(state_file, what):
    """What cannot be read for another reason stays where it is, as before."""
    if what == "good":
        state_file.write_bytes(GOOD)
    elif what == "a folder":
        state_file.mkdir()
    _load()
    assert state.damaged_copies(state_file) == [] and state_file.exists() == (what != "missing")


def test_uninstall_takes_them_along(state_file, monkeypatch):
    state_file.write_bytes(b"{")
    _load()
    assert state.damaged_copies(state_file)
    monkeypatch.setattr(updater, "_USER_PATHS_TO_REMOVE", [state_file])
    monkeypatch.setattr(updater, "_MACOS_PATHS_TO_REMOVE", [])
    monkeypatch.setattr(updater, "_detect_installer", lambda: None)
    monkeypatch.setattr(updater, "_stop_daemon", lambda: None)
    monkeypatch.setattr(updater, "_remove_tmp_sockets", lambda: None)
    monkeypatch.setattr("aipager.miniapp.tunnel_manager.kill_recorded_tunnel", lambda: None)
    updater.cmd_uninstall(type("Args", (), {"force": True})())
    assert state.damaged_copies(state_file) == []
