"""Unit tests of an agent's own rights (batch s2a): Claude Code's meta file,
the settled pin, messages into an agent, the stand-in's spawn window, the
floor file's ``members``, the transcript proof of a launch, and how the
purge and a live reload treat the new pins."""

from __future__ import annotations

import json
import os
import time

import pytest

from aipager import peer_auth
from aipager import policy_snapshot as ps

S = "claude-backend"
AGENT, CALL = "a0000000000000001", "toolu_0001"
OWNER = dict(peer_auth.UNRESTRICTED_RULES)


@pytest.fixture(autouse=True)
def _dirs():
    ps.snapshot_path(S).parent.mkdir(parents=True, exist_ok=True)


def _floor():
    return ps.safety_rules(ps.floor_snapshot())


def _transcript(tmp_path, calls=(CALL,)):
    """The session's transcript, holding the Agent calls *calls*."""
    p = tmp_path / "sess.jsonl"
    p.write_text("".join(json.dumps({"type": "assistant", "message": {"role": "assistant",
                 "content": [{"type": "tool_use", "id": c, "name": "Agent", "input": {}}]}}) + "\n"
                         for c in calls))
    return str(p)


def _write_meta(transcript, agent=AGENT, meta=None):
    d = os.path.join(transcript[:-len(".jsonl")], "subagents")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"agent-{agent}.meta.json")
    with open(path, "w") as fh:
        fh.write(json.dumps({"toolUseId": CALL} if meta is None else meta))
    return path


# ---- the floor file's members -------------------------------------------------------------

@pytest.mark.parametrize("content,members", [
    (None, True), ("{", True), ('{"members": false}', False), ('{"members": true}', True),
    ('{"members": 0}', True), ('[]', True),
], ids=["no-file", "corrupt", "alone", "members", "not-a-bool", "not-an-object"])
def test_whether_the_install_has_members(_isolate_safety_floor, content, members):
    if content is not None:
        _isolate_safety_floor.write_text(content)
    assert ps.install_has_members() is members


def test_the_daemon_writes_it_and_an_older_reader_ignores_it(_isolate_safety_floor, monkeypatch):
    ps.write_floor_file(ps.safety_floor_lists(), members=False)
    data = json.loads(_isolate_safety_floor.read_text())
    assert data["members"] is False
    assert set(data) == {"members", "deny_paths_no_access", "deny_paths_no_write",
                         "deny_bash_patterns"}
    ps.write_floor_file(ps.safety_floor_lists())
    assert "members" not in json.loads(_isolate_safety_floor.read_text())


def test_the_daemon_knows_it_without_the_file(monkeypatch):
    monkeypatch.setattr(ps, "_live_members", None)
    ps.set_live_policy(None, members=False)
    try:
        assert ps.install_has_members() is False
    finally:
        monkeypatch.setattr(ps, "_live_floor_lists", None)


# ---- Claude Code's meta file -----------------------------------------------------------------

def test_the_meta_file_names_the_launch(tmp_path):
    t = _transcript(tmp_path)
    _write_meta(t, meta={"toolUseId": CALL, "parentAgentId": "a0000000000000009"})
    got = ps.agent_meta(t, AGENT)
    assert got.pop("_mtime") > 0
    assert got == {"toolUseId": CALL, "parentAgentId": "a0000000000000009"}


@pytest.mark.parametrize("case", ["missing", "link", "not-regular", "too-big", "not-object",
                                  "bad-agent", "bad-path"])
def test_a_meta_file_that_cannot_be_trusted_says_nothing(tmp_path, case):
    t = _transcript(tmp_path)
    agent = AGENT
    if case == "link":
        real = tmp_path / "real.json"
        real.write_text(json.dumps({"toolUseId": CALL}))
        p = _write_meta(t)
        os.unlink(p)
        os.symlink(real, p)
    elif case == "not-regular":
        p = _write_meta(t)
        os.unlink(p)
        os.mkfifo(p)
    elif case == "too-big":
        _write_meta(t, meta={"toolUseId": CALL, "pad": "x" * ps._META_MAX_BYTES})
    elif case == "not-object":
        _write_meta(t, meta=[CALL])
    elif case == "bad-agent":
        _write_meta(t, agent=AGENT)
        agent = "../a"
    elif case == "bad-path":
        t = t[:-len(".jsonl")] + ".txt"
    assert ps.agent_meta(t, agent) == {}


