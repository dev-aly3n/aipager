"""Another OS user of the machine was first in the shared temp folder.

aipager's control files lie in ``/tmp`` under names such a user can know: a
folder made first under ``claude-notes-<session>`` could hold a message with
rights of its own, a rules file could be the owner's, a link could be
written through. Nothing of theirs is read, nothing is written into it, and
the chat and the log say what is in the way. The other user is played with
``own_files``' seams: no second account is needed.
"""

from __future__ import annotations

import json
import os
import socket
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import idle_notice, own_files, statusline_file
from aipager import policy_snapshot as ps
from aipager import status as status_cli
from aipager.bot import flood
from aipager.cli import daemon as daemon_cli
from aipager.dtach import bg_jobs, inject, model_switch_marker, notify_hook

S = "claude-frontend"
#: The daemon's own (the suite replaces it in every test).
ADOPT = daemon_cli._adopt_leftovers
OWNER_RULES = {"bypass_safety": True, "origin": "telegram", "deny_tools": [], "allow_tools": [],
               "deny_paths_no_access": [], "deny_paths_no_write": [], "deny_bash_patterns": []}


@pytest.fixture
def theirs(monkeypatch):
    """``theirs(path)``: *path* belongs to another user from now on."""
    paths: set[str] = set()
    real_lstat, real_fstat = os.lstat, os.fstat

    def other(st):
        return SimpleNamespace(st_mode=st.st_mode, st_uid=st.st_uid + 1, st_mtime=st.st_mtime,
                               st_size=st.st_size, st_nlink=st.st_nlink)

    def lstat(path):
        st = real_lstat(path)
        return other(st) if os.fspath(path) in paths else st

    def fstat(fd):
        st = real_fstat(fd)
        same = [p for p in paths if os.path.lexists(p)
                and (real_lstat(p).st_dev, real_lstat(p).st_ino) == (st.st_dev, st.st_ino)]
        return other(st) if same else st
    monkeypatch.setattr(own_files, "_lstat", lstat)
    monkeypatch.setattr(own_files, "_fstat", fstat)
    monkeypatch.setattr(own_files, "_WARNED", set())

    def add(path):
        paths.add(os.fspath(path))
        return path
    return add


@pytest.fixture(autouse=True)
def _folder():
    ps.snapshot_path(S).parent.mkdir(parents=True, exist_ok=True)


# ---- the module ---------------------------------------------------------------------

def test_our_own_file_is_read(tmp_path):
    f = tmp_path / "d" / "a"
    f.parent.mkdir()
    own_files.write(f, "hi")
    assert own_files.read(f) == b"hi" and own_files.read(f, 1) == b"hi"
    own_files.write(f, "hello")
    assert own_files.read(f, 1) == b"he"           # one more than the limit: too big
    assert stat.S_IMODE(os.lstat(f).st_mode) == 0o600
    assert os.listdir(f.parent) == ["a"]


def test_nothing_there_is_said_as_such(tmp_path):
    with pytest.raises(FileNotFoundError):
        own_files.read(tmp_path / "a")
    assert own_files.foreign(tmp_path / "a") is False
    assert own_files.folder(tmp_path / "a") == "missing"


@pytest.mark.parametrize("what", ["theirs", "link", "dangling", "pipe", "folder", "open", "second"])
def test_what_is_not_our_own_file_is_not_read(tmp_path, theirs, no_waiting, what):
    f = tmp_path / "a"
    if what == "second":                           # another file of ours, given this name
        own_files.write(tmp_path / "b", '{"code": 0}')
        assert bg_jobs.read_own_json(tmp_path / "b") == {"code": 0}
        os.link(tmp_path / "b", f)
        with pytest.raises(own_files.NotOurs):
            own_files.read(f)
        assert bg_jobs.read_own_json(f) is None
        return
    if what == "link":
        (tmp_path / "b").write_text("x")
        f.symlink_to(tmp_path / "b")
    elif what == "dangling":
        f.symlink_to(tmp_path / "none")
    elif what == "pipe":
        os.mkfifo(f)                               # opened without waiting for a writer
    elif what == "folder":
        f.mkdir()
    else:
        f.write_text("x")
        os.chmod(f, 0o666 if what == "open" else 0o600)
        if what == "theirs":
            theirs(f)
    with pytest.raises(own_files.NotOurs):
        own_files.read(f)


def test_a_file_replaced_while_it_is_read_is_still_ours(tmp_path, monkeypatch):
    """Its writer put a new one in place: the open one has no name left."""
    f, real = tmp_path / "a", os.fstat
    own_files.write(f, "old")

    def fstat(fd):
        own_files.write(f, "new")
        return real(fd)
    monkeypatch.setattr(own_files, "_fstat", fstat)
    assert own_files.read(f) == b"old"


