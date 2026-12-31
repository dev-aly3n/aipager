"""The hook's refusal message to the daemon (``safety_blocked``) names the
turn of the refused call (``turn_mark``, the turn-open file): the daemon
halts a turn once and never the turn after it for a refusal of this one
(roadmap 8.158, review 2). Every way the PreToolUse hook refuses: the first
refusal, a repeat (sticky), a subagent's call; a soft refusal and refused
files send no ``safety_blocked`` at all."""

from __future__ import annotations

import io
import json
import socket as socket_mod
import sys

import pytest

from aipager import policy_snapshot as ps
from aipager.dtach import enforce, notify_hook

S = "claude-marked"
FIRST = "Bash is in this role's deny_tools"
REPEAT = ("session halted - a prior tool call this turn was blocked by the "
          "safety policy")


class _Sink:
    def __init__(self, sent):
        self._sent = sent

    def sendto(self, data, _addr):
        self._sent.append(json.loads(data.decode()))

    def close(self):
        pass


@pytest.fixture
def hook(monkeypatch, tmp_path, capsys):
    from aipager.policy import load_policy
    monkeypatch.setattr(notify_hook, "SOCKET_PATH", str(tmp_path / "nope.sock"))
    monkeypatch.setenv("CLAUDE_DTACH_SESSION", S)
    member = load_policy(tmp_path / "none.yaml", tmp_path / "none.d").get_role("user")
    ps.write_merged_snapshot(S, ps.resolve_snapshot(member, None, None))
    sent: list[dict] = []
    monkeypatch.setattr(socket_mod, "socket", lambda *_a, **_k: _Sink(sent))
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "user", "message": {
        "content": "[via Telegram · @bob · role:user]\ntidy"}}) + "\n")

    def run(block, *, agent=False, info=None):
        monkeypatch.setattr(enforce, "decide", lambda data: block)
        monkeypatch.setattr(enforce, "take_decide_extra", lambda: (None, dict(info or {})))
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": "ls"}, "tool_use_id": "toolu_1",
                   "cwd": str(tmp_path), "session_id": "s1",
                   "transcript_path": str(transcript)}
        if agent:
            payload["agent_id"] = "a1"
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        sent.clear()
        notify_hook.main()
        capsys.readouterr()
        return [d for d in sent if d.get("hook_event_name") == "safety_blocked"], list(sent)
    return run


@pytest.mark.parametrize("reason", [FIRST, REPEAT], ids=["first", "repeated"])
def test_a_refusal_names_its_turn(hook, reason):
    blocked, _ = hook({"tool": "Bash", "reason": reason})
    mark = ps.turn_open_mark(S)
    assert mark and [b["turn_mark"] for b in blocked] == [mark]


def test_a_subagents_refusal_names_the_turn_it_runs_in(hook):
    ps.mark_turn_open(S)            # the parent's turn (an agent's call marks none)
    mark = ps.turn_open_mark(S)
    blocked, _ = hook({"tool": "Bash", "reason": FIRST}, agent=True)
    assert [b["turn_mark"] for b in blocked] == [mark]


def test_a_new_turn_has_a_new_mark(hook):
    first, _ = hook({"tool": "Bash", "reason": FIRST})
    ps.clear_turn_open(S)
    second, _ = hook({"tool": "Bash", "reason": FIRST})
    assert first[0]["turn_mark"] != second[0]["turn_mark"]


def test_soft_and_files_refused_send_no_halt(hook):
    soft, _ = hook({"tool": "Bash", "reason": "x", "soft": True})
    files, sent = hook({"tool": "SendUserFile", "reason": "x", "soft": True},
                       info={"send_refusals": [{"path": "/x", "code": "floor"}]})
    assert soft == [] and files == []
    assert [d["hook_event_name"] for d in sent][-1] == "send_files_refused"


def test_without_a_turn_open_the_refusal_still_goes(hook, monkeypatch):
    """A mark that cannot be read: the refusal is sent without one (the
    daemon then halts what runs)."""
    monkeypatch.setattr(ps, "turn_open_mark", lambda s: None)
    blocked, _ = hook({"tool": "Bash", "reason": FIRST})
    assert len(blocked) == 1 and "turn_mark" not in blocked[0]