def test_a_meta_file_of_another_user_says_nothing(tmp_path, monkeypatch):
    t = _transcript(tmp_path)
    _write_meta(t)
    monkeypatch.setattr(ps, "_own_uid", lambda: os.getuid() + 1)
    assert ps.agent_meta(t, AGENT) == {}


# ---- the settled pin ----------------------------------------------------------------------------

def _launch(rules, authors=(1,), call=CALL, **more):
    more.setdefault("tool", "Agent")
    assert ps.write_pin(S, ps.task_pin_key(call), {"rules": rules, "at": time.time() - 5,
                                                   "authors": list(authors), **more})


def test_a_stand_in_is_settled_from_the_launch_the_meta_file_names(tmp_path):
    t = _transcript(tmp_path)
    _write_meta(t)
    _launch(_floor(), authors=[7])
    ps.write_pin(S, AGENT, {"rules": OWNER, "at": 1.0, "pending": True})
    got = ps.agent_rights(S, AGENT, t)
    assert got["launch"] == CALL and got["authors"] == [7]
    assert got["rules"]["bypass_safety"] is False
    assert ps.read_pin(S, AGENT) == got


def test_nothing_is_written_when_it_may_not(tmp_path):
    t = _transcript(tmp_path)
    _write_meta(t)
    _launch(OWNER)
    ps.write_pin(S, AGENT, {"rules": _floor(), "at": 1.0, "pending": True})
    assert ps.agent_rights(S, AGENT, t, write=False)["launch"] == CALL
    assert ps.read_pin(S, AGENT)["pending"] is True


def test_without_a_meta_file_the_launch_link_settles_it(tmp_path):
    t = _transcript(tmp_path)
    _launch(_floor())
    ps.link_agent_launch(S, AGENT, CALL)
    ps.write_pin(S, AGENT, {"rules": OWNER, "at": 1.0, "pending": True})
    assert ps.agent_rights(S, AGENT, t)["rules"]["bypass_safety"] is False


@pytest.mark.parametrize("launch", [
    None, {"rules": {"deny_tools": "x"}, "authors": [1]}, {"rules": OWNER},
    {"rules": OWNER, "authors": [1], "tool": "SendMessage"},
], ids=["none", "unreadable", "no-authors", "a-message"])
@pytest.mark.parametrize("by", ["meta", "link"])
def test_a_stand_in_without_a_launch_stays_one(tmp_path, launch, by):
    """Named by Claude Code's meta file or by the launch link alike."""
    t = _transcript(tmp_path)
    if by == "meta":
        _write_meta(t)
    else:
        ps.link_agent_launch(S, AGENT, CALL)
    if launch is not None:
        ps.write_pin(S, ps.task_pin_key(CALL), launch)
    stand_in = {"rules": _floor(), "at": 1.0, "pending": True}
    ps.write_pin(S, AGENT, stand_in)
    assert ps.agent_rights(S, AGENT, t) == {**stand_in, "unknown": True}


@pytest.mark.parametrize("case", ["no-tool", "a-bash-row"])
def test_a_meta_file_settles_only_through_an_agent_call(tmp_path, case):
    """The pin the meta file names was written for an Agent call, and the
    transcript's row of that call is one: each on its own is not enough."""
    p = tmp_path / "sess.jsonl"
    p.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": CALL, "name": "Bash" if case == "a-bash-row" else "Agent",
         "input": {}}]}}) + "\n")
    _write_meta(str(p))
    if case == "no-tool":
        ps.write_pin(S, ps.task_pin_key(CALL), {"rules": OWNER, "at": time.time() - 5,
                                                "authors": [1]})
    else:
        _launch(OWNER)
    assert ps.meta_launch(S, str(p), AGENT) == (None, None)


def test_no_pin_and_no_launch_is_none_and_an_unreadable_one_is_empty(tmp_path):
    t = _transcript(tmp_path)
    assert ps.agent_rights(S, AGENT, t) is None
    ps.pins_dir(S).mkdir(mode=0o700, exist_ok=True)
    (ps.pins_dir(S) / f"{AGENT}.json").write_text("{")
    assert ps.agent_rights(S, AGENT, t) == {}


