"""Tests for aipager.bot.animation.AnimationMixin.

Targets the spinner / busy-message lifecycle: send_busy, _build_busy_text,
_edit_busy_raw, _start_animation, _stop_animation, _animate_compact,
_send_busy_and_animate, _safe_edit_callback.
"""

from __future__ import annotations

import asyncio
import re
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager.state import FINISHED_SUBAGENTS_CAP, Status, TrackedSession
from aipager.bot.animation import (
    _build_sections,
    _CARD_CHAR_BUDGET,
    _fit_sections,
    build_full_log,
    build_stream_card,
    build_stream_card_ex,
)
from tests.footer_text import status_md


# ===== _safe_edit_callback ===============================================

def test_safe_edit_callback_swallows_error(mk_bot, run_async):
    bot = mk_bot()
    query = MagicMock()
    query.edit_message_text = AsyncMock(side_effect=RuntimeError("nope"))
    # MUST NOT raise
    run_async(bot._safe_edit_callback(query, "hi"))


def test_safe_edit_callback_passes_parse_mode(mk_bot, run_async):
    bot = mk_bot()
    query = MagicMock()
    query.edit_message_text = AsyncMock()
    run_async(bot._safe_edit_callback(query, "hi", parse_mode="HTML"))
    query.edit_message_text.assert_awaited_once()
    assert query.edit_message_text.await_args.kwargs.get("parse_mode") == "HTML"


# ===== send_busy =========================================================

def test_send_busy_returns_message_id(mk_bot, run_async):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    msg_id = run_async(bot.send_busy(sess))
    assert msg_id == 42


def test_send_busy_no_app_returns_none(mk_bot, run_async):
    bot = mk_bot()
    bot._app = None
    sess = TrackedSession(name="claude-jim", label="jim")
    assert run_async(bot.send_busy(sess)) is None


def test_send_busy_swallows_send_failure(mk_bot, run_async):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    bot._app.bot.send_message = AsyncMock(side_effect=RuntimeError("flooded"))
    assert run_async(bot.send_busy(sess)) is None


# ===== _fmt_tokens =======================================================

@pytest.mark.parametrize("n,expected", [
    (0, "0"),
    (500, "500"),
    (999, "999"),
    (1_000, "1.0k"),
    (1_500, "1.5k"),
    (15_000, "15.0k"),
    (99_999, "100.0k"),
    (100_000, "100k"),
    (150_000, "150k"),
])
def test_fmt_tokens(mk_bot, n, expected):
    bot = mk_bot()
    assert bot._fmt_tokens(n) == expected


# ===== _build_busy_text ==================================================