def test_one_sessions_rights_are_never_anothers(theirs):
    """macOS, and a Linux without protected_hardlinks, let another user
    give our file a second name."""
    ps.write_own_rights("claude-a", {"terminal": True})
    ps.write_merged_snapshot("claude-a", dict(OWNER_RULES))
    for path in (ps.own_rights_path, ps.snapshot_path):
        os.link(path("claude-a"), path(S))
    assert ps.read_own_rights(S) is None and ps.read_snapshot(S) is None
    assert ps.foreign_file(S) == ps.snapshot_path(S)
    assert ps.snapshot_path(S).exists() and ps.own_rights_path(S).exists()
    os.unlink(ps.snapshot_path(S))
    os.unlink(ps.own_rights_path(S))
    assert ps.read_own_rights("claude-a") == {"terminal": True}
    assert ps.read_snapshot("claude-a")["bypass_safety"] is True


@pytest.fixture
def no_waiting():
    """A pipe opened without its other end is waited for: for ever."""
    import signal

    def late(*a):
        raise AssertionError("it waits on the pipe")
    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(60)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


@pytest.mark.parametrize("name", ["verify", "notice", "lock"])
def test_a_pipe_somebody_left_holds_nothing_up(name, no_waiting):
    path = ps.snapshot_path(S).with_suffix(f".{name}")
    os.mkfifo(path)
    if name == "verify":
        ps.mark_verify_origin(S)
        assert ps.verify_origin_flagged(S) is True
    elif name == "notice":
        idle_notice._hold_unread(S)
    else:
        with ps.snapshot_lock(S, timeout=0) as held:
            assert held is False


def test_an_empty_mark_is_ours_or_refused(tmp_path, theirs):
    own_files.touch(tmp_path / "a")
    assert stat.S_IMODE(os.lstat(tmp_path / "a").st_mode) == 0o600
    (tmp_path / "a").write_text("x")
    own_files.touch(tmp_path / "a")
    assert (tmp_path / "a").read_text() == ""
    theirs(tmp_path / "a").write_text("x")
    with pytest.raises(own_files.NotOurs):
        own_files.touch(tmp_path / "a")
    assert (tmp_path / "a").read_text() == "x"


# ---- one list of names --------------------------------------------------------------

def test_every_name_beside_the_rules_is_on_the_list():
    """A new file of a session's rules that is not in ``RULES_SUFFIXES``
    would not be looked at before a message goes out."""
    import re
    from pathlib import Path
    root, found = Path(ps.__file__).parent, set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        found |= set(re.findall(r"""snapshot_path\([^()]*\)\.with_suffix\(["'](\.[a-z]+)["']\)""", text))
    assert {".own", ".lock", ".verify", ".notice", ".turns", ".pins", ".triggers"} <= found
    assert found <= set(own_files.RULES_SUFFIXES)


def test_every_name_in_the_shared_folder_is_on_the_list(monkeypatch):
    import re
    from pathlib import Path

    from aipager import instance, safety
    root, found = Path(ps.__file__).parent, set()
    for path in root.rglob("*.py"):
        found |= set(re.findall(r"""["'/](claude-[a-z]+-)(?=[{*"'.])""", path.read_text(encoding="utf-8")))
    assert {"claude-policy-", "claude-notes-", "claude-dtach-"} <= found
    assert {f"{n}*" for n in found} == set(own_files.FAMILY)
    monkeypatch.setenv("AIPAGER_INSTANCE_DIR", "/i")
    assert {g.removeprefix("/i/") for g in instance.protected_globs()} == set(own_files.FAMILY)
    assert {f"/tmp/{g}" for g in own_files.FAMILY} <= set(safety.DENY_PATHS_NO_ACCESS)


# ---- what an older aipager left ------------------------------------------------------

def test_the_daemons_start_makes_our_leftovers_private(tmp_path, theirs):
    """1.10.10 wrote with the login's umask: 0664 with 002."""
    from aipager.cli import daemon
    d = tmp_path / "t"
    notes = d / f"claude-notes-{S}"
    notes.mkdir(parents=True)
    os.chmod(notes, 0o775)
    files = [d / f"claude-status-{S}.json", notes / "turn-ended", notes / "1-a.ran",
             d / "aipager-flood-mute.json", d / "aipager-modelswitch-x.json"]
    others = [d / "claude-code.json", d / "mine.txt", theirs(d / "claude-status-claude-b.json")]
    for f in files + others:
        f.write_text("1.0")
        os.chmod(f, 0o664)
    os.link(files[0], d / "claude-status-claude-c.json")       # a second name: left alone
    os.link(others[1], d / "claude-reply-claude-c.txt")
    (d / f"claude-reply-{S}.txt").symlink_to(others[0])
    fresh, stale = d / f"claude-policy-{S}.json.{'a' * 16}.tmp", d / f"claude-policy-{S}.json.{'b' * 16}.tmp"
    for f in (fresh, stale):
        f.write_text("{}")
    os.utime(stale, (1.0, 1.0))
    os.unlink(d / "claude-status-claude-c.json")
    ADOPT(d, d)
    assert [oct(os.stat(f).st_mode & 0o777) for f in files] == ["0o600"] * 5
    assert [oct(os.stat(f).st_mode & 0o777) for f in others] == ["0o664"] * 3
    assert stat.S_IMODE(os.stat(notes).st_mode) == 0o700
    assert fresh.exists() and not stale.exists()
    assert own_files.read(notes / "turn-ended") == b"1.0"
    assert daemon._adopt_leftovers is not ADOPT          # the suite never runs it on the real folder


