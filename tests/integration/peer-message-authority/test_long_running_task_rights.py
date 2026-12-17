"""A background task that reports more than a day after it started keeps the
rights of the turn that started it.

The launch rights a background task's notice is matched to are kept in pins
that expired after 24 hours, whether the task still ran or not: a persistent
Monitor's event, or a long shell's end, more than a day later found no pin
and fell back to the floor (Bash refused, the turn halted), and a background
agent running for more than a day lost its own pin and followed the
session's current rights instead.

Now a pin a still-running task may need (its launch link, the launch pin the
link names, an agent's own pin) stays for the session's life, up to
``PIN_KEEP_MAX`` of each; everything else expires as before.

Every step runs through the real hook body (``notify_hook._run``) or the
real purge. Nothing leaves the test's tmp folder.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest

from aipager import policy_snapshot as ps
from aipager.dtach import enforce


def _sibling(name: str, file: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().parent / file)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _sibling("_peer_kit_pma", "_peer_kit.py")
mon = _sibling("_monitor_event_rights_ltr", "test_monitor_event_rights.py")
R = kit.RECEIVER
DAY_AND_AN_HOUR = 25 * 3600

SHELL_TASK = "bsh000001"
SHELL_LAUNCH = "toolu_shell1"
SHELL_CALL = {"command": "make soak-test", "run_in_background": True,
              "description": "soak test"}
SHELL_DONE = (
    "<task-notification>\n<task-id>{tid}</task-id>\n{tuid}"
    "<status>completed</status>\n<summary>Background command \"soak test\" "
    "completed (exit code 0)</summary>\n</task-notification>")


@pytest.fixture(autouse=True)
def _no_settle_wait(monkeypatch):
    monkeypatch.setattr(ps, "SELF_WAKE_SETTLE_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(enforce, "_self_row_wait", lambda: None)


def _age_everything(seconds: float = DAY_AND_AN_HOUR) -> None:
    """Make every pin *seconds* old."""
    old = time.time() - seconds
    for p in ps.pins_dir(R).iterdir():
        if p.name != ps.PIN_PURGE_STAMP:
            os.utime(p, (old, old))


def _purge() -> None:
    """Let the next pin write run the purge, then write one."""
    stamp = ps.pins_dir(R) / ps.PIN_PURGE_STAMP
    if stamp.exists():
        os.utime(stamp, (time.time() - ps.PIN_PURGE_EVERY_SECONDS - 5,) * 2)
    ps.write_pin(R, "task-toolu_unrelated", {"rules": {}})


def _shell_post(run_hook, t, *, task_id=SHELL_TASK, tool_use_id=SHELL_LAUNCH,
                response=None, **extra):
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash",
              "tool_input": dict(SHELL_CALL), "tool_use_id": tool_use_id,
              "tool_response": response if response is not None else
              {"stdout": "", "stderr": "", "interrupted": False,
               "backgroundTaskId": task_id},
              **mon._base(t), **extra})


def _terminal_job_starting_a_shell(tmp_path, run_hook):
    """A turn typed at the terminal started a background shell and ended."""
    entries = [kit.human_entry("run the soak test in the background")]
    mon._ups(run_hook, mon._tx(tmp_path, entries), "run the soak test in the background")
    entries += [mon._tool_use()]
    out = run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                    "tool_input": dict(SHELL_CALL), "tool_use_id": SHELL_LAUNCH,
                    **mon._base(mon._tx(tmp_path, entries))})
    assert mon._answer(out) is None, out
    _shell_post(run_hook, mon._tx(tmp_path, entries))
    entries += [kit.tool_result("Command running in background"), mon._text("started")]
    mon._stop(run_hook, mon._tx(tmp_path, entries))
    assert "Bash" in ps.read_snapshot(R)["deny_tools"]  # the placeholder: the floor
    return entries


def _woken_bash(tmp_path, run_hook, entries, text):
    mon._ups(run_hook, mon._tx(tmp_path, entries), text)
    entries += [mon._wake_row(text), mon._tool_use()]
    return mon._pre(run_hook, mon._tx(tmp_path, entries), mon.BASH)


# ---- the regressions -----------------------------------------------------------------------

def test_a_monitor_event_a_day_later_keeps_its_launch_rights(tmp_path, run_hook):
    entries = mon._terminal_job_starting_the_monitor(tmp_path, run_hook)
    _age_everything()
    _purge()
    assert ps.launch_pin_for_agent(R, mon.TASK)
    assert _woken_bash(tmp_path, run_hook, entries, mon.EVENT_TEXT.format(tid=mon.TASK)) is None
    assert ps.read_snapshot(R).get("bypass_safety") is True


def test_a_monitor_expiry_a_day_later_may_re_arm_it(tmp_path, run_hook):
    entries = mon._terminal_job_starting_the_monitor(tmp_path, run_hook)
    _age_everything()
    _purge()
    text = mon.EXPIRY_TEXT.format(tid=mon.TASK)
    mon._ups(run_hook, mon._tx(tmp_path, entries), text)
    entries += [mon._wake_row(text), mon._tool_use("Monitor")]
    assert mon._pre(run_hook, mon._tx(tmp_path, entries),
                    ("Monitor", mon.MONITOR_CALL)) is None


@pytest.mark.parametrize("names_the_call", [True, False], ids=["tool-use-id", "task-id-only"])
def test_a_background_shell_s_end_a_day_later_keeps_its_launch_rights(
        tmp_path, run_hook, names_the_call):
    entries = _terminal_job_starting_a_shell(tmp_path, run_hook)
    _age_everything()
    _purge()
    tuid = f"<tool-use-id>{SHELL_LAUNCH}</tool-use-id>\n" if names_the_call else ""
    text = SHELL_DONE.format(tid=SHELL_TASK, tuid=tuid)
    assert _woken_bash(tmp_path, run_hook, entries, text) is None
    assert ps.read_snapshot(R).get("bypass_safety") is True


def test_a_background_agent_s_own_pin_outlives_a_day(tmp_path, run_hook):
    t = mon._tx(tmp_path, [kit.human_entry("go")])
    run_hook({"hook_event_name": "SubagentStart", "agent_id": "a1b2c3d4e5",
              "agent_type": "general-purpose", **mon._base(t)})
    pinned = ps.read_pin(R, "a1b2c3d4e5")
    assert pinned and "rules" in pinned
    _age_everything()
    _purge()
    assert ps.read_pin(R, "a1b2c3d4e5") == pinned
    # Its end still drops it.
    run_hook({"hook_event_name": "SubagentStop", "agent_id": "a1b2c3d4e5",
              "agent_type": "general-purpose", **mon._base(t)})
    assert ps.read_pin(R, "a1b2c3d4e5") is None


def test_a_member_s_agent_a_day_later_never_takes_a_later_owner_turn_s_rights(tmp_path):
    """With its pin purged the agent fell back to the session's current
    rights: a later owner turn's, wider than the member turn that launched
    it."""
    t = kit.write_transcript(tmp_path / "t.jsonl", [kit.telegram_entry("x")])
    ps.write_pin(R, "agent1", {"rules": kit.member_rules()})
    ps.write_merged_snapshot(R, kit.owner_snapshot())  # a later owner turn
    _age_everything()
    _purge()
    call = kit.pretool(t, "Bash", {"command": "ls"}, agent_id="agent1")
    assert enforce.decide(call) is not None
    assert enforce.decide(kit.pretool(t, "Bash", {"command": "ls"})) is None


# ---- what still expires --------------------------------------------------------------------

def test_a_foreground_bash_call_s_pin_still_expires_after_a_day(tmp_path, run_hook):
    entries = [kit.human_entry("count them")]
    mon._ups(run_hook, mon._tx(tmp_path, entries), "count them")
    entries += [mon._tool_use()]
    t = mon._tx(tmp_path, entries)
    run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
              "tool_input": {"command": "wc -l out.log"}, "tool_use_id": "toolu_fg1",
              **mon._base(t)})
    assert ps.read_pin(R, "task-toolu_fg1")
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash",
              "tool_input": {"command": "wc -l out.log"}, "tool_use_id": "toolu_fg1",
              "tool_response": {"stdout": "3", "stderr": "", "interrupted": False},
              **mon._base(t)})
    assert ps.read_pin(R, ps.agent_launch_key("toolu_fg1")) is None
    _age_everything()
    _purge()
    assert ps.read_pin(R, "task-toolu_fg1") is None


def test_a_pin_no_kept_link_names_still_expires():
    ps.write_pin(R, "task-toolu_kept", {"rules": {}})
    ps.write_pin(R, "task-toolu_loose", {"rules": {}})
    assert ps.link_agent_launch(R, "bkept0001", "toolu_kept")
    _age_everything()
    _purge()
    assert ps.read_pin(R, "task-toolu_kept") is not None
    assert ps.read_pin(R, "task-toolu_loose") is None


def test_an_unreadable_link_keeps_no_launch_pin():
    ps.write_pin(R, "task-toolu_x", {"rules": {}})
    (ps.pins_dir(R) / "launch-bjunk0001.json").write_text("not json", encoding="utf-8")
    ps.write_pin(R, "launch-bodd0001", {"tool_use_id": 5})
    _age_everything()
    _purge()
    assert ps.read_pin(R, "task-toolu_x") is None


def test_a_left_over_temp_file_still_expires():
    ps.write_pin(R, "task-toolu_x", {"rules": {}})
    leftover = ps.pins_dir(R) / "launch-b1.1234.tmp"
    leftover.write_text("{}", encoding="utf-8")
    _age_everything()
    _purge()
    assert not leftover.exists()


def test_a_fresh_pin_is_never_purged():
    ps.write_pin(R, "task-toolu_new", {"rules": {}})
    _purge()
    assert ps.read_pin(R, "task-toolu_new") is not None


# ---- the caps ------------------------------------------------------------------------------

def test_the_keep_limit_is_256():
    assert ps.PIN_KEEP_MAX == 256


def _age_in_order(names):
    """Age *names* past a day, the first the oldest."""
    base = time.time() - 30 * 3600
    for i, name in enumerate(names):
        os.utime(ps.pins_dir(R) / f"{name}.json", (base + i, base + i))


def test_links_past_the_keep_limit_expire_oldest_first(monkeypatch):
    monkeypatch.setattr(ps, "PIN_KEEP_MAX", 3)
    names = []
    for n in range(5):
        ps.write_pin(R, f"task-toolu_{n}", {"rules": {}})
        assert ps.link_agent_launch(R, f"btask{n}", f"toolu_{n}")
        names += [f"task-toolu_{n}", f"launch-btask{n}"]
    _age_in_order(names)
    _purge()
    for n in range(5):
        kept = n >= 2
        assert (ps.read_pin(R, f"launch-btask{n}") is not None) is kept, n
        assert (ps.read_pin(R, f"task-toolu_{n}") is not None) is kept, n


def test_links_past_the_keep_limit_live_a_day(monkeypatch):
    monkeypatch.setattr(ps, "PIN_KEEP_MAX", 1)
    ps.write_pin(R, "task-toolu_stale", {"rules": {}})
    _age_everything()  # one old pin: the purge looks at everything
    for n in range(3):
        ps.write_pin(R, f"task-toolu_{n}", {"rules": {}})
        assert ps.link_agent_launch(R, f"btask{n}", f"toolu_{n}")
        ps.write_pin(R, f"agent{n}", {"rules": {}})
    _purge()
    assert ps.read_pin(R, "task-toolu_stale") is None
    for n in range(3):
        assert ps.launch_pin_for_agent(R, f"btask{n}"), n
        assert ps.read_pin(R, f"agent{n}") is not None, n


def test_agents_own_pins_and_agent_links_are_counted_apart(monkeypatch):
    monkeypatch.setattr(ps, "PIN_KEEP_MAX", 2)
    names = ["agent0", "agent1"]
    for name in names:
        ps.write_pin(R, name, {"rules": {}})
    for n in range(2):
        ps.write_pin(R, f"task-toolu_{n}", {"rules": {}})
        assert ps.link_agent_launch(R, f"a{n}", f"toolu_{n}")
        names += [f"task-toolu_{n}", f"launch-a{n}"]
    _age_in_order(names)  # the agents' own pins the oldest
    _purge()
    assert ps.read_pin(R, "agent0") is not None
    assert ps.read_pin(R, "agent1") is not None
    assert ps.launch_pin_for_agent(R, "a0") and ps.launch_pin_for_agent(R, "a1")


def test_many_background_shells_never_push_a_monitor_out(monkeypatch):
    """Review 1: every background shell is linked too; counted together,
    a busy session's shells would push out the persistent Monitor."""
    monkeypatch.setattr(ps, "PIN_KEEP_MAX", 2)
    names = []
    ps.write_pin(R, "task-toolu_mon", {"rules": {}})
    assert ps.link_agent_launch(R, "bmon", "toolu_mon", "Monitor")
    names += ["task-toolu_mon", "launch-bmon"]
    ps.write_pin(R, "task-toolu_ag", {"rules": {}})
    assert ps.link_agent_launch(R, "aag", "toolu_ag")
    names += ["task-toolu_ag", "launch-aag"]
    for n in range(4):
        ps.write_pin(R, f"task-toolu_sh{n}", {"rules": {}})
        assert ps.link_agent_launch(R, f"bsh{n}", f"toolu_sh{n}", "Bash")
        names += [f"task-toolu_sh{n}", f"launch-bsh{n}"]
    _age_in_order(names)  # the Monitor and the agent the oldest of all
    _purge()
    assert ps.launch_pin_for_agent(R, "bmon")
    assert ps.launch_pin_for_agent(R, "aag")
    assert [bool(ps.launch_pin_for_agent(R, f"bsh{n}")) for n in range(4)] == [
        False, False, True, True]


