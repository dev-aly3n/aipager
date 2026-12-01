"""The permission_prompt fallback's tool lookup (hook_receiver
``_extract_pending_tool``): it names the newest tool call in the
transcript's last lines whose result is not there yet, never one that
already finished (a permission card must not show a call that ran)."""

from __future__ import annotations

import json

from aipager.dtach import hook_receiver as hr


def call(tool_id, name="Read", inp=None):
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": name, "input": inp or {"file_path": "/x"}},
    ]}}


def result(tool_id):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": "ok"},
    ]}}


def write(path, *entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return str(path)


def test_finished_tool_use_skipped(tmp_path):
    path = write(tmp_path / "t.jsonl", call("toolu_1"), result("toolu_1"),
                 {"type": "system", "content": "x"})
    assert hr._extract_pending_tool(path) is None


def test_earlier_unfinished_found(tmp_path):
    """Two calls in one message, the second finished: the first is the
    pending one."""
    both = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_a", "name": "Bash", "input": {"command": "ls"}},
        {"type": "tool_use", "id": "toolu_b", "name": "Read", "input": {"file_path": "/y"}},
    ]}}
    path = write(tmp_path / "t.jsonl", both, result("toolu_b"))
    got = hr._extract_pending_tool(path)
    assert got["name"] == "Bash"
    assert got["input"] == {"command": "ls"}


def test_unfinished_call_still_found(tmp_path):
    path = write(tmp_path / "t.jsonl", call("toolu_1"), result("toolu_1"),
                 call("toolu_2", "Write", {"file_path": "/z", "content": "c"}))
    assert hr._extract_pending_tool(path)["name"] == "Write"


def test_a_call_without_an_id_is_still_found(tmp_path):
    path = write(tmp_path / "t.jsonl", {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}})
    assert hr._extract_pending_tool(path)["name"] == "Bash"


def test_odd_result_blocks_are_ignored(tmp_path):
    odd = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": ["toolu_1"]}, "text", None,
        {"type": "tool_result"}]}}
    weird_id = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": ["x"], "name": "Grep", "input": {}}]}}
    path = write(tmp_path / "t.jsonl", call("toolu_1"), weird_id, odd)
    assert hr._extract_pending_tool(path)["name"] == "Grep"