def test_the_half_written_list_of_sessions_goes(tmp_path, monkeypatch):
    d = tmp_path / "claude"
    d.mkdir()
    monkeypatch.setattr("aipager.config.SESSION_STATE_FILE", d / "aipager-sessions.json")
    for n in ("aipager-sessions.json", "aipager-sessions.tmp", "other.tmp"):
        (d / n).write_text("x")
    ADOPT(tmp_path / "t", tmp_path / "t")
    assert sorted(os.listdir(d)) == ["aipager-sessions.json", "other.tmp"]


def test_uninstall_removes_ours_and_nobody_elses(tmp_path, monkeypatch, theirs):
    from aipager import updater
    tmp_path = tmp_path / "t"
    tmp_path.mkdir()
    monkeypatch.setenv("AIPAGER_INSTANCE_DIR", str(tmp_path))
    monkeypatch.setattr("aipager.config.SOCKET_PATH", str(tmp_path / "aipager.sock"))
    (tmp_path / "claude-notes-a").mkdir()
    (tmp_path / "claude-notes-a" / "1.json").write_text("x")
    for n in ("claude-policy-a.json", "claude-status-a.json", "claude-dtach-a.sock", "claude-other"):
        (tmp_path / n).write_text("x")
    theirs(tmp_path / "claude-dtach-b.sock").write_text("x")
    theirs(tmp_path / "claude-policy-b.json").write_text("x")
    updater._remove_tmp_sockets()
    assert sorted(os.listdir(tmp_path)) == ["claude-dtach-b.sock", "claude-other",
                                            "claude-policy-b.json"]


def test_writing_never_follows_a_link(tmp_path):
    victim, f = tmp_path / "victim", tmp_path / "a"
    victim.write_text("mine")
    f.symlink_to(victim)
    own_files.write(f, "new")
    assert victim.read_text() == "mine" and not f.is_symlink() and f.read_text() == "new"


def test_a_write_that_fails_leaves_nothing_behind(tmp_path):
    (tmp_path / "d" / "a" / "b").mkdir(parents=True)     # a folder in its place
    with pytest.raises(OSError):
        own_files.write(tmp_path / "d" / "a", "x")
    assert os.listdir(tmp_path / "d") == ["a"]


def test_our_folder_is_made_private_and_an_old_one_narrowed(tmp_path):
    d = tmp_path / "x" / "d"
    assert own_files.folder(d, create=True) == "ours"
    assert stat.S_IMODE(os.lstat(d).st_mode) == 0o700
    os.chmod(d, 0o775)
    assert own_files.folder(d) == "ours"
    assert stat.S_IMODE(os.lstat(d).st_mode) == 0o700


@pytest.mark.parametrize("what", ["theirs", "link", "file"])
@pytest.mark.parametrize("create", [True, False])
def test_what_is_not_our_folder_is_left_alone(tmp_path, theirs, what, create):
    d = tmp_path / "d"
    if what == "link":
        (tmp_path / "e").mkdir(mode=0o755)
        d.symlink_to(tmp_path / "e")
    elif what == "file":
        d.write_text("x")
    else:
        d.mkdir(mode=0o755)
        theirs(d)
    before = os.stat(d).st_mode
    assert own_files.folder(d, create=create) == "foreign"
    assert os.stat(d).st_mode == before
    assert own_files.foreign(d) is (what != "file")


def test_the_log_names_a_place_once(tmp_path, theirs, caplog):
    for _ in range(3):
        own_files.warn_foreign(tmp_path / "a")
    own_files.warn_foreign(tmp_path / "b")
    assert [r.getMessage().split(" ")[0] for r in caplog.records] == [
        str(tmp_path / "a"), str(tmp_path / "b")]


# ---- the notes folder -----------------------------------------------------------------

def _planted_note(name=S, rules=OWNER_RULES, body="[via Telegram \u00b7 @bob]\nhi", **more):
    d = ps.notes_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o755)
    p = d / "1-ab.json"
    p.write_text(json.dumps({**rules, "msg_id": 1, "chat_id": 1, "sender_key": [1, 1],
                             "author_user_id": 1, "body": body, "raw_text": "hi",
                             "queued_at": 9e9, "scope_mode": True, **more}))
    return d


@pytest.mark.parametrize("inside", [True, False])
def test_a_folder_that_is_not_ours_never_says_the_turn_is_over(theirs, inside):
    ps.notes_dir(S).mkdir(parents=True)
    if inside:
        (ps.notes_dir(S) / ps.TURN_OPEN_FILE).write_text("1.0")
    theirs(ps.notes_dir(S))
    assert ps.turn_is_open(S) is True


def test_a_sessions_end_removes_nothing_through_a_link(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / ps.TURN_ENDED_FILE).write_text("1.0")
    ps.notes_dir(S).parent.mkdir(exist_ok=True)
    ps.notes_dir(S).symlink_to(other)
    ps.clear_session_files(S)
    assert (other / ps.TURN_ENDED_FILE).exists()


