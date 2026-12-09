"""A transcript path that is a number never reaches ``open``.

``open(123)`` does not fail: it adopts the process's own file descriptor
123 and closes it when the read ends. The readers below take their path
from a hook payload, so a number there would close whatever the process
holds under it (a socket of the daemon's event loop, the hook's stdout
where its decision goes). In the test suite one such call closed a live
event loop's epoll, and the stale owners of that number then closed one
another's descriptors until a loop failed at teardown with EBADF.

Each reader is given the number of a live descriptor of a real transcript
file: the descriptor must still be open on the same file afterwards, and
the reader must answer as it does for a path it cannot read.
"""

from __future__ import annotations

import hashlib
import json
import os

import pytest

from aipager import transcript as tr
from aipager.dtach import enforce
from aipager.dtach import hook_receiver as hr
from aipager.state import SessionRegistry

SHA = hashlib.sha256(b"ls").hexdigest()

_LINES = [
    {"type": "user", "timestamp": "2026-12-09T10:00:00.000Z",
     "message": {"role": "user", "content": "[via Telegram msg=1]\nhello"}},
    {"type": "assistant", "timestamp": "2026-12-09T10:00:01.000Z",
     "message": {"id": "msg_1", "role": "assistant", "content": [
         {"type": "tool_use", "id": "toolu_1", "name": "Bash",
          "input": {"command": "ls"}}]}},
    {"type": "user", "timestamp": "2026-12-09T10:00:02.000Z",
     "message": {"role": "user", "content": [
         {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok",
          "is_error": True}]}},
    {"type": "assistant", "timestamp": "2026-12-09T10:00:03.000Z",
     "message": {"id": "msg_2", "role": "assistant", "content": [
         {"type": "text", "text": "done"}]}},
]

READERS = {
    "extract_last_response_entry": lambda p: tr.extract_last_response_entry(p),
    "extract_last_response_flagged": lambda p: tr.extract_last_response_flagged(p),
    "turn_appears_complete": lambda p: tr.turn_appears_complete(p),
    "agents_killed_since": lambda p: tr.agents_killed_since(p, 0.0),
    "last_exchange_at": lambda p: tr.last_exchange_at(p),
    "turn_tail_since": lambda p: tr.turn_tail_since(p, 0.0),
    "saved_prompt_evidence": lambda p: tr.saved_prompt_evidence(p, 0.0, "toolu_1", "Bash"),
    "tool_call_result": lambda p: tr.tool_call_result(p, "toolu_1", "Bash", SHA),
    "terminal_end_kind": lambda p: tr.terminal_end_kind(p, "toolu_1"),
    "read_turn_blocks": lambda p: tr.read_turn_blocks(p, 0),
    "read_queue_events": lambda p: tr.read_queue_events(p, 0),
    "read_still_queued": lambda p: tr.read_still_queued(p),
    "last_real_assistant_text": lambda p: tr.last_real_assistant_text(p),
    "enforce._classify_turn": lambda p: enforce._classify_turn(p),
    "enforce._turn_already_blocked": lambda p: enforce._turn_already_blocked(p),
    "enforce._typed_by_a_person": lambda p: enforce._typed_by_a_person(p),
    "enforce._foreign_input_near_end": lambda p: enforce._foreign_input_near_end(p),
    "enforce._turn_region": lambda p: enforce._turn_region(p, 0),
    "enforce._own_row_before": lambda p: enforce._own_row_before(p, 1, SHA),
}


@pytest.fixture
def live_fd(tmp_path):
    """The number of a descriptor this test holds open on a real
    transcript, and the (device, inode) it must still point at."""
    path = tmp_path / "held.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in _LINES))
    fd = os.open(path, os.O_RDONLY)
    st = os.fstat(fd)
    ident = (st.st_dev, st.st_ino)
    yield fd, ident
    if _still_held(fd, ident):
        os.close(fd)    # else a reader closed it and the number may be
                        # someone else's now: leave it alone


def _still_held(fd: int, ident) -> bool:
    try:
        st = os.fstat(fd)
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == ident


@pytest.mark.parametrize("name", list(READERS))
def test_a_number_never_closes_the_descriptor_it_names(name, live_fd, tmp_path):
    fd, ident = live_fd
    read = READERS[name]
    unreadable = read(str(tmp_path))       # a directory: open raises OSError
    assert read(fd) == unreadable
    assert _still_held(fd, ident), f"{name} closed descriptor {fd}"


@pytest.mark.parametrize("opener", [tr._open_path, enforce._open_path],
                         ids=["transcript", "enforce"])
def test_the_opener_refuses_a_number_before_open(opener, live_fd):
    fd, ident = live_fd
    with pytest.raises(OSError):
        opener(fd)
    assert _still_held(fd, ident)


@pytest.mark.parametrize("opener", [tr._open_path, enforce._open_path],
                         ids=["transcript", "enforce"])
def test_the_opener_still_opens_a_str_bytes_or_pathlike_path(opener, tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"x\n")
    for p in (str(path), os.fsencode(path), path):
        with opener(p) as fh:
            assert fh.read() == b"x\n"


def test_a_number_as_transcript_path_in_a_datagram_is_not_kept(
        mk_bot, run_async, live_fd, tmp_path):
    fd, ident = live_fd
    bot = mk_bot()
    recv = hr.HookReceiver(bot.registry, bot.notify)
    tp = tmp_path / "s.jsonl"
    tp.write_text("")

    sess = bot.registry.get_or_create("frontend")
    sess.transcript_path = str(tp)
    recv._recent_fingerprints.clear()
    run_async(recv._on_datagram(json.dumps(
        {"session": "frontend", "hook_event_name": "Notification",
         "notification_type": "idle_prompt", "message": "waiting",
         "transcript_path": fd}).encode()))
    assert sess.transcript_path == str(tp)
    assert _still_held(fd, ident)


def test_a_number_as_transcript_path_in_the_state_file_loads_as_no_path(
        tmp_state_file, live_fd):
    fd, ident = live_fd
    tmp_state_file.write_text(json.dumps({"version": 1, "sessions": {
        "claude-frontend": {"name": "claude-frontend", "label": "frontend",
                            "claude_session_id": "abc", "transcript_path": fd},
    }}))
    registry = SessionRegistry()
    registry.load()
    sess = registry.get("claude-frontend")
    assert sess is not None and sess.transcript_path == ""
    assert _still_held(fd, ident)
