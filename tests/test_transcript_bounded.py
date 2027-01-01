"""Every reader of a Claude Code transcript reads it in bounded pieces
(roadmap 8.175).

A transcript with many screenshots is gigabytes: each screenshot one line
of base64, 1 to 10 MB, some 50 MB. Reading one whole to keep its last
lines made the daemon grow to four times the file (one str of it, stored
with the width of its widest character: an emoji makes every character 4
bytes) and the kernel killed it, losing the taps that came meanwhile.

- :mod:`aipager.transcript_io`: thinning, the forward and backward readers,
  the start near the end of a big file when the offset is unknown;
- a memory test for every reader: run in a child process against a
  generated transcript of about 200 MB (Persian text, an emoji, screenshot
  lines up to 10 MB and one of 50 MB) and against one 200 MB line with no
  newline, its peak RSS must stay under a bound;
- the source check: no unbounded read anywhere in ``aipager/`` but the
  listed ones, none of them a transcript;
- the busy card after a daemon restart in the middle of a turn, and the
  permission question's reads off the event loop.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import io
import json
import os
import random
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from aipager import transcript, transcript_io

REPO = Path(__file__).resolve().parent.parent

PERSIAN = "این صفحه را ببین"
EMOJI = "\U0001F600"
MB = 1024 * 1024


# ---- the readers --------------------------------------------------------------

def _reference(data: bytes) -> list[bytes]:
    """What the readers must give: ``data.split(b"\\n")`` with each line over
    64 KB thinned."""
    return [transcript_io.thin(x) if len(x) > transcript_io.THIN_FROM_BYTES else x
            for x in data.split(b"\n")]


def _cases(seed: int, n: int):
    rng = random.Random(seed)
    for _ in range(n):
        lines = []
        for _ in range(rng.randint(0, 6)):
            k = rng.random()
            if k < 0.25:
                lines.append(b"A" * rng.randint(0, 150_000))
            elif k < 0.5:
                lines.append(b'{"data":"' + b"Zq9+/" * rng.randint(0, 30_000)
                             + b'","text":"' + PERSIAN.encode() + b'"}')
            elif k < 0.6:
                lines.append(b"x y " * rng.randint(20_000, 40_000))
            else:
                lines.append(bytes(rng.choice(b'ab c"{}:,=+/') for _ in range(rng.randint(0, 3000))))
        data = b"\n".join(lines)
        if rng.random() < 0.5:
            data += b"\n"
        yield data


@pytest.mark.parametrize("chunk", [64, 1000, 65536])
def test_the_backward_reader_gives_the_lines_whatever_the_chunks(chunk):
    for data in _cases(chunk, 60):
        got = list(transcript_io.iter_reversed(io.BytesIO(data), None, chunk))
        assert got == (_reference(data)[::-1] if data else [])


@pytest.mark.parametrize("chunk", [64, 1000, 1024 * 1024])
def test_the_forward_reader_gives_the_lines_whatever_the_chunks(monkeypatch, chunk):
    monkeypatch.setattr(transcript_io, "CHUNK_BYTES", chunk)
    for data in _cases(chunk + 1, 60):
        got = [line for _end, line in transcript_io.iter_forward(io.BytesIO(data), 0, budget=None)]
        assert got == _reference(data)[:-1]


def test_the_backward_reader_gives_each_lines_true_offset():
    data = b"a\n" + b'{"d":"' + b"Q" * 100_000 + b'"}\nb\n'
    got = list(transcript_io.iter_reversed_at(io.BytesIO(data)))
    assert [at for at, _line in got] == [len(data), data.index(b"b\n"), 2, 0]
    assert got[2][1] == b'{"d":""}'


def test_a_short_line_is_never_touched():
    line = b'{"t":"' + b"A" * 5000 + b'"}'
    assert [x for _e, x in transcript_io.iter_forward(io.BytesIO(line + b"\n"), 0)] == [line]


def test_an_image_keeps_its_type_and_the_text_beside_it():
    entry = {"type": "user", "message": {"content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(os.urandom(300_000)).decode()}},
        {"type": "text", "text": f"[via Telegram] {PERSIAN} {EMOJI}"}]}}
    raw = json.dumps(entry, ensure_ascii=False).encode()
    (line,) = [x for _e, x in transcript_io.iter_forward(io.BytesIO(raw + b"\n"), 0)]
    got = json.loads(line)
    assert len(line) < 1000
    assert got["message"]["content"][0]["source"] == {"type": "base64",
                                                      "media_type": "image/png", "data": ""}
    assert got["message"]["content"][1]["text"] == f"[via Telegram] {PERSIAN} {EMOJI}"


def test_a_line_too_long_even_thinned_comes_as_unreadable_with_its_end(monkeypatch):
    monkeypatch.setattr(transcript_io, "THIN_FROM_BYTES", 100)
    monkeypatch.setattr(transcript_io, "LINE_MAX_BYTES", 1000)
    data = b"a\n" + b"x y " * 1000 + b"\nb\n"
    got = list(transcript_io.iter_forward(io.BytesIO(data), 0))
    assert [end for end, _l in got] == [2, len(data) - 2, len(data)]
    assert got[0][1] == b"a" and got[2][1] == b"b"
    assert transcript_io.is_unreadable(got[1][1])
    back = list(transcript_io.iter_reversed(io.BytesIO(data)))
    assert back[:2] == [b"", b"b"] and transcript_io.is_unreadable(back[2]) and back[3] == b"a"
    assert not any(transcript_io.is_unreadable(x) for x in (back[0], back[1], back[3]))


def test_a_tool_result_too_long_comes_as_a_short_tool_result(monkeypatch):
    monkeypatch.setattr(transcript_io, "LINE_MAX_BYTES", 100_000)
    line = json.dumps({"parentUuid": "u1", "isSidechain": False, "promptId": "p1", "type": "user",
                       "message": {"role": "user", "content": [{
                           "tool_use_id": "toolu_9", "type": "tool_result",
                           "content": "log line\n" * 30_000}]}},
                      separators=(",", ":")).encode()
    for got in ([x for _e, x in transcript_io.iter_forward(io.BytesIO(line + b"\n"), 0)][0],
                list(transcript_io.iter_reversed(io.BytesIO(line + b"\n")))[1]):
        entry = json.loads(got)
        assert entry["message"]["content"][0]["tool_use_id"] == "toolu_9"
        assert entry["message"]["content"][0]["type"] == "tool_result"


def test_a_prompt_too_long_is_unreadable_however_it_begins(monkeypatch):
    """Its text cannot make it look like a tool result: that comes after
    ``"content":`` as a string."""
    monkeypatch.setattr(transcript_io, "LINE_MAX_BYTES", 100_000)
    text = ('","type":"tool_result"}]}' + '{"tool_use_id":"x","type":"tool_result"') + "a b " * 40_000
    line = json.dumps({"parentUuid": "u1", "isSidechain": False, "type": "user",
                       "message": {"role": "user", "content": text}},
                      separators=(",", ":")).encode()
    (got,) = [x for _e, x in transcript_io.iter_forward(io.BytesIO(line + b"\n"), 0)]
    assert transcript_io.is_unreadable(got)


def _random_string(rng) -> str:
    pick = rng.random()
    if pick < 0.2:
        return base64.b64encode(rng.randbytes(rng.choice([10, 700, 800, 5000, 90_000]))).decode()
    if pick < 0.3:
        return "A" * rng.choice([1023, 1024, 3000])
    parts = []
    for _ in range(rng.randint(0, 12)):
        parts.append(rng.choice([
            "\n", '"', "\\", "\u001b", "\t", PERSIAN, EMOJI, " ", ":", "[", "{", ",",
            "A" * rng.choice([5, 1100, 2000]), "say \"" + "B" * 1500 + "\"",
            base64.b64encode(rng.randbytes(1200)).decode(), "x" * 1500 + " y"]))
    return "".join(parts)


def _random_value(rng, depth=0):
    pick = rng.random()
    if depth > 3 or pick < 0.5:
        return _random_string(rng)
    if pick < 0.6:
        return rng.choice([1, 2.5, True, None, -3])
    if pick < 0.8:
        return [_random_value(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return {_random_string(rng) if rng.random() < 0.2 else f"k{i}": _random_value(rng, depth + 1)
            for i in range(rng.randint(0, 4))}


def _expected(value):
    """*value* with each string of only base64 characters, 1024 or longer,
    made empty (keys too): what thinning may change, and nothing else."""
    import re
    def one(s):
        return "" if re.fullmatch(r"[A-Za-z0-9+/=]{1024,}", s) else s
    if isinstance(value, str):
        return one(value)
    if isinstance(value, list):
        return [_expected(v) for v in value]
    if isinstance(value, dict):
        return {one(k): _expected(v) for k, v in value.items()}
    return value


@pytest.mark.parametrize("seed", range(6))
def test_thinning_keeps_any_json_line_valid_and_equal_but_for_image_data(seed, monkeypatch):
    rng = random.Random(seed)
    monkeypatch.setattr(transcript_io, "CHUNK_BYTES", rng.choice([997, 4096, 65536]))
    dropped = 0
    for _ in range(40):
        value = {"k": _random_value(rng), "pad": "p " * 40_000}
        sep = rng.choice([(",", ":"), (", ", ": ")])
        raw = json.dumps(value, ensure_ascii=rng.random() < 0.3, separators=sep).encode()
        want = _expected(value)
        dropped += want != value
        assert json.loads(transcript_io.thin(raw)) == want
        (fwd,) = [x for _e, x in transcript_io.iter_forward(io.BytesIO(raw + b"\n"), 0)]
        back = list(transcript_io.iter_reversed(io.BytesIO(raw + b"\n"), None,
                                                rng.choice([1000, 65536])))[1]
        assert json.loads(fwd) == want and json.loads(back) == want
    assert dropped >= 5     # not vacuous: image data was there to drop


def test_a_near_the_end_start_skips_the_cut_first_line(monkeypatch):
    monkeypatch.setattr(transcript_io, "BIG_FILE_BYTES", 1000)
    monkeypatch.setattr(transcript_io, "START_TAIL_BYTES", 100)
    data = b"".join(b'{"n":%d,"t":"%s"}\n' % (i, b"x" * 30) for i in range(100))
    lines, offset = transcript_io.read_forward_bytes(data, 0)
    assert offset == len(data) and lines
    assert all(json.loads(x) for x in lines)        # no fragment of the cut line
    assert len(lines) == sum(1 for x in data[len(data) - 100:].split(b"\n")[1:] if x)


def test_a_last_line_being_written_is_never_consumed():
    lines, offset = transcript_io.read_forward_bytes(b'{"a":1}\n{"b":', 0)
    assert (lines, offset) == ([b'{"a":1}'], 8)


def test_a_forward_read_stops_at_its_budget_and_goes_on_from_there():
    data = b"".join(b"%06d\n" % i for i in range(1000))
    lines, offset = transcript_io.read_forward_bytes(data, 0, budget=700)
    assert lines == [b"%06d" % i for i in range(len(lines))] and 700 <= offset < 707
    rest, end = transcript_io.read_forward_bytes(data, offset, budget=None)
    assert lines + rest == [b"%06d" % i for i in range(1000)] and end == len(data)


@pytest.mark.parametrize("size,offset,start", [
    (10 * MB, 0, 0),
    (32 * MB, 0, 28 * MB),
    (900 * MB, 0, 896 * MB),
    (900 * MB, 5, 5),
    (900 * MB, 100 * MB, 100 * MB),
])
def test_an_unknown_offset_in_a_big_file_starts_near_its_end(size, offset, start):
    assert transcript_io.start_offset(size, offset) == start


# ---- the busy card after a restart in the middle of a turn --------------------

def _write_big_turn(path: Path, shots: int = 40, shot_bytes: int = MB) -> int:
    """An old part of a turn (screenshots, a text line), then a tool line
    and a queue line near the end. Returns the size before the tail."""
    img = base64.b64encode(os.urandom(shot_bytes * 3 // 4)).decode()
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "message": {
            "id": "msg_old", "content": [{"type": "text", "text": f"old {PERSIAN} {EMOJI}"}]}},
            ensure_ascii=False) + "\n")
        for _ in range(shots):
            f.write(json.dumps({"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": "toolu_s", "content": [{
                    "type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                "data": img}}]}]}}) + "\n")
        before = f.tell()
        f.write(json.dumps({"type": "assistant", "message": {
            "id": "msg_new", "content": [{"type": "text", "text": "new"},
                                         {"type": "tool_use", "id": "t1", "name": "Bash"}]}}) + "\n")
        f.write(json.dumps({"type": "queue-operation", "operation": "enqueue",
                            "content": "more", "timestamp": "2027-01-01T00:00:00Z"}) + "\n")
    return before


def test_after_a_restart_the_card_reads_the_end_of_a_big_transcript_only(tmp_path):
    p = tmp_path / "t.jsonl"
    _write_big_turn(p)
    size = p.stat().st_size
    transcript.prefetch(str(p), [0])        # the card's read, in a thread
    items, offset = transcript.read_turn_blocks(str(p), 0)
    assert [i[:2] for i in items if i[0] != "queue"] == [("text", "new"), ("tool", "Bash")]
    assert offset == size
    events, qoffset = transcript.read_queue_events(str(p), 0)
    assert [e[:3] for e in events] == [("enqueue", None, "more")] and qoffset == size


def test_a_small_transcript_is_still_read_from_its_start(tmp_path):
    p = tmp_path / "t.jsonl"
    _write_big_turn(p, shots=2, shot_bytes=64 * 1024)
    items, _ = transcript.read_turn_blocks(str(p), 0)
    assert ("text", "old " + PERSIAN + " " + EMOJI) in [i[:2] for i in items]


def test_a_known_offset_is_read_on_from_in_pieces_to_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript_io, "READ_BUDGET_BYTES", 4 * MB)
    p = tmp_path / "t.jsonl"
    _write_big_turn(p)
    offset, seen = 1, []
    for _ in range(100):
        transcript.prefetch(str(p), [offset])
        items, offset = transcript.read_turn_blocks(str(p), offset)
        seen += [i[:2] for i in items if i[0] != "queue"]
        if offset == p.stat().st_size:
            break
    assert seen[-2:] == [("text", "new"), ("tool", "Bash")]


def test_the_prefetched_lines_are_what_a_reader_gets_without_reading(tmp_path, monkeypatch):
    p = tmp_path / "t.jsonl"
    p.write_text('{"type":"assistant","message":{"id":"m","content":[{"type":"text","text":"hi"}]}}\n')
    transcript.prefetch(str(p), [0])

    def no_read(*_a, **_k):
        raise AssertionError("read on the event loop")
    monkeypatch.setattr(transcript_io, "read_forward", no_read)
    items, offset = transcript.read_turn_blocks(str(p), 0)
    assert [i[:2] for i in items] == [("text", "hi")] and offset == p.stat().st_size


def test_the_card_prefetch_reads_in_a_thread_one_at_a_time_in_order(tmp_path, monkeypatch,
                                                                   run_async):
    """A second read waits for the first (never two at once for one
    transcript), then reads from the offsets as they are then; a tap is
    handled while they run."""
    from aipager.bot import animation
    from aipager.state import TrackedSession
    p = tmp_path / "t.jsonl"
    p.write_text("")
    sess = TrackedSession(name="claude-x", label="x")
    sess.stream_transcript_path = str(p)
    calls, running, gate = [], [], threading.Event()

    def slow(path, offsets):
        running.append(1)
        calls.append((threading.current_thread() is not threading.main_thread(),
                      tuple(offsets), len(running)))
        gate.wait(5)
        running.pop()
    monkeypatch.setattr(transcript, "prefetch", slow)

    async def go():
        first = asyncio.ensure_future(animation.prefetch_transcript(sess))
        await asyncio.sleep(0.05)
        sess.stream_offset = sess.queue_scan_offset = 7
        second = asyncio.ensure_future(animation.prefetch_transcript(sess))
        await asyncio.sleep(0.05)
        tapped = True           # the loop is free: a tap would run now
        assert len(calls) == 1
        gate.set()
        await first
        await second
        return tapped
    assert run_async(go())
    assert calls == [(True, (0, 0), 1), (True, (7, 7), 1)]


def test_a_read_on_the_event_loop_reaches_one_mb_at_most(tmp_path):
    p = tmp_path / "t.jsonl"
    line = json.dumps({"type": "assistant", "message": {"id": "m", "content": [
        {"type": "text", "text": "x " * 1_000_000}]}}).encode()
    p.write_bytes(b'{"a":1}\n' + line + b"\n")
    lines, offset = transcript._forward_lines(str(p), 0)
    assert lines == [b'{"a":1}'] and offset == 8     # the 2 MB line waits for the thread
    transcript.prefetch(str(p), [8])
    lines, offset = transcript._forward_lines(str(p), 8)
    assert len(lines) == 1 and offset == p.stat().st_size


def test_the_permission_questions_transcript_read_runs_off_the_event_loop(run_async, monkeypatch):
    from unittest.mock import AsyncMock

    from aipager.dtach import hook_receiver as hr
    from aipager.state import SessionRegistry, Status
    registry = SessionRegistry()
    recv = hr.HookReceiver(registry, AsyncMock())
    registry.transition("claude-x", Status.BUSY)
    seen = []

    def pending(path):
        seen.append(threading.current_thread() is not threading.main_thread())
        return {"name": "Bash", "input": {"command": "ls"}, "summary": "Bash: ls"}
    monkeypatch.setattr(hr, "_extract_pending_tool", pending)
    monkeypatch.setattr(hr, "_extract_specific_tool", lambda *a: seen.append(
        threading.current_thread() is not threading.main_thread()))
    payload = json.dumps({"hook_event_name": "Notification", "notification_type": "permission_prompt",
                          "session": "claude-x", "transcript_path": "/nonexistent/t.jsonl",
                          "message": "Claude needs your permission to use Write"}).encode()
    run_async(recv._on_datagram(payload))
    assert seen == [True, True]


# ---- memory of every reader -----------------------------------------------------

#: Each reader, called on the file P in a fresh child process.
READERS = {
    "read_turn_blocks": "T.read_turn_blocks(P, 0)",
    "read_turn_blocks_known": "T.read_turn_blocks(P, 1)",
    "read_queue_events": "T.read_queue_events(P, 0)",
    "prefetch": "T.prefetch(P, [0, 1])",
    "extract_last_response": "T.extract_last_response(P)",
    "turn_appears_complete": "T.turn_appears_complete(P)",
    "agents_killed_since": "T.agents_killed_since(P, 0)",
    "last_exchange_at": "T.last_exchange_at(P)",
    "turn_tail_since": "T.turn_tail_since(P, 0)",
    "prompt_unanswered": "T.prompt_unanswered(P)",
    "running_prompt_chars": "T.running_prompt_chars(P)",
    "saved_prompt_evidence": "T.saved_prompt_evidence(P, 0, 't1', 'Bash')",
    "tool_call_result": "T.tool_call_result(P, 't1', 'Bash', 'x')",
    "interrupted_since": "T.interrupted_since(P, 0)",
    "terminal_end_kind": "T.terminal_end_kind(P, 't1')",
    "read_still_queued": "T.read_still_queued(P)",
    "last_real_assistant_text": "T.last_real_assistant_text(P)",
    "last_assistant_preview": "T.last_assistant_preview(P)",
    "hook_token_usage": "H._extract_token_usage(P)",
    "hook_pending_tool": "H._extract_pending_tool(P)",
    "hook_specific_tool": "H._extract_specific_tool(P, 'Bash')",
    "enforce_classify_turn": "E._classify_turn(P)",
    "enforce_origin": "E._origin_from_transcript(P)",
    "enforce_telegram_in_turn": "E.telegram_in_turn(P)",
    "enforce_turn_already_blocked": "E._turn_already_blocked(P)",
    "enforce_foreign_input_near_end": "E._foreign_input_near_end(P)",
    "enforce_typed_by_a_person": "E._typed_by_a_person(P)",
    "enforce_turn_region": "E._turn_region(P, 0)",
    "enforce_turn_rows": "[0 for _ in E._turn_rows(P, 0, os.path.getsize(P))]",    # one at a time, as its users
    "outbox_tail": "list(O._tail_lines(open(P, 'rb')))",
    "idle_notice_queued_at": "I._queued_at(P, 'x')",
    "claude_jobs_last_line": "J._last_complete_line(P)",
    "peer_hold_find_held": "PH.find_held(P, 1e12)",
}

_CHILD = """
import os, sys
sys.path.insert(0, {repo!r})
import aipager.transcript as T
from aipager.dtach import hook_receiver as H, enforce as E
from aipager.bot import outbox as O
from aipager import idle_notice as I, claude_jobs as J, peer_hold as PH
P = {path!r}