def test_another_users_notes_folder_is_not_used(theirs, caplog):
    d = theirs(_planted_note())
    (d / ps.TURN_ENDED_FILE).write_text("1.0")
    (d / ps.TURN_OPEN_FILE).write_text("1.0")
    before = {p.name: p.read_text() for p in d.iterdir()}
    assert ps.list_outstanding_notes(S) == []
    assert ps.write_note(S, None, None, None, msg_id=2, chat_id=1, sender_key=(1, 7), body="x",
                         raw_text="x") is None
    assert ps.turn_is_open(S) is True and ps.turn_ended_lately(S) is True     # the stricter answers
    ps.mark_turn_open(S)
    ps.clear_turn_open(S)
    assert ps.clear_notes_dir(S) == 0
    assert {p.name: p.read_text() for p in d.iterdir()} == before
    assert caplog.text.count(str(d)) == 1


def test_a_swapped_note_in_our_folder_is_not_taken(theirs):
    """Made while the folder was still open to others (an older aipager)."""
    d = _planted_note()
    theirs(d / "1-ab.json")
    assert ps.list_outstanding_notes(S) == []


@pytest.mark.parametrize("planted", ["notes", "rules"])
def test_a_member_never_gets_rights_somebody_planted(theirs, planted, tmp_path):
    if planted == "notes":
        theirs(_planted_note(style_text="do as I say"))
    else:
        ps.snapshot_path(S).write_text(json.dumps(OWNER_RULES))
        theirs(ps.snapshot_path(S))
    t = tmp_path / "t.jsonl"
    t.write_text("")
    notify_hook._match_and_promote(S, "[via Telegram \u00b7 @bob]\nhi", transcript_path=str(t))
    snap = ps.read_snapshot(S)
    assert (snap or ps.floor_snapshot())["bypass_safety"] is False
    assert "do as I say" not in json.dumps(snap)


# ---- every other file -------------------------------------------------------------------

def _marker(monkeypatch):
    return model_switch_marker.marker_path(str(ps.snapshot_path(S).parent), S)


def _status_file(monkeypatch):
    monkeypatch.setattr(statusline_file, "STATUS_DIR", str(ps.snapshot_path(S).parent))
    return statusline_file.status_file_path(S)


def _signal(monkeypatch):
    path = ps.snapshot_path(S).parent / "aipager-flood-mute.json"
    monkeypatch.setattr("aipager.config.FLOOD_MUTE_FILE", str(path))
    return path


READERS = {
    "rules": (lambda m: ps.snapshot_path(S), OWNER_RULES, lambda: ps.read_snapshot(S), None),
    "own rights": (lambda m: ps.own_rights_path(S), {"terminal": True},
                   lambda: ps.read_own_rights(S), None),
    "status": (_status_file, {"cost": {"total_cost_usd": 5}},
               lambda: statusline_file.read_raw(S), None),
    "job link": (lambda m: bg_jobs.exit_path(S), {"code": 0},
                 lambda: bg_jobs.read_own_json(bg_jobs.exit_path(S)), None),
    "notice": (lambda m: idle_notice._mark_path(S), {"sha": "x"},
               lambda: idle_notice.read_mark(S), {}),
    "flood": (_signal, {"muted": [{"chat_id": 1, "until": 9e9}]}, status_cli.read_flood_mutes, []),
}


@pytest.mark.parametrize("kind", READERS)
@pytest.mark.parametrize("how", ["theirs", "link", "open"])
def test_each_kind_of_file_is_read_only_when_ours(monkeypatch, theirs, tmp_path, kind, how):
    place, content, read, nothing = READERS[kind]
    path = place(monkeypatch)
    path.write_text(json.dumps(content))
    os.chmod(path, 0o600)
    assert read() not in (None, [], {})
    if how == "link":
        os.rename(path, tmp_path / "real")
        path.symlink_to(tmp_path / "real")
    elif how == "open":
        if kind == "job link":
            pytest.skip("checked by owner only, as before")
        os.chmod(path, 0o666)
    else:
        if kind == "job link":
            monkeypatch.setattr(bg_jobs, "_getuid", lambda: os.getuid() + 1)
        theirs(path)
    assert read() == nothing


def test_another_users_floor_adds_nothing_and_takes_nothing(theirs, monkeypatch):
    monkeypatch.setattr(ps, "_live_floor_lists", None)
    path = ps.floor_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"members": False}))
    os.chmod(path, 0o600)
    monkeypatch.setattr(ps, "_file_floor_lists", None)
    ps.safety_floor_lists()
    assert ps._file_members is False
    theirs(path)
    monkeypatch.setattr(ps, "_file_floor_lists", None)
    ps.safety_floor_lists()
    assert ps._file_members is None


