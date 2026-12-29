"""A session's folder is trusted in ~/.claude.json before it starts, and
Claude Code's own files are only ever rewritten when that is safe.

Claude Code asks "Do you trust this folder?" in a folder it has never
trusted; the first message sent from Telegram answers it with Enter on
"No, exit" and the session ends (real Claude Code 2.1.301). So
``inject.launch_session`` trusts the folder first
(``claude_bootstrap.prepare_session_start``, which also answers the API key
question and the first-run screens: tests/test_session_start_answers.py).
~/.claude.json is Claude Code's whole user config and every running Claude
rewrites it, so ``_update_json`` never writes a file it could not read
whole, and never replaces one that changed since it read it.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import stat
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from aipager import claude_bootstrap, safety
from aipager.dtach import inject as dtach_inject
from aipager import claude_paths


@pytest.fixture
def claude_json(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "home" / ".claude.json"
    path.parent.mkdir()
    monkeypatch.setattr(claude_paths, "DEFAULT_GLOBAL_DIR", Path(path).parent)
    return path


def _write(path: Path, data) -> bytes:
    raw = (json.dumps(data, indent=2) + "\n").encode()
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    return raw


def _projects(path: Path) -> dict:
    return json.loads(path.read_text())["projects"]


def _leftovers(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir() if p.name != path.name)


# ---- ensure_folder_trusted ----------------------------------------------------

def test_an_untrusted_folder_is_trusted_by_its_real_path(claude_json, tmp_path):
    real = tmp_path / "work"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    _write(claude_json, {"oauthAccount": {"x": 1}, "projects": {"/other": {"a": 1}}})

    assert claude_bootstrap.ensure_folder_trusted(str(link)) is True

    data = json.loads(claude_json.read_text())
    assert data["oauthAccount"] == {"x": 1}
    assert data["projects"]["/other"] == {"a": 1}
    entry = data["projects"][str(real)]
    assert entry["hasTrustDialogAccepted"] is True
    assert str(link) not in data["projects"]
    assert stat.S_IMODE(claude_json.stat().st_mode) == 0o600
    assert _leftovers(claude_json) == []


@pytest.mark.parametrize("trusted", ["self", "parent", "root"])
def test_no_write_when_the_folder_or_one_above_is_trusted(claude_json, tmp_path, trusted):
    folder = tmp_path / "a" / "b"
    folder.mkdir(parents=True)
    key = {"self": str(folder), "parent": str(tmp_path / "a"), "root": "/"}[trusted]
    raw = _write(claude_json, {"projects": {key: {"hasTrustDialogAccepted": True}}})
    before = claude_json.stat().st_mtime_ns

    assert claude_bootstrap.ensure_folder_trusted(str(folder)) is False

    assert claude_json.read_bytes() == raw
    assert claude_json.stat().st_mtime_ns == before


def test_an_entry_marked_untrusted_is_completed_not_replaced(claude_json, tmp_path):
    folder = tmp_path / "w"
    folder.mkdir()
    _write(claude_json, {"projects": {str(folder): {"allowedTools": ["Read"],
                                                    "hasTrustDialogAccepted": False}}})

    assert claude_bootstrap.ensure_folder_trusted(str(folder)) is True

    entry = _projects(claude_json)[str(folder)]
    assert entry["allowedTools"] == ["Read"]
    assert entry["hasTrustDialogAccepted"] is True


@pytest.mark.parametrize("content", [
    b"{\n  \"oauthAccount\": {\"x\": 1},\n  \"projects\": {",   # half written
    b"",                                                         # truncated
    b"[1, 2, 3]\n",                                              # not an object
    b"\xff\xfe not utf-8",
])
def test_a_file_that_is_not_a_whole_json_object_is_never_written(claude_json, tmp_path,
                                                                 content):
    claude_json.write_bytes(content)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is False

    assert claude_json.read_bytes() == content
    assert _leftovers(claude_json) == []


def test_an_unreadable_file_is_never_written(claude_json, tmp_path):
    raw = _write(claude_json, {"projects": {}})
    os.chmod(claude_json, 0)
    try:
        if os.access(claude_json, os.R_OK):
            pytest.skip("running as a user who can read a mode-000 file")
        assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is False
    finally:
        os.chmod(claude_json, 0o600)
    assert claude_json.read_bytes() == raw


def test_a_missing_file_is_created(claude_json, tmp_path):
    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    assert _projects(claude_json)[str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert stat.S_IMODE(claude_json.stat().st_mode) == 0o600


def test_a_projects_value_that_is_not_an_object_is_left_alone(claude_json, tmp_path):
    raw = _write(claude_json, {"projects": ["not", "a", "dict"]})

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is False

    assert claude_json.read_bytes() == raw


# ---- the race with a running Claude --------------------------------------------

def _claude_writes(path: Path, key: str) -> None:
    """What a running Claude does meanwhile: rewrites the file whole."""
    data = json.loads(path.read_text())
    data[key] = True
    tmp = path.with_name(".claude-own-write")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def test_a_change_before_the_replace_is_kept_and_the_trust_retried(
        claude_json, tmp_path, monkeypatch):
    _write(claude_json, {"projects": {}})
    calls = {"n": 0}

    def _before_replace(path):
        calls["n"] += 1
        if calls["n"] == 1:
            _claude_writes(path, "claudeWroteThis")

    monkeypatch.setattr(claude_bootstrap, "_before_replace", _before_replace)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    data = json.loads(claude_json.read_text())
    assert data["claudeWroteThis"] is True            # Claude's change kept
    assert data["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert calls["n"] == 2
    assert _leftovers(claude_json) == []


def test_a_read_torn_by_a_writer_is_read_again(claude_json, tmp_path, monkeypatch):
    """Claude rewrote the file while it was read: the bytes read are torn
    (not JSON). Read again, not given up on as a broken file."""
    _write(claude_json, {"projects": {}})
    calls = {"n": 0}
    real_read = claude_bootstrap._read_bytes

    def _read_bytes(path):
        calls["n"] += 1
        if calls["n"] == 1:
            torn = real_read(path)[:7]
            _claude_writes(path, "claudeWroteThis")
            return torn
        return real_read(path)

    monkeypatch.setattr(claude_bootstrap, "_read_bytes", _read_bytes)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    data = json.loads(claude_json.read_text())
    assert data["claudeWroteThis"] is True
    assert data["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert calls["n"] == 3   # the torn read, the read again, the check before the replace


def _torn_reads(monkeypatch, path, torn: list[bytes]) -> dict:
    """``_read_bytes`` gives *torn*, one per read, before the real bytes
    (the file itself unchanged: another Claude Code mid-save, read while
    its stamp held still), and the waits are recorded."""
    seen = {"reads": 0, "waits": []}
    real_read = claude_bootstrap._read_bytes

    def _read_bytes(p):
        seen["reads"] += 1
        if torn and Path(p) == Path(os.path.realpath(path)):
            return torn.pop(0)
        return real_read(p)

    monkeypatch.setattr(claude_bootstrap, "_read_bytes", _read_bytes)
    monkeypatch.setattr(claude_paths, "_sleep", seen["waits"].append)
    return seen


@pytest.mark.parametrize("bad", [b'{"projects": {', b"", b"\x00" * 40],
                         ids=["cut-short", "blank", "nul-bytes"])
def test_a_half_written_read_is_read_again_on_claudes_schedule(
        claude_json, tmp_path, monkeypatch, bad):
    """Another Claude Code mid-save: the bytes read do not parse while the
    file's stamp holds still. Read again after Claude Code's own waits,
    then trusted; the file's other content kept."""
    _write(claude_json, {"projects": {}, "oauthAccount": {"x": 1}})
    seen = _torn_reads(monkeypatch, claude_json, [bad, bad])

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    data = json.loads(claude_json.read_text())
    assert data["oauthAccount"] == {"x": 1}
    assert data["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert seen["waits"] == list(claude_bootstrap.TORN_READ_WAITS[:2])
    assert _leftovers(claude_json) == []


def test_a_file_that_stays_broken_is_left_untouched(claude_json, tmp_path, monkeypatch,
                                                    caplog):
    """Still not JSON after every wait: never written (a near-empty file
    would replace Claude Code's whole config)."""
    claude_json.write_text('{"oauthAccount": {"x": 1}, "projects": {')
    before = claude_json.read_bytes()
    seen = _torn_reads(monkeypatch, claude_json, [])

    with caplog.at_level(logging.WARNING, logger="aipager.claude_bootstrap"):
        assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is False

    assert claude_json.read_bytes() == before
    assert seen["waits"] == list(claude_bootstrap.TORN_READ_WAITS)
    assert "not readable JSON" in caplog.text
    assert _leftovers(claude_json) == []


def test_torn_reads_and_changes_have_their_own_tries(claude_json, tmp_path, monkeypatch):
    """A torn read does not use up the tries for a file that changed under
    the update, nor the other way round: two torn reads, then a change
    before the replace, still end trusted with Claude's change kept."""
    _write(claude_json, {"projects": {}})
    seen = _torn_reads(monkeypatch, claude_json, [b"{", b"{"])
    calls = {"n": 0}

    def _before_replace(path):
        calls["n"] += 1
        if calls["n"] <= claude_bootstrap.UPDATE_TRIES - 1:
            _claude_writes(path, f"claudeWrite{calls['n']}")

    monkeypatch.setattr(claude_bootstrap, "_before_replace", _before_replace)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    data = json.loads(claude_json.read_text())
    assert all(data[f"claudeWrite{n}"] for n in range(1, claude_bootstrap.UPDATE_TRIES))
    assert data["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert len(seen["waits"]) == 2


def test_already_trusted_reads_a_half_written_file_again(claude_json, tmp_path,
                                                         monkeypatch):
    """The read-only trust check: a torn read of a file that trusts the
    folder is read again, not taken for "not trusted"."""
    folder = os.path.realpath(tmp_path)
    _write(claude_json, {"projects": {folder: {"hasTrustDialogAccepted": True}}})
    seen = _torn_reads(monkeypatch, claude_json, [b'{"proj'])
    paths = claude_paths.locate({"HOME": str(Path.home())}, cwd=folder)

    assert claude_bootstrap._already_trusted(folder, paths) is True
    assert seen["waits"] == [claude_bootstrap.TORN_READ_WAITS[0]]


def test_settings_read_again_when_half_saved_and_blank_at_once(tmp_path, monkeypatch):
    """claude_paths.read_settings (the session environment, the default
    model, the wired hooks): bytes that do not parse are read again on
    Claude Code's schedule; a blank file is {} at once, with no wait."""
    path = tmp_path / "settings.json"
    path.write_text('{"model": "opus"}')
    waits: list = []
    monkeypatch.setattr(claude_paths, "_sleep", waits.append)
    reads = [b'{"mod', b'{"model": "op']
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes",
                        lambda self: reads.pop(0) if reads and self == path else real(self))

    assert claude_paths.read_settings(path) == {"model": "opus"}
    assert waits == list(claude_paths.TORN_READ_WAITS[:2])

    blank = tmp_path / "settings.local.json"
    blank.write_text("  \n")
    waits.clear()
    assert claude_paths.read_settings(blank) == {}
    assert waits == []


def test_a_settings_file_left_invalid_costs_the_waits_once(tmp_path, monkeypatch):
    """A settings file a person left invalid (a trailing comma), with
    nothing writing it: the waits once, then {} at once until it changes.
    The daemon reads settings on its loop at every session start."""
    path = tmp_path / "settings.json"
    path.write_text('{"model": "opus",}')
    waits: list = []
    monkeypatch.setattr(claude_paths, "_sleep", waits.append)

    assert claude_paths.read_settings(path) == {}
    assert waits == list(claude_paths.TORN_READ_WAITS)
    waits.clear()
    assert claude_paths.read_settings(path) == {}
    assert claude_paths.read_settings(path) == {}
    assert waits == []                                  # remembered while unchanged

    path.write_text('{"model": "sonnet"}')               # fixed: read again
    assert claude_paths.read_settings(path) == {"model": "sonnet"}
    assert os.fspath(path) not in claude_paths._BROKEN   # forgotten once valid


def test_a_settings_file_fixed_during_the_waits_is_not_remembered_broken(
        tmp_path, monkeypatch):
    """The file is replaced with a valid one between the last failed read
    and the check (an editor saving the fix): never remembered as broken,
    so the next read sees it."""
    path = tmp_path / "settings.json"
    path.write_text('{"model": "opus",}')
    monkeypatch.setattr(claude_paths, "_sleep", lambda s: None)
    real_stamp = claude_paths._stamp
    calls = {"n": 0}

    def _stamp(p):
        calls["n"] += 1
        if calls["n"] == 2:                               # the check after the waits
            tmp = tmp_path / "settings.json.new"
            tmp.write_text('{"model": "sonnet"}')
            os.replace(tmp, path)
        return real_stamp(p)

    monkeypatch.setattr(claude_paths, "_stamp", _stamp)
    assert claude_paths.read_settings(path) == {}
    assert os.fspath(path) not in claude_paths._BROKEN
    assert claude_paths.read_settings(path) == {"model": "sonnet"}


def test_a_blank_read_of_a_settings_file_with_bytes_is_read_again(tmp_path, monkeypatch):
    """Empty bytes from a file whose size says it holds some: a read caught
    mid-save, read again (only a file blank on disk is {} at once)."""
    path = tmp_path / "settings.json"
    path.write_text('{"model": "opus"}')
    waits: list = []
    monkeypatch.setattr(claude_paths, "_sleep", waits.append)
    reads = [b""]
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes",
                        lambda self: reads.pop(0) if reads and self == path else real(self))

    assert claude_paths.read_settings(path) == {"model": "opus"}
    assert waits == [claude_paths.TORN_READ_WAITS[0]]