def test_build_busy_text_basic(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    text = bot._build_busy_text("jim", "Thinking", sess)
    assert "jim" in text
    assert "Thinking" in text


def test_build_busy_text_elapsed_appears_after_2s(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_started_at = time.monotonic() - 10
    text = bot._build_busy_text("jim", "Thinking", sess)
    assert "Thinking… 0:10" in text


def test_build_busy_text_with_cost_delta(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.cost_baseline = 0.0
    sess.last_cost_usd = 0.42
    text = bot._build_busy_text("jim", "Working", sess)
    assert "$0.42" in text


def test_build_busy_text_with_subagent_count(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.cost_baseline = 0.0
    sess.last_cost_usd = 0.10
    sess.subagent_count_this_turn = 3
    text = bot._build_busy_text("jim", "Working", sess)
    assert "3 agents" in text


def test_build_busy_text_with_one_subagent_singular(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.cost_baseline = 0.0
    sess.last_cost_usd = 0.10
    sess.subagent_count_this_turn = 1
    text = bot._build_busy_text("jim", "Working", sess)
    assert "1 agent)" in text  # singular


def test_build_busy_text_with_tool_history(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [
        ("Bash: ls", True),
        ("Read: /x", False),
        ("Edit: /y", "failed"),
    ]
    text = bot._build_busy_text("jim", "Working", sess)
    assert "Bash" in text and "✅" in text
    assert "Read" in text and "⏳" in text
    assert "Edit" in text and "❌" in text


def test_build_busy_text_collapses_long_history(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    # 20 done tools + 5 in-progress
    sess.tool_history = [
        (f"done{i}", True) for i in range(20)
    ] + [(f"todo{i}", False) for i in range(5)]
    text = bot._build_busy_text("jim", "Working", sess)
    # Last 15 are visible; first 10 collapsed into "10 earlier tools"
    assert "earlier tool" in text


def test_build_busy_text_with_subagent_elapsed(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [("🤖 explore", False)]
    sess.active_subagents["a1"] = {
        "type": "explore",
        "started_at": time.monotonic() - 15,
        "history_idx": 0,
    }
    text = bot._build_busy_text("jim", "Working", sess)
    # Subagent elapsed time shown
    assert "explore · starting · 0:15" in text


def test_build_busy_text_agent_row_shows_activity(mk_bot):
    """"agent activity rows on the busy card": the legacy HTML card's live
    agent row shows type · activity · elapsed, HTML-escaped, same shape as
    the rich card."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [("🤖 explore", False)]
    sess.active_subagents["a1"] = {
        "type": "explore",
        "started_at": time.monotonic() - 15,
        "history_idx": 0,
        "activity": "Bash: ls",
    }
    text = bot._build_busy_text("jim", "Working", sess)
    assert "explore · Bash: ls · 0:15" in text


def test_build_busy_text_agent_row_settled_shows_frozen_text(mk_bot):
    """The settled row's frozen text lives straight in tool_history and
    needs zero special-casing from _build_busy_text — it renders like any
    other done tool row."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [("🤖 explore · 5 tool calls · 42s", True)]
    text = bot._build_busy_text("jim", "Working", sess)
    assert "✅" in text
    assert "explore · 5 tool calls · 42s" in text


def test_build_busy_text_with_inline_permission_ask(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.INTERACTIVE)
    sess.pending_permission = {
        "ask_question": True,
        "question": "Pick one",
        "options": [{"label": "A"}, {"label": "B"}],
    }
    text = bot._build_busy_text("jim", "Waiting", sess)
    assert "Pick one" in text
    assert "1." in text


def test_build_busy_text_with_inline_permission_tool(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.INTERACTIVE)
    sess.pending_permission = {
        "ask_question": False,
        "tool_summary": "Bash: ls",
    }
    text = bot._build_busy_text("jim", "Waiting", sess)
    assert "🔐" in text
    assert "Bash" in text


# ===== _edit_busy_raw ====================================================

def test_edit_busy_raw_no_app(mk_bot, run_async):
    bot = mk_bot()
    bot._app = None
    assert run_async(bot._edit_busy_raw(42, "text", chat_id=111)) is False


def test_edit_busy_raw_success(mk_bot, run_async):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock()
    assert run_async(bot._edit_busy_raw(42, "text", chat_id=111)) is True


def test_edit_busy_raw_not_modified_returns_true(mk_bot, run_async):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock(
        side_effect=RuntimeError("Bad Request: message is not modified"),
    )
    assert run_async(bot._edit_busy_raw(42, "text", chat_id=111)) is True


def test_edit_busy_raw_message_not_found_returns_none(mk_bot, run_async):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock(
        side_effect=RuntimeError("Bad Request: message to edit not found"),
    )
    assert run_async(bot._edit_busy_raw(42, "text", chat_id=111)) is None


def test_edit_busy_raw_transient_returns_false(mk_bot, run_async):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock(
        side_effect=RuntimeError("Rate limit"),
    )
    assert run_async(bot._edit_busy_raw(42, "text", chat_id=111)) is False


def test_edit_busy_raw_success_edits_in_the_chat_it_was_given(mk_bot, run_async):
    bot = mk_bot()
    bot._app.bot.edit_message_text = AsyncMock()
    assert run_async(bot._edit_busy_raw(42, "text", chat_id=111)) is True
    assert bot._app.bot.edit_message_text.await_args.kwargs["chat_id"] == 111


def test_edit_busy_raw_has_no_default_chat(mk_bot, run_async):
    """Roadmap 8.81: ``chat_id`` is a required keyword. A default (the
    install's CHAT_ID, a group's id on a DM+group install) aimed DM card
    edits at the group; a caller that forgets the chat must fail loudly."""
    import inspect
    bot = mk_bot()
    param = inspect.signature(bot._edit_busy_raw).parameters["chat_id"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        run_async(bot._edit_busy_raw(42, "text"))


# ===== _start_animation / _stop_animation ===============================

def test_stop_animation_cancels_running_task(mk_bot, run_async):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    loop = asyncio.new_event_loop()
    async def _long():
        await asyncio.sleep(100)
    sess.animate_task = loop.create_task(_long())
    bot._stop_animation(sess)
    assert sess.animate_task is None
    loop.close()


def test_stop_animation_no_task_is_noop(mk_bot):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.animate_task = None
    bot._stop_animation(sess)  # MUST NOT raise


def test_start_animation_creates_task(mk_bot, run_async):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_msg_id = 42

    async def _go():
        bot._start_animation(sess)
        # Immediately cancel so we don't actually loop
        bot._stop_animation(sess)

    run_async(_go())


# ===== _animate_compact ==================================================

def test_animate_compact_loops_dot_then_message_gone(mk_bot, run_async, monkeypatch):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_msg_id = 42
    # _animate_compact is tied to the stack: production only starts it from
    # notify's "compacting" branch, which pushes this entry first.
    sess.push_compacting(42, time.monotonic(), deadline_seconds=None)

    calls = []
    async def _no_sleep(_):
        # After first iteration, simulate message being gone
        if len(calls) >= 1:
            sess.busy_msg_id = -1

    monkeypatch.setattr("aipager.bot.animation._compact_sleep", _no_sleep)
    edit_calls = []
    async def _edit(msg_id, text, **k):
        edit_calls.append(text)
        calls.append(1)
        return True
    monkeypatch.setattr(bot, "_edit_busy_raw", _edit)
    run_async(bot._animate_compact(sess))
    assert any("Compacting" in t for t in edit_calls)


def test_animate_compact_handles_message_gone(mk_bot, run_async, monkeypatch):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_msg_id = 42
    sess.push_compacting(42, time.monotonic(), deadline_seconds=None)

    async def _no_sleep(_): pass
    monkeypatch.setattr("aipager.bot.animation._compact_sleep", _no_sleep)
    monkeypatch.setattr(bot, "_edit_busy_raw",
                        AsyncMock(return_value=None))  # message gone
    run_async(bot._animate_compact(sess))
    assert sess.busy_msg_id is None


# ===== _send_busy_and_animate ============================================

def test_send_busy_and_animate_happy(mk_bot, run_async):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    bot._app.bot.send_chat_action = AsyncMock()
    bot._start_animation = MagicMock()
    run_async(bot._send_busy_and_animate(sess))
    assert sess.busy_msg_id == 42
    bot._start_animation.assert_called_once()


def test_send_busy_and_animate_clears_stale_state(mk_bot, run_async):
    """If busy_msg_id is set but animation is dead, clear and resend."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_msg_id = 99  # leftover from previous cycle
    # Set animate_task to a done task
    loop = asyncio.new_event_loop()
    async def _done(): return None
    sess.animate_task = loop.create_task(_done())
    loop.run_until_complete(sess.animate_task)
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    bot._app.bot.send_chat_action = AsyncMock()
    bot._start_animation = MagicMock()
    run_async(bot._send_busy_and_animate(sess))
    # Fresh msg_id picked up
    assert sess.busy_msg_id == 42
    loop.close()


def test_send_busy_and_animate_skips_when_already_busy(mk_bot, run_async):
    """If busy_msg_id is set and animation is alive, skip."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_msg_id = 99
    # Live animate_task (just a sleeping coroutine)
    loop = asyncio.new_event_loop()
    async def _long(): await asyncio.sleep(100)
    sess.animate_task = loop.create_task(_long())
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    run_async(bot._send_busy_and_animate(sess))
    # busy_msg_id NOT replaced
    assert sess.busy_msg_id == 99
    bot._app.bot.send_message.assert_not_called()
    sess.animate_task.cancel()
    loop.close()


def test_send_busy_and_animate_send_failure_clears_sentinel(mk_bot, run_async):
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    bot._app.bot.send_message = AsyncMock(side_effect=RuntimeError("flooded"))
    run_async(bot._send_busy_and_animate(sess))
    # Sentinel cleared back to None on failure
    assert sess.busy_msg_id is None


_INTERIM = "interim answer text"
# A single commentary block far over the 32 768-byte card ceiling: the
# final render clips it and reports last_card_truncated=True.
_INTERIM_HUGE = (_INTERIM + " ") * 2500


def _reclaim_setup(mk_bot, *, commentary=None):
    """The exact state the reclaim branch sees, built through the REAL
    production path (review rev-iter2: an isolated-unit version bypassed
    transition() and hid a dead gate): a session parked on a live waiting
    card (busy_msg_id=99, the job's grace window open, the old job's tool
    rows and commentary still in memory, the animate task still alive),
    then a genuinely new prompt entering BUSY via registry.transition() —
    which sets job_reclaim_pending because the prior state was IDLE.

    Returns ``(bot, sess, seen, original_task, loop)``. ``seen`` is the
    ordered log of outbound calls — ("edit", msg_id, markdown, kwargs,
    animate_task-at-edit-time, last_card_truncated-at-edit-time),
    ("doc", kwargs) and ("send", text) — recorded by mocks the caller may
    still replace. Callers must cancel ``original_task`` and close
    ``loop``."""
    bot = mk_bot()
    sess = bot.registry.get_or_create("claude-jim")
    sess.label = "jim"
    sess.status = Status.IDLE  # waiting card up between turns
    sess.busy_msg_id = 99
    sess.job_interim_seen = True
    sess.busy_started_at = time.monotonic() - 5
    sess.tool_history = [("Read: /a", True), ("Grep: x in y", True)]
    sess.stream_commentary = list(
        commentary if commentary is not None else [(2, _INTERIM)],
    )
    # The job's agents have all stopped and its continuation grace window
    # is open: the card is still the job's. (With an agent still RUNNING
    # the new turn moves that card instead of settling it — roadmap 8.56,
    # tests/integration/card-lifecycle.)
    sess.job_grace_until = time.monotonic() + 60
    loop = asyncio.new_event_loop()
    async def _long(): await asyncio.sleep(100)
    original_task = loop.create_task(_long())
    sess.animate_task = original_task

    seen: list[tuple] = []

    async def _send(chat_id, text, **kw):
        seen.append(("send", text))
        return MagicMock(message_id=42)

    async def _doc(chat_id, **kw):
        seen.append(("doc", kw))
        return MagicMock(message_id=43)

    bot._app.bot.send_message = AsyncMock(side_effect=_send)
    bot._app.bot.send_document = AsyncMock(side_effect=_doc)
    bot._app.bot.send_chat_action = AsyncMock()
    bot._start_animation = MagicMock()

    # the real handler order: transition first, card second
    assert bot.registry.transition("claude-jim", Status.BUSY) is not None
    assert sess.job_reclaim_pending is True
    return bot, sess, seen, original_task, loop


def _recording_edit(sess, seen, *, result=None, raises=None):
    """A stand-in for aipager.bot.animation.edit_message_text_rich that
    records what _edit_busy_rich sent and the session state at that
    moment (the old animate task must already be stopped, and the
    renderer's truncation verdict is what the attachment rule reads)."""
    async def _edit(chat_id, msg_id, markdown, **kw):
        seen.append((
            "edit", msg_id, markdown, kw,
            sess.animate_task, sess.last_card_truncated,
        ))
        if raises is not None:
            raise raises
        return {} if result is None else result
    return _edit


def _teardown(original_task, loop):
    if not original_task.done():
        original_task.cancel()
    loop.close()


def test_send_busy_and_animate_reclaims_when_job_background_open(
    mk_bot, run_async, monkeypatch,
):
    """design.md "model Claude Code background-agent jobs", Decision 9:
    a genuinely new prompt arriving over a live waiting card is reclaimed
    instead of being swallowed by the still-alive animate task — and the
    superseded card is SETTLED in place first, not left frozen reading
    "still working" under a live Stop button (the 2026-09-03 card 3502
    report). The old message gets one final render — ✅ status line, no
    keyboard, the interim prose still inside it — with the old animate
    task already stopped, THEN the fresh card goes out. Nothing else is
    sent for the superseded job."""
    bot, sess, seen, original_task, loop = _reclaim_setup(mk_bot)
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich",
        _recording_edit(sess, seen),
    )

    run_async(bot._send_busy_and_animate(sess))

    # Settle the old card FIRST, then send the fresh one — nothing else.
    assert [c[0] for c in seen] == ["edit", "send"]
    _, msg_id, markdown, kw, task_at_edit, _ = seen[0]
    assert msg_id == 99
    assert status_md(markdown).startswith("✅")
    assert "still working" not in markdown
    assert kw["reply_markup"] is None  # Stop button comes off
    assert _INTERIM in markdown  # the interim prose stays in the card
    # The old animate task was stopped BEFORE the final edit, so it cannot
    # wake mid-POST and re-arm the Stop button over the settled card.
    assert task_at_edit is None
    # No composed answer message for the superseded job — the one send is
    # the NEW turn's busy card.
    bot._app.bot.send_message.assert_awaited_once()
    assert _INTERIM not in seen[1][1]
    bot._app.bot.send_document.assert_not_awaited()  # nothing was hidden
    # Reclaimed — a fresh busy card WAS sent, not swallowed.
    assert sess.busy_msg_id == 42
    assert sess.job_reclaim_pending is False
    _teardown(original_task, loop)


def test_reclaim_final_edit_raising_still_sends_fresh_card(
    mk_bot, run_async, monkeypatch,
):
    """Best-effort: an exception out of the final render must not block
    the new turn's card."""
    bot, sess, seen, original_task, loop = _reclaim_setup(mk_bot)
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich",
        _recording_edit(sess, seen, raises=RuntimeError("edit exploded")),
    )

    run_async(bot._send_busy_and_animate(sess))

    assert [c[0] for c in seen] == ["edit", "send"]
    assert sess.busy_msg_id == 42
    bot._app.bot.send_document.assert_not_awaited()
    _teardown(original_task, loop)


def test_reclaim_final_edit_transient_failure_still_sends_fresh_card(
    mk_bot, run_async, monkeypatch,
):
    """A transient edit failure (edit_message_text_rich → None, which
    _edit_busy_rich reports as False) is logged and skipped the same
    way."""
    bot, sess, seen, original_task, loop = _reclaim_setup(mk_bot)

    async def _edit_none(chat_id, msg_id, markdown, **kw):
        seen.append(("edit", msg_id, markdown, kw, None, None))
        return None
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich", _edit_none,
    )

    run_async(bot._send_busy_and_animate(sess))

    assert [c[0] for c in seen] == ["edit", "send"]
    assert sess.busy_msg_id == 42
    _teardown(original_task, loop)


def test_reclaim_truncated_card_attaches_full_log_under_old_card(
    mk_bot, run_async, monkeypatch,
):
    """When the final render had to hide anything, the complete
    play-by-play goes out as {label}_full_log.md threaded under the OLD
    card (the same last_card_truncated rule as the idle close) — before
    the fresh card, and as the only extra message."""
    bot, sess, seen, original_task, loop = _reclaim_setup(
        mk_bot, commentary=[(2, _INTERIM_HUGE)],
    )
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich",
        _recording_edit(sess, seen),
    )

    run_async(bot._send_busy_and_animate(sess))

    assert [c[0] for c in seen] == ["edit", "doc", "send"]
    assert seen[0][5] is True  # the renderer reported truncation
    doc_kw = seen[1][1]
    assert doc_kw["filename"] == "jim_full_log.md"
    assert doc_kw["reply_to_message_id"] == 99
    # A reply to the attachment goes to its session.
    assert {v for (_, m), v in bot.registry._msg_map.items() if m == 43} == {sess.name}
    assert doc_kw["document"].filename == "jim_full_log.md"
    assert doc_kw["document"].mimetype == "text/markdown"
    body = doc_kw["document"].input_file_content.decode("utf-8")
    assert body.startswith("# jim - full log\n")
    assert "\n- \u2705 `Read: /a`\n" in body
    # the full prose, unclipped, quoted line by line
    assert "\n".join(f"> {ln}"
                     for ln in _INTERIM_HUGE.strip().split("\n")) in body
    assert "## Final answer" not in body  # no composed answer exists
    bot._app.bot.send_message.assert_awaited_once()
    assert sess.busy_msg_id == 42
    _teardown(original_task, loop)


def test_reclaim_full_log_skipped_when_old_card_is_gone(
    mk_bot, run_async, monkeypatch,
):
    """A permanent edit failure (message deleted) leaves nothing to
    thread the attachment under — no document, fresh card still sent."""
    from aipager.bot.rich_message import RichMessageGone

    bot, sess, seen, original_task, loop = _reclaim_setup(
        mk_bot, commentary=[(2, _INTERIM_HUGE)],
    )
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich",
        _recording_edit(sess, seen, raises=RichMessageGone("deleted")),
    )

    run_async(bot._send_busy_and_animate(sess))

    assert [c[0] for c in seen] == ["edit", "send"]
    bot._app.bot.send_document.assert_not_awaited()
    assert sess.busy_msg_id == 42
    _teardown(original_task, loop)


def test_reclaim_full_log_over_doc_limit_not_attached(
    mk_bot, run_async, monkeypatch,
):
    """Mirror of the idle close: a play-by-play over Telegram's document
    ceiling is dropped with a warning, never sent."""
    bot, sess, seen, original_task, loop = _reclaim_setup(
        mk_bot, commentary=[(2, _INTERIM_HUGE)],
    )
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich",
        _recording_edit(sess, seen),
    )
    monkeypatch.setattr("aipager.bot.animation.TELEGRAM_MAX_DOC_BYTES", 100)

    run_async(bot._send_busy_and_animate(sess))

    assert [c[0] for c in seen] == ["edit", "send"]
    bot._app.bot.send_document.assert_not_awaited()
    assert sess.busy_msg_id == 42
    _teardown(original_task, loop)


def test_reclaim_full_log_send_failure_still_sends_fresh_card(
    mk_bot, run_async, monkeypatch,
):
    """Best-effort: a failed attachment send must not block the new
    turn's card."""
    bot, sess, seen, original_task, loop = _reclaim_setup(
        mk_bot, commentary=[(2, _INTERIM_HUGE)],
    )
    monkeypatch.setattr(
        "aipager.bot.animation.edit_message_text_rich",
        _recording_edit(sess, seen),
    )
    bot._app.bot.send_document = AsyncMock(side_effect=RuntimeError("io"))

    run_async(bot._send_busy_and_animate(sess))

    assert [c[0] for c in seen] == ["edit", "send"]
    bot._app.bot.send_document.assert_awaited_once()
    assert sess.busy_msg_id == 42
    _teardown(original_task, loop)


def test_send_busy_and_animate_still_skips_when_no_job_open(mk_bot, run_async):
    """Unchanged behaviour: with no background job open, the original
    "already showing busy" race guard still applies."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_msg_id = 99
    loop = asyncio.new_event_loop()
    async def _long(): await asyncio.sleep(100)
    sess.animate_task = loop.create_task(_long())
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    run_async(bot._send_busy_and_animate(sess))
    assert sess.busy_msg_id == 99
    bot._app.bot.send_message.assert_not_called()
    sess.animate_task.cancel()
    loop.close()


# ===== _animate_busy ======================================================

def test_animate_busy_keeps_ticking_while_job_background_open(mk_bot, run_async):
    """The loop condition widens from status == BUSY to status == BUSY or
    job_background_open() (design.md "model Claude Code background-agent
    jobs") — proven by observing the task is STILL RUNNING (blocked in its
    sleep, not returned) shortly after being scheduled, while status is
    IDLE but a background agent is still open.

    Not implemented via ``asyncio.wait_for(..., timeout=...)`` expecting
    ``TimeoutError``: ``_animate_busy`` catches ``asyncio.CancelledError``
    itself (``except asyncio.CancelledError: pass``), which swallows
    ``wait_for``'s own cancellation-on-timeout signal and makes it return
    normally instead of raising — unrelated to whether the loop condition
    even holds. Scheduling the coroutine as a bare ``Task`` and checking
    ``.done()`` directly sidesteps that. No ``asyncio.sleep`` patching
    (forbidden by spec.md).
    """
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.IDLE)
    sess.busy_msg_id = 42
    sess.active_subagents["a1"] = {
        "type": "Explore", "started_at": time.monotonic(),
    }

    async def _run() -> bool:
        task = asyncio.ensure_future(bot._animate_busy(sess))
        await asyncio.sleep(0.05)
        still_running = not task.done()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return still_running

    assert run_async(_run()) is True


def test_animate_busy_returns_immediately_when_idle_and_no_job_open(mk_bot, run_async):
    """Unchanged behaviour: with no background job open, the loop
    condition is False on entry and the coroutine returns right away."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.IDLE)
    sess.busy_msg_id = 42

    async def _run():
        # Must NOT raise TimeoutError — the coroutine returns instantly.
        await asyncio.wait_for(bot._animate_busy(sess), timeout=0.05)

    run_async(_run())


def test_animate_busy_tick_computes_waiting_frame_when_not_busy(mk_bot, run_async):
    """Each tick computes waiting = status != BUSY, forwarded to
    _edit_busy_rich, and skips the typing indicator while genuinely idle.
    Real-time bounded to the animator's fixed ~1.5s first-tick delay
    rather than patching asyncio.sleep (forbidden by spec.md)."""
    bot = mk_bot()
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.IDLE)
    sess.busy_msg_id = 42
    sess.active_subagents["a1"] = {
        "type": "Explore", "started_at": time.monotonic(),
    }
    # None → "permanent failure" → the loop breaks after exactly one tick.
    bot._edit_busy_rich = AsyncMock(return_value=None)
    bot._app.bot.send_chat_action = AsyncMock()

    async def _run():
        await asyncio.wait_for(bot._animate_busy(sess), timeout=3.0)

    run_async(_run())
    bot._edit_busy_rich.assert_awaited_once()
    assert bot._edit_busy_rich.await_args.kwargs.get("waiting") is True
    bot._app.bot.send_chat_action.assert_not_called()  # no typing while idle



def test_send_busy_and_animate_no_reclaim_mid_continuation(mk_bot, run_async):
    """Review rev-iter1-001 / rev-iter2: an ordinary Telegram message
    arriving while the continuation turn is RUNNING is a same-state
    BUSY→BUSY transition no-op — job_reclaim_pending is never set — so the
    card path gives it the "already showing busy" no-op any busy turn
    gets, never a reclaim that wipes the continuation state."""
    bot = mk_bot()
    sess = bot.registry.get_or_create("claude-jim")
    sess.label = "jim"
    sess.status = Status.BUSY
    sess.busy_msg_id = 99
    sess.job_continuation_active = True
    sess.job_interim_seen = True
    loop = asyncio.new_event_loop()
    async def _long(): await asyncio.sleep(100)
    original_task = loop.create_task(_long())
    sess.animate_task = original_task
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=43))
    bot._app.bot.send_chat_action = AsyncMock()
    bot._start_animation = MagicMock()

    # the real handler order: transition (same-state no-op), card second
    assert bot.registry.transition("claude-jim", Status.BUSY) is None
    assert sess.job_reclaim_pending is False
    run_async(bot._send_busy_and_animate(sess))

    # Swallowed by the race guard — no fresh card, continuation state intact.
    assert sess.busy_msg_id == 99
    bot._app.bot.send_message.assert_not_called()
    assert sess.job_continuation_active is True
    assert sess.job_interim_seen is True
    if not original_task.done():
        original_task.cancel()
    loop.close()


