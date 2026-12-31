"""A file of aipager's with bytes that are no text (a torn block, another
program's hand) is a damaged one, exactly as one with broken JSON is in the
same place: the reader gives the same answer and leaves the same file behind.
Each of these raised ``UnicodeDecodeError`` instead, which its caller did not
expect: a damaged sessions file kept the daemon from starting (roadmap 8.163).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aipager import config, preferences, scope, self_update, status
from aipager import policy_snapshot as ps
from aipager.bot import flood_state
from aipager.state import SessionRegistry
from aipager.wizard import draft

S = "claude-damaged"
#: Valid but for one byte, so nothing else can be what is wrong with it.
NOT_TEXT = b'{"version": 1, "queued_at": 1e12, "muted": [], "a": "\xff"}'
BROKEN = b'{"version": 1, "a": '
BROKEN_YAML = b"a: [1"


def _registry():
    registry = SessionRegistry()
    registry.load()
    return registry.button_tables_lost, list(registry._sessions)


def _sessions_file():
    from aipager import state
    return state.SESSION_STATE_FILE


#: name -> (its file, the reader, what it says of a damaged file)
READERS = {
    "read_snapshot": (lambda: ps.snapshot_path(S), lambda: ps.read_snapshot(S), None),
    "preferences": (lambda: preferences._PREFERENCES_PATH, preferences._load_raw, {}),
    "flood_state": (lambda: flood_state._path(None), flood_state.read, {}),
    "status mutes": (lambda: config.FLOOD_MUTE_FILE, status.read_flood_mutes, []),
    "status chats": (lambda: config.FLOOD_STATE_FILE, status.read_flood_chats, []),
    "status backoffs": (lambda: config.FLOOD_BACKOFF_FILE, status.read_flood_backoffs, []),
    "status sessions": (lambda: status.SESSION_STATE_FILE, status._read_state, {}),
    "sessions": (_sessions_file, _registry, (True, [])),
    "update marker": (lambda: self_update.UPDATE_MARKER_PATH,
                      self_update.read_and_clear_marker, None),
    "update notices": (lambda: self_update.HOOK_NOTICES_PATH, self_update.read_hook_notices, []),
    "scope": (lambda: scope.CONFIG_PATH, lambda: scope._raw_yaml(scope.CONFIG_PATH), {}),
    "wizard draft": (lambda: draft.DRAFT_PATH, draft.load_draft, None),
}


def test_a_message_on_its_way_counts_as_damaged():
    """A note with such bytes is one nobody can tell the sender of: it is
    collected as damaged (the strictest rules), never simply skipped."""
    note = ps.notes_dir(S) / "5-ab.json"
    note.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    note.write_bytes(NOT_TEXT)
    damaged: list = []
    assert ps.list_outstanding_notes(S, damaged_out=damaged) == []
    assert len(damaged) == 1 and note.exists()


@pytest.mark.parametrize("name", READERS)
def test_it_is_a_damaged_file(name, tmp_path, monkeypatch, caplog):
    where, read, damaged = READERS[name]
    if name == "scope":
        monkeypatch.setattr(scope, "CONFIG_PATH", tmp_path / "aipager.yaml")
    if name == "wizard draft":
        monkeypatch.setattr(draft, "DRAFT_PATH", tmp_path / "draft.json")
    seen = []
    for data in (BROKEN_YAML if name == "scope" else BROKEN, NOT_TEXT):
        path = Path(where())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)
        caplog.clear()
        got = read()
        assert got == damaged
        # A name with the time in it (a sessions file kept aside) has none here.
        there = [p for p in path.parent.iterdir() if p.name.startswith(path.name)]
        beside = sorted(p.name.rstrip("0123456789") for p in there)
        kept = path.exists() and path.read_bytes() == data
        seen.append((beside, kept, [r.levelname for r in caplog.records]))
        for p in there:
            p.unlink()
    assert seen[0] == seen[1]
    with pytest.raises(UnicodeDecodeError):
        json.loads(NOT_TEXT)
