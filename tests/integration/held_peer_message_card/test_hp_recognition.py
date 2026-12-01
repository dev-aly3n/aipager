"""Black-box rows for the held-peer-message recognisers (entrypoints.md
"Exported functions"): ``peer_hold.is_peer_notice``, ``parse_held_line``,
``find_held`` (window [status_at - 1.0, status_at + 5.0]), ``find_released``,
``peer_hold_card.parse_verb``, the tap gate's capability for the card's
verbs, and ``_extract_pending_tool`` never returning a finished call
(design.md success criteria 1, 3, 7)."""

from __future__ import annotations

import json

import pytest

from aipager import peer_hold
from aipager.bot import peer_hold_card, tap_gate
from aipager.dtach.hook_receiver import _extract_pending_tool
from tests.integration.held_peer_message_card.conftest import (
    PEER_NOTICE, SENDER_PID, held_content, held_entry, released_entry, stamp)

T0 = 1_790_000_000.0


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


# -- is_peer_notice: equivalence classes and boundaries ---------------------------------

def test_notice_exact_text_recognised():
    assert peer_hold.is_peer_notice(PEER_NOTICE) is True


def test_notice_surrounding_whitespace_ignored():
    assert peer_hold.is_peer_notice(f"  {PEER_NOTICE}\n") is True


@pytest.mark.parametrize("text", [
    "Claude needs your permission to use Bash",
    "Claude is waiting for your input",
    PEER_NOTICE + ".",
    PEER_NOTICE[:-1],
    PEER_NOTICE.upper(),
    "Note: " + PEER_NOTICE,
    "",
], ids=["tool-permission", "idle", "trailing-dot", "one-char-short",
        "upper-case", "prefixed", "empty"])
def test_notice_other_texts_not_recognised(text):
    assert peer_hold.is_peer_notice(text) is False


@pytest.mark.parametrize("value", [None, 42, ["x"]], ids=["none", "int", "list"])
def test_notice_non_string_not_recognised(value):
    assert peer_hold.is_peer_notice(value) is False


# -- parse_held_line -----------------------------------------------------------------------

def test_parse_full_line_address():
    assert peer_hold.parse_held_line(held_content())["address"] == \
        f"uds:/tmp/cc-socks/{SENDER_PID}.sock"


def test_parse_full_line_verified_pid_is_int():
    assert peer_hold.parse_held_line(held_content())["verified_pid"] == SENDER_PID


def test_parse_full_line_claimed_name():
    assert peer_hold.parse_held_line(held_content())["claimed_name"] == "proj-fb"


def test_parse_full_line_preview():
    assert peer_hold.parse_held_line(held_content())["preview"] == "peer body one"


def test_parse_line_without_name_has_empty_name():
    assert not peer_hold.parse_held_line(held_content(name=None))["claimed_name"]


def test_parse_line_without_pid_has_no_pid():
    assert peer_hold.parse_held_line(held_content(pid=None))["verified_pid"] is None


def test_parse_line_without_preview_has_empty_preview():
    assert not peer_hold.parse_held_line(held_content(preview=None))["preview"]


def test_parse_preview_with_guillemets_inside_kept_whole():
    parsed = peer_hold.parse_held_line(held_content(preview="say «hi» to it"))
    assert parsed["preview"] == "say «hi» to it"


def test_parse_long_preview_capped_at_600():
    parsed = peer_hold.parse_held_line(held_content(preview="x" * 2000))
    assert len(parsed["preview"]) <= 600


def test_parse_long_claimed_name_capped_at_64():
    parsed = peer_hold.parse_held_line(held_content(name="n" * 300))
    assert len(parsed["claimed_name"]) <= 64


@pytest.mark.parametrize("content", [
    "Released 1 held cross-session message to Claude's queue (you approved it).",
    "Compacted from 80%",
    "",
], ids=["released", "other-system", "empty"])
def test_parse_not_a_held_line_is_none(content):
    assert peer_hold.parse_held_line(content) is None


@pytest.mark.parametrize("value", [None, 7, {"content": "x"}], ids=["none", "int", "dict"])
def test_parse_non_string_is_none(value):
    assert peer_hold.parse_held_line(value) is None


# -- find_held: the window -----------------------------------------------------------------

@pytest.mark.parametrize("offset", [-1.0, -0.5, 0.0, 2.0, 5.0],
                         ids=["lower-edge", "before", "at", "after", "upper-edge"])
def test_find_held_inside_window(tmp_path, offset):
    path = _write(tmp_path / "t.jsonl", [held_entry(T0 + offset)])
    assert peer_hold.find_held(path, T0) is not None


@pytest.mark.parametrize("offset", [-1.1, -60.0, 5.1, 120.0],
                         ids=["just-before", "long-before", "just-after", "long-after"])
def test_find_held_outside_window(tmp_path, offset):
    path = _write(tmp_path / "t.jsonl", [held_entry(T0 + offset)])
    assert peer_hold.find_held(path, T0) is None


def test_find_held_returns_parsed_preview(tmp_path):
    path = _write(tmp_path / "t.jsonl", [held_entry(T0, preview="hello peer")])
    assert peer_hold.find_held(path, T0)["preview"] == "hello peer"