# ---- permission card shows the real command ("allow-always-auto-mode-guard")

def _perm_sess(pending):
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.INTERACTIVE)
    sess.pending_permission = pending
    return sess


def test_permission_display_shows_the_real_command(mk_bot):
    bot = mk_bot()
    sess = _perm_sess({"tool_summary": "Bash: List tmp",
                       "tool_info": {"name": "Bash", "detail": "ls -la /tmp && echo <x>"}})
    text = bot._build_busy_text("jim", "Waiting", sess)
    assert "🔐 <code>Bash: List tmp</code>" in text
    assert "<pre>ls -la /tmp &amp;&amp; echo &lt;x&gt;</pre>" in text


def test_permission_display_truncates_a_long_command(mk_bot):
    from aipager.bot.transport import _PERM_DETAIL_CHARS
    bot = mk_bot()
    sess = _perm_sess({"tool_summary": "Bash: big",
                       "tool_info": {"name": "Bash", "detail": "x" * 2000}})
    text = bot._build_busy_text("jim", "Waiting", sess)
    # the cap keeps _PERM_DETAIL_CHARS raw characters and marks the cut
    assert "<pre>" + "x" * _PERM_DETAIL_CHARS + "…</pre>" in text
    assert "x" * (_PERM_DETAIL_CHARS + 1) not in text


