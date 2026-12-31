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

from aipager import own_files, peer_auth
from aipager import policy_snapshot as ps
from aipager.bot import live_reload, schedule_rights
from aipager.dtach import enforce, notify_hook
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
R_ = kit.RECEIVER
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
                                 b'{"rules": {"bypass_safety": "yes"}}',
                                 json.dumps({"rules": OWNER}).encode() + b" " * 70000])
def test_a_damaged_record_gives_nothing(raw):  # the last one is whole, but too big to be ours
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


def test_what_was_lowered_still_says_whose_it_is():
    """Lowered again later: by the same chat, and by whoever is not known."""
    assert ps.write_trigger(S, T, OWNER, authors=[ALICE], chats=[(ALICE, OTHER)], unknown=True)
    assert ps.narrow_triggers(S, lambda uid, _r: [kit.member_rules()]) == 1
    rec = ps.trigger_record(S, T)
    assert (rec["authors"], rec["chats"], rec["unknown"]) == ([ALICE], [[ALICE, OTHER]], True)


def test_a_removed_member_leaves_the_floor():
    record()
    assert hold(scopes(bob="owner")) == 1
    assert ps.read_trigger(S, T)["bypass_safety"] is False
    assert "Bash" in ps.read_trigger(S, T)["deny_tools"]


def test_one_of_two_authors_is_enough():
    record(authors=(ALICE, BOB))
    assert hold(scopes(alice="owner", bob="read_only")) == 1 and not wide()


def test_an_older_record_names_no_chat_the_sessions_own_counts():
    """Being an owner elsewhere keeps nothing for somebody lowered here."""
    record()
    hold(scopes(alice="read_only", alice2="owner"))
    assert not wide()


def test_an_older_record_of_somebody_who_wrote_from_another_chat():
    record()
    hold(scopes(bob="user", alice2="owner"))
    assert wide()
    hold(scopes(bob="user", alice2="read_only"))
    assert not wide()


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


# -- everybody who has a part in it ---------------------------------------------------------

def rec(session=S, text=T):
    return ps.trigger_record(session, text)