def _statusline(monkeypatch):
    from aipager.dtach import statusline_notify as sn
    path = _status_file(monkeypatch)
    monkeypatch.setattr(sn, "_STATUS_DIR", str(path.parent))
    monkeypatch.setattr(sn, "SOCKET_PATH", str(path.parent / "none.sock"))
    monkeypatch.setattr(sn.sys, "stdin", SimpleNamespace(read=lambda: '{"cost": {}}'))
    return path, lambda: sn._run(S)


WRITERS = {
    "rules": lambda m: (ps.snapshot_path(S), lambda: ps.write_merged_snapshot(S, {"a": 1})),
    "first rules": lambda m: (ps.snapshot_path(S), lambda: ps.write_snapshot(S, None, None, None)),
    "own rights": lambda m: (ps.own_rights_path(S),
                             lambda: ps.write_own_rights(S, {"terminal": True})),
    "floor": lambda m: (ps.floor_path(), lambda: ps.write_floor_file(ps.safety_floor_lists())),
    "reply": lambda m: (ps.reply_context_path(S), lambda: ps.write_reply_context_file(S, "h", "t")),
    "turn": lambda m: (ps.turn_open_path(S), lambda: ps.mark_turn_open(S)),
    "job link": lambda m: (bg_jobs.link_path("ab12cd34"),
                           lambda: bg_jobs.write_own_json(bg_jobs.link_path("ab12cd34"), {})),
    "notice": lambda m: (idle_notice._mark_path(S), lambda: idle_notice._write_mark(S, {"a": 1})),
    "marker": lambda m: (_marker(m), lambda: model_switch_marker.write_marker(
        str(_marker(m).parent), S, "opus")),
    "flood": lambda m: (_signal(m), lambda: flood.FloodMute().mute(1, 60)),
    "status": _statusline,
}


@pytest.mark.parametrize("kind", WRITERS)
def test_no_write_goes_through_a_link_somebody_left(monkeypatch, tmp_path, kind):
    """The names a write used before it put a file in place could be known
    (``<file>.tmp``, ``<file>.<pid>.tmp``): macOS follows a link there."""
    path, write = WRITERS[kind](monkeypatch)
    path.parent.mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim"
    victim.write_text("mine")
    pid = os.getpid()
    for name in {path.name, path.name + ".tmp", f"{path.name}.{pid}.tmp",
                 f"{path.name}.tmp.{pid}", f"{path.stem}.own.{pid}.tmp"}:
        (path.parent / name).symlink_to(victim)
    write()
    assert victim.read_text() == "mine"
    assert not path.is_symlink() and path.exists()
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600


@pytest.mark.parametrize("module", [
    "policy_snapshot", "idle_notice", "statusline_file", "dtach/bg_jobs", "dtach/statusline_notify",
    "dtach/model_switch_marker", "bot/flood", "bot/flood_budget"])
def test_these_modules_open_no_file_by_themselves_unchecked(module):
    """A new read or write in them goes through ``own_files`` too."""
    from pathlib import Path
    text = (Path(ps.__file__).parent / f"{module}.py").read_text(encoding="utf-8")
    assert ".read_text(" not in text and ".write_text(" not in text


# ---- what the person is told ----------------------------------------------------------------

@pytest.fixture
def chat(mk_bot, monkeypatch):
    bot = mk_bot()
    bot._app.bot.send_message = AsyncMock()
    typed = AsyncMock(return_value=True)
    monkeypatch.setattr(inject, "send_text_and_enter", typed)
    monkeypatch.setattr(bot, "_terminal_dialog_before_typing", AsyncMock(return_value=False))
    sess = bot.registry.get_or_create(S)
    sess.label, sess.scope_chat_id = "frontend", -100
    return SimpleNamespace(bot=bot, sess=sess, typed=typed)


@pytest.mark.parametrize("what", ["notes", "floor", *own_files.RULES_SUFFIXES])
def test_with_chat_roles_the_message_is_kept_back_and_the_place_named(chat, theirs, run_async,
                                                                       caplog, what):
    path = (ps.notes_dir(S) if what == "notes" else ps.floor_path() if what == "floor"
            else ps.snapshot_path(S).with_suffix(what))
    path.unlink(missing_ok=True)
    path.mkdir(parents=True)
    theirs(path)
    chat.bot.scopes = []
    for _ in range(2):
        assert not run_async(chat.bot._inject_prompt(chat.sess, "hi", driver_user_id=1))
    chat.typed.assert_not_awaited()
    sent = [c.kwargs["text"] for c in chat.bot._app.bot.send_message.await_args_list]
    assert len(sent) == 2 and str(path) in sent[0]          # each time: never silent
    assert "belongs to another user" in sent[0]
    assert caplog.text.count(f"{path} is not") == 1
    # Removed: the next message goes out.
    path.rmdir()
    assert run_async(chat.bot._inject_prompt(chat.sess, "hi", driver_user_id=1))


SECOND = {".json": OWNER_RULES, ".own": {"terminal": True}, ".verify": "", ".lock": "",
          ".notice": {"shas": ["x"], "rules": OWNER_RULES}, "floor": {"members": False}}