def test_a_legacy_blank_read_of_a_full_file_is_read_again(tmp_path, monkeypatch):
    """The legacy .config.json reads as {} only when it really is empty: a
    blank read of a file whose stamp says it holds bytes is torn."""
    path = tmp_path / ".config.json"
    _write(path, {"oauthAccount": {"x": 1}, "projects": {}})
    seen = _torn_reads(monkeypatch, path, [b""])

    def change(data):
        data.setdefault("projects", {})["/srv"] = {"hasTrustDialogAccepted": True}
        return True

    assert claude_bootstrap._update_json(path, change, empty_ok=True) is True
    data = json.loads(path.read_text())
    assert data["oauthAccount"] == {"x": 1}          # never replaced by a near-empty file
    assert seen["waits"] == [claude_bootstrap.TORN_READ_WAITS[0]]


def test_a_file_that_keeps_changing_is_left_as_claude_wrote_it(
        claude_json, tmp_path, monkeypatch):
    _write(claude_json, {"projects": {}})
    calls = {"n": 0}

    def _before_replace(path):
        calls["n"] += 1
        _claude_writes(path, f"claudeWrite{calls['n']}")

    monkeypatch.setattr(claude_bootstrap, "_before_replace", _before_replace)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is False

    data = json.loads(claude_json.read_text())
    assert calls["n"] == claude_bootstrap.UPDATE_TRIES
    assert all(data[f"claudeWrite{n}"] for n in range(1, calls["n"] + 1))
    assert str(tmp_path) not in data["projects"]
    assert _leftovers(claude_json) == []