def test_permission_display_skips_detail_the_summary_already_shows(mk_bot):
    bot = mk_bot()
    # a bare file path is already the summary
    sess = _perm_sess({"tool_summary": "Edit: /a/b.py",
                       "tool_info": {"name": "Edit", "detail": "/a/b.py"}})
    assert "<pre>" not in bot._build_busy_text("jim", "Waiting", sess)
    # a short command with no description, likewise
    sess = _perm_sess({"tool_summary": "Bash: ls -la",
                       "tool_info": {"name": "Bash", "detail": "ls -la"}})
    assert "<pre>" not in bot._build_busy_text("jim", "Waiting", sess)
    # an older/fallback prompt with no detail renders exactly as before
    sess = _perm_sess({"tool_summary": "Bash: ls"})
    text = bot._build_busy_text("jim", "Waiting", sess)
    assert "🔐 <code>Bash: ls</code>" in text and "<pre>" not in text


def test_permission_display_bounds_escape_heavy_commands(mk_bot):
    """The cap holds in rendered HTML too (rev-iter1-003): a command made
    of `&` grows 5× on escaping, so 300 raw chars would be 1500 rendered."""
    from aipager.bot.transport import _PERM_DETAIL_HTML_MAX
    bot = mk_bot()
    sess = _perm_sess({"tool_summary": "Bash: amp",
                       "tool_info": {"name": "Bash", "detail": "&" * 2000}})
    text = bot._build_busy_text("jim", "Waiting", sess)
    block = text.split("<pre>", 1)[1].split("</pre>", 1)[0]
    assert block.endswith("…")
    assert len(block) <= _PERM_DETAIL_HTML_MAX + 1
    assert "&amp;" in block and "&" * 2 not in block.replace("&amp;", "")


