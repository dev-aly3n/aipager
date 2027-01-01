"""Contract case table row B9: "session goes IDLE while the re-anchor is
mid-send" — "fresh card is finalised as Done immediately (never left
'Working'), no duplicate answer."

Best-effort black-box approximation: the true race (a live re-anchor's
own send in flight, cancelled mid-way by the finish path's
``_stop_animation``) is an internal scheduling detail this suite cannot
reach directly (entrypoints.md does not expose ``_reanchor_busy_card``
or ``_stop_animation``). What IS observable and asserted here is the
CONTRACT's own stated outcome: firing the live absorption detection and
the turn's own finish (Stop/idle_prompt) back to back — the narrowest
gap this suite can create between them — must still settle into exactly
one final answer and no card left showing a non-final ("Working")
state.
"""

from __future__ import annotations

import asyncio

import pytest

from aipager import preferences as prefs
from aipager.state import Status

M1 = 1601
M2 = 1602


def test_absorption_immediately_followed_by_finish_settles_on_one_final_answer(
    wire_transport, rich_calls, mid_turn, append_queue_op, run_async,
):
    bot, injected = wire_transport
    sess, tp, c1 = mid_turn(bot, "hello?", M1, ("second", M2))
    prefs.set_preference(sess.scope_chat_id, "layout", "card")
    # A card with a timeline, which the finish path renders final. The
    # tool-less variant (the card is deleted instead, roadmap 8.32) is
    # tests/test_quiet_toolless_turns.py's race test.
    sess.tool_history = [("Read: /a.py", True)]
    append_queue_op(sess, "remove", "absorbed_mid_turn", "second")

    async def _scenario():
        live_task = asyncio.create_task(bot.notify(sess, "assistant_text", {
            "delta": "...", "message_id": "tick-1", "index": 0, "final": False,
        }))
        await asyncio.sleep(0)  # give the live re-anchor a chance to start
        sess.status = Status.IDLE
        await bot.notify(sess, "idle_prompt", {"summary": "it was a test"})
        await live_task

    run_async(_scenario())

    # Answers only: the card's move is a silent sendRichMessage too.
    send_rich_payloads = [p for m, p in rich_calls if m == "sendRichMessage"
                          and not p.get("disable_notification")]
    assert len(send_rich_payloads) == 1, (
        f"exactly one answer must be sent, never a duplicate: {rich_calls}")
    assert send_rich_payloads[-1].get("reply_to_message_id") == M2

    edit_payloads = [p for m, p in rich_calls if m == "editMessageText"]
    if edit_payloads:
        last_markdown = edit_payloads[-1]["rich_message"]["markdown"]
        assert "Working" not in last_markdown, (
            f"the card must never settle showing a non-final state: "
            f"{last_markdown!r}")


@pytest.mark.parametrize("read", [1, 2])
def test_a_message_taken_while_the_finish_reads_gets_the_answer(
    wire_transport, rich_calls, mid_turn, run_async, monkeypatch, read,
):
    """The live card's own scan takes the absorbed message while the finish
    waits for its first or its second transcript read."""
    from aipager.bot import notify as notify_mod

    bot, _injected = wire_transport
    sess, _tp, _c1 = mid_turn(bot, "hello?", M1, ("second", M2))
    sess.tool_history = [("Read: /a.py", True)]
    reads = []

    async def prefetch(s):
        reads.append(1)
        if len(reads) == read:
            await bot._apply_consumption(s, [{"msg_id": M2, "raw_text": "second"}])
    monkeypatch.setattr(notify_mod, "prefetch_transcript", prefetch)
    sess.queued_targets.clear()     # taken: nothing is left for the finish to pop
    sess.status = Status.IDLE
    run_async(bot.notify(sess, "idle_prompt", {"summary": "it was a test"}))
    answers = [p for m, p in rich_calls if m == "sendRichMessage"
               and "it was a test" in str(p)]
    assert len(reads) >= read and len(answers) == 1
    assert answers[0].get("reply_to_message_id") == M2


def test_a_prompt_of_the_next_turn_never_takes_the_answer(
    wire_transport, rich_calls, mid_turn, run_async, monkeypatch,
):
    """A new prompt sets the reply target before its turn counts: the
    finishing turn's answer stays under its own message."""
    from aipager.bot import notify as notify_mod

    bot, _injected = wire_transport
    sess, _tp, _c1 = mid_turn(bot, "hello?", M1)
    sess.tool_history = [("Read: /a.py", True)]

    async def prefetch(s):
        s.trigger_msg_id = M2
    monkeypatch.setattr(notify_mod, "prefetch_transcript", prefetch)
    sess.status = Status.IDLE
    run_async(bot.notify(sess, "idle_prompt", {"summary": "it was a test"}))
    answers = [p for m, p in rich_calls if m == "sendRichMessage"
               and "it was a test" in str(p)]
    assert [a.get("reply_to_message_id") for a in answers] == [M1]


def test_only_a_message_taken_by_this_turn_since_then_counts():
    from types import SimpleNamespace

    from aipager.bot.notify import NotifyMixin

    follow = NotifyMixin._followed_target
    old = (7, M1)
    assert follow(SimpleNamespace(consumed_target=(7, M2)), 7, old, M1) == M2
    assert follow(SimpleNamespace(consumed_target=(8, M2)), 7, old, M1) == M1
    assert follow(SimpleNamespace(consumed_target=old), 7, old, 5) == 5


def test_an_interim_answer_follows_a_message_taken_while_it_reads(
    wire_transport, mid_turn, run_async, monkeypatch,
):
    """The same with background agents still running: the job's interim
    answer goes under the message the live card just took."""
    from aipager.bot import notify as notify_mod

    bot, _injected = wire_transport
    sess, _tp, _c1 = mid_turn(bot, "hello?", M1, ("second", M2))
    sess.queued_targets.clear()
    under = []

    async def prefetch(s):
        await bot._apply_consumption(s, [{"msg_id": M2, "raw_text": "second"}])

    async def interim(s, context, wall, *, gate, reply_to):
        under.append(reply_to)
    monkeypatch.setattr(notify_mod, "prefetch_transcript", prefetch)
    monkeypatch.setattr(type(sess), "job_background_open", lambda self: True)
    monkeypatch.setattr(bot, "_handle_job_interim", interim)
    sess.status = Status.IDLE
    run_async(bot.notify(sess, "idle_prompt", {"summary": "it was a test"}))
    assert under == [M2]
