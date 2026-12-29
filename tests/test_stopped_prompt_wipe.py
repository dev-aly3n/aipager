"""A stopped prompt Claude Code put back into its input box is wiped there.

Measured with 2.1.358 (release harness test_97): a prompt stopped before
any answer is back in the box within 0.1 s and nothing follows it in the
transcript; otherwise the interrupt marker or the answer does, and the box
keeps what a person had there. So only a Telegram prompt nothing followed is
wiped, a draft never is.
"""

from __future__ import annotations

import json

import pytest

from aipager import transcript
from aipager.bot import session_ops
from aipager.bot.session_ops import SessionOpsMixin
from aipager.dtach import inject
from aipager.state import Status, TrackedSession

NAME = "claude-boxdev"
KILL = b"\x15" * inject.DISCARD_KILL_BATCH
PROMPT = {"type": "user", "message": {"role": "user", "content": "[via Telegram · @bob]\nrm it"}}
MARKER = {"type": "user", "message": {"role": "user", "content": [
    {"type": "text", "text": "[Request interrupted by user]"}]}}
ANSWER = {"type": "assistant", "message": {"role": "assistant", "content": [
    {"type": "text", "text": "some words"}]}}
RESULT = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}
META = {"type": "user", "isMeta": True, "message": {"role": "user", "content": "x"}}
OTHER = {"type": "last-prompt", "lastPrompt": "x"}


def _file(tmp_path, *entries):
    p = tmp_path / "t.jsonl"
    p.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(p)


@pytest.fixture
def writes(monkeypatch):
    """Every write to the terminal (the dtach seam), and no waiting."""
    out: list[bytes] = []

    async def run(args, stdin=b"", timeout=5):
        out.append(bytes(stdin))
        return True, ""

    async def none(_d):
        return None
    monkeypatch.setattr(inject, "_run", run)
    monkeypatch.setattr(inject, "_key_gap_sleep", none)
    monkeypatch.setattr(inject, "_gate_sleep", none)
    monkeypatch.setattr(session_ops, "_sleep", none)
    return out


@pytest.fixture
def stop(run_async, monkeypatch):
    """Stop's keys into a working session, and everything it leaves running."""
    def go(path, *, origin="telegram", held=(), during=None, status=Status.BUSY):
        sess = TrackedSession(name=NAME, label="dev", status=status)
        sess.transcript_path = path
        sess.last_prompt_origin = origin
        tasks = []
        monkeypatch.setattr(session_ops, "_spawn", tasks.append)

        async def scenario():
            await SessionOpsMixin._send_stop_keys(object.__new__(SessionOpsMixin), sess,
                                                  list(held), 0)
            if during is not None:
                await during()
            for t in tasks:
                await t
        run_async(scenario())
        return sess
    return go


# ---- what the transcript says -----------------------------------------------------

@pytest.mark.parametrize("entries,said", [
    ([PROMPT], True), ([ANSWER, PROMPT, META, OTHER], True), ([PROMPT, MARKER], False),
    ([PROMPT, ANSWER], False), ([PROMPT, ANSWER, RESULT], False), ([MARKER, PROMPT], True),
    ([PROMPT, {**ANSWER, "isSidechain": True}], True), ([], None), ([OTHER], None)])
def test_whether_a_prompt_was_left_unanswered(tmp_path, entries, said):
    assert transcript.prompt_unanswered(_file(tmp_path, *entries)) is said


@pytest.mark.parametrize("path", ["", "/nonexistent/x.jsonl"])
def test_no_transcript_says_nothing(path):
    assert transcript.prompt_unanswered(path) is None
    # Only a new conversation's first prompt, stopped before it was written.
    assert transcript.prompt_unanswered(path, 1.0) is (True if path else None)


@pytest.mark.parametrize("entry", [ANSWER, MARKER, RESULT])
def test_a_prompt_stopped_at_once_is_never_written(tmp_path, entry):
    """The newest entry is then the turn before's."""
    path = _file(tmp_path, {**entry, "timestamp": "2026-12-29T12:00:00.000Z"})
    at = 1798545600.0        # the same moment
    assert transcript.prompt_unanswered(path, at + 5) is True
    assert transcript.prompt_unanswered(path, at - 5) is False
    assert transcript.prompt_unanswered(path) is False


# ---- Stop -------------------------------------------------------------------------

def test_a_prompt_put_back_is_wiped_with_ctrl_u_only(tmp_path, writes, stop):
    stop(_file(tmp_path, PROMPT))
    assert writes[:2] == [b"\x1b", b"\x1b"]
    assert writes[2:] and set(writes[2:]) == {KILL}
    assert inject._PENDING_WIPE == {}