def test_no_pin_but_a_launch_is_settled(tmp_path):
    """SubagentStart's hook did not run (or its pin was lost)."""
    t = _transcript(tmp_path)
    _write_meta(t)
    _launch(_floor())
    assert ps.agent_rights(S, AGENT, t)["launch"] == CALL


def test_an_older_pin_counts_with_its_launch(tmp_path):
    t = _transcript(tmp_path)
    _write_meta(t)
    _launch(OWNER)
    ps.write_pin(S, AGENT, {"rules": _floor(), "at": 1.0})
    assert ps.agent_rights(S, AGENT, t)["rules"]["bypass_safety"] is False


def test_a_settled_pin_is_not_read_again(tmp_path, monkeypatch):
    t = _transcript(tmp_path)
    ps.write_pin(S, AGENT, {"rules": OWNER, "at": 1.0, "launch": CALL, "authors": [1]})
    monkeypatch.setattr(ps, "agent_meta", lambda *a: pytest.fail("read the meta file"))
    assert ps.agent_rights(S, AGENT, t)["rules"] == OWNER


# ---- messages into an agent --------------------------------------------------------------------

def test_messages_narrow_a_settled_pin_and_their_authors_join(tmp_path):
    t = _transcript(tmp_path)
    ps.write_pin(S, AGENT, {"rules": OWNER, "at": 1.0, "launch": CALL, "authors": [1]})
    assert ps.note_agent_message(S, ps.agent_message_keys(S, AGENT, launch=CALL), _floor(), [5])
    got = ps.agent_rights(S, AGENT, t)
    assert got["rules"]["bypass_safety"] is False and got["authors"] == [1, 5]


def test_the_strictest_message_counts(tmp_path):
    """Each message is a file of its own: every one counts."""
    keys = [f"{ps.MSG_PREFIX}{CALL}"]
    assert ps.note_agent_message(S, keys, _floor(), [5], "toolu_send1")
    assert ps.note_agent_message(S, keys, OWNER, [1], "toolu_send2")
    pins = ps.agent_message_pins(S, keys)
    assert sorted(p["rules"]["bypass_safety"] for p in pins) == [False, True]
    assert ps._strictest_rules([p["rules"] for p in pins])["bypass_safety"] is False
    assert sorted(a for p in pins for a in p["authors"]) == [1, 5]


def test_the_same_send_twice_is_one_message():
    keys = [f"{ps.MSG_PREFIX}{CALL}"]
    assert ps.note_agent_message(S, keys, _floor(), [5], "toolu_send1")
    assert ps.note_agent_message(S, keys, OWNER, [1], "toolu_send1")
    assert [p["rules"]["bypass_safety"] for p in ps.agent_message_pins(S, keys)] == [False]


def test_a_message_without_its_mark_is_not_read_and_a_mark_alone_is_none():
    """The mark is written first: a crash after it leaves no message, and the
    send it belonged to was never let through."""
    keys = [f"{ps.MSG_PREFIX}{CALL}"]
    ps.write_pin(S, keys[0], {"at": 1.0, "messages": True})
    assert ps.agent_message_pins(S, keys) == []


def test_an_unreadable_message_record_counts_as_the_peer_floor(tmp_path):
    ps.pins_dir(S).mkdir(mode=0o700, exist_ok=True)
    (ps.pins_dir(S) / f"{ps.MSG_PREFIX}{CALL}.json").write_text("[")
    pins = ps.agent_message_pins(S, [f"{ps.MSG_PREFIX}{CALL}"])
    assert pins[0]["rules"] == ps.safety_rules(ps.peer_floor_snapshot())


def test_message_keys_come_from_the_meta_file_the_link_or_the_id(tmp_path):
    t = _transcript(tmp_path)
    assert ps.agent_message_keys(S, AGENT, t) == [f"msg-{AGENT}"]
    ps.link_agent_launch(S, AGENT, "toolu_link")
    assert ps.agent_message_keys(S, AGENT, t) == ["msg-toolu_link", f"msg-{AGENT}"]
    _write_meta(t)
    assert ps.agent_message_keys(S, AGENT, t) == [f"msg-{CALL}", f"msg-{AGENT}"]


