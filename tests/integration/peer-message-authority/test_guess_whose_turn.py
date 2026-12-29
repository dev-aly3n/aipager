"""A guess (an Edit Claude Code answered itself) is judged when the row that
says whose turn it is comes late (batch s6b): the check waits by reading only,
then decides once, so it uses up none of the calls the turn's own checks may
wait for. Every test here runs the real decision.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from aipager import policy_snapshot as ps
from aipager.dtach import enforce, notify_hook


def _kit():
    name = "_peer_kit_pma"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().parent / "_peer_kit.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _kit()
R = kit.RECEIVER
OWNER = {"class": "owner", "labels": ["@alice"]}
STEPS = int(enforce.GUESS_WAIT_SECONDS / enforce.SELF_ROW_WAIT_STEP)


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    path.write_text("", encoding="utf-8")

    class World:
        t, naps, on_nap = str(path), 0, None

        def write(self, *entries):
            with path.open("a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(e) + "\n" for e in entries))

        def guess(self, file="~/.ssh/key", n=1):
            return enforce.guessed_at(
                {"session": R, "transcript_path": self.t, "cwd": kit.PROJECT, "session_id": "s1"},
                [{"tool_name": "Edit", "tool_use_id": f"t{i}",
                  "tool_input": {"file_path": file, "old_string": "x"}} for i in range(n)])
    w = World()

    def nap():
        w.naps += 1
        if w.on_nap:
            w.on_nap()
    monkeypatch.setattr(enforce, "_guess_nap", nap)
    if hasattr(enforce, "_own_prompt_wait"):
        monkeypatch.setattr(enforce, "_own_prompt_wait", lambda: None)
    return w


# ---- another session's message --------------------------------------------------------------

def _peer_message(world):
    """A message of another session; its row is not written yet."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    world.write(kit.telegram_entry("earlier owner request"))
    notify_hook._match_and_promote(R, kit.envelope_text(), transcript_path=world.t)
    assert ps.read_snapshot(R)["peer"]["status"] == "pending"


@pytest.mark.parametrize("guesses", [1, 5])
def test_a_guess_before_the_senders_row_uses_up_none_of_the_waiting(world, guesses):
    _peer_message(world)
    before = ps.read_snapshot(R)
    got = world.guess(n=guesses)
    assert got["reason"] == "Edit on protected path ~/.ssh/**" and got["peer"] is True
    assert world.naps == STEPS                 # once for all of them
    assert ps.read_snapshot(R) == before       # still pending, nothing counted
    # The row comes: the owner's own session has the owner's rights.
    kit.put_receipt(kit.OWNER_RULES, driver=OWNER)
    world.write(kit.peer_entry())
    assert enforce.decide(kit.pretool(world.t, "Bash", {"command": "touch x"})) is None
    assert ps.read_snapshot(R)["peer"]["status"] == "verified"


def test_a_harmless_miss_before_the_senders_row_goes_on(world):
    _peer_message(world)
    before = ps.read_snapshot(R)
    assert world.guess(f"{kit.PROJECT}/a.txt", n=3) is None
    assert world.naps == STEPS                 # one wait for the whole answer
    assert ps.read_snapshot(R) == before


@pytest.mark.parametrize("rules,stopped", [("owner", False), ("member", True)])
def test_a_row_that_comes_a_moment_later_decides(world, rules, stopped):
    _peer_message(world)
    if rules == "owner":
        kit.put_receipt(kit.OWNER_RULES, driver=OWNER)
    else:
        kit.put_receipt(kit.member_rules(), driver={"class": "member", "labels": ["@bob"]})
    world.on_nap = lambda: world.naps == 3 and world.write(kit.peer_entry())
    assert (world.guess() is not None) is stopped
    assert world.naps == 3
    assert ps.read_snapshot(R)["peer"]["status"] == "verified"


# ---- a possible /loop fire ----------------------------------------------------------------------

LOOP_PROMPT = "<<autonomous-loop-dynamic>>"


@pytest.fixture
def loop(world, run_hook, tmp_path):
    """The owner's bare /loop fires; its entry is not written yet."""
    from tests.test_enforce_read_only import LOOP_TEXT, _fire_entry
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    world.write(kit.telegram_entry("/loop"))
    run_hook({"hook_event_name": "PreToolUse", "tool_name": "ScheduleWakeup",
              "tool_input": {"delaySeconds": 900, "prompt": LOOP_PROMPT, "reason": "idle tick"},
              "transcript_path": world.t, "cwd": kit.PROJECT, "session_id": "s1"})
    ps.clear_turn_open(R)
    notify_hook._match_and_promote(R, LOOP_TEXT, transcript_path=world.t)
    assert "loop_rules" in ps.read_snapshot(R)
    return _fire_entry(LOOP_TEXT)


def test_a_guess_before_the_loops_entry_uses_up_none_of_its_waiting(world, loop):
    before = ps.read_snapshot(R)
    assert world.guess() is not None
    assert world.naps == STEPS and ps.read_snapshot(R) == before


def test_a_loops_entry_that_comes_a_moment_later_gives_its_rights(world, loop):
    world.on_nap = lambda: world.naps == 3 and world.write(loop)
    assert world.guess() is None
    assert world.naps == 3