def test_permission_display_bound_holds_for_front_loaded_escapes(mk_bot):
    """rev-iter2-002: a single proportional shrink uses the slice's average
    escape ratio and under-shrinks when the heavy characters come first.
    The bound must hold regardless of where they sit."""
    from aipager.bot.transport import _PERM_DETAIL_HTML_MAX
    bot = mk_bot()
    # each exceeds the rendered bound after escaping; heavy characters sit
    # at the front, the front and back, and the back respectively
    for detail in ("&" * 250 + "a" * 250, "<" * 260 + "b" * 40, "a" * 100 + "&" * 200):
        sess = _perm_sess({"tool_summary": "Bash: mix",
                           "tool_info": {"name": "Bash", "detail": detail}})
        text = bot._build_busy_text("jim", "Waiting", sess)
        block = text.split("<pre>", 1)[1].split("</pre>", 1)[0]
        assert len(block) <= _PERM_DETAIL_HTML_MAX + 1, (len(block), detail[:20])
        assert block.endswith("…")


# ===== agent activity rows on the busy card ==============================
# _build_sections / _fit_sections / build_full_log — live-row rendering,
# Phase-1 shedding protection, and the full-log AGENTS section.

MARK = "\U0001f916"


def _agent_sess(agent_info, *, tool_summary="\U0001f916 explore"):
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(tool_summary, False)]
    sess.active_subagents["a1"] = {"history_idx": 0, **agent_info}
    return sess


