"""The Notification fallback reads the transcript in a thread (roadmap 8.175),
so a tap is handled meanwhile. It must never open a second card for a question
that was answered during that read."""

from __future__ import annotations

import pytest

from aipager import claude_jobs
from aipager.dtach import hook_receiver
from aipager.state import Status
from tests.two_prompts_rig import CARD, Rig

NOTE = "Claude needs your permission to use Bash"
FOUND = {"name": "Bash", "input": {"command": "rm -rf build/"}, "summary": "rm -rf build/"}


@pytest.fixture
def rig(mk_bot, monkeypatch, run_async):
    return Rig(mk_bot, monkeypatch, run_async)


def _during_the_read(rig, monkeypatch, *steps):
    """Each of *steps* (a call on the rig) is handled while the transcript is
    read; the list tells how many reads there were."""
    reads, todo = [], list(steps)

    async def to_thread(fn, *args, **kwargs):
        if fn is hook_receiver._extract_pending_tool:
            reads.append(args)
            while todo:
                coros, run = [], rig.run_async
                rig.run_async = coros.append
                try:
                    todo.pop(0)()
                finally:
                    rig.run_async = run
                for coro in coros:
                    await coro
            return dict(FOUND)
        return fn(*args, **kwargs)
    monkeypatch.setattr(claude_jobs, "_to_thread", to_thread)
    return reads


def _came_back(rig):
    rig.hook("PostToolUse", tool_name="Bash", tool_use_id="toolu_p1",
             tool_input={"command": "rm -rf build/"}, tool_response={"stdout": ""})


def test_a_notice_for_an_open_question_reads_nothing_and_opens_no_second_card(
        rig, monkeypatch, tmp_path):
    rig.claude_bash()
    rig.timeout("req-toolu_p1")
    rig.elapse()
    reads = _during_the_read(rig, monkeypatch, lambda: rig.tap(CARD, "allow"),
                             lambda: _came_back(rig))
    before = len(rig.prompt_messages())
    rig.hook("Notification", notification_type="permission_prompt", message=NOTE,
             transcript_path=str(tmp_path / "t.jsonl"))
    assert reads == []
    assert len(rig.prompt_messages()) == before
    rig.tap(CARD, "allow")
    _came_back(rig)
    assert rig.sess.status != Status.INTERACTIVE and not rig.sess.open_prompts()


def test_a_question_opened_and_answered_during_the_read_is_not_asked_again(
        rig, monkeypatch, tmp_path):
    reads = _during_the_read(
        rig, monkeypatch, rig.claude_bash, lambda: rig.timeout("req-toolu_p1"), rig.elapse,
        lambda: rig.tap(CARD, "allow"), lambda: _came_back(rig))
    rig.hook("Notification", notification_type="permission_prompt", message=NOTE,
             transcript_path=str(tmp_path / "t.jsonl"))
    assert len(reads) == 1
    assert rig.sess.status != Status.INTERACTIVE and not rig.sess.open_prompts()


def test_a_notice_alone_still_asks(rig, monkeypatch, tmp_path):
    reads = _during_the_read(rig, monkeypatch)
    rig.hook("Notification", notification_type="permission_prompt", message=NOTE,
             transcript_path=str(tmp_path / "t.jsonl"))
    assert len(reads) == 1 and rig.sess.status == Status.INTERACTIVE
    assert rig.sess.pending_permission["tool_info"]["summary"] == "rm -rf build/"
