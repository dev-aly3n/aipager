"""Files with the bot token or other private content are the user's own from
their first byte, and are there whole or not at all.

The config writers put the content in ``<file>.tmp`` with the login's umask
(readable by every user of the machine) and narrowed it afterwards; on a
full disk that file stayed behind. Others wrote once and took what the
system had taken for the whole. A full disk is played with the process's
file size limit: the system then writes a part, as a full disk does.
"""

from __future__ import annotations

import contextlib
import json
import os
import resource
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from aipager import own_files, peer_auth, preferences, scope, self_update, session_store
from aipager.bot import flood_state
from aipager.dtach import bg_jobs, model_switch_marker, typing_gate
from aipager.wizard import draft

LONG = "x" * 400
S = "claude-frontend"


@contextlib.contextmanager
def full_disk(limit: int = 100):
    """Every file ends after *limit* bytes; a write over it is cut short.
    (``prlimit``: the suite keeps ``setrlimit`` from working, for the
    hook's own memory limit.)"""
    if not hasattr(resource, "prlimit"):
        pytest.skip("no prlimit here")
    old = resource.getrlimit(resource.RLIMIT_FSIZE)
    before = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.prlimit(0, resource.RLIMIT_FSIZE, (limit, old[1]))
    try:
        yield
    finally:
        resource.prlimit(0, resource.RLIMIT_FSIZE, old)
        signal.signal(signal.SIGXFSZ, before)


def _team(path):
    from aipager.team import Role, Team, User, dump_team
    user = User(id=1, label="alice" + LONG, role=Role.ADMIN)
    return lambda: dump_team(Team(group_id=-100, users={1: user}), path)


def _sessions(path, m):
    from aipager.state import SessionRegistry
    m.setattr("aipager.state.SESSION_STATE_FILE", path)
    registry = SessionRegistry()
    registry.get_or_create(S).last_prompt = LONG
    return registry.save


def _flood(path, m):
    m.setattr(flood_state, "_document", lambda: {"t": LONG})
    return lambda: flood_state.save_if_dirty(path=path, force=True)


#: These say it in the log (or by their answer) and go on.
QUIET = {"the chats' settings", "the sessions", "the flood state"}

#: name -> (file name, the write): what raises when it cannot be written.
PRIVATE = {
    "aipager.yaml": lambda d, m: (d / "aipager.yaml", lambda: scope._atomic_write_yaml(
        {"telegram": {"bot_token": LONG}}, d / "aipager.yaml")),
    "aipager.yaml, as text": lambda d, m: (d / "aipager.yaml", lambda: scope._atomic_write_text(
        LONG, d / "aipager.yaml")),
    "team.yaml": lambda d, m: (d / "team.yaml", _team(d / "team.yaml")),
    "the wizard's draft": lambda d, m: (m.setattr(draft, "DRAFT_PATH", d / "draft.json"),
                                        (d / "draft.json", lambda: draft.save_draft({"t": LONG})))[1],
    "a session's description": lambda d, m: (d / "SESSION.md", lambda: session_store.write_private(
        d / "SESSION.md", LONG)),
    "the chats' settings": lambda d, m: (
        m.setattr(preferences, "_PREFERENCES_PATH", d / "preferences.json"),
        (d / "preferences.json", lambda: preferences._save_raw({"1": {"t": LONG}})))[1],
    "the sessions": lambda d, m: (d / "sessions.json", _sessions(d / "sessions.json", m)),
    "the flood state": lambda d, m: (d / "flood.json", _flood(d / "flood.json", m)),
    "the update marker": lambda d, m: (
        m.setattr(self_update, "UPDATE_MARKER_PATH", str(d / "marker.json")),
        (d / "marker.json", lambda: self_update.write_marker({"t": LONG})))[1],
}


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "conf"
    d.mkdir()
    old = os.umask(0)            # the widest login there is
    yield d
    os.umask(old)


@pytest.mark.parametrize("what", PRIVATE)
def test_a_private_file_is_ours_alone(folder, monkeypatch, what):
    path, write = PRIVATE[what](folder, monkeypatch)
    write()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert os.listdir(folder) == [path.name]


@pytest.mark.parametrize("what", PRIVATE)
def test_a_full_disk_leaves_the_old_file_and_no_other(folder, monkeypatch, what):
    path, write = PRIVATE[what](folder, monkeypatch)
    path.write_text("old")
    with contextlib.nullcontext() if what in QUIET else pytest.raises(OSError), full_disk():
        write()
    assert path.read_text() == "old" and os.listdir(folder) == [path.name]


@pytest.mark.parametrize("what", PRIVATE)
@pytest.mark.parametrize("left", ["wide", "link"])
def test_what_an_older_aipager_left_is_gone_after_the_next_write(folder, monkeypatch, tmp_path,
                                                                 what, left):
    path, write = PRIVATE[what](folder, monkeypatch)
    tmp, victim = path.with_name(path.name + ".tmp"), tmp_path / "victim"
    victim.write_text("mine")
    tmp.symlink_to(victim) if left == "link" else tmp.write_text("the token, half")
    write()
    assert os.listdir(folder) == [path.name] and victim.read_text() == "mine"


@pytest.mark.parametrize("what", PRIVATE)
def test_an_older_file_open_to_others_is_closed_at_its_next_write(folder, monkeypatch, what):
    path, write = PRIVATE[what](folder, monkeypatch)
    path.write_text("{}")
    assert stat.S_IMODE(path.stat().st_mode) == 0o666
    write()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