def test_a_link_records_its_kind(tmp_path, run_hook):
    _shell_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]))
    assert ps.read_pin(R, ps.agent_launch_key(SHELL_TASK))["tool"] == "Bash"
    mon._monitor_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]))
    assert ps.read_pin(R, ps.agent_launch_key(mon.TASK))["tool"] == "Monitor"
    assert ps.link_agent_launch(R, "bx", "toolu_x", "Read")
    assert "tool" not in ps.read_pin(R, "launch-bx")


def test_a_link_too_deep_to_parse_breaks_no_purge(monkeypatch):
    """Nested brackets past the parser's depth raise RecursionError (an
    older Python's json does within the 4 KiB read)."""
    ps.write_pin(R, "task-toolu_x", {"rules": {}})
    ps.write_pin(R, "launch-bdeep", {"tool_use_id": "toolu_x"})
    _age_everything()

    def too_deep(*a, **k):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(ps.json, "loads", too_deep)
    _purge()
    assert not (ps.pins_dir(R) / "task-toolu_x.json").exists()
    assert (ps.pins_dir(R) / "task-toolu_unrelated.json").exists()  # the write went on


def test_agent_pins_past_the_keep_limit_expire_oldest_first(monkeypatch):
    monkeypatch.setattr(ps, "PIN_KEEP_MAX", 2)
    names = [f"agent{n}" for n in range(4)]
    for name in names:
        ps.write_pin(R, name, {"rules": {}})
    _age_in_order(names)
    _purge()
    assert [ps.read_pin(R, name) is not None for name in names] == [False, False, True, True]


