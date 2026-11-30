"""Claude Code's held message from another session, the reading side
(aipager/peer_hold.py): the Notification it is told by, the transcript line
that names the sender and quotes the message, the line that says it went to
Claude, and aipager's own name for the sender (only on a verified pid that
matches exactly one live session aipager runs)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from aipager import peer_hold
from aipager.state import SessionRegistry, Status

DASH = chr(0x2014)
AT = 1_796_053_032.968


def held_content(*, address="uds:/tmp/cc-socks/4200.sock", pid="4200", name="proj-fb",
                 body="peer body one") -> str:
    head = f"Held peer message {DASH} from {address}"
    if pid is not None:
        head += f" [verified pid {pid}]"
    if name is not None:
        head += f" (peer claims name: {name})"
    tail = (f"; preview: «{body}» {DASH} not delivered to Claude (1 held). "
            "The sending session's permission mode class doesn't match this "
            "session's. Review it below, or set \"crossSessionInbound\" to \"accept\".")
    return head + tail


def stamp(at: float) -> str:
    dt = datetime.fromtimestamp(at, timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def write(path, *entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return str(path)


def held_line(at=AT, **kw):
    return {"type": "system", "subtype": "informational", "isMeta": False,
            "level": "warning", "content": held_content(**kw), "timestamp": stamp(at)}


# ---- the Notification ------------------------------------------------------------

def test_notice_text_is_claude_codes():
    assert peer_hold.PEER_NOTICE_TEXT == "A message from another session needs your approval"
    assert peer_hold.is_peer_notice("A message from another session needs your approval")
    assert peer_hold.is_peer_notice("  A message from another session needs your approval\n")


@pytest.mark.parametrize("message", [
    "Claude needs your permission to use Bash",
    "A message from another session needs your approval please",
    "", None, 3,
])
def test_other_notices_are_not_it(message):
    assert not peer_hold.is_peer_notice(message)


# ---- G34: the held line ----------------------------------------------------------

def test_parse_held_line_full():
    got = peer_hold.parse_held_line(held_content())
    assert got == {"address": "uds:/tmp/cc-socks/4200.sock", "verified_pid": 4200,
                   "claimed_name": "proj-fb", "preview": "peer body one"}


def test_parse_held_line_no_name():
    got = peer_hold.parse_held_line(held_content(name=None))
    assert got == {"address": "uds:/tmp/cc-socks/4200.sock", "verified_pid": 4200,
                   "claimed_name": "", "preview": "peer body one"}


def test_parse_held_line_no_pid():
    got = peer_hold.parse_held_line(held_content(pid=None))
    assert got["verified_pid"] is None
    assert got["claimed_name"] == "proj-fb"
    assert got["address"] == "uds:/tmp/cc-socks/4200.sock"


def test_parse_held_line_guillemets_in_body():
    body = f"use «quotes» {DASH} and keep going"
    got = peer_hold.parse_held_line(held_content(body=body))
    assert got["preview"] == body
    # A name in the body is not the sender's.
    got = peer_hold.parse_held_line(held_content(body="(peer claims name: evil)",
                                                 name="proj-fb"))
    assert got["claimed_name"] == "proj-fb"
    assert got["preview"] == "(peer claims name: evil)"


def test_parse_held_line_truncated():
    content = held_content(body="x" * 50)
    cut = content[:content.index("x" * 50) + 20]       # no closing guillemet
    got = peer_hold.parse_held_line(cut)
    assert got["preview"] == "x" * 20
    long = peer_hold.parse_held_line(held_content(body="y" * 2000, name="n" * 300))
    assert len(long["preview"]) == peer_hold.PREVIEW_MAX
    assert long["preview"].endswith("…")
    assert len(long["claimed_name"]) == peer_hold.NAME_MAX


@pytest.mark.parametrize("content", [
    None, 7, "", "Released 1 held cross-session message to Claude's queue (you approved it).",
    "held peer message from somewhere",
])
def test_parse_held_line_not_one(content):
    assert peer_hold.parse_held_line(content) is None


def test_parse_held_line_bare_prefix_is_empty():
    """Every key is there, empty, when the line has none of them
    (entrypoints.md)."""
    assert peer_hold.parse_held_line("Held peer message") == {
        "address": "", "verified_pid": None, "claimed_name": "", "preview": ""}


# ---- find_held: the window --------------------------------------------------------

def test_find_held_in_window(tmp_path):
    path = write(tmp_path / "t.jsonl", {"type": "user", "timestamp": stamp(AT - 30)},
                 held_line(AT + 0.04, body="newest"))
    assert peer_hold.find_held(path, AT)["preview"] == "newest"


@pytest.mark.parametrize("offset,found", [
    (-peer_hold.HELD_LINE_BEFORE - 0.01, False), (-peer_hold.HELD_LINE_BEFORE, True),
    (peer_hold.HELD_LINE_AFTER, True), (peer_hold.HELD_LINE_AFTER + 0.01, False),
], ids=["too-old", "oldest", "newest", "too-new"])
def test_find_held_window_edges(tmp_path, offset, found):
    path = write(tmp_path / "t.jsonl", held_line(AT + offset))
    assert (peer_hold.find_held(path, AT) is not None) is found


def test_find_held_newest_match(tmp_path):
    path = write(tmp_path / "t.jsonl", held_line(AT - 60, body="old one"),
                 held_line(AT + 0.01, body="this one"))
    assert peer_hold.find_held(path, AT)["preview"] == "this one"


def test_find_held_needs_a_system_line(tmp_path):
    user = {"type": "user", "content": held_content(), "timestamp": stamp(AT)}
    path = write(tmp_path / "t.jsonl", user)
    assert peer_hold.find_held(path, AT) is None


@pytest.mark.parametrize("path,at", [("", AT), (None, AT), ("/nonexistent/t.jsonl", AT),
                                     ("x", None), ("x", True)])
def test_find_held_never_raises(path, at):
    assert peer_hold.find_held(path, at) is None


# ---- find_released ----------------------------------------------------------------

def released_line(at):
    return {"type": "system", "subtype": "informational",
            "content": "Released 1 held cross-session message to Claude's queue "
                       "(you approved it).", "timestamp": stamp(at)}


def enqueue_line(at):
    return {"type": "queue-operation", "operation": "enqueue",
            "content": "<cross-session-message from=\"uds:/tmp/cc-socks/4200.sock\" "
                       "from-name=\"proj-fb\">\nhi\n</cross-session-message>",
            "timestamp": stamp(at)}


def test_find_released_line(tmp_path):
    path = write(tmp_path / "t.jsonl", held_line(AT), released_line(AT + 0.8))
    assert peer_hold.find_released(path, AT) is True
    several = {**released_line(AT + 0.8),
               "content": "Released 2 held cross-session messages to Claude's queue."}
    path = write(tmp_path / "t2.jsonl", held_line(AT), several)
    assert peer_hold.find_released(path, AT) is True


def test_find_released_enqueue(tmp_path):
    path = write(tmp_path / "t.jsonl", held_line(AT), enqueue_line(AT + 0.8))
    assert peer_hold.find_released(path, AT) is True


def test_find_released_not_an_earlier_opening(tmp_path):
    path = write(tmp_path / "t.jsonl", released_line(AT - 30), enqueue_line(AT - 30),
                 held_line(AT))
    assert peer_hold.find_released(path, AT) is False


def test_find_released_needs_the_right_line(tmp_path):
    other = {"type": "user", "content": "Released 3 things", "timestamp": stamp(AT + 1)}
    # A system line that releases something else is not the held message's.
    not_held = {"type": "system", "subtype": "informational",
                "content": "Released 1 queued prompt to Claude.", "timestamp": stamp(AT + 1)}
    dequeue = {**enqueue_line(AT + 1), "operation": "dequeue"}
    path = write(tmp_path / "t.jsonl", held_line(AT), other, dequeue, not_held)
    assert peer_hold.find_released(path, AT) is False
    assert peer_hold.find_released("", AT) is False
    assert peer_hold.find_released(path, None) is False


# ---- G27: aipager's name for the sender --------------------------------------------

@pytest.fixture
def reg():
    registry = SessionRegistry()
    receiver = registry.get_or_create("claude-backend")
    receiver.claude_pid = 4100
    sender = registry.get_or_create("claude-frontend")
    sender.claude_pid = 4200
    registry.transition("claude-frontend", Status.BUSY)
    return registry, receiver, sender


def test_sender_label_match(reg):
    registry, receiver, sender = reg
    assert peer_hold.sender_session(registry, receiver, 4200) is sender


def test_sender_label_gone(reg):
    """An ended session that still carries its old claude's pid (its end
    clears the pid; a record read back from disk may not)."""
    registry, receiver, sender = reg
    sender.status = Status.GONE
    assert sender.claude_pid == 4200
    assert peer_hold.sender_session(registry, receiver, 4200) is None


def test_sender_label_receiver(reg):
    registry, receiver, _sender = reg
    assert peer_hold.sender_session(registry, receiver, 4100) is None


def test_sender_label_two_matches(reg):
    registry, receiver, _sender = reg
    twin = registry.get_or_create("claude-twin")
    twin.claude_pid = 4200
    assert peer_hold.sender_session(registry, receiver, 4200) is None


@pytest.mark.parametrize("pid", [None, 0, -1, True, "4200", 9999])
def test_sender_label_none(reg, pid):
    registry, receiver, _sender = reg
    assert peer_hold.sender_session(registry, receiver, pid) is None