def test_build_sections_agent_row_shows_starting_before_first_activity():
    sess = _agent_sess({"type": "explore", "started_at": time.monotonic()})
    sections = _build_sections(sess)
    assert sections == [
        ("agent-run", ["⏳ `\U0001f916 explore · starting · 0:00`"], []),
    ]


def test_build_sections_agent_row_shows_activity_and_elapsed_when_active():
    sess = _agent_sess({
        "type": "explore", "started_at": time.monotonic() - 130,
        "activity": "Bash: run tests",
    })
    sections = _build_sections(sess)
    assert len(sections) == 1
    kind, rows, agent_tools = sections[0]
    assert kind == "agent-run"
    assert "· Bash: run tests ·" in rows[0]
    assert re.search(r" · 2:1\d`$", rows[0])      # 130 s, as a clock
    assert agent_tools == []


def test_build_sections_agent_row_carries_its_own_tools_list():
    sess = _agent_sess({
        "type": "explore", "started_at": time.monotonic(),
        "tools": ["Bash: a", "Bash: b"],
    })
    sections = _build_sections(sess)
    assert sections[0][2] == ["Bash: a", "Bash: b"]


def test_build_sections_gives_a_settled_agent_its_own_section_kind():
    """The settled row's own kind ("agent-settled", not "run"), sourced
    from the matching finished_subagents entry via its history_idx —
    this feature's one state addition."""
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore · 4 tool calls · 5s", True)]
    sess.finished_subagents.append({
        "type": "explore", "started_at": 0.0, "elapsed": 5.0, "tool_count": 4,
        "tools": ["Bash: a", "Bash: b", "Bash: c", "Bash: d"], "history_idx": 0,
    })
    sections = _build_sections(sess)
    assert len(sections) == 1
    kind, rows, agent_tools = sections[0]
    assert kind == "agent-settled"
    assert rows == [f"✅ `{MARK} explore · 4 tool calls · 5s`"]
    assert agent_tools == ["Bash: a", "Bash: b", "Bash: c", "Bash: d"]