def test_find_held_takes_last_matching_line(tmp_path):
    path = _write(tmp_path / "t.jsonl", [held_entry(T0, preview="first"),
                                         held_entry(T0 + 0.5, preview="second")])
    assert peer_hold.find_held(path, T0)["preview"] == "second"


def test_find_held_ignores_non_system_entry(tmp_path):
    row = {"type": "user", "timestamp": stamp(T0),
           "message": {"role": "user", "content": held_content()}}
    path = _write(tmp_path / "t.jsonl", [row])
    assert peer_hold.find_held(path, T0) is None


def test_find_held_missing_file_is_none(tmp_path):
    assert peer_hold.find_held(str(tmp_path / "absent.jsonl"), T0) is None


def test_find_held_garbage_file_is_none(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_bytes(b"\x00\xff not json\n{broken\n")
    assert peer_hold.find_held(str(p), T0) is None


@pytest.mark.parametrize("path", ["", None], ids=["empty", "none"])
def test_find_held_no_path_is_none(path):
    assert peer_hold.find_held(path, T0) is None


# -- find_released ---------------------------------------------------------------------------

def test_find_released_line_after_open(tmp_path):
    path = _write(tmp_path / "t.jsonl", [held_entry(T0), released_entry(T0 + 3)])
    assert peer_hold.find_released(path, T0) is True


def test_find_released_line_at_lower_edge(tmp_path):
    path = _write(tmp_path / "t.jsonl", [released_entry(T0 - 1.0)])
    assert peer_hold.find_released(path, T0) is True


def test_find_released_old_line_not_counted(tmp_path):
    path = _write(tmp_path / "t.jsonl", [released_entry(T0 - 30)])
    assert peer_hold.find_released(path, T0) is False


def test_find_released_enqueue_envelope_counts(tmp_path):
    row = {"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(T0 + 2),
           "content": '<cross-session-message from="uds:/tmp/cc-socks/1.sock" '
                      'from-name="proj-fb" from-mode="bypass">\nhi\n</cross-session-message>'}
    path = _write(tmp_path / "t.jsonl", [row])
    assert peer_hold.find_released(path, T0) is True


def test_find_released_without_release_is_false(tmp_path):
    path = _write(tmp_path / "t.jsonl", [held_entry(T0)])
    assert peer_hold.find_released(path, T0) is False


def test_find_released_missing_file_is_false(tmp_path):
    assert peer_hold.find_released(str(tmp_path / "absent.jsonl"), T0) is False


# -- parse_verb and the tap gate -----------------------------------------------------------

@pytest.mark.parametrize("action,expected", [
    ("pdlv1", ("pdlv", 1)), ("pdcl1", ("pdcl", 1)), ("pdlv42", ("pdlv", 42)),
], ids=["deliver", "decline", "two-digits"])
def test_parse_verb_valid(action, expected):
    assert peer_hold_card.parse_verb(action) == expected


@pytest.mark.parametrize("action", ["pdlvx", "allow", "opt1", "rdnew1", "pdxx1", ""],
                         ids=["not-digits", "allow", "opt", "resume", "other-prefix", "empty"])
def test_parse_verb_invalid_is_none(action):
    assert peer_hold_card.parse_verb(action) is None


@pytest.mark.parametrize("action", ["pdlv3", "pdcl3"], ids=["deliver", "decline"])
def test_card_verbs_need_approve(action):
    assert tap_gate.required_capability("claude-frontend", action) == tap_gate.APPROVE


# -- _extract_pending_tool ---------------------------------------------------------------

def _call(tid, name="Bash", command="ls"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tid, "name": name, "input": {"command": command}}]}}


def _result(tid):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}


def _filler(n):
    return [{"type": "system", "content": f"note {i}"} for i in range(n)]


def test_pending_unfinished_call_found(tmp_path):
    path = _write(tmp_path / "t.jsonl", [_call("t1")])
    assert _extract_pending_tool(path)["name"] == "Bash"


def test_pending_finished_call_skipped(tmp_path):
    path = _write(tmp_path / "t.jsonl", [_call("t1"), _result("t1")])
    assert _extract_pending_tool(path) is None


def test_pending_finished_call_then_filler_skipped(tmp_path):
    path = _write(tmp_path / "t.jsonl", [_call("t1"), _result("t1")] + _filler(3))
    assert _extract_pending_tool(path) is None


def test_pending_earlier_unfinished_found_under_finished(tmp_path):
    path = _write(tmp_path / "t.jsonl",
                  [_call("t1", name="Write"), _call("t2"), _result("t2")])
    assert _extract_pending_tool(path)["name"] == "Write"


def test_pending_result_of_other_call_does_not_hide_it(tmp_path):
    path = _write(tmp_path / "t.jsonl", [_call("t1"), _result("t0")])
    assert _extract_pending_tool(path)["name"] == "Bash"


def test_pending_call_at_tenth_line_from_end_found(tmp_path):
    path = _write(tmp_path / "t.jsonl", [_call("t1")] + _filler(9))
    assert _extract_pending_tool(path) is not None


def test_pending_call_at_eleventh_line_from_end_not_found(tmp_path):
    path = _write(tmp_path / "t.jsonl", [_call("t1")] + _filler(10))
    assert _extract_pending_tool(path) is None


def test_pending_missing_file_is_none(tmp_path):
    assert _extract_pending_tool(str(tmp_path / "absent.jsonl")) is None