def test_a_file_created_meanwhile_is_not_replaced(claude_json, tmp_path, monkeypatch):
    """No file at the read, one by the replace (Claude's first start):
    read again, never clobbered with a file that only has projects."""
    calls = {"n": 0}

    def _before_replace(path):
        calls["n"] += 1
        if calls["n"] == 1:
            _write(path, {"oauthAccount": {"x": 1}})

    monkeypatch.setattr(claude_bootstrap, "_before_replace", _before_replace)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    data = json.loads(claude_json.read_text())
    assert data["oauthAccount"] == {"x": 1}
    assert data["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True


def test_a_same_size_rewrite_in_place_is_caught_by_its_bytes(
        claude_json, tmp_path, monkeypatch):
    """Claude rewrote the file in place, same size, within one tick of the
    file clock: inode, size and mtime are as they were. The bytes are not,
    so the trust is retried on top of Claude's change, never over it."""
    _write(claude_json, {"projects": {}, "tipsSeen": "aaaa"})
    calls = {"n": 0}

    def _before_replace(path):
        calls["n"] += 1
        if calls["n"] == 1:
            st = path.stat()
            raw = path.read_bytes()
            with open(path, "r+b") as f:
                f.write(raw.replace(b'"aaaa"', b'"bbbb"'))
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            after = path.stat()
            assert (after.st_ino, after.st_size, after.st_mtime_ns) == \
                (st.st_ino, st.st_size, st.st_mtime_ns)

    monkeypatch.setattr(claude_bootstrap, "_before_replace", _before_replace)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    data = json.loads(claude_json.read_text())
    assert data["tipsSeen"] == "bbbb"
    assert data["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert calls["n"] == 2


def test_a_failed_write_leaves_the_file_and_no_temp_file(claude_json, tmp_path, monkeypatch):
    raw = _write(claude_json, {"oauthAccount": {"x": 1}})

    def _replace(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(claude_bootstrap, "_replace", _replace)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is False

    assert claude_json.read_bytes() == raw
    assert _leftovers(claude_json) == []


def test_a_symlinked_file_is_written_where_it_points(claude_json, tmp_path):
    """A dotfile manager's link stays a link."""
    real = tmp_path / "dotfiles" / "claude.json"
    real.parent.mkdir()
    _write(real, {"oauthAccount": {"x": 1}})
    claude_json.symlink_to(real)

    assert claude_bootstrap.ensure_folder_trusted(str(tmp_path)) is True

    assert claude_json.is_symlink()
    assert json.loads(real.read_text())["projects"][str(tmp_path)]["hasTrustDialogAccepted"]


def test_the_file_keeps_its_mode_and_its_own_letters(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    folder = "/home/alice/\u067e\u0631\u0648\u0698\u0647"
    settings.write_text(json.dumps({"projects_note": folder}, ensure_ascii=False))
    os.chmod(settings, 0o600)
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", Path(settings).parent)

    assert claude_bootstrap._ensure_bypass_accepted(claude_paths.locate({})) is True

    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert folder in settings.read_text(encoding="utf-8")


# ---- the bootstrap uses the same guarded write ----------------------------------

def test_the_bootstrap_never_writes_a_broken_claude_json(claude_json, tmp_path, monkeypatch):
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", Path(tmp_path / "settings.json").parent)
    claude_json.write_bytes(b'{"oauthAccount": {')

    claude_bootstrap.bootstrap_claude_settings(str(tmp_path))

    assert claude_json.read_bytes() == b'{"oauthAccount": {'


def test_the_bootstrap_never_marks_the_work_folder_trusted(claude_json, tmp_path, monkeypatch):
    """A folder is marked when a session starts in it, never at daemon
    start: the work folder may never get a session."""
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", Path(tmp_path / "settings.json").parent)
    raw = _write(claude_json, {"oauthAccount": {"x": 1}})

    claude_bootstrap.bootstrap_claude_settings(str(tmp_path))

    assert claude_json.read_bytes() == raw


@pytest.mark.parametrize("where, warned", [
    ("root", True), ("above home", True), ("above home, trusted", False),
    ("above home, a folder below it trusted", True), ("home", False), ("project", False)])
def test_the_bootstrap_warns_when_sessions_would_start_above_home(
        claude_json, tmp_path, monkeypatch, caplog, where, warned):
    """A session started in / or a folder above home that Claude Code does
    not trust yet stops at its trust question (never marked), so the
    daemon says so at start."""
    home = tmp_path / "h"
    (home / "project").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", Path(tmp_path / "settings.json").parent)
    workdir = {"root": Path("/"), "above home": tmp_path, "above home, trusted": tmp_path,
               "above home, a folder below it trusted": tmp_path,
               "home": home, "project": home / "project"}[where]
    raw = None
    if where == "above home, trusted":
        raw = _write(claude_json, {"projects": {str(tmp_path): {"hasTrustDialogAccepted": True}}})
    if where == "above home, a folder below it trusted":
        raw = _write(claude_json, {"projects": {str(home): {"hasTrustDialogAccepted": True}}})

    with caplog.at_level(logging.WARNING, logger="aipager.claude_bootstrap"):
        claude_bootstrap.bootstrap_claude_settings(str(workdir))

    lines = [r.getMessage() for r in caplog.records
             if "Do you trust this folder?" in r.getMessage()]
    assert lines == ([f"claude bootstrap: the default session folder {workdir} is / or a "
                      "folder above the home folder and Claude Code does not trust it; a "
                      "session started there stops at its \"Do you trust this folder?\" "
                      "question - start aipager in a project folder (`aipager service "
                      "install` runs it in the home folder) or set AIPAGER_WORK_DIR"]
                     if warned else [])
    assert (claude_json.read_bytes() if raw else claude_json.exists()) == (raw or False)


def test_the_bootstrap_goes_on_when_the_folder_check_raises(claude_json, tmp_path, monkeypatch):
    def _boom(path):
        raise FileNotFoundError("the daemon's folder was removed")

    monkeypatch.setattr(safety, "holds_home_folder", _boom)
    monkeypatch.setattr(claude_paths, "DEFAULT_CONFIG_HOME", Path(tmp_path / "settings.json").parent)
    wired = []
    monkeypatch.setattr(claude_bootstrap, "_ensure_hooks_and_statusline",
                        lambda paths: wired.append(True) or False)

    claude_bootstrap.bootstrap_claude_settings("relative/folder")

    assert wired == [True]


# ---- safety.holds_home_folder: the folders never marked trusted -----------------

def test_holds_home_folder_is_root_and_the_folders_above_home(tmp_path, monkeypatch):
    home = tmp_path / "home" / "alice"
    (home / "proj").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "to-home").symlink_to(home)
    (tmp_path / "to-above").symlink_to(home.parent)

    assert safety.holds_home_folder("/")
    assert safety.holds_home_folder(str(home.parent))
    assert safety.holds_home_folder(str(tmp_path))
    assert safety.holds_home_folder(str(tmp_path / "to-above"))
    monkeypatch.chdir(home.parent)
    assert safety.holds_home_folder(".")

    assert not safety.holds_home_folder(str(home))
    assert not safety.holds_home_folder(str(home) + "/")
    assert not safety.holds_home_folder(str(tmp_path / "to-home"))
    assert not safety.holds_home_folder(str(home / "proj"))
    assert not safety.holds_home_folder(str(tmp_path / "elsewhere"))


@pytest.mark.parametrize("path", ["", None, 7, "/srv/a\x00b"])
def test_holds_home_folder_fails_closed_on_an_unusable_path(path):
    assert safety.holds_home_folder(path) is True


def test_holds_home_folder_matches_home_in_any_case_where_case_is_ignored(
        tmp_path, monkeypatch):
    """On a case-insensitive file system (macOS) home spelled in other
    letters is still home itself, not a folder above it."""
    home = tmp_path / "Users" / "alice"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(safety, "_case_insensitive_fs", lambda: True)

    assert not safety.holds_home_folder(str(tmp_path / "Users" / "ALICE"))
    assert safety.holds_home_folder(str(tmp_path / "USERS"))


def test_holds_home_folder_fails_closed_when_the_current_folder_is_gone(
        tmp_path, monkeypatch):
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    assert safety.holds_home_folder("relative/folder") is True


def test_root_holds_the_home_folder_even_when_it_is_home(monkeypatch):
    monkeypatch.setenv("HOME", "/")

    assert safety.holds_home_folder("/") is True


# ---- launch_session trusts the folder before the session starts -----------------

def _spawn_recorder(monkeypatch, seen: dict, claude_json: Path):
    async def _fake_exec(*args, **kwargs):
        seen["cwd"] = kwargs.get("cwd")
        seen["claude_json_at_spawn"] = (claude_json.read_bytes()
                                        if claude_json.exists() else None)
        proc = AsyncMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"", b""))
        return proc

    monkeypatch.setattr(dtach_inject, "_create_subprocess_exec", _fake_exec)
    calls = {"n": 0}

    def _is_socket(self):
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(dtach_inject.Path, "is_socket", _is_socket)


def test_launch_trusts_the_folder_before_the_session_starts(
        claude_json, tmp_path, monkeypatch, run_async):
    folder = tmp_path / "aipager-users" / "group-team"
    folder.mkdir(parents=True)
    _write(claude_json, {"oauthAccount": {"x": 1}})
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft1", mode="ask", cwd=str(folder)))

    assert ok, err
    assert seen["cwd"] == str(folder)
    at_spawn = json.loads(seen["claude_json_at_spawn"])
    assert at_spawn["projects"][str(folder)]["hasTrustDialogAccepted"] is True
    assert at_spawn["oauthAccount"] == {"x": 1}


def test_launch_goes_on_when_the_folder_cannot_be_trusted(
        claude_json, tmp_path, monkeypatch, run_async):
    claude_json.write_bytes(b"{ half")
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft2", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert claude_json.read_bytes() == b"{ half"


def test_launch_trusts_the_home_folder(claude_json, tmp_path, monkeypatch, run_async):
    """The home folder is the default session folder (a systemd user unit,
    the container). Claude Code keeps a yes given there for that session
    only, which a session started from Telegram cannot give."""
    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _write(claude_json, {"oauthAccount": {"x": 1}})
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft5", mode="ask", cwd=str(home)))

    assert ok, err
    at_spawn = json.loads(seen["claude_json_at_spawn"])
    assert at_spawn["projects"][str(home)]["hasTrustDialogAccepted"] is True
    assert list(at_spawn["projects"]) == [str(home)]


@pytest.mark.parametrize("where", ["above home", "root"])
def test_launch_never_trusts_a_folder_that_holds_the_home_folder(
        claude_json, tmp_path, monkeypatch, run_async, where):
    """Trusting / or a folder above home would trust every folder under it
    outside a git repository, other users' included: never done at
    launch, and the launch goes on."""
    home = tmp_path / "h"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    cwd = {"above home": tmp_path, "root": Path("/")}[where]
    # First run done already, so a trust entry is the only thing that
    # could change the file.
    raw = _write(claude_json, {"oauthAccount": {"x": 1}, "hasCompletedOnboarding": True})
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft4", mode="ask", cwd=str(cwd)))

    assert ok, err
    assert seen["cwd"] == str(cwd)
    assert claude_json.read_bytes() == raw


def test_launch_goes_on_when_trusting_raises(claude_json, tmp_path, monkeypatch, run_async):
    def _boom(folder, env, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(claude_bootstrap, "prepare_session_start", _boom)
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft3", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert seen["cwd"] == str(tmp_path)


# ---- a closing Claude Code writes its old copy over the answers ------------------

class _Closing:
    """Another Claude Code that writes *old* back right before the looks in
    *at* (1 is the first look after the answers were written)."""

    def __init__(self, monkeypatch, path: Path, old: bytes, at):
        self.looks = 0
        real = claude_bootstrap.global_config_stamp

        def look(env, cwd):
            self.looks += 1
            if self.looks in at:
                temp = path.with_name("other")
                temp.write_bytes(old)
                os.replace(temp, path)
            return real(env, cwd)
        monkeypatch.setattr(claude_bootstrap, "global_config_stamp", look)


@pytest.mark.parametrize("at", [{1}, {2}, {8}, {1, 2, 3}, {8, 16}],
                         ids=["at once", "later", "at the last look", "three times", "twice, late"])
def test_an_answer_written_over_is_there_again_when_the_session_starts(
        claude_json, tmp_path, monkeypatch, run_async, at):
    """Measured 2026-12-28: a session started in the second another one ended
    asked "Trust this folder?" and was gone with the first message."""
    old = _write(claude_json, {"oauthAccount": {"x": 1}, "numStartups": 7})
    other = _Closing(monkeypatch, claude_json, old, at)
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft6", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    at_spawn = json.loads(seen["claude_json_at_spawn"])
    assert at_spawn["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True
    assert at_spawn["numStartups"] == 7
    # As many quiet looks as ever after the last time.
    assert other.looks == max(at) + dtach_inject._ANSWERS_KEEP_STEPS


def test_what_another_claude_writes_beside_the_answers_stays(
        claude_json, tmp_path, monkeypatch, run_async):
    _write(claude_json, {"numStartups": 7})
    theirs = json.dumps({"numStartups": 8, "projects": {str(tmp_path): {
        "hasTrustDialogAccepted": True, "lastCost": 3}}}).encode()
    _Closing(monkeypatch, claude_json, theirs, {3})
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft7", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert seen["claude_json_at_spawn"] == theirs


def test_no_wait_when_there_was_nothing_to_answer(claude_json, tmp_path, monkeypatch, run_async):
    raw = _write(claude_json, {"hasCompletedOnboarding": True, "projects": {
        str(tmp_path): {"hasTrustDialogAccepted": True}}})
    other = _Closing(monkeypatch, claude_json, raw, set())
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft8", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert other.looks == 0 and seen["claude_json_at_spawn"] == raw


def test_a_file_that_is_always_written_over_does_not_hold_the_start(
        claude_json, tmp_path, monkeypatch, run_async, caplog):
    old = _write(claude_json, {"numStartups": 7})
    # A clock that only the looks move: a slow machine changes nothing.
    monkeypatch.setattr(dtach_inject, "_ANSWERS_MAX_SECONDS", 5.0)
    ticks = itertools.count()
    monkeypatch.setattr(dtach_inject, "_answers_clock", lambda: float(next(ticks)))
    other = _Closing(monkeypatch, claude_json, old, range(1, 300))      # then it would be left alone
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    with caplog.at_level(logging.WARNING):
        ok, err = run_async(dtach_inject.launch_session("ft9", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert other.looks == 4
    assert "keep being overwritten" in caplog.text


@pytest.mark.parametrize("at", [1, 4])
def test_a_file_gone_during_the_looks_is_written_again(claude_json, tmp_path, monkeypatch,
                                                       run_async, at):
    _write(claude_json, {})
    looks = []
    real = claude_bootstrap.global_config_stamp

    def look(env, cwd):
        looks.append(1)
        if len(looks) == at:
            claude_json.unlink()
        return real(env, cwd)
    monkeypatch.setattr(claude_bootstrap, "global_config_stamp", look)
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft12", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    at_spawn = json.loads(seen["claude_json_at_spawn"])
    assert at_spawn["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True


@pytest.mark.parametrize("stat_fails", [False, True])
def test_a_quiet_file_is_read_once_more_not_at_every_look(claude_json, tmp_path, monkeypatch,
                                                          run_async, stat_fails):
    """It holds Claude Code's whole config and can be megabytes."""
    _write(claude_json, {})
    reads = []
    real = claude_bootstrap.prepare_session_start
    monkeypatch.setattr(claude_bootstrap, "prepare_session_start",
                        lambda *a, **kw: reads.append(1) or real(*a, **kw))
    if stat_fails:
        real_stamp = claude_bootstrap._stamp

        def stamp(path):
            if not writing:
                raise PermissionError("no")
            return real_stamp(path)
        writing: list = []
        real_update = claude_bootstrap._update_json

        def update(*a, **kw):
            writing.append(1)
            try:
                return real_update(*a, **kw)
            finally:
                writing.pop()
        monkeypatch.setattr(claude_bootstrap, "_stamp", stamp)
        monkeypatch.setattr(claude_bootstrap, "_update_json", update)
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft13", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert len(reads) == 2      # the answers themselves, and the first look


def test_with_the_real_pause_a_write_100_ms_later_is_noticed(
        claude_json, tmp_path, monkeypatch, run_async, real_answers_step):
    """Without the pause all the looks would be over in a millisecond."""
    import threading
    monkeypatch.setattr(dtach_inject, "_ANSWERS_STEP", real_answers_step)
    old = _write(claude_json, {"numStartups": 7})
    timers = []
    written_over = threading.Event()

    def write_over():
        temp = claude_json.with_name("other")
        temp.write_bytes(old)
        os.replace(temp, claude_json)
        written_over.set()
    real = claude_bootstrap.prepare_session_start

    def prepare(*a, **kw):
        done = real(*a, **kw)
        if not timers:
            timers.append(threading.Timer(0.1, write_over))
            timers[0].start()
        return done
    monkeypatch.setattr(claude_bootstrap, "prepare_session_start", prepare)
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)
    spawn = dtach_inject._create_subprocess_exec

    async def spawned(*a, **kw):
        seen["after the write"] = written_over.is_set()
        return await spawn(*a, **kw)
    monkeypatch.setattr(dtach_inject, "_create_subprocess_exec", spawned)

    ok, err = run_async(dtach_inject.launch_session("ft14", mode="ask", cwd=str(tmp_path)))
    timers[0].join()

    assert ok, err
    assert seen["after the write"] is True
    at_spawn = json.loads(seen["claude_json_at_spawn"])
    assert at_spawn["projects"][str(tmp_path)]["hasTrustDialogAccepted"] is True


def test_the_answers_are_watched_long_enough(real_answers_step):
    """A closing Claude Code wrote 19 ms after them (2026-12-28)."""
    assert real_answers_step * dtach_inject._ANSWERS_KEEP_STEPS >= 0.3
    assert dtach_inject._ANSWERS_MAX_SECONDS >= 5 * real_answers_step


def test_a_folder_not_trusted_on_purpose_is_not_trusted_by_the_second_look(
        claude_json, tmp_path, monkeypatch, run_async):
    raw = _write(claude_json, {"hasCompletedOnboarding": True})
    _Closing(monkeypatch, claude_json, raw, {2})
    run_async(dtach_inject._keep_start_answers("ft10", None, {}, str(tmp_path)))
    assert claude_json.read_bytes() == raw


def test_a_failing_look_does_not_stop_the_start(claude_json, tmp_path, monkeypatch, run_async):
    _write(claude_json, {})

    def _boom(env, cwd):
        raise RuntimeError("boom")
    monkeypatch.setattr(claude_bootstrap, "global_config_stamp", _boom)
    seen: dict = {}
    _spawn_recorder(monkeypatch, seen, claude_json)

    ok, err = run_async(dtach_inject.launch_session("ft11", mode="ask", cwd=str(tmp_path)))

    assert ok, err
    assert json.loads(seen["claude_json_at_spawn"])["projects"][str(tmp_path)]