def test_build_sections_settled_agent_without_a_matching_entry_falls_back_to_plain_run():
    """An entry that has aged out past FINISHED_SUBAGENTS_CAP (no match
    at this history_idx) gets "same section rules as any other run" —
    not "agent-settled", per entrypoints.md."""
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore · 2 tool calls · 5s", True)]
    sections = _build_sections(sess)  # no finished_subagents entry at all
    assert sections[0][0] == "run"


def test_build_sections_settled_agent_evicted_by_the_cap_falls_back_to_plain_run():
    """End-to-end cap eviction: a settled agent's own section survives
    while its finished_subagents entry is present, and reverts to a
    plain run once FINISHED_SUBAGENTS_CAP churn evicts it."""
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} keep-me · 1 tool calls · 5s", True)]
    info = {"history_idx": 0, "started_at": 0.0, "tool_count": 1,
            "tools": ["Bash: only"]}
    sess.archive_finished_subagent("keep-me", info, 5.0)
    assert _build_sections(sess)[0][0] == "agent-settled"

    for i in range(FINISHED_SUBAGENTS_CAP):
        sess.archive_finished_subagent(
            "filler", {"history_idx": 999 + i, "started_at": 0.0,
                       "tool_count": 0, "tools": []}, 1.0,
        )
    assert not any(e.get("history_idx") == 0 for e in sess.finished_subagents)
    assert _build_sections(sess)[0][0] == "run"


def test_build_sections_adjacent_live_agents_never_merge_into_one_section():
    """_push must never merge two agent sections, even the same kind, or
    two adjacent agents would share one tools list."""
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore", False), (f"{MARK} review", False)]
    sess.active_subagents["a1"] = {
        "type": "explore", "started_at": time.monotonic(),
        "history_idx": 0, "tools": ["Bash: e1"],
    }
    sess.active_subagents["a2"] = {
        "type": "review", "started_at": time.monotonic(),
        "history_idx": 1, "tools": ["Bash: r1", "Bash: r2"],
    }
    sections = _build_sections(sess)
    assert len(sections) == 2
    assert sections[0][0] == "agent-run" and sections[1][0] == "agent-run"
    assert sections[0][2] == ["Bash: e1"]
    assert sections[1][2] == ["Bash: r1", "Bash: r2"]


def test_build_sections_adjacent_live_and_settled_agents_never_merge():
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [
        (f"{MARK} settled-one · 1 tool calls · 5s", True),
        (f"{MARK} live-two", False),
    ]
    sess.finished_subagents.append({
        "type": "settled-one", "started_at": 0.0, "elapsed": 5.0,
        "tool_count": 1, "tools": ["Bash: s1"], "history_idx": 0,
    })
    sess.active_subagents["a2"] = {
        "type": "live-two", "started_at": time.monotonic(),
        "history_idx": 1, "tools": [],
    }
    sections = _build_sections(sess)
    assert [k for k, _r, _a in sections] == ["agent-settled", "agent-run"]


def test_fit_sections_step_b_never_drops_an_active_agent_run_section():
    """Mutation target: Step B must skip (never drop) an "agent-run"
    section, even when everything droppable around it is dropped."""
    def _sections():
        old_run = ("run", [f"⏳ `Bash: old-{i} " + "x" * 30 + "`" for i in range(3)], None)
        agent_run = ("agent-run", ["⏳ `\U0001f916 explore · Bash: ls · 5s`"], [])
        newest_run = ("run", ["⏳ `Bash: newest`"], None)
        return [old_run, agent_run, newest_run]

    budget = 75
    body, dropped = _fit_sections(
        _sections(), _CARD_CHAR_BUDGET - budget, 32_768 - budget,
    )
    assert dropped is True
    assert "\U0001f916 explore" in body


def test_fit_sections_step_b_skips_past_an_agent_section_to_keep_shedding():
    """Step B must ``continue`` (not stop) past a still-live agent's
    section — a section positioned AFTER it must still get dropped if the
    budget demands it, proving the loop didn't halt at the agent."""
    def _sections():
        prose_a = ("prose", ["> " + "A" * 1500], None)
        agent_run = ("agent-run", ["⏳ `\U0001f916 explore · Bash: ls · 5s`"], [])
        prose_b = ("prose", ["> " + "B" * 1500], None)
        prose_c = ("prose", ["> " + "C" * 60], None)  # newest prose — protected
        newest_run = ("run", ["⏳ `Bash: newest`"], None)
        return [prose_a, agent_run, prose_b, prose_c, newest_run]

    budget = 400
    body, dropped = _fit_sections(
        _sections(), _CARD_CHAR_BUDGET - budget, 32_768 - budget,
    )
    assert dropped is True
    assert "\U0001f916 explore" in body  # never collapsed or dropped
    assert "AAAA" not in body
    assert "BBBB" not in body  # dropped too — proves the loop kept going
    assert "CCCC" in body
    assert "newest" in body


