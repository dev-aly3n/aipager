"""The rights of prompts Claude scheduled outlive a restart of the machine
(roadmap 8.170), and only they: a daily job set up by the owner was refused
every day after a reboot, because its record lay in the temp folder.

A record grants rights to a prompt that fires with nobody at the keyboard,
so every doubt goes to the strict side."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from aipager import own_files
from aipager import policy_snapshot as ps
from aipager.bot import live_reload, schedule_rights
from aipager.dtach import enforce
from aipager.policy import load_policy
from aipager.scope import Member, Scope


def _kit():
    name = "_peer_kit_pma"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("_peer_kit.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _kit()
S, T = "claude-web", "look at the logs and say what is new"
OWNER = dict(kit.OWNER_RULES)
ALICE, BOB = 11, 22
GROUP, OTHER = -100, -200


def record(session=S, text=T, rules=OWNER, authors=(ALICE,)):
    assert ps.write_trigger(session, text, rules, authors=authors) is True


def wide(session=S, text=T) -> bool:
    got = ps.read_trigger(session, text)
    return got is not None and got["bypass_safety"] is True


def old_place(session=S, text=T, rules=OWNER, authors=(ALICE,)):
    """As an aipager before 1.10.12 wrote it."""
    d = ps.temp_triggers_dir(session)
    d.mkdir(mode=0o700, exist_ok=True)
    f = d / ps._trigger_name(text)
    f.write_text(json.dumps({"rules": rules, "authors": list(authors)}))
    f.chmod(0o600)
    return f


# -- where they live ------------------------------------------------------------------

def test_a_restart_of_the_machine_leaves_them(tmp_path):
    record()
    temp = ps.snapshot_path(S).parent
    for f in temp.glob("claude-policy-*"):
        shutil.rmtree(f) if f.is_dir() else f.unlink()
    assert wide()
    assert str(ps.triggers_dir(S)).startswith(str(ps.schedules_root()))


def test_the_real_folder_is_in_the_state_folder_and_closed_to_restricted_turns(monkeypatch,
                                                                              tmp_path):
    from aipager import safety
    real = _real_root()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AIPAGER_INSTANCE_DIR", raising=False)
    root = real()
    assert root == tmp_path / ".local" / "state" / "aipager" / "schedules" / "main"
    assert "~/.local/state/aipager/**" in safety.DENY_PATHS_NO_ACCESS
    monkeypatch.setenv("AIPAGER_INSTANCE_DIR", str(tmp_path / "i"))
    one = real()
    monkeypatch.setenv("AIPAGER_INSTANCE_DIR", str(tmp_path / "j"))
    assert len({root, one, real()}) == 3 and one.parent == root.parent


def _real_root():
    """``schedules_root`` itself: the suite redirects the module's."""
    spec = importlib.util.find_spec("aipager.policy_snapshot")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.schedules_root


def test_records_and_their_folders_are_private():
    old = os.umask(0)
    try:
        record()
    finally:
        os.umask(old)
    d = ps.triggers_dir(S)
    for path in (d.parent.parent, d.parent, d):
        assert path.stat().st_mode & 0o777 == 0o700
    assert (d / ps._trigger_name(T)).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("level", [0, 1, 2])
def test_a_folder_that_was_open_to_others_is_not_trusted(level):
    record()
    d = ps.triggers_dir(S)
    folder = [d, d.parent, d.parent.parent][level]
    folder.chmod(0o770)
    assert ps.read_trigger(S, T) is None
    assert ps.write_trigger(S, T, OWNER) is False
    assert ps.trigger_slot_free(S, "another") is False
    assert folder.stat().st_mode & 0o777 == 0o770  # neither closed nor used


def test_a_linked_folder_is_not_trusted(tmp_path):
    record("claude-other")
    ps.triggers_dir(S).symlink_to(ps.triggers_dir("claude-other"))
    assert ps.read_trigger(S, T) is None and ps.write_trigger(S, T, OWNER) is False