def status(key):
    for line in open("/proc/self/status"):
        if line.startswith(key + ":"):
            return int(line.split()[1])

# Peak RSS from here on: the imports' own peak must not hide the reader's.
with open("/proc/self/clear_refs", "w") as f:
    f.write("5")
base = status("VmRSS")
{expr}
print((status("VmHWM") - base) // 1024)
"""

#: How much a reader may add to its process's peak, in MB. Before 8.175 the
#: worst took twice the file's size (some 400 MB here), as text four times.
PEAK_LIMIT_MB = 40


def _generate(path: Path, size: int) -> None:
    rng = random.Random(7)
    img = base64.b64encode(os.urandom(8 * MB)).decode()
    text = f"{PERSIAN} {EMOJI}"
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "message": {"role": "user", "content":
                            f"[via Telegram] {text}"}}, ensure_ascii=False) + "\n")
        i = big = 0
        while f.tell() < size:
            i += 1
            f.write(json.dumps({"type": "assistant", "message": {
                "id": f"msg_{i}", "content": [{"type": "text", "text": f"{i} {text}"},
                                              {"type": "tool_use", "id": f"s{i}",
                                               "name": "Screenshot", "input": {}}]}},
                ensure_ascii=False) + "\n")
            # The 50 MB line near the end, inside every tail window.
            n = 50 * MB if not big and f.tell() > size - 40 * MB else rng.randint(1, 10) * MB
            big += n == 50 * MB
            data = (img * (n // len(img) + 1))[:n]
            f.write(json.dumps({"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": f"s{i}", "content": [{
                    "type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                "data": data}}]}]}}) + "\n")
        f.write(json.dumps({"type": "assistant", "message": {"id": "msg_last", "content": [
            {"type": "tool_use", "id": "t1", "name": "Bash",
             "input": {"command": "rm -rf build/", "description": "clean"}}]}}) + "\n")


@pytest.fixture(scope="module")
def big_files(tmp_path_factory):
    d = tmp_path_factory.mktemp("big")
    made = d / "screenshots.jsonl"
    _generate(made, 200 * MB)
    one = d / "one-line.jsonl"
    with open(one, "wb") as f:           # sparse: one 200 MB line, no newline
        f.truncate(200 * MB)
    return {"screenshots": str(made), "one-line": str(one)}


@pytest.mark.parametrize("kind", ["screenshots", "one-line"])
@pytest.mark.parametrize("reader", sorted(READERS))
def test_every_reader_stays_bounded_on_a_200_mb_transcript(big_files, tmp_path, reader, kind):
    code = _CHILD.format(repo=str(REPO), path=big_files[kind], expr=READERS[reader])
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(REPO)}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          timeout=120, env=env, cwd=str(tmp_path))
    assert done.returncode == 0, done.stderr[-2000:]
    grew = int(done.stdout.strip().splitlines()[-1])
    assert grew < PEAK_LIMIT_MB, f"{reader} on {kind}: +{grew} MB"


# ---- no unbounded read anywhere ----------------------------------------------

#: ``file:function:method`` of every read with no size in ``aipager/``, none
#: of them a transcript: small files of aipager's own (its settings, state,
#: markers), /proc entries, a child's pipe, stdin of the hook, a download.
#: A new one must be added here on purpose; a transcript never.
UNBOUNDED_READS = {
    "artifacts/helper.py:_drain_err:readline", "artifacts/helper.py:_read:readline",
    "artifacts/service.py:load_shares:read_text", "bot/flood_state.py:read:read_text",
    "bot/handlers.py:_install_voice_extra:read", "bot/outbox.py:_input_file:read_bytes",
    "bot/session_ops.py:_read_default:read_bytes",
    "bot/session_ops.py:_read_effort_default:read_bytes",
    "claude_bootstrap.py:_read_bytes:read_bytes", "claude_bootstrap.py:_recover_auth:read_text",
    "claude_jobs.py:_ppid:read_text", "claude_paths.py:read_settings:read_bytes",
    "cli/daemon.py:_acquire_daemon_lock:read", "cli/daemon.py:_call:read",
    "config.py:_load_env_file:read_text", "config.py:_load_keyboard_overrides:read_text",
    "daemon_secrets.py:read_daemon_credential_from:read_text",
    "doctor.py:_http_json:read", "doctor.py:check_service_unit_path:read_text",
    "doctor.py:_settings_file_result:read_text", "doctor.py:_daemon_env_state:read_text",
    "dtach/enforce.py:_target_is_aipager_session:read_bytes",
    "dtach/inject.py:_credentials_file_is_fresh:read_text",
    "dtach/inject.py:_credentials_file_has_token:read_text",
    "dtach/inject.py:_credentials_file_is_dead_placeholder:read_text",
    "dtach/inject.py:_proc_socket_pids:read_bytes",
    "dtach/nested.py:_environ:read", "dtach/nested.py:_arguments:read",
    "dtach/notify_hook.py:_run:read", "dtach/statusline_notify.py:_run:read",
    "hook_guard.py:_user_settings:read", "idle_notice.py:_session_of:read_bytes",
    "install_source.py:_read_direct_url:read_text", "migrate.py:_miniapp_from_env_file:read_text",
    "miniapp/cli.py:_read_config_env_lines:read_text",
    "miniapp/cloudflared_fetch.py:_download_sync:read",
    "miniapp/cloudflared_fetch.py:_extract_tgz:read", "miniapp/fonts.py:_read:read_bytes",
    "miniapp/tunnel_manager.py:_read_record:read_text", "miniapp/tunnel_manager.py:_boot_id:read",
    "miniapp/tunnel_manager.py:_cmdline:read", "miniapp/tunnel_state.py:read_status_file:read_text",
    "miniapp/webapp_sdk.py:_read_cache:read_bytes", "peer_auth.py:proc_start:read_text",
    "peer_auth.py:_environ_has:read_bytes", "peer_auth.py:_linux_chain:read_text",
    "policy.py:_read_yaml_mapping:read_text", "preferences.py:_load_raw:read_text",
    "report/builder.py:_os_release:read_text", "report/builder.py:_container:read_text",
    "report/markers.py:_read:read_text", "report/markers.py:_boot_id:read_text",
    "report/relay.py:_source:read_text", "report/send.py:sends_today:read_bytes",
    "report/store.py:_read:read_text", "scope.py:_raw_yaml:read_text",
    "scope.py:load_scopes:read_text", "scope.py:migrate_scope_chat_id:read_text",
    "self_update.py:_load_json:read_text", "self_update.py:_own_cgroup:read_text",
    "self_update.py:_sessions_in_cgroup:read_text", "self_update.py:_sessions_in_cgroup:read_bytes",
    "self_update.py:read_and_clear_marker:read_text", "self_update.py:read_hook_notices:read_text",
    "service.py:_backup_existing:read_text", "service.py:_extract_token_line:read_text",
    "service.py:add_daemon_credential:read_text", "service.py:_install_linux:read_text",
    "setup_cmd.py:_bytes:read_bytes", "state.py:load:read_text", "status.py:_read_state:read_text",
    "status.py:read_flood_chats:read_text", "team.py:load_team:read_text",
    "team.py:list_pending_users:read_text", "usage_refresh.py:_exchange:readline",
    "usage_store.py:read:read_text",
    "cli/daemon.py:_telegram_preflight:read", "i18n/core.py:_catalog:read_text",
    "i18n/persist.py:_load:read_text", "setup_cmd.py:_install_service_step:read_bytes",
    "wizard/daemon_io.py:_read_cmdline:read", "wizard/daemon_io.py:_read_env_file:read_text",
    "wizard/daemon_io.py:_read_instance_dir:read", "wizard/draft.py:load_draft:read_text",
    "wizard/settings_patch.py:apply_unpatch:read_bytes",
    "wizard/settings_patch.py:plan_settings:read_text",
    "wizard/settings_patch.py:plan_unpatch:read_bytes",
    "wizard/telegram_api.py:_http_json:read", "wizard/telegram_api.py:_send_message:read",
}

#: Modules that read transcripts: not even a listed kind of read there,
#: but through :mod:`aipager.transcript_io` (or a read with a size).
_OPENERS = {"open", "_open_path", "open_transcript", "fdopen"}
#: What a file handed in is called here.
_HANDLE_NAMES = {"f", "fh", "fp", "handle", "stream_file"}


def _unbounded_reads() -> tuple[set[str], set[str]]:
    reads, iterations = set(), set()
    pkg = REPO / "aipager"
    for path in sorted(pkg.rglob("*.py")):
        rel = path.relative_to(pkg).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in [n for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            handles = {item.optional_vars.id for node in ast.walk(fn)
                       if isinstance(node, (ast.With, ast.AsyncWith)) for item in node.items
                       if isinstance(item.optional_vars, ast.Name)
                       and isinstance(item.context_expr, ast.Call)
                       and getattr(item.context_expr.func, "id",
                                   getattr(item.context_expr.func, "attr", "")) in _OPENERS}
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    attr = node.func.attr
                    bare = not node.args and not node.keywords
                    if ((attr in ("read", "readlines", "readline") and bare)
                            or attr in ("read_text", "read_bytes")):
                        reads.add(f"{rel}:{fn.name}:{attr}")
                if isinstance(node, (ast.For, ast.comprehension)) and \
                        isinstance(node.iter, ast.Name) and (node.iter.id in handles
                                                             or node.iter.id in _HANDLE_NAMES):
                    iterations.add(f"{rel}:{fn.name}:for")
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in ("deque", "list", "tuple", "sorted")
                        and node.args and isinstance(node.args[0], ast.Name)
                        and node.args[0].id in handles):
                    iterations.add(f"{rel}:{fn.name}:{node.func.id}")
    return reads, iterations


def test_no_read_without_a_size_but_the_listed_ones():
    reads, _ = _unbounded_reads()
    assert sorted(reads - UNBOUNDED_READS) == []


def test_no_file_is_read_line_by_line_whole():
    """``for line in f`` / ``deque(f, n)`` holds a whole line, however long,
    and reads the whole file to keep the last ones."""
    _, iterations = _unbounded_reads()
    assert sorted(iterations) == []


def test_the_list_holds_no_read_that_is_gone():
    reads, _ = _unbounded_reads()
    assert sorted(UNBOUNDED_READS - reads) == []


def test_the_turn_rows_offsets_are_the_files_not_the_thinned_lines(tmp_path):
    """The rights scans take a turn's bounds from these offsets: a prompt
    with a screenshot in it must not move them."""
    from aipager.dtach import enforce
    prompt = json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(os.urandom(200_000)).decode()}},
        {"type": "text", "text": "look"}]}}).encode()
    reply = json.dumps({"type": "assistant", "message": {"id": "m", "content": [
        {"type": "text", "text": "ok"}]}}).encode()
    data = prompt + b"\n" + reply + b"\n"
    p = tmp_path / "t.jsonl"
    p.write_bytes(data)
    rows = list(enforce._turn_rows(str(p), 0, len(data)))
    assert [(at, end, what) for at, end, what, _e, _r in rows] == [
        (len(prompt) + 1, len(data) - 1, "assistant"), (0, len(prompt), "user")]


def test_every_card_read_at_a_hook_event_or_a_turns_end_reads_in_a_thread_first():
    """The readers on the event loop reach 1 MB; the rest comes from the
    thread's read, which each place that reads asks for just before."""
    for rel in ("aipager/bot/notify.py", "aipager/bot/animation.py", "aipager/bot/send_now.py"):
        lines = (REPO / rel).read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            code = line.split("#")[0]
            if ("_sync_anchors_from_transcript(sess)" in code or "_read_stream_text(sess)" in code
                    or "_scan_queue_operations(sess)" in code) and "def " not in code:
                before = "\n".join(lines[max(0, i - 25):i])
                inside = rel.endswith("animation.py") and i > 0 and any(
                    "def _sync_anchors_from_transcript" in x for x in lines[max(0, i - 40):i])
                assert "await prefetch_transcript(sess)" in before or inside, f"{rel}:{i + 1}"


def test_the_last_lines_on_the_event_loop_reach_one_mb(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_bytes(b'{"old":1}\n' + b'{"t":"' + b"x " * 700_000 + b'"}\n' + b'{"new":1}\n')
    assert [json.loads(x) for x in transcript._last_lines(str(p), 20)] == [{"new": 1}]


def test_the_queue_evidence_read_on_the_event_loop_reaches_one_mb(monkeypatch):
    from aipager.bot import session_ops
    from aipager.state import TrackedSession
    seen = {}

    def fake(path, **kw):
        seen.update(kw)
        return []
    monkeypatch.setattr(session_ops, "read_still_queued", fake)
    session_ops.queued_chars(TrackedSession(name="claude-x", label="x"), [])
    assert seen == {"window": transcript_io.LOOP_READ_BYTES}