def test_build_stream_card_ex_keeps_active_agent_row_visible_under_pressure():
    """End-to-end via build_stream_card_ex: an oversized tool_history
    forces genuine dropping, but the still-active agent's row survives."""
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.busy_started_at = time.monotonic()
    sess.tool_history = [
        (f"Bash: old command number {i} " + "y" * 100, True) for i in range(300)
    ]
    idx = len(sess.tool_history)
    sess.tool_history.append(("\U0001f916 explore", False))
    sess.active_subagents["a1"] = {
        "type": "explore", "started_at": time.monotonic() - 5,
        "history_idx": idx, "activity": "Bash: ls",
    }
    card, dropped = build_stream_card_ex(sess, "Working")
    assert dropped is True
    assert len(card) <= _CARD_CHAR_BUDGET
    assert "\U0001f916 explore · Bash: ls · 0:05" in card


# ---- live and settled agent nested folds ------------------------------------

def test_live_agent_gets_a_nested_fold_once_three_calls_precede_its_newest():
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore", False)]
    sess.active_subagents["a1"] = {
        "type": "explore", "started_at": time.monotonic() - 10,
        "history_idx": 0, "activity": "Bash: ls",
        "tools": ["Bash: a", "Bash: b", "Bash: c", "Bash: d"],
    }
    card = build_stream_card(sess, "Working")
    # The fold holds the three older calls; the newest stays plain after it.
    assert "<details><summary>▸ 3 tool calls</summary>" in card
    assert f"{MARK} explore · Bash: ls · 0:10" in card
    # The nested fold sits directly beneath the agent's own row.
    assert card.index(f"{MARK} explore") < card.index("<details>")
    assert card.index("</details>") < card.index("`Bash: d`")


def test_live_agent_with_fewer_than_three_tools_shows_them_plain():
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore", False)]
    sess.active_subagents["a1"] = {
        "type": "explore", "started_at": time.monotonic() - 10,
        "history_idx": 0, "activity": "Bash: ls",
        "tools": ["Bash: a", "Bash: b"],
    }
    card = build_stream_card(sess, "Working")
    assert "<details" not in card
    assert "Bash: a" in card and "Bash: b" in card


def test_live_agent_with_no_tools_shows_only_its_own_row():
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore", False)]
    sess.active_subagents["a1"] = {
        "type": "explore", "started_at": time.monotonic(),
        "history_idx": 0, "tools": [],
    }
    card = build_stream_card(sess, "Working")
    assert "<details" not in card


def test_settled_agent_gets_a_nested_fold_from_finished_subagents():
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore · 4 tool calls · 5s", True)]
    sess.finished_subagents.append({
        "type": "explore", "started_at": 0.0, "elapsed": 5.0, "tool_count": 4,
        "tools": ["Bash: a", "Bash: b", "Bash: c", "Bash: d"], "history_idx": 0,
    })
    card = build_stream_card(sess, "Working")
    assert "<details><summary>▸ 3 tool calls</summary>" in card
    assert card.index("</details>") < card.index("`Bash: d`")
    assert f"✅ `{MARK} explore · 4 tool calls · 5s`" in card


def test_settled_agent_aged_out_past_the_cap_gets_no_fold():
    sess = TrackedSession(name="claude-jim", label="jim", status=Status.BUSY)
    sess.tool_history = [(f"{MARK} explore · 4 tool calls · 5s", True)]
    # No finished_subagents entry — simulates having aged out past
    # FINISHED_SUBAGENTS_CAP (see the eviction test above for the
    # end-to-end path through archive_finished_subagent).
    card = build_stream_card(sess, "Working")
    assert "<details" not in card
    assert f"✅ `{MARK} explore · 4 tool calls · 5s`" in card


def test_build_full_log_agents_section_lists_type_elapsed_count_and_tools():
    agents = [
        {"type": "explore", "started_at": 0.0, "elapsed": 7.0,
         "tool_count": 2, "tools": ["Bash: ls", "Read: /x"]},
        {"type": "review", "started_at": 10.0, "elapsed": 65.0,
         "tool_count": 1, "tools": ["Grep: foo"]},
    ]
    log = build_full_log(
        "jim", [("Bash: parent", True)], [], "the answer", agents=agents,
    )
    assert "\n## Agents\n" in log
    assert "- \U0001f916 `explore` (0:07, 2 tool calls)" in log
    assert "  - `Bash: ls`" in log
    assert "  - `Read: /x`" in log
    assert "- \U0001f916 `review` (1:05, 1 tool call)" in log
    assert "1 tool calls" not in log  # singular, not plural
    assert log.index("## Agents") < log.index("## Final answer")


def test_build_full_log_omits_agents_section_when_no_agents_ran():
    log_default = build_full_log("jim", [("Bash: x", True)], [], "answer")
    assert "## Agents" not in log_default
    log_empty = build_full_log(
        "jim", [("Bash: x", True)], [], "answer", agents=[],
    )
    assert "## Agents" not in log_empty
    log_none = build_full_log(
        "jim", [("Bash: x", True)], [], "answer", agents=None,
    )
    assert "## Agents" not in log_none