def test_whoever_scheduled_it_first_still_counts():
    """bob schedules it, then the owner schedules the same text: when bob
    goes, his part goes, and with it what the job may do."""
    ps.write_trigger(S, T, OWNER, authors=(BOB,), chats=[(BOB, GROUP)])
    ps.write_trigger(S, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    assert rec()["authors"] == [ALICE, BOB]
    assert rec()["chats"] == [[ALICE, GROUP], [BOB, GROUP]]
    hold(scopes(alice="owner"))
    assert not wide()


def _pick_up(text=T, session=R_):
    snap = ps.snapshot_for_prompt(session, text, [], [], turn_open=False)
    ps.write_merged_snapshot(session, snap)
    return snap


def test_what_a_scheduled_prompt_schedules_is_its_authors_too(tmp_path, run_hook):
    """A job that sets up the next one: alice is removed, and all of the
    chain goes, not only her first."""
    ps.write_trigger(R_, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    assert [d["user_id"] for d in _pick_up()["drivers"]] == [ALICE]
    t = tmp_path / "chain.jsonl"
    t.write_text(json.dumps({"type": "user", "isMeta": True, "turnOrigin": "scheduled",
                             "message": {"role": "user", "content": T}}) + "\n")
    run_hook({"hook_event_name": "PreToolUse", "tool_name": "CronCreate",
              "tool_input": {"cron": "1 * * * *", "prompt": "and then this"},
              "transcript_path": str(t), "cwd": kit.PROJECT, "session_id": "s1"})
    child = rec(R_, "and then this")
    assert child["authors"] == [ALICE] and child["chats"] == [[ALICE, GROUP]]
    assert child["unknown"] is False and wide(R_, "and then this")
    schedule_rights.hold_schedules(scopes(bob="owner"), load_policy(), {R_: GROUP})
    assert not wide(R_, "and then this")


def test_a_fire_found_only_in_the_transcript_names_its_people(tmp_path):
    ps.write_merged_snapshot(R_, {**ps.floor_snapshot(), "turn_origin": "terminal"})
    ps.write_trigger(R_, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    _block, _rules, info = _fire(tmp_path)
    assert ALICE in [d["user_id"] for d in info["snapshot"]["drivers"]]


def test_a_bare_loops_people_go_with_it():
    ps.write_trigger(S, ps.LOOP_SENTINELS[0], OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    ps.write_merged_snapshot(S, {**ps.floor_snapshot(), "loop_rules": OWNER})
    new = ps.adopt_loop_rules(S)
    assert [d["user_id"] for d in new["drivers"]] == [ALICE]


def test_somebody_unknown_keeps_nothing_past_the_next_look():
    ps.write_trigger(S, T, OWNER, unknown=True)
    assert wide()
    hold(scopes(alice="owner"))
    assert not wide()


@pytest.mark.parametrize("snap, origin, unknown", [
    ({"drivers": [{"user_id": ALICE}]}, "telegram", False),
    ({"drivers": []}, "telegram", False),              # the operator's own rights
    ({"drivers": [{"user_id": None}]}, "telegram", True),
    ({"drivers": [{"user_id": ALICE}, {"user_id": None}]}, "telegram", True),
    ({}, "telegram", True),
    ({}, "terminal", False),
])
def test_when_the_people_of_a_turn_are_known(snap, origin, unknown):
    data = {"tool_name": "CronCreate", "tool_input": {"prompt": T}, "session": S}
    assert notify_hook._record_schedule(data, OWNER, {"snapshot": snap, "origin": origin})
    assert rec()["unknown"] is unknown


@pytest.mark.parametrize("receipts, joins, want", [
    ([{"authors": [ALICE]}], [], [ALICE]),
    ([{"authors": [ALICE]}, {"authors": [BOB, ALICE]}], [], [ALICE, BOB]),
    ([{"authors": [], "driver": {"class": "terminal"}}], [], []),
    ([{"authors": [], "driver": {"class": "peer"}}], [], [None]),
    ([{"authors": "x"}], [], [None]),
    ([], [], [None]),
    ([{"authors": [ALICE]}], [{}], [None, ALICE]),
])
def test_the_people_behind_a_message_from_another_session(receipts, joins, want):
    assert [d["user_id"] for d in enforce._people_behind(receipts, joins)] == want


def test_one_unknown_part_is_enough():
    ps.write_trigger(S, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    ps.write_trigger(S, T, OWNER, unknown=True)
    ps.write_trigger(S, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    assert rec()["unknown"] is True
    assert [d["user_id"] for d in ps.record_drivers(rec())] == [ALICE, None]


def test_lowered_here_an_older_record_does_not_look_elsewhere_at_all():
    """Not even for what is stricter there: the session's chat decides."""
    record(rules=kit.member_rules())
    sc = scopes(alice="user", alice2="read_only")
    hold(sc)
    now = [r for r in schedule_rights.rules_now(sc, load_policy(), GROUP, ALICE, rec())]
    assert len(now) == 1


def test_a_second_fire_in_the_same_turn_adds_its_people(tmp_path):
    """Claude Code runs a fire that waited with no prompt event of its own."""
    other = "and the other job"
    ps.write_trigger(R_, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    ps.write_trigger(R_, other, OWNER, authors=(BOB,), chats=[(BOB, GROUP)])
    t = tmp_path / "two.jsonl"
    t.write_text("")
    snap = _pick_up()
    snap["turn_start_size"] = 0
    ps.write_merged_snapshot(R_, snap)
    t.write_text("".join(json.dumps({
        "type": "user", "isMeta": True, "turnOrigin": "scheduled",
        "message": {"role": "user", "content": text}}) + "\n" for text in (T, other)))
    data = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"},
            "transcript_path": str(t), "cwd": kit.PROJECT, "session_id": "s1", "session": R_}
    _block, _rules, info = enforce.decide_full(data)
    assert {ALICE, BOB} <= {d["user_id"] for d in info["snapshot"]["drivers"]}


def test_a_fire_whose_text_cannot_be_read_is_not_called_lost():
    enforce._cur = {"rules": None, "info": {}, "read_only": False}
    rules, who = enforce._fire_rights(S, None)
    assert rules["bypass_safety"] is False and who == []
    assert enforce._cur["info"] == {}


def test_a_message_from_another_session_names_its_people(tmp_path):
    peer_auth.write_receipt(
        sender_session=kit.SENDER, chain=[{"pid": kit.SENDER_PID, "start": kit.SENDER_START}],
        message=kit.BODY, rules=OWNER, turn_origin="telegram",
        driver={"class": "owner", "labels": ["@alice"]}, via=None, sender_chat=None,
        authors=[ALICE])
    text = kit.envelope_text()
    snap = ps.snapshot_for_prompt(R_, text, [], [], envelope=peer_auth.parse_envelope(text))
    ps.write_merged_snapshot(R_, snap)
    t = kit.write_transcript(tmp_path / "p.jsonl", [kit.peer_entry()])
    data = {**kit.pretool(t, "Bash", {"command": "ls"}), "session": R_}
    _block, _rules, info = enforce.decide_full(data)
    assert info["snapshot"]["peer"]["status"] == "verified"
    assert [d["user_id"] for d in info["snapshot"]["drivers"]] == [ALICE]


def test_a_message_that_matches_no_note_still_has_its_people():
    """An owner's message whose text came out differently: what they
    schedule in that turn must not be nobody's, or it is refused from the
    next start on."""
    note = {**OWNER, "author_user_id": ALICE, "role_chat_id": GROUP, "queued_at": 1.0,
            "body": "x", "raw_text": "x", "scope_mode": True}
    text = "[via Telegram · @alice · role:owner]\nanother wording"
    snap = ps.snapshot_for_prompt(R_, text, [note], [], turn_open=False)
    assert [(d["user_id"], d["chat"]) for d in snap["drivers"]] == [(ALICE, GROUP)]


def test_what_is_typed_in_the_terminal_is_nobodys_who_waits(tmp_path, run_hook):
    """The operator sets up a job in the terminal while a member's message
    waits: the member has no part in it."""
    waiting = {**kit.member_rules(), "author_user_id": BOB, "queued_at": 1.0, "body": "x",
               "raw_text": "x"}
    ps.write_merged_snapshot(R_, ps.snapshot_for_prompt(R_, "set it up", [waiting], [],
                                                        turn_open=False))
    t = tmp_path / "typed.jsonl"
    t.write_text(json.dumps(kit.human_entry("set it up")) + "\n")
    run_hook({"hook_event_name": "PreToolUse", "tool_name": "CronCreate",
              "tool_input": {"cron": "1 * * * *", "prompt": T},
              "transcript_path": str(t), "cwd": kit.PROJECT, "session_id": "s1"})
    got = rec(R_)
    assert got["authors"] == [] and got["unknown"] is False and wide(R_)
    schedule_rights.hold_schedules(scopes(bob="user"), load_policy(), {R_: GROUP})
    assert wide(R_)


def test_a_message_that_joins_a_turn_unmatched_adds_its_people():
    ps.write_merged_snapshot(R_, {**OWNER, "turn_origin": "telegram",
                                  "drivers": [{"user_id": ALICE, "label": "", "role": ""}]})
    note = {**kit.member_rules(), "author_user_id": BOB, "queued_at": 1.0, "body": "x",
            "raw_text": "x"}
    snap = ps.snapshot_for_prompt(R_, "[via Telegram · @bob · role:user]\nother", [note], [],
                                  turn_open=True)
    assert {d["user_id"] for d in snap["drivers"]} == {ALICE, BOB}


def test_a_fire_beside_a_waiting_message_has_the_people_of_both():
    ps.write_trigger(R_, T, OWNER, authors=(ALICE,), chats=[(ALICE, GROUP)])
    note = {**OWNER, "author_user_id": BOB, "queued_at": 1.0, "body": "x", "raw_text": "x"}
    snap = ps.snapshot_for_prompt(R_, T, [note], [], turn_open=False)
    assert {d["user_id"] for d in snap["drivers"]} == {ALICE, BOB}


def test_a_job_of_somebody_unknown_is_told_as_lost(tmp_path):
    ps.write_trigger(R_, T, kit.member_rules(), unknown=True)
    ps.write_merged_snapshot(R_, {**ps.floor_snapshot(), "turn_origin": "terminal"})
    block, _rules, info = _fire(tmp_path)
    assert block is not None and info.get("schedule_lost") is True


def test_taking_over_waits_for_whoever_has_the_lock():
    f = old_place()
    real = ps.snapshot_lock

    class Never(real):
        def __enter__(self):
            return False

        def __exit__(self, *a):
            return None
    ps.snapshot_lock = Never
    try:
        assert ps.adopt_triggers() == 0
    finally:
        ps.snapshot_lock = real
    assert f.exists() and wide()        # still read where it is
    assert ps.adopt_triggers() == 1 and wide()


# -- two at the same record ------------------------------------------------------------------

def test_the_hook_and_the_daemon_take_turns(monkeypatch):
    record()
    with ps.snapshot_lock(S, timeout=1.0) as held:
        assert held
        real = ps.snapshot_lock

        class Quick(real):
            def __init__(self, name, timeout=0.05):
                super().__init__(name, timeout=0.05)
        monkeypatch.setattr(ps, "snapshot_lock", Quick)
        assert ps.write_trigger(S, "another", OWNER) is False   # refused, not guessed
        # the daemon narrows all the same: only ever stricter
        assert ps.narrow_triggers(S, lambda uid, _r: [kit.member_rules()]) == 1
    assert not wide()


# -- a folder that is hard to look at -----------------------------------------------------------

def test_a_file_that_goes_while_the_daemon_looks_hides_no_session(monkeypatch):
    record()
    record("claude-b")
    gone = ps.triggers_dir(S) / "x.json"
    gone.write_text("{}")
    real = os.lstat

    def lstat(path, *a, **kw):
        if Path(path) == gone:
            raise FileNotFoundError(path)
        return real(path, *a, **kw)
    monkeypatch.setattr(ps, "_lstat", lstat)
    assert set(ps.scheduled_sessions()) == {S, "claude-b"}
    hold(scopes(bob="owner"))
    assert not wide()


def test_one_session_that_cannot_be_looked_at_hides_no_other(monkeypatch):
    record("claude-a")
    record("claude-b")
    real = ps._trigger_folder

    def folder(name, **kw):
        if name == "claude-a":
            raise ValueError
        return real(name, **kw)
    monkeypatch.setattr(ps, "_trigger_folder", folder)
    assert set(ps.scheduled_sessions()) == {"claude-b"}


# -- when a conversation is another one ----------------------------------------------------------

@pytest.mark.parametrize("args, goes_on", [
    ([], False), (["--model", "opus"], False), (["fix the tests"], False),
    (["--resume"], True), (["--resume", "abc"], True), (["--resume=abc"], True),
    (["-r", "abc"], True), (["--continue"], True), (["-c"], True), (["-pc"], True),
    (["--session-id", "x"], True), (["--", "x"], True)])
def test_which_terminal_starts_go_on_with_a_conversation(args, goes_on):
    from aipager.dtach import launcher
    assert launcher._goes_on(args) is goes_on


@pytest.mark.parametrize("args, in_the_way, stays", [
    ([], False, False), (["--resume", "abc"], False, True), ([], True, True)],
    ids=["another", "goes-on", "a-session-that-hangs"])
def test_a_terminal_start_forgets_the_conversation_before(monkeypatch, tmp_path, args,
                                                          in_the_way, stays):
    """Only once it is known that no session runs under the name."""
    from unittest.mock import MagicMock

    from aipager.dtach import launcher
    monkeypatch.setattr(launcher, "_resolve_dtach", lambda: "/usr/bin/dtach")
    monkeypatch.setattr(launcher, "_dtach_works", lambda p: (True, ""))
    monkeypatch.setattr(launcher, "_claude_version", lambda *a: "")
    monkeypatch.setattr(launcher, "_claude_version_diag", lambda: "")
    monkeypatch.setattr(launcher, "prepare_resume", lambda sid: (sid, 0))
    monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
    monkeypatch.setattr(launcher.subprocess, "run",
                        lambda *a, **k: MagicMock(returncode=0, stderr="", stdout=""))
    monkeypatch.setattr(launcher.instance, "dtach_sock_prefix",
                        lambda: f"{tmp_path}/claude-dtach-")
    (tmp_path / "claude-dtach-web.sock").touch()
    monkeypatch.setattr(launcher._inject, "_holders", lambda sock: [4242] if in_the_way else [])
    record()
    assert launcher.launch("web", args) == 1
    assert wide() is stays


def test_kill_forgets_what_an_older_aipager_left_too():
    old_place()
    ps.clear_triggers(S)
    assert ps.read_trigger(S, T) is None


def test_a_bare_loop_answers_for_a_month_at_most():
    loop = ps.LOOP_SENTINELS[0]
    record(text=loop)
    record()
    long_ago = 1_000_000_000
    for f in ps.triggers_dir(S).iterdir():
        os.utime(f, (long_ago, long_ago))
    assert ps.read_trigger(S, loop) is None
    assert wide()                        # a prompt's own text has no such end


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
