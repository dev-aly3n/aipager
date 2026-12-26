"""Only a refused tool call halts a turn, not text that quotes the words.

On 2026-12-26 a session worked on aipager itself: a test run and a review it
printed held the words "aipager safety policy". A later turn with stricter
rights found them in the transcript, took them for a refusal and halted the
session, and every wake-up after it, although nothing had been refused.
The layouts are Claude Code's own (2.1.300 to 2.1.358).
"""

from __future__ import annotations

import json

import pytest

from aipager.dtach import enforce

LEAD = "PreToolUse:Bash hook error: "
WHY = "aipager safety policy: Bash is in this role's deny_tools"


def _result(text, is_error=None, pieces=False):
    block = {"type": "tool_result", "tool_use_id": "toolu_1",
             "content": [{"type": "text", "text": text}] if pieces else text}
    if is_error is not None:
        block["is_error"] = is_error
    return {"type": "user", "message": {"role": "user", "content": [block]}}


def _halted(tmp_path, *entries):
    path = tmp_path / "t.jsonl"
    prompt = {"type": "user", "message": {"role": "user", "content": "go"}}
    path.write_text("".join(json.dumps(e) + "\n" for e in (prompt, *entries)))
    # Both scans: the ordinary one, and the one of a turn's own bytes (a turn
    # the session woke itself for, a scheduled prompt).
    region = enforce._turn_region(str(path), 0)
    scans = {enforce._turn_already_blocked(str(path)), region["blocked"]}
    assert len(scans) == 1, "the two scans disagree"
    return scans.pop()


@pytest.mark.parametrize("entry", [
    _result(LEAD + WHY, True),
    _result(LEAD + WHY, True, pieces=True),
    _result("PreToolUse:Bash hook error: [other]: no\nPreToolUse:Bash hook error: " + WHY, True),
    _result(LEAD + WHY),
    _result(WHY, True),
    _result(WHY),
    _result("\n " + LEAD + WHY, True),
], ids=["claude-code", "in-pieces", "beside-another-hook", "no-error-flag", "no-lead", "bare",
        "after-a-blank"])
def test_a_refusal_halts_the_turn(tmp_path, entry):
    assert _halted(tmp_path, entry) is True


@pytest.mark.parametrize("entry", [
    _result("1 failed\nPreToolUse:Bash hook error: " + WHY, False),
    _result(LEAD + WHY, False),
    _result(WHY, False),
    _result("# Review\nthis session's own aipager safety policy refused me the shell", False,
            pieces=True),
    _result("Exit code 1\nE  AssertionError: 'aipager safety policy: x'", True),
], ids=["a-test-run", "a-quoted-refusal", "a-printed-reason", "a-page", "a-failed-command"])
def test_text_that_quotes_the_words_does_not(tmp_path, entry):
    assert _halted(tmp_path, entry) is False


def test_a_refusal_beside_quoted_text_still_halts(tmp_path):
    entry = _result("a page about the aipager safety policy", False)
    entry["message"]["content"] += _result(LEAD + WHY, True)["message"]["content"]
    assert _halted(tmp_path, entry, _result("ok", False)) is True