def test_names_keep_the_last_eight_calls():
    for i in range(10):
        assert ps.note_agent_name(S, "helper", f"toolu_{i:04d}")
    assert ps.agent_name_calls(S, "helper") == [f"toolu_{i:04d}" for i in range(2, 10)]
    assert ps.agent_name_calls(S, "nobody") is None
    assert ps.note_agent_name(S, None, "toolu_1")   # no name: nothing to keep


def test_running_agents_are_the_pins_without_a_prefix():
    ps.write_pin(S, AGENT, {"rules": OWNER})
    for name in ("task-x", "launch-y", "msg-z", "name-w", "spawn-v", "idle-u"):
        ps.write_pin(S, name, {})
    assert ps.running_agents(S) == [AGENT]


# ---- the stand-in's spawn window ----------------------------------------------------------------

def test_agents_launched_by_agents_just_before_count(monkeypatch):
    _launch(_floor(), call="toolu_kid1")
    _launch(OWNER, call="toolu_kid2")
    assert ps.note_spawn(S, "toolu_kid1", AGENT) and ps.note_spawn(S, "toolu_kid2", AGENT)
    old = time.time() - ps.SPAWN_WINDOW_SECONDS - 5
    ps.write_pin(S, "spawn-toolu_kid2", {"tool_use_id": "toolu_kid2", "at": old, "by": AGENT})
    assert ps.spawn_rules(S) == [_floor()]


def test_an_unreadable_spawn_counts_as_the_peer_floor():
    ps.note_spawn(S, "toolu_kid1", AGENT)
    (ps.pins_dir(S) / "task-toolu_kid1.json").write_text("{")
    assert ps.spawn_rules(S) == [ps.safety_rules(ps.peer_floor_snapshot())]


# ---- the transcript proof of a launch ------------------------------------------------------------

def _rows(tmp_path, *rows):
    p = tmp_path / "t.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(p)


def _use(tid):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tid, "name": "Bash", "input": {}}]}}


def test_a_launch_after_the_point_is_found(tmp_path):
    first = json.dumps(_use("toolu_a")) + "\n"
    p = _rows(tmp_path, _use("toolu_a"), _use("toolu_b"))
    assert ps.launched_since(p, "toolu_b", len(first))
    assert not ps.launched_since(p, "toolu_a", len(first))
    assert ps.launched_since(p, "toolu_a", 0)


@pytest.mark.parametrize("row", [
    {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_b", "content": "x"}]}},
    {"type": "user", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_b", "name": "Bash", "input": {}}]}},
    {"type": "user", "message": {"role": "user", "content": '"assistant" toolu_b'}},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "toolu_b"}]}},
], ids=["its-result", "a-user-row", "quoted", "named-in-text"])
def test_only_its_own_call_row_proves_it(tmp_path, row):
    assert not ps.launched_since(_rows(tmp_path, row), "toolu_b", 0)


@pytest.mark.parametrize("start", [None, -1, True, "0"])
def test_no_point_proves_nothing(tmp_path, start):
    assert not ps.launched_since(_rows(tmp_path, _use("toolu_b")), "toolu_b", start)


# ---- the purge and a live reload ------------------------------------------------------------------

def test_the_purge_keeps_messages_and_names_like_links_and_lets_spawns_go(monkeypatch):
    d = ps.pins_dir(S)
    old = time.time() - ps.PIN_TTL_SECONDS - 60
    for name in ("msg-toolu_1", "name-helper", "spawn-toolu_1"):
        ps.write_pin(S, name, {"at": 1.0})
        os.utime(d / f"{name}.json", (old, old))
    ps._purge_pins(d, time.time())
    assert sorted(p.name for p in d.iterdir() if p.name.endswith(".json")) == [
        "msg-toolu_1.json", "name-helper.json"]