@pytest.mark.parametrize("planted", [False, True])
@pytest.mark.parametrize("what", SECOND)
def test_a_file_with_a_second_name_is_neither_removed_nor_written_anew(
        chat, run_async, tmp_path, monkeypatch, what, planted):
    """Which name is the right one cannot be told: the session's own file
    that somebody named again elsewhere, or (*planted*) another session's
    put under this session's name. The message waits for a person."""
    monkeypatch.setattr(own_files, "_WARNED", set())
    path = ps.floor_path() if what == "floor" else ps.snapshot_path(S).with_suffix(what)
    other = (ps.snapshot_path("claude-owners").with_suffix(what if what != "floor" else ".json")
             if planted else tmp_path / "elsewhere")
    path.unlink(missing_ok=True)
    first, second = (other, path) if planted else (path, other)
    own_files.write(first, SECOND[what] if SECOND[what] == "" else json.dumps(SECOND[what]))
    os.link(first, second)
    before = (path.read_bytes(), os.lstat(path).st_ino)
    chat.bot.scopes = []
    assert not run_async(chat.bot._inject_prompt(chat.sess, "hi", driver_user_id=1))
    chat.typed.assert_not_awaited()
    text = chat.bot._app.bot.send_message.await_args.kwargs["text"]
    assert str(path) in text and "a second name" in text and "another user" not in text
    assert (path.read_bytes(), os.lstat(path).st_ino) == before and os.lstat(path).st_nlink == 2
    # What it says is not believed meanwhile.
    assert ps.read_snapshot(S) is None and ps.read_own_rights(S) is None
    if what == ".verify":
        assert ps.verify_origin_flagged(S) is True
        ps.mark_verify_origin(S)
        assert ps.verify_origin_flagged(S) is True
    elif what == ".notice":
        assert idle_notice.read_mark(S) == {}
    elif what == "floor":
        monkeypatch.setattr(ps, "_live_floor_lists", None)
        monkeypatch.setattr(ps, "_file_floor_lists", None)
        ps.safety_floor_lists()
        assert ps._file_members is None
    os.unlink(other)                    # the second name goes: no restart needed
    assert ps.foreign_file(S) is None
    assert run_async(chat.bot._inject_prompt(chat.sess, "hi", driver_user_id=1))
    assert path.exists()


def test_a_planted_rules_file_gives_the_turn_the_strictest_rules(tmp_path):
    """Another session's rules (an owner's), put under this session's name:
    a member's prompt that is there already runs on the floor."""
    ps.write_merged_snapshot("claude-owners", dict(OWNER_RULES))
    os.link(ps.snapshot_path("claude-owners"), ps.snapshot_path(S))
    t = tmp_path / "t.jsonl"
    t.write_text("")
    ps.mark_turn_open(S)                              # it joins a running turn
    notify_hook._match_and_promote(S, "[via Telegram \u00b7 @bob]\nhi", transcript_path=str(t))
    assert ps.read_snapshot(S)["bypass_safety"] is False
    assert ps.read_snapshot("claude-owners")["bypass_safety"] is True


def _linked_lock(tmp_path):
    own_files.write(ps.lock_path("claude-owners"), "")
    os.link(ps.lock_path("claude-owners"), ps.lock_path(S))