def test_a_prompt_stopped_at_once_is_wiped_too(tmp_path, writes, stop, run_async):
    run_async(inject.send_text_and_enter(NAME, "[via Telegram · @bob]\nrm it"))
    writes.clear()
    stop(_file(tmp_path, {**ANSWER, "timestamp": "2026-01-01T00:00:00.000Z"}))
    assert writes[:2] == [b"\x1b", b"\x1b"] and set(writes[2:]) == {KILL}


@pytest.mark.parametrize("entries", [[PROMPT, MARKER], [PROMPT, ANSWER], [PROMPT, ANSWER, RESULT],
                                     [OTHER]])
def test_a_persons_draft_is_never_wiped(tmp_path, writes, stop, run_async, entries):
    stop(_file(tmp_path, *entries))
    assert writes == [b"\x1b", b"\x1b"]
    writes.clear()
    assert run_async(inject.send_text_and_enter(NAME, "next")) is True
    assert writes == [b"next", b"\r"]


def test_a_prompt_typed_at_the_terminal_is_left_to_the_person_there(tmp_path, writes, stop):
    stop(_file(tmp_path, PROMPT), origin="terminal")
    assert writes == [b"\x1b", b"\x1b"]
    assert inject._PENDING_WIPE == {}


def test_a_message_sent_at_once_wipes_the_box_first(tmp_path, writes, stop):
    async def during():
        assert await inject.send_text_and_enter(NAME, "next") is True
    stop(_file(tmp_path, PROMPT), during=during)
    assert writes[-2:] == [b"next", b"\r"]
    assert KILL in writes[2:-2] and set(writes[2:-2]) == {KILL}


def test_nothing_is_typed_into_a_dialog_and_the_next_prompt_wipes(tmp_path, writes, stop,
                                                                  run_async):
    inject.set_dialog_probe(lambda _n: True)
    stop(_file(tmp_path, PROMPT))
    assert writes == [b"\x1b", b"\x1b"]
    inject.set_dialog_probe(None)
    writes.clear()
    assert run_async(inject.send_text_and_enter(NAME, "next")) is True
    assert writes[0] == KILL and writes[-2:] == [b"next", b"\r"]


def test_an_open_dialog_on_claudes_record_stops_the_wipe(tmp_path, writes, stop):
    async def shows(_n):
        return True
    inject.set_record_probe(shows)
    stop(_file(tmp_path, PROMPT))
    assert writes == [b"\x1b", b"\x1b"]


def test_a_session_whose_turn_is_over_gets_no_key_and_no_wipe(tmp_path, writes, stop):
    stop(_file(tmp_path, PROMPT), status=Status.IDLE)
    assert writes == []
    assert inject._PENDING_WIPE == {}


# ---- how much is wiped -------------------------------------------------------------

def test_the_longest_prompt_typed_lately_is_covered(writes, run_async):
    assert inject.put_back_chars(NAME) == inject._UNKNOWN_PUT_BACK_CHARS >= 4096 + 200
    run_async(inject.send_text_and_enter(NAME, "x" * 3000))
    run_async(inject.send_text_and_enter(NAME, "short"))
    assert inject.put_back_chars(NAME) == 3000
    writes.clear()
    inject.request_put_back_wipe(NAME)
    assert run_async(inject.wipe_now(NAME)) is True
    assert len(b"".join(writes)) >= 3000


def test_queued_messages_and_the_stopped_prompt_are_wiped_together(tmp_path, writes, stop,
                                                                   run_async):
    run_async(inject.send_text_and_enter(NAME, "x" * 3000))
    writes.clear()
    stop(_file(tmp_path, PROMPT), held=[{"body": "queued"}])
    assert b"".join(writes).count(b"\x15") >= 3000


def test_a_wipe_due_for_another_reason_is_not_withdrawn(tmp_path, writes, stop):
    """A prompt a dialog stopped half typed is in the box, whatever the
    transcript says of the turn before."""
    inject._stopped_while_typing(NAME, 200)
    stop(_file(tmp_path, PROMPT, MARKER))
    assert inject._PENDING_WIPE[NAME] >= 200
    inject.cancel_put_back_wipe(NAME)
    assert inject._PENDING_WIPE[NAME] >= 200


def test_a_new_claude_starts_with_nothing_due(run_async):
    inject.request_put_back_wipe(NAME)
    inject._TYPED_LENGTHS[NAME] = inject.deque([5])
    inject._TYPED_AT[NAME] = 1.0
    inject._forget_box(NAME)
    assert not inject.put_back_wipe_due(NAME) and inject._PENDING_WIPE == {}
    assert inject.last_typed_at(NAME) is None
    assert inject.put_back_chars(NAME) == inject._UNKNOWN_PUT_BACK_CHARS