def test_a_record_given_to_another_session_by_a_link_is_none():
    record("claude-owners")
    record(text="something else")
    name = ps._trigger_name(T)
    os.link(ps.triggers_dir("claude-owners") / name, ps.triggers_dir(S) / name)
    assert ps.read_trigger(S, T) is None
    os.unlink(ps.triggers_dir(S) / name)
    os.symlink(ps.triggers_dir("claude-owners") / name, ps.triggers_dir(S) / name)
    assert ps.read_trigger(S, T) is None


@pytest.mark.parametrize("name", ["", ".", "..", "../x", "a/b", "a\0b", "/etc"])
def test_a_name_that_is_no_name_reaches_no_folder(name):
    assert ps.write_trigger(name, T, OWNER) is False
    assert ps.read_trigger(name, T) is None
    ps.clear_triggers(name)


@pytest.mark.parametrize("raw", [b"{", b"\xff\xfe", b"[]", b'{"rules": 1}', b"x" * 70000,
                                 b'{"rules": {"bypass_safety": "yes"}}'])
def test_a_damaged_record_gives_nothing(raw):
    record()
    f = ps.triggers_dir(S) / ps._trigger_name(T)
    f.write_bytes(raw)
    f.chmod(0o600)
    assert ps.read_trigger(S, T) is None


# -- an older aipager's ------------------------------------------------------------------

def test_what_an_older_aipager_left_counts_and_is_taken_over():
    f = old_place()
    assert wide()                       # a hook that is newer than the daemon
    assert ps.adopt_triggers() == 1
    assert not f.parent.exists() and wide()
    assert ps.adopt_triggers() == 0


def test_of_two_records_the_strictest_counts():
    record()
    old_place(rules=kit.admin_rules(), authors=(BOB,))
    assert not wide()
    ps.adopt_triggers()
    rec = ps._read_trigger_record(ps.triggers_dir(S), ps._trigger_name(T))
    assert rec["rules"]["bypass_safety"] is False and rec["authors"] == [ALICE, BOB]


def test_an_old_folder_that_is_not_ours_alone_is_left(tmp_path):
    f = old_place()
    f.parent.chmod(0o777)
    assert ps.adopt_triggers() == 0 and ps.read_trigger(S, T) is None
    assert f.exists()


# -- when they go -------------------------------------------------------------------------

def test_kill_forgets_them_an_ended_session_keeps_them():
    record()
    ps.clear_session_files(S, keep_triggers=True)
    assert wide()
    ps.clear_session_files(S)
    assert ps.read_trigger(S, T) is None and not ps.triggers_dir(S).exists()


@pytest.mark.parametrize("resume_id, stays", [("", False), ("abc-1", True)])
def test_a_new_conversation_under_the_name_starts_without_them(monkeypatch, run_async, tmp_path,
                                                              resume_id, stays):
    from aipager.dtach import inject
    monkeypatch.setattr(inject, "SOCK_PREFIX", f"{tmp_path}/claude-dtach-")
    record()
    ok, err = run_async(inject.launch_session("web", mode="ask", resume_id=resume_id,
                                              cwd=str(tmp_path / "gone")))
    assert (ok, err) == (False, "original project dir is gone")
    assert wide() is stays


def test_a_running_session_keeps_them_when_its_name_is_asked_for_again(monkeypatch, run_async,
                                                                       tmp_path):
    from aipager.dtach import inject
    monkeypatch.setattr(inject, "SOCK_PREFIX", f"{tmp_path}/claude-dtach-")
    monkeypatch.setattr(inject.Path, "is_socket", lambda self: True)
    monkeypatch.setattr(inject, "_connect", lambda sock: None)
    record()
    ok, _ = run_async(inject.launch_session("web", mode="ask"))
    assert ok is False and wide()


def test_unused_ones_go_after_their_time():
    day = 86400.0
    record("claude-known")
    record("claude-unknown")
    now = max(ps.scheduled_sessions().values())
    known = {"claude-known"}
    assert schedule_rights.drop_unused(known, now=now + 31 * day) == 0
    assert schedule_rights.drop_unused(known, now=now + 46 * day) == 1
    assert wide("claude-known") and ps.read_trigger("claude-unknown", T) is None
    assert schedule_rights.drop_unused(known, now=now + 401 * day) == 1