def test_a_live_reload_narrows_messages_and_settled_agents():
    member = ps.safety_rules({**_floor(), "deny_tools": ["Bash", "Write"]})
    ps.write_pin(S, "msg-toolu_1", {"rules": OWNER, "authors": [2], "at": 1.0})
    ps.write_pin(S, AGENT, {"rules": OWNER, "authors": [2], "launch": CALL, "at": 1.0})
    ps.write_pin(S, "a0000000000000002", {"rules": OWNER, "pending": True, "at": 1.0})
    assert ps.narrow_task_pins(S, lambda uid: [member] if uid == 2 else None) == 2
    assert ps.read_pin(S, AGENT)["rules"]["deny_tools"] == ["Bash", "Write"]
    assert ps.read_pin(S, AGENT)["launch"] == CALL
    assert ps.read_pin(S, "a0000000000000002")["rules"] == OWNER


# ---- the daemon tells the hook --------------------------------------------------------------------

@pytest.mark.parametrize("members", [False, True])
def test_the_daemon_tells_the_hook_at_start_and_at_a_reload(mk_bot, run_async, monkeypatch,
                                                           members):
    from aipager import hook_guard
    monkeypatch.setattr(hook_guard, "has_members", lambda: members)
    bot = mk_bot()
    assert json.loads(ps.floor_path().read_text())["members"] is members
    monkeypatch.setattr(hook_guard, "has_members", lambda: not members)
    run_async(bot.reload_team())
    assert json.loads(ps.floor_path().read_text())["members"] is (not members)


def test_a_legacy_team_reload_tells_it_too(mk_bot, run_async, monkeypatch):
    from aipager import hook_guard
    from aipager import team as team_mod
    bot = mk_bot()
    monkeypatch.setattr(hook_guard, "has_members", lambda: True)
    from types import SimpleNamespace
    team = SimpleNamespace(users=[1, 2], admin_count=lambda: 0,
                           rules=SimpleNamespace(deny_tools=()))
    monkeypatch.setattr(team_mod, "load_team", lambda *a, **k: team)
    # A scope-mode daemon whose aipager.yaml is gone keeps its scopes, so only
    # the team's reload tells the hook.
    from aipager import scope as scope_mod
    monkeypatch.setattr(scope_mod, "load_scopes", lambda *a, **k: None)
    bot.scopes = [object()]
    calls: list = []
    monkeypatch.setattr(ps, "set_live_policy", lambda policy, members=None: calls.append(members))
    run_async(bot.reload_team())
    assert calls == [True]


def test_an_agent_id_that_leaves_its_folder_is_none(tmp_path):
    t = _transcript(tmp_path)
    d = os.path.join(t[:-len(".jsonl")], "subagents", "agent-..")
    os.makedirs(d)
    with open(os.path.join(d, "x.meta.json"), "w") as fh:
        fh.write(json.dumps({"toolUseId": CALL}))
    assert ps.agent_meta(t, "../x") == {}


def test_the_daemon_without_knowing_says_members(monkeypatch):
    monkeypatch.setattr(ps, "_live_members", None)
    ps.set_live_policy(None)
    try:
        assert ps.install_has_members() is True
    finally:
        monkeypatch.setattr(ps, "_live_floor_lists", None)


@pytest.mark.parametrize("tid", ["toolu/../x", "t" * 80, "toolu_é"])
def test_an_agent_call_with_an_unusual_id_is_kept_under_a_hash(tid):
    key = ps.launch_pin_key(tid)
    assert key.startswith("task-h") and ps._pin_name(key) is not None
    assert ps.task_pin_key(tid) in (None, f"task-{tid}")
    assert ps.launch_pin_key("toolu_ok1") == "task-toolu_ok1"



def test_a_message_file_that_cannot_be_written_leaves_nothing():
    """Review 2: written whole under another name, then put in place; a
    failed write (here a pin that cannot be encoded) leaves no empty file."""
    bad: dict = {}
    bad["self"] = bad
    assert ps.write_pin(S, "msgs-x-y", bad, exclusive=True) is False
    assert sorted(p.name for p in ps.pins_dir(S).iterdir() if p.name != "purged") == []
    assert ps.write_pin(S, "msgs-x-y", {"rules": OWNER}, exclusive=True)
    assert ps.write_pin(S, "msgs-x-y", {"rules": _floor()}, exclusive=True)
    assert ps.read_pin(S, "msgs-x-y")["rules"] == OWNER   # the first stays