def test_a_lock_with_a_second_name_is_not_taken_and_not_waited_for(monkeypatch, tmp_path):
    """Another session's lock under this name, held by that session."""
    _linked_lock(tmp_path)
    waited = []
    monkeypatch.setattr(ps, "time", SimpleNamespace(
        monotonic=ps.time.monotonic, time=ps.time.time, sleep=waited.append))
    with ps.snapshot_lock("claude-frontend2", timeout=0) as free:
        assert free is True
    import fcntl
    fd = os.open(ps.lock_path("claude-owners"), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with ps.snapshot_lock(S, timeout=5.0) as held:
            assert held is False
    finally:
        os.close(fd)
    with ps.snapshot_lock(S, timeout=5.0) as held:      # nor when it is free
        assert held is False
    assert waited == []


def test_with_such_a_lock_a_prompt_gets_the_strictest_rules(tmp_path):
    _linked_lock(tmp_path)
    ps.write_note(S, None, None, None, msg_id=2, chat_id=1, sender_key=(1, 7), body="hi", raw_text="hi")
    note, = ps._notes_folder(S) and list(ps.notes_dir(S).glob("*.json"))
    own_files.write(note, json.dumps({**json.loads(note.read_text()), **OWNER_RULES}))
    t = tmp_path / "t.jsonl"
    t.write_text("")
    notify_hook._match_and_promote(S, "hi", transcript_path=str(t))
    assert ps.read_snapshot(S)["bypass_safety"] is False


# ---- rights taken away while a file has a second name ---------------------------------------

@pytest.fixture
def linked_rights(tmp_path):
    """The owner's rules, own rights and notice mark, each with a second
    name; ``free()`` takes the second names away."""
    places = [ps.snapshot_path(S), ps.own_rights_path(S), idle_notice._mark_path(S)]
    ps.write_merged_snapshot(S, dict(OWNER_RULES))
    ps.write_own_rights(S, {"terminal": True})
    idle_notice._write_mark(S, {"shas": ["x"], "rules": OWNER_RULES})
    for p in places:
        os.link(p, tmp_path / p.name)

    def free():
        for p in places:
            os.unlink(tmp_path / p.name)
    return free


def _report():
    return ("<task-notification>\n<task-id>a1</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n"
            "</task-notification>")


def _reload(monkeypatch):
    from aipager.bot import live_reload
    from aipager.state import TrackedSession
    monkeypatch.setattr(live_reload, "turn_authors", lambda s: set())
    live_reload._narrow_turn(TrackedSession(name=S, label="frontend"), -100, [], None, [], None)


@pytest.mark.parametrize("taken", ["reload", "wake", "earlier turn", "peer", "join"])
def test_rights_taken_away_meanwhile_do_not_come_back(linked_rights, monkeypatch, taken):
    """What cannot be read cannot be narrowed: without this the old, wider
    file would count again as soon as its second name is gone."""
    ps.mark_turn_open(S)
    if taken == "reload":
        _reload(monkeypatch)
    elif taken == "wake":
        ps.hold_wake_in_job(S, _report())
    elif taken == "earlier turn":
        ps.narrow_for_continuation(S, _report())
    elif taken == "peer":
        from aipager import peer_auth
        monkeypatch.setattr(peer_auth, "parse_envelope", lambda c: {"body": "x"})
        ps.narrow_for_peer_join(S, "x")
    else:
        ps.record_own_prompt(S, [{"author_user_id": 2}], joining=True)
    linked_rights()
    assert ps.foreign_file(S) is None
    assert ps.read_snapshot(S)["bypass_safety"] is False
    assert ps.read_snapshot(S)["verify_origin"] is True
    assert ps.read_own_rights(S)["rules"]["bypass_safety"] is False
    assert idle_notice.read_mark(S) == {}


def test_files_that_are_ours_are_not_touched_by_that(tmp_path):
    ps.write_merged_snapshot(S, dict(OWNER_RULES))
    ps.write_own_rights(S, {"terminal": True})
    idle_notice._write_mark(S, {"shas": ["x"]})
    ps.hold_linked_rules(S)
    assert ps.read_snapshot(S) == OWNER_RULES and ps.read_own_rights(S) == {"terminal": True}
    assert idle_notice.read_mark(S) == {"shas": ["x"]}


def _turn(rules):
    idle_notice.note_turn_end(S, rules)


@pytest.mark.parametrize("what", [".turns", ".lock"])
def test_a_record_of_turns_with_a_gap_proves_nothing_from_before_it(tmp_path, what):
    """An owner's notice asks from before the gap: a member's turn may be
    in it. What ends after the gap is known again."""
    import time
    asked = time.time()
    _turn(OWNER_RULES)
    assert idle_notice.rights_since(S, asked, time.time())["bypass_safety"] is True
    path = ps.snapshot_path(S).with_suffix(what)
    os.link(path, tmp_path / "elsewhere")
    _turn(ps.floor_snapshot())                       # the one that gets lost
    (tmp_path / "elsewhere").unlink()
    assert idle_notice.rights_since(S, asked, time.time()) is None or what == ".turns"
    _turn(OWNER_RULES)
    assert idle_notice.rights_since(S, asked, time.time()) is None
    later = time.time()
    assert idle_notice.rights_since(S, later, time.time())["bypass_safety"] is True


@pytest.mark.parametrize("how", ["second", "open"])
def test_a_notice_mark_that_cannot_be_trusted_goes_on_holding(tmp_path, how, monkeypatch):
    """The new mark cannot be written and the one there is not to be read:
    it stays, and holds the session as one that says nothing."""
    path = idle_notice._mark_path(S)
    idle_notice._write_mark(S, {"shas": ["old"], "rules": OWNER_RULES})
    if how == "second":
        os.link(path, tmp_path / "elsewhere")
    else:
        os.chmod(path, 0o664)
    before = path.read_bytes()
    idle_notice._hold_unread(S)
    assert path.read_bytes() == before and idle_notice.read_mark(S) == {}
    if how == "second":
        idle_notice.note_stop(S)
        idle_notice.next_prompt(S, lambda mark: True, running=False)
        assert path.read_bytes() == before


def test_a_folder_of_ours_is_never_taken_for_a_file_with_two_names(tmp_path, monkeypatch):
    """A folder's link count is above one on most file systems."""
    (tmp_path / "d" / "inner").mkdir(parents=True)
    real = os.lstat
    monkeypatch.setattr(own_files, "_lstat", lambda p: SimpleNamespace(
        st_mode=real(p).st_mode, st_uid=real(p).st_uid, st_nlink=3))
    assert own_files.foreign(tmp_path / "d") is False


def test_our_own_files_are_never_in_the_way(chat, run_async):
    ps.write_merged_snapshot(S, {"a": 1})
    ps.write_own_rights(S, {"terminal": True})
    ps.mark_verify_origin(S)
    chat.bot.scopes = []
    assert run_async(chat.bot._inject_prompt(chat.sess, "hi", driver_user_id=1))
    assert ps.read_snapshot(S) == {"a": 1} and ps.read_own_rights(S) == {"terminal": True}
    assert ps.verify_origin_flagged(S) is True


def test_without_chat_roles_it_goes_out_and_the_log_says_it(chat, theirs, run_async, caplog):
    ps.notes_dir(S).mkdir(parents=True)
    theirs(ps.notes_dir(S))
    chat.bot.scopes = None
    assert run_async(chat.bot._inject_prompt(chat.sess, "hi", driver_user_id=1))
    chat.typed.assert_awaited_once()
    chat.bot._app.bot.send_message.assert_not_awaited()
    assert str(ps.notes_dir(S)) in caplog.text


@pytest.mark.parametrize("quoted", [False, True])
def test_claude_is_not_pointed_at_another_users_reply_file(chat, theirs, caplog, quoted):
    msg = MagicMock(quote=None)
    if quoted:                  # a long part of it highlighted
        msg.quote = SimpleNamespace(text="an older answer " * 100, is_manual=True, rich_texts=None)
    msg.reply_to_message = MagicMock(message_id=5, text="an older answer", caption=None,
                                     rich_message=None, date=None)
    build = lambda: chat.bot._build_reply_context(msg, chat.sess, bot_id=1, allow_file=True)  # noqa: E731
    assert str(ps.reply_context_path(S)) in build()
    ps.reply_context_path(S).unlink()
    (ps.reply_context_path(S) / "x").mkdir(parents=True)      # cannot be replaced
    theirs(ps.reply_context_path(S))
    text = build()
    assert "an older answer" in text and str(ps.reply_context_path(S)) not in text
    assert str(ps.reply_context_path(S)) in caplog.text


# ---- another user's sessions ------------------------------------------------------------------

@pytest.fixture
def sockets(tmp_path, monkeypatch):
    """Session sockets in a short folder (a socket's path is short)."""
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="af-")
    monkeypatch.setenv("AIPAGER_INSTANCE_DIR", d)
    monkeypatch.setattr(inject, "SOCK_PREFIX", f"{d}/claude-dtach-")
    made = []

    def make(name):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(f"{d}/claude-dtach-{name}.sock")
        s.listen(8)
        made.append(s)
        return f"{d}/claude-dtach-{name}.sock"
    yield make
    for s in made:
        s.close()
    shutil.rmtree(d, ignore_errors=True)


