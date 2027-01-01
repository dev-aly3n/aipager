"""The scans that decide a turn's rights, on lines the bounded reader cannot
give whole (roadmap 8.175, review 1 of huge-transcripts).

A line the reader could not give whole (too long even thinned and no tool
result, or no JSON after an image was dropped from it) may have been input
from outside the session: before the thing a scan looks for is found, it
gives the strictest answer, never "go on". An ordinary screenshot line of
the owner's own turn is thinned, read, and changes nothing; nor does a line
that is broken in the file itself, as before.
"""

from __future__ import annotations

import base64
import json
import os

import pytest

from aipager import transcript_io
from aipager.dtach import enforce

OWN = {"parentUuid": None, "isSidechain": False, "promptId": "p1", "type": "user",
       "message": {"role": "user", "content": "[via Telegram · @owner]\nhello"}}
ANSWER = {"parentUuid": "u1", "isSidechain": False, "message": {
    "model": "m", "id": "msg_1", "type": "message", "role": "assistant",
    "content": [{"type": "text", "text": "ok"}]}, "type": "assistant"}


def _peer(text):
    return {"parentUuid": "u2", "isSidechain": False, "type": "user",
            "origin": {"kind": "peer", "from": "other"},
            "message": {"role": "user", "content": text}}


def _write(path, lines, tail=b""):
    with open(path, "wb") as f:
        for line in lines:
            f.write(line if isinstance(line, bytes) else
                    json.dumps(line, ensure_ascii=False, separators=(",", ":")).encode())
            f.write(b"\n")
        f.write(tail)


def _scans(path):
    enforce._SCAN_CACHE.clear()
    return {"origin": enforce._origin_from_transcript(str(path)),
            "telegram_in_turn": enforce.telegram_in_turn(str(path)),
            "blocked": enforce._turn_already_blocked(str(path)),
            "typed": enforce._typed_by_a_person(str(path))}


STRICT = {"origin": "foreign", "telegram_in_turn": True, "blocked": True, "typed": False}


@pytest.fixture
def small_bound(monkeypatch):
    monkeypatch.setattr(transcript_io, "LINE_MAX_BYTES", 200_000)


def test_a_short_message_from_another_session_is_the_peers(tmp_path):
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, ANSWER, _peer("hi")])
    assert _scans(p)["origin"] == "peer"


def test_a_long_message_with_an_escape_before_letters_is_still_the_peers(tmp_path):
    """Review 1's first probe: ``\\n`` then 1100 letters once lost its
    ``n``, the line was no JSON, and the owner's prompt counted."""
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, ANSWER, _peer("please\n" + "A" * 1100 + " do it " + "x " * 35_000)])
    assert _scans(p)["origin"] == "peer"


def test_a_message_too_long_to_read_gives_the_strictest_answers(tmp_path, small_bound):
    """Review 1's second probe, with the bound made small: a peer message
    longer than the bound is not passed over."""
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, ANSWER, _peer("word " * 60_000)])
    assert _scans(p) == STRICT


TERMINAL = {**OWN, "message": {"role": "user", "content": "typed in the terminal"}}


def test_an_unreadable_line_in_a_terminal_turn_gets_it_checked(tmp_path, small_bound):
    """telegram_in_turn: False for a turn typed in the terminal, True (checked)
    once a line before its prompt could not be read."""
    p = tmp_path / "t.jsonl"
    _write(p, [TERMINAL, ANSWER])
    assert _scans(p)["telegram_in_turn"] is False
    _write(p, [TERMINAL, ANSWER, _peer("word " * 60_000)])
    assert _scans(p)["telegram_in_turn"] is True


def test_a_line_the_reader_broke_gives_the_strictest_answers(
        tmp_path, monkeypatch, small_bound):
    """Dropping an image leaves valid JSON; should it ever not, the line is
    not passed over."""
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, ANSWER, _peer([_image(400_000), {"type": "text", "text": "hi"}]), ANSWER])
    assert _scans(p)["origin"] == "peer"
    real = transcript_io._thin_span
    monkeypatch.setattr(transcript_io, "_thin_span", lambda *a: real(*a)[:-5])
    assert _scans(p) == STRICT
    rows = enforce._turn_rows(str(p), 0, p.stat().st_size)
    assert [what for _at, _end, what, _e, _r in rows][1] == "unreadable"


def test_a_line_broken_in_the_file_never_stops_the_owners_turn(tmp_path):
    """A half-written line (a crash) was always passed over: it is no input,
    and the owner's turn goes on."""
    p = tmp_path / "t.jsonl"
    broken = json.dumps(_result("x"), separators=(",", ":")).encode()[:-5]
    _write(p, [OWN, ANSWER, broken, ANSWER])
    got = _scans(p)
    assert (got["origin"], got["telegram_in_turn"], got["blocked"]) == ("telegram", True, False)
    rows = enforce._turn_rows(str(p), 0, p.stat().st_size)
    assert "unreadable" not in [what for _at, _end, what, _e, _r in rows]