def test_the_session_s_end_drops_the_kept_pins():
    ps.write_pin(R, "task-toolu_k", {"rules": {}})
    assert ps.link_agent_launch(R, "bk0001", "toolu_k")
    ps.write_pin(R, "agentk", {"rules": {}})
    ps.clear_session_files(R)
    assert not ps.pins_dir(R).exists()


# ---- which shells are linked ---------------------------------------------------------------

def test_a_background_shell_is_linked_to_its_call(tmp_path, run_hook):
    _shell_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]))
    assert ps.read_pin(R, ps.agent_launch_key(SHELL_TASK))["tool_use_id"] == SHELL_LAUNCH


def test_a_subagent_s_background_shell_is_not_linked(tmp_path, run_hook):
    _shell_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]),
                agent_id="a1b2c3", agent_type="general-purpose")
    assert ps.read_pin(R, ps.agent_launch_key(SHELL_TASK)) is None


@pytest.mark.parametrize("response", [
    {"stdout": "x"}, {"backgroundTaskId": None}, {"backgroundTaskId": ""},
    {"backgroundTaskId": 7}, {"backgroundTaskId": "a/b"}, {"backgroundTaskId": "b" * 80},
    {"backgroundTaskId": ["b1"]}, "Command running in background with ID: b1"],
    ids=["none", "null", "empty", "number", "slash", "too-long", "list", "text"])
def test_a_shell_without_a_usable_task_id_is_not_linked(tmp_path, run_hook, response):
    _shell_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]), response=response)
    links = [p for p in ps.pins_dir(R).glob("launch-*")] if ps.pins_dir(R).exists() else []
    assert links == []


@pytest.mark.parametrize("tool_use_id", [None, "", "a/b", "t" * 80],
                         ids=["none", "empty", "slash", "too-long"])
def test_a_shell_without_a_usable_call_id_is_not_linked(tmp_path, run_hook, tool_use_id):
    _shell_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]), tool_use_id=tool_use_id)
    assert ps.read_pin(R, ps.agent_launch_key(SHELL_TASK)) is None


def test_a_shell_s_task_id_field_is_its_own(tmp_path, run_hook):
    """A Bash response names its task ``backgroundTaskId``; a ``taskId`` in
    it (a Monitor's field) links nothing."""
    _shell_post(run_hook, mon._tx(tmp_path, [kit.human_entry("go")]),
                response={"taskId": SHELL_TASK})
    assert ps.read_pin(R, ps.agent_launch_key(SHELL_TASK)) is None