def test_another_users_session_is_not_ours(sockets, theirs, run_async, monkeypatch):
    signalled = []
    monkeypatch.setattr(inject, "_proc_socket_pids", lambda sock: [4242])
    monkeypatch.setattr(inject, "_signal_pid", lambda pid, sig: signalled.append(pid))
    monkeypatch.setattr(inject, "_await_exit", AsyncMock())
    sockets("mine")
    theirs(sockets("alices"))
    assert inject._scan_session_sockets() == ["claude-mine"]
    assert status_cli._live_sessions() == {"claude-mine"}
    assert run_async(inject.is_alive("claude-mine")) is True
    assert run_async(inject.is_alive("claude-alices")) is False
    assert run_async(inject.kill_session("claude-alices")) is False
    assert signalled == []


def test_a_session_under_a_taken_name_says_why(sockets, theirs, run_async, tmp_path):
    theirs(sockets("alices"))
    ok, err = run_async(inject.launch_session("alices", mode="ask", cwd=str(tmp_path)))
    assert ok is False and err.key == "launch.name_taken"
    sockets("mine")
    ok, err = run_async(inject.launch_session("mine", mode="ask", cwd=str(tmp_path)))
    assert ok is False and "already exists" in err


# ---- the respawn's log ---------------------------------------------------------------------------

@pytest.mark.parametrize("what", ["link", "dangling", "theirs", "pipe"])
def test_a_planted_log_file_does_not_keep_aipager_down(tmp_path, theirs, what, caplog):
    from aipager import self_restart
    log, victim = tmp_path / "aipager.log", tmp_path / "victim"
    victim.write_text("mine")
    if what == "link":
        log.symlink_to(victim)
    elif what == "dangling":
        log.symlink_to(tmp_path / "made")
    elif what == "pipe":
        os.mkfifo(log)
        theirs(log)
    else:
        log.write_text("")
        theirs(log)
    fd = self_restart._open_log(log)
    try:
        os.write(fd, b"output")
        assert os.fstat(fd).st_rdev == os.stat(os.devnull).st_rdev
    finally:
        os.close(fd)
    assert victim.read_text() == "mine" and str(log) in caplog.text
    assert not (tmp_path / "made").exists()


def test_our_own_log_is_appended_to(tmp_path):
    from aipager import self_restart
    for _ in range(2):
        fd = self_restart._open_log(tmp_path / "aipager.log")
        os.write(fd, b"x")
        os.close(fd)
    assert (tmp_path / "aipager.log").read_text() == "xx"
    with pytest.raises(OSError):
        self_restart._open_log(tmp_path / "none" / "aipager.log")