def test_the_last_line_still_being_written_changes_nothing(tmp_path):
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, ANSWER], tail=b'{"type":"user","message":{"role":"user","content":"[via')
    assert _scans(p)["origin"] == "telegram"
    assert _scans(p)["blocked"] is False


def test_the_owners_turn_alone_is_the_owners(tmp_path):
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, ANSWER])
    got = _scans(p)
    assert (got["origin"], got["telegram_in_turn"], got["blocked"]) == ("telegram", True, False)


def _b64(n):
    return base64.b64encode(os.urandom(n * 3 // 4 + 3)).decode()[:n]


def _result(content, **extra):
    return {"parentUuid": "u9", "isSidechain": False, "promptId": "p1", "type": "user",
            "message": {"role": "user", "content": [{"tool_use_id": "toolu_1",
                                                     "type": "tool_result", "content": content}]},
            **extra}


def _image(n, media="image/png"):
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": _b64(n)}}


def _call(name="Screenshot", **inp):
    return {"parentUuid": "u8", "isSidechain": False, "message": {
        "model": "m", "id": "msg_2", "type": "message", "role": "assistant",
        "content": [{"type": "tool_use", "id": "toolu_1", "name": name, "input": inp}]},
        "type": "assistant"}


MB = 1024 * 1024

#: What an owner's turn full of screenshots writes, in the shapes Claude Code
#: writes them (measured on this machine's transcripts): each must leave the
#: turn the owner's.
SHAPES = {
    "image_in_result_list": lambda: [_call(), _result([_image(2 * MB)])],
    "image_and_text_in_result": lambda: [_call(), _result([_image(MB), {"type": "text",
                                                                          "text": "shot"}])],
    "two_images": lambda: [_call(), _result([_image(MB), _image(MB, "image/jpeg")])],
    "jpeg_10mb": lambda: [_call(), _result([_image(10 * MB, "image/jpeg")])],
    "image_with_tool_use_result": lambda: [_call(), _result([_image(MB)], toolUseResult={
        "type": "image", "file": {"base64": _b64(MB), "type": "image/png"}})],
    "no_prompt_id": lambda: [_call(), {k: v for k, v in _result([_image(MB)]).items()
                                       if k != "promptId"}],
    "sidechain_agent_image": lambda: [{**_result([_image(MB)]), "isSidechain": True}],
    "text_result_over_the_bound": lambda: [_call("Bash", command="cat log"),
                                           _result("line of log\n" * 30_000)],
    "image_in_a_prompt_of_the_owner": lambda: [],
    "attachment_line": lambda: [{"parentUuid": "u7", "isSidechain": False, "attachment": {
        "type": "file", "filename": "x.png", "content": _b64(MB)}, "type": "attachment"}],
    "queue_operation": lambda: [{"type": "queue-operation", "operation": "dequeue",
                                 "timestamp": "2027-01-01T00:00:00Z", "sessionId": "s"}],
    "assistant_long_text": lambda: [{**ANSWER, "message": {**ANSWER["message"], "content": [
        {"type": "text", "text": "word " * 20_000}]}}],
    "write_of_a_base64_file": lambda: [_call("Write", file_path="/tmp/x.b64",
                                             content=_b64(2 * MB)), _result("ok")],
    "many_small_shots": lambda: [x for _ in range(20) for x in (_call(),
                                                               _result([_image(80_000)]))],
    "system_line": lambda: [{"parentUuid": "u6", "isSidechain": False, "type": "system",
                             "subtype": "informational", "content": "x " * 40_000}],
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_an_owners_turn_with_big_lines_stays_the_owners(tmp_path, shape, small_bound):
    p = tmp_path / "t.jsonl"
    own = OWN
    if shape == "image_in_a_prompt_of_the_owner":
        own = {**OWN, "message": {"role": "user", "content": [
            _image(2 * MB), {"type": "text", "text": "[via Telegram · @owner]\nlook"}]}}
    _write(p, [own, *SHAPES[shape](), ANSWER])
    got = _scans(p)
    assert (got["origin"], got["telegram_in_turn"], got["blocked"]) == ("telegram", True, False)


def _rows(monkeypatch, rows):
    def fake(path, start, size):
        yield from rows
    monkeypatch.setattr(enforce, "_turn_rows", fake)


UNREADABLE_ROW = (10, 20, "unreadable", None, transcript_io.UNREADABLE)


def test_an_unreadable_row_leaves_a_notices_rules_standing(monkeypatch, tmp_path):
    from aipager.idle_notice import text_sha
    p = tmp_path / "t.jsonl"
    p.write_text("{}\n")
    stop = {"type": "user", "message": {"role": "user",
                                        "content": "[Request interrupted by user]"}}
    notice = {"type": "user", "message": {"role": "user", "content": "the notice"}}
    mark = {"shas": [text_sha("the notice")], "start": 0, "next": True}
    monkeypatch.setattr(enforce, "_own_row_before", lambda *a: 0)
    rows = [(30, 40, "turn_end", stop, b""), (20, 29, "user", notice, b"")]
    _rows(monkeypatch, rows)
    assert enforce._notice_over(str(p), mark) is True      # what it says when all is read
    _rows(monkeypatch, [rows[0], UNREADABLE_ROW, rows[1]])
    assert enforce._notice_over(str(p), mark) is False


def test_an_unreadable_row_proves_no_own_turn(monkeypatch, tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text("{}\n")
    _rows(monkeypatch, [UNREADABLE_ROW])
    monkeypatch.setattr(enforce, "queued_records", lambda snap: [{"sha": "s"}])
    assert enforce._queued_turn(str(p), {"turn_start_size": 0}, "toolu_1") == (None, True)


def test_an_unreadable_row_counts_as_a_continuation_that_narrows(monkeypatch, tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text("{}\n")
    _rows(monkeypatch, [UNREADABLE_ROW])
    assert enforce._later_continuations(str(p), {"reports_from": 0}) == [
        enforce._TASK_NOTIFICATION_PREFIX]


def test_the_rows_say_which_line_could_not_be_read(tmp_path, small_bound):
    p = tmp_path / "t.jsonl"
    _write(p, [OWN, _peer("word " * 60_000), b'{"type":"user","message":{"role":"us', ANSWER],
           tail=b'{"type":"user","message":{"role":"user","content":"[via')
    size = p.stat().st_size
    whats = [what for _a, _e, what, _en, _r in enforce._turn_rows(str(p), 0, size)]
    assert whats == ["assistant", "unreadable", "user"]     # the broken one is passed over


def test_the_scans_before_a_tool_call_look_through_no_ordinary_line(tmp_path, monkeypatch):
    """They run before every tool call: a line under the bound is taken as
    it is (thinning it made a turn of long outputs ten times slower), a
    longer one is thinned."""
    p = tmp_path / "t.jsonl"
    calls = []
    real = transcript_io._long_line
    monkeypatch.setattr(transcript_io, "_long_line",
                        lambda *a: calls.append(a) or real(*a))
    _write(p, [OWN, _call(), _result("word " * 200_000), _call(), _result([_image(3 * MB)]), ANSWER])
    assert _scans(p)["origin"] == "telegram"
    list(enforce._turn_rows(str(p), 0, p.stat().st_size))
    assert calls == []
    _write(p, [OWN, _call(), _result([_image(9 * MB)]), ANSWER])
    assert _scans(p)["origin"] == "telegram" and calls


@pytest.mark.parametrize("text, kept", [
    ('x"' + "A" * 5000, True),                  # no value opens there
    ("A" * 3 * transcript_io.CHUNK_BYTES, True),        # a run with no quote, over chunks
    ('{"k":"' + "A" * 3 * transcript_io.CHUNK_BYTES + '"}', False),
    (" " * (transcript_io.CHUNK_BYTES - 6) + '{"k":"' + "A" * 5000 + '"}', False),  # quote ends a chunk
    (" " * (transcript_io.CHUNK_BYTES - 5) + '{"k":"' + "A" * 5000 + '"}', False),
    (" " * (transcript_io.CHUNK_BYTES - 500) + '{"k":"' + "A" * 1100 + '"}', False),
    (" " * (transcript_io.CHUNK_BYTES - 500) + '{"k":"' + "A" * 1000 + '"}', True)])
def test_a_line_is_thinned_the_same_in_pieces_as_whole(tmp_path, text, kept):
    p = tmp_path / "t.jsonl"
    data = text.encode()
    p.write_bytes(data)
    with open(p, "rb") as fh:
        got = transcript_io._thin_span(fh, 0, len(data))
    assert got == transcript_io.thin(data)
    assert (got == data) is kept


def test_a_long_word_is_not_held_while_its_line_is_read(tmp_path):
    """A base64 run with no quote before it is text: handed on piece by
    piece, so a line of it is given up at the bound, not at its end."""
    p = tmp_path / "t.jsonl"
    with open(p, "wb") as f:
        f.write(b"x " + b"A" * (30 * MB))
    with open(p, "rb") as fh:
        with pytest.raises(transcript_io._TooLong):
            transcript_io._thin_span(fh, 0, p.stat().st_size)
        assert fh.tell() <= transcript_io.LINE_MAX_BYTES + 2 * transcript_io.CHUNK_BYTES