# -- what the authors may do now -------------------------------------------------------------

def scopes(**roles):
    """``alice="owner"``: alice's role in the group; ``alice2``: in the other chat."""
    ids = {"alice": ALICE, "bob": BOB}
    here = tuple(Member(id=ids[k], label=k, role=r) for k, r in roles.items() if k in ids)
    there = tuple(Member(id=ids[k[:-1]], label=k[:-1], role=r) for k, r in roles.items()
                  if k.endswith("2"))
    out = [Scope(kind="group", chat_id=GROUP, label="team", members=here)]
    if there:
        out.append(Scope(kind="group", chat_id=OTHER, label="other", members=there))
    return out


def hold(sc, chat=GROUP, session=S):
    return schedule_rights.hold_schedules(sc, load_policy(), {session: chat})


def test_an_author_who_may_still_do_it_keeps_it():
    record()
    hold(scopes(alice="owner"))
    assert wide()
    assert hold(scopes(alice="owner")) == 0  # the second time finds nothing to do


def test_a_lowered_role_lowers_the_job():
    record()
    assert hold(scopes(alice="read_only")) == 1
    assert "Bash" in ps.read_trigger(S, T)["deny_tools"]
    hold(scopes(alice="owner"))
    assert not wide()  # never raised again


def test_a_removed_member_leaves_the_floor():
    record()
    assert hold(scopes(bob="owner")) == 1
    assert ps.read_trigger(S, T)["bypass_safety"] is False
    assert "Bash" in ps.read_trigger(S, T)["deny_tools"]


def test_one_of_two_authors_is_enough():
    record(authors=(ALICE, BOB))
    assert hold(scopes(alice="owner", bob="read_only")) == 1 and not wide()


def test_a_role_from_another_chat_still_counts():
    """The owner wrote from another chat of theirs: a restart must not take
    the job's rights away."""
    record()
    hold(scopes(bob="user", alice2="owner"))
    assert wide()
    hold(scopes(alice="user", alice2="owner"))
    assert wide()
    assert hold(scopes(alice="user", alice2="read_only")) == 1 and not wide()