_WRITER = """
import sys
from pathlib import Path
from aipager import private_file
name, n = sys.argv[2], int(sys.argv[3])
for i in range(n):
    private_file.write_private(Path(sys.argv[1]), (name * 200_000) + "END")
"""


def test_two_writers_and_a_reader_see_whole_files_only(tmp_path):
    """The daemon and ``aipager config`` can write at the same moment."""
    target = tmp_path / "conf" / "aipager.yaml"
    target.parent.mkdir()
    target.write_text("aEND")
    env = {**os.environ, "PYTHONPATH": str(Path(scope.__file__).parents[1])}
    writers = [subprocess.Popen([sys.executable, "-c", _WRITER, str(target), who, "150"], env=env,
                                stderr=subprocess.PIPE, text=True) for who in "ab"]
    seen = 0
    while any(w.poll() is None for w in writers):
        text = target.read_text()
        assert text.endswith("END") and len(set(text[:-3])) == 1
        seen += 1
    assert [(w.returncode, w.communicate()[1]) for w in writers] == [(0, ""), (0, "")]
    assert seen and os.listdir(target.parent) == [target.name]


@pytest.mark.parametrize("what", PRIVATE)
def test_a_killed_writes_copy_is_gone_after_the_next_write(folder, monkeypatch, what):
    """A kill or a power cut leaves the new copy behind, with the token."""
    path, write = PRIVATE[what](folder, monkeypatch)
    n, hexes = path.name, "0123456789abcdef"
    old = {f"{n}.{hexes}.tmp": "goes",
           f"{n}.{'a' * 16}.tmp": "fresh: another process may be writing it",
           f"{n}.bak.{hexes}.tmp": "another file's", f"x{n}.{hexes}.tmp": "another file's",
           f"{'z' * len(n)}.{hexes}.tmp": "another file's",
           f"{n}.{hexes}.tmp.bak": "a person's", f"{n}.{hexes}0.tmp": "a person's",
           f"{n}.0123.tmp": "a person's"}
    for name, text in old.items():
        (folder / name).write_text(text)
        if not text.startswith("fresh"):
            os.utime(folder / name, (1.0, 1.0))
    (folder / f"{n}.{'b' * 16}.tmp").mkdir()
    os.utime(folder / f"{n}.{'b' * 16}.tmp", (1.0, 1.0))
    write()
    assert set(os.listdir(folder)) == ({n, f"{n}.{'b' * 16}.tmp", *old} - {f"{n}.{hexes}.tmp"})


def test_another_users_copy_is_left_alone(tmp_path, monkeypatch):
    f = tmp_path / f"a.{'a' * 16}.tmp"
    f.write_text("x")
    os.utime(f, (1.0, 1.0))
    monkeypatch.setattr(own_files, "_uid", lambda: os.getuid() + 1)
    own_files.drop_leftovers(tmp_path / "a")
    assert f.exists()


def test_a_leftover_that_is_not_ours_stays(tmp_path, monkeypatch):
    from aipager import private_file
    d = tmp_path / "conf"
    (d / "a.tmp").mkdir(parents=True)
    private_file.write_private(d / "a", "x")
    assert sorted(os.listdir(d)) == ["a", "a.tmp"]


def test_a_config_that_is_a_link_is_read_and_written_as_before(folder, tmp_path):
    """A person's ``aipager.yaml`` may lie in a dotfiles folder."""
    real = tmp_path / "dotfiles.yaml"
    real.write_text("miniapp:\n  enabled: false\n")
    link = folder / "aipager.yaml"
    link.symlink_to(real)
    assert scope.load_miniapp(link)["enabled"] is False
    scope._atomic_write_yaml({"miniapp": {"enabled": True}}, link)
    assert scope.load_miniapp(link)["enabled"] is True


# ---- whole or not at all: what says so by its answer ---------------------------------------

ANSWERS = {
    "job link": lambda d, m: lambda: bg_jobs.write_own_json(d / "a.json", {"t": LONG}),
    "model switch": lambda d, m: lambda: model_switch_marker.write_marker(str(d), S, LONG),
    "typing": lambda d, m: lambda: typing_gate.begin(str(d), S),
}


@pytest.mark.parametrize("what", ANSWERS)
def test_a_cut_off_file_is_not_called_written(folder, monkeypatch, what):
    write = ANSWERS[what](folder, monkeypatch)
    with full_disk(20):
        assert write() is False
    assert not [p for p in folder.rglob("*") if p.is_file()]
    assert write() is True


def test_a_cut_off_receipt_is_not_called_written(monkeypatch, tmp_path):
    """The receipt that carries a message's rights to another session."""
    store = tmp_path / "peer"
    monkeypatch.setattr(peer_auth, "store_dir", lambda: store)

    def write():
        return peer_auth.write_receipt(
            sender_session=S, chain=[{"pid": 1, "start": 2}], message="hi",
            rules=dict(peer_auth.UNRESTRICTED_RULES), turn_origin="telegram",
            driver={"class": "owner", "labels": [LONG]}, via=None, sender_chat=None)
    with full_disk(20):
        assert write() is False
    assert os.listdir(store) == []
    assert write() is True
    name, = os.listdir(store)
    assert json.loads(own_files.read(store / name))["driver"]["labels"] == [LONG]


@pytest.mark.parametrize("module", ["scope", "team", "wizard/draft", "session_store", "self_update",
                                    "state", "preferences", "bot/flood_state"])
def test_these_writers_leave_it_to_the_private_one(module):
    text = (Path(scope.__file__).parent / f"{module}.py").read_text(encoding="utf-8")
    assert "tmp.write_text(" not in text and "os.O_TRUNC" not in text