def test_the_chat_the_role_came_from_decides_when_it_is_known():
    """Lowered in the group the job was set up from: that they are an owner
    elsewhere does not keep it."""
    assert ps.write_trigger(S, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    hold(scopes(alice="owner", alice2="read_only"))
    assert wide()
    hold(scopes(alice="read_only", alice2="owner"))
    assert not wide()


def test_removed_from_that_chat_is_the_floor():
    ps.write_trigger(S, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    hold(scopes(bob="owner", alice2="owner"))
    assert not wide() and "Bash" in ps.read_trigger(S, T)["deny_tools"]


def test_a_tool_closed_in_the_sessions_chat_is_closed_for_its_jobs():
    ps.write_trigger(S, T, {**kit.member_rules(), "deny_tools": []}, authors=(ALICE,),
                     chats=[(ALICE, OTHER)])
    sc = [Scope(kind="group", chat_id=GROUP, label="team", deny_tools=("WebFetch",)),
          Scope(kind="group", chat_id=OTHER, label="other",
                members=(Member(id=ALICE, label="alice", role="user"),))]
    hold(sc)
    assert "WebFetch" in ps.read_trigger(S, T)["deny_tools"]


@pytest.mark.parametrize("junk", [5, "x", [1], [[1]], [[1, True]], [["a", 2]], [None]])
def test_a_record_with_an_odd_chat_list_is_read_without_it(junk):
    record()
    f = ps.triggers_dir(S) / ps._trigger_name(T)
    data = json.loads(f.read_text())
    data["chats"] = junk
    f.write_text(json.dumps(data))
    assert ps._read_trigger_record(f.parent, f.name)["chats"] == [] and wide()


def test_a_note_names_the_chat_of_the_role(tmp_path):
    from aipager.policy_snapshot import _drivers_of, list_outstanding_notes, write_note
    for chat in (GROUP, None):
        write_note(S, None, None, None, msg_id=1, chat_id=5, sender_key=(5, ALICE),
                   body="b", raw_text="b", role_chat_id=chat)
    got = {d.get("chat") for d in _drivers_of(list_outstanding_notes(S))}
    assert got == {GROUP, None}


def test_a_longer_list_of_protected_places_is_no_lost_right(monkeypatch):
    rules = {**OWNER, "deny_paths_no_access": []}
    record(rules=rules)
    hold(scopes(alice="owner"))
    assert wide()


def test_an_ended_or_unknown_session_is_held_too():
    record("claude-gone")
    assert schedule_rights.hold_schedules(scopes(bob="owner"), load_policy(), {}) == 1
    assert not wide("claude-gone")


def test_without_roles_nothing_is_touched():
    record()
    assert schedule_rights.hold_schedules(None, None, {}) == 0 and wide()


def test_a_job_whose_check_fails_loses_its_rights():
    record()

    def fails(uid, rules):
        raise RuntimeError
    ps.narrow_triggers(S, fails)
    assert ps.read_trigger(S, T) is None


def test_the_daemons_start_does_all_of_it(monkeypatch):
    old_place()
    sess = SimpleNamespace(name=S)
    monkeypatch.setattr("aipager.bot.transport.resolve_chat_id_int", lambda s: GROUP)
    bot = SimpleNamespace(registry=SimpleNamespace(all_sessions=lambda: {S: sess}),
                          scopes=scopes(alice="read_only"), policy=load_policy())
    schedule_rights.at_start(bot)
    assert not ps.temp_triggers_dir(S).exists()
    assert ps.read_trigger(S, T) is not None and not wide()


def test_the_daemons_start_calls_it_before_the_bot_starts():
    from aipager.cli import daemon
    import inspect
    src = inspect.getsource(daemon._run_daemon)
    assert src.index("registry.load()") < src.index("schedule_rights.at_start(bot)") \
        < src.index("await bot.start()")


def test_a_reload_reaches_ended_sessions_jobs(monkeypatch, run_async):
    from aipager.state import Status
    record("claude-gone")
    sess = SimpleNamespace(name="claude-gone", status=Status.GONE, label="gone")
    monkeypatch.setattr("aipager.bot.transport.resolve_chat_id_int", lambda s: GROUP)
    monkeypatch.setattr(live_reload, "_drop_receipts", lambda *a: None)
    bot = SimpleNamespace(registry=SimpleNamespace(all_sessions=lambda: {sess.name: sess}),
                          scopes=scopes(bob="owner"), policy=load_policy())
    run_async(live_reload.reach_work_in_flight(bot, scopes(alice="owner"), load_policy()))
    assert not wide("claude-gone")


# -- scheduling and firing through the hook -----------------------------------------------

R = kit.RECEIVER


def _schedule(tmp_path, run_hook, prompt=T, tool="CronCreate", full=None):
    ps.write_merged_snapshot(R, {**OWNER, "scope_mode": True, "turn_origin": "telegram",
                                 "drivers": [{"user_id": ALICE, "label": "", "role": "",
                                              "chat": GROUP}]})
    t = tmp_path / "s.jsonl"
    t.write_text(json.dumps(kit.telegram_entry("set it up")) + "\n")
    if full is not None:  # the disk, from here on
        full.setattr(own_files, "write", _full)
    inp = {"cron": "* * * * *", "prompt": prompt} if prompt is not None else {"stop": True}
    return run_hook({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inp,
                     "transcript_path": str(t), "cwd": kit.PROJECT, "session_id": "s1"})


def test_scheduling_records_who_and_what(tmp_path, run_hook):
    _schedule(tmp_path, run_hook)
    rec = ps._read_trigger_record(ps.triggers_dir(R), ps._trigger_name(T))
    assert rec["rules"]["bypass_safety"] is True and rec["authors"] == [ALICE]
    assert rec["chats"] == [[ALICE, GROUP]]


def test_what_cannot_be_recorded_is_not_scheduled(tmp_path, run_hook, monkeypatch):
    """An older, wider record under the same text could answer for it."""
    out = _schedule(tmp_path, run_hook, full=monkeypatch)
    assert "could not save what this scheduled prompt may do" in out and '"deny"' in out


def _full(path, data):
    raise OSError(28, "No space left on device")


def test_ending_a_loop_needs_no_record(tmp_path, run_hook, monkeypatch):
    out = _schedule(tmp_path, run_hook, prompt=None, tool="ScheduleWakeup", full=monkeypatch)
    assert "deny" not in out


def _fire(tmp_path, call=("Bash", {"command": "ls"})):
    t = tmp_path / "f.jsonl"
    t.write_text(json.dumps({"type": "user", "isMeta": True, "turnOrigin": "scheduled",
                             "message": {"role": "user", "content": T}}) + "\n")
    data = {"hook_event_name": "PreToolUse", "tool_name": call[0], "tool_input": call[1],
            "transcript_path": str(t), "cwd": kit.PROJECT, "session_id": "s1", "session": R}
    return enforce.decide_full(data)


def test_a_lost_record_is_said_and_a_kept_one_is_not(tmp_path):
    ps.write_merged_snapshot(R, {**ps.floor_snapshot(), "turn_origin": "terminal"})
    block, _rules, info = _fire(tmp_path)
    assert block is not None and info.get("schedule_lost") is True
    record(R)
    block, _rules, info = _fire(tmp_path)
    assert "schedule_lost" not in info


def test_the_hook_tells_the_daemon(tmp_path, run_hook):
    ps.write_merged_snapshot(R, {**ps.floor_snapshot(), "turn_origin": "terminal"})
    t = tmp_path / "f.jsonl"
    t.write_text(json.dumps({"type": "user", "isMeta": True, "turnOrigin": "scheduled",
                             "message": {"role": "user", "content": T}}) + "\n")
    call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"},
            "transcript_path": str(t), "cwd": kit.PROJECT, "session_id": "s1"}
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as daemon:
        daemon.bind(str(tmp_path / "no-daemon"))    # where run_hook sends its events
        daemon.setblocking(False)

        def blocked():
            got = []
            while True:
                try:
                    msg = json.loads(daemon.recv(1 << 20))
                except BlockingIOError:
                    return [m for m in got if m.get("hook_event_name") == "safety_blocked"]
                got.append(msg)
        assert '"deny"' in run_hook(call)
        assert [m.get("schedule_lost") for m in blocked()] == [True]
        record(R, rules=kit.member_rules())     # recorded, and still not allowed to
        run_hook(call)
        after = blocked()
        assert after and all("schedule_lost" not in m for m in after)


@pytest.mark.parametrize("lost", [True, False])
def test_the_daemon_tells_the_chat(mk_bot, run_async, monkeypatch, lost):
    from unittest.mock import AsyncMock

    from aipager.dtach.hook_receiver import HookReceiver
    from aipager.state import Status, TrackedSession
    bot = mk_bot()
    bot._app.bot.send_message = AsyncMock()
    bot._maybe_update_bot_name = AsyncMock()
    monkeypatch.setattr("aipager.dtach.inject.send_keys", AsyncMock(return_value=True))
    monkeypatch.setattr("aipager.audit.append", lambda **k: None)
    sess = TrackedSession(name="claude-x__g100", label="x", status=Status.BUSY)
    sess.scope_chat_id = 999
    bot.registry._sessions[sess.name] = sess
    run_async(HookReceiver(bot.registry, bot.notify)._handle_datagram(json.dumps(
        {"hook_event_name": "safety_blocked", "session": sess.name, "tool": "Bash",
         "reason": "Bash is in this role's deny_tools",
         "schedule_lost": lost}).encode(), spilled=0, wake_routing=[]))
    text = bot._app.bot.send_message.await_args.args[1]
    assert "Blocked by safety policy" in text
    assert ("schedule it again" in text) is lost


def test_an_author_whose_role_may_not_prompt_any_more_leaves_the_floor(monkeypatch):
    """Whatever else that role may do."""
    from dataclasses import replace
    policy = load_policy()
    role = replace(policy.get_role("owner"), can_prompt=False)
    monkeypatch.setattr(type(policy), "get_role", lambda self, name: role)
    record()
    schedule_rights.hold_schedules(scopes(alice="owner"), policy, {S: GROUP})
    assert not wide()
