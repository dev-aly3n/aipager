"""Roadmap 8.177: comments Claude Code files as thinking "updates".

Claude Code 2.1.355+ with Opus 5.6 asks the API for
``thinking.display = "updates"`` (beta ``thinking-display-updates-2026-08-18``)
and writes some of Claude's comments between tool calls as a ``thinking``
block WITH text on a row that records ``"thinkingDisplay": "updates"`` and
``"staysIfReplyIsCut": true`` (both required: the first only says what was
asked for, a gateway can send real thinking under it); the
terminal shows them as "· summary". The MessageDisplay hook never fires for
them (measured in the release harness, test_114), so the busy card showed
only the ``text`` comments. They now come from the transcript and sit on
the card like the others, once, in their place. Real thinking text (a
person who turned it on: ``"summarized"``; no display recorded; any other
display) never reaches the card, and the answer, previews and the
"did the turn say something" checks still read ``text`` blocks only.

Every text here is made up.
"""

from __future__ import annotations

import json
import time
from unittest.mock import AsyncMock

import pytest

from aipager import transcript as tmod
from aipager.bot import animation as anim
from aipager.bot.animation import _ROW_SEP, build_stream_card_ex
from aipager.bot.divider import DIVIDER_SEP
from aipager.miniapp.sessions import build_timeline
from aipager.state import Status, TrackedSession

C1 = "Reading the loader module first."
C2 = "The cache key drops the region, checking the writer."
C3 = "Writer found in the nightly job, reading its schedule."
SECRET = "I should weigh whether the parser or the cache is at fault."
ANSWER = "The nightly job rewrites the cache key without the region."


# -- helpers ----------------------------------------------------------------

def _sess(tmp_path, *, hook_live=True, busy_msg_id=0):
    s = TrackedSession(name="claude-dev", label="dev", status=Status.BUSY)
    s.scope_kind = "dm"
    s.scope_chat_id = 12345
    s.busy_started_at = time.monotonic() - 10
    s.busy_msg_id = busy_msg_id
    p = tmp_path / "t.jsonl"
    p.write_bytes(b"")
    s.stream_transcript_path = str(p)
    s.stream_offset = 0
    s.stream_hook_live = hook_live
    return s


def _think(mid, text, display="updates", stays=True, **extra):
    row = {"type": "assistant", "message": {"id": mid, "content": [
        {"type": "thinking", "thinking": text, "signature": "c2ln"}]}, **extra}
    if display is not None:
        row["thinkingDisplay"] = display
    if stays is not None:
        row["staysIfReplyIsCut"] = stays
    return row


def _textrow(mid, text):
    return {"type": "assistant", "message": {"id": mid, "content": [
        {"type": "text", "text": text}]}}


def _toolrow(mid, name, i=0):
    return {"type": "assistant", "message": {"id": mid, "content": [
        {"type": "tool_use", "id": f"{mid}-{i}", "name": name, "input": {}}]}}


def _write(path, *rows):
    with open(path, "ab") as fh:
        for row in rows:
            fh.write((json.dumps(row) + "\n").encode("utf-8"))


def _sync_anchors_from_transcript(sess):
    """The scan as the daemon runs it: a fresh read (the hook handler's
    prefetch keeps the lines it read for a few seconds, empty ones too)."""
    tmod._PREFETCHED.clear()
    return anim._sync_anchors_from_transcript(sess)


def _read_stream_text(sess):
    tmod._PREFETCHED.clear()
    return anim._read_stream_text(sess)


def _rows(card: str) -> list[str]:
    body, sep, _status = card.rpartition(DIVIDER_SEP)
    return body.split(_ROW_SEP) if sep and body else []


def _at(rows, needle):
    hits = [i for i, r in enumerate(rows) if needle in r]
    assert hits, f"{needle!r} not in {rows}"
    return hits[0]


def _tool(bot, run_async, sess, summary):
    run_async(bot.notify(sess, "tool_use", {
        "tool_name": summary.split(":", 1)[0], "tool_summary": summary,
    }))


def _hook_text(bot, run_async, sess, delta, mid, final=True):
    run_async(bot.notify(sess, "assistant_text", {
        "delta": delta, "message_id": mid, "index": 0, "final": final,
    }))


# -- which thinking blocks are comments -----------------------------------------

@pytest.mark.parametrize("display,stays,text,want", [
    ("updates", True, C2, C2),
    ("summarized", True, SECRET, ""),        # a person turned thinking text on
    (None, True, SECRET, ""),                # nothing recorded: older Claude Code, other setups
    ("omitted", True, SECRET, ""),
    ("highlights", True, SECRET, ""),
    ("Updates", True, SECRET, ""),           # exact value only
    ("updates", None, SECRET, ""),           # asked for updates, a gateway sent real thinking
    ("updates", False, SECRET, ""),
    ("updates", "true", SECRET, ""),         # True itself only
    ("updates", 1, SECRET, ""),
    ("updates", True, "", ""),               # ordinary thinking: empty text
    ("updates", True, "   \n", ""),
    ("updates", True, None, ""),
    ("updates", True, ["x"], ""),
], ids=["updates", "summarized", "no-display", "omitted", "highlights",
        "other-case", "no-stays", "stays-false", "stays-string", "stays-one",
        "empty", "blank", "none", "not-a-string"])
def test_summary_comment_text_only_for_updates_with_text(display, stays, text, want):
    entry = {"type": "assistant"}
    if display is not None:
        entry["thinkingDisplay"] = display
    if stays is not None:
        entry["staysIfReplyIsCut"] = stays
    block = {"type": "thinking", "thinking": text}
    assert tmod.summary_comment_text(entry, block) == want


def test_summary_comment_text_ignores_other_block_types():
    entry = {"thinkingDisplay": "updates", "staysIfReplyIsCut": True}
    assert tmod.summary_comment_text(entry, {"type": "text", "text": C2, "thinking": C2}) == ""
    assert tmod.summary_comment_text(entry, {"type": "redacted_thinking", "thinking": C2}) == ""
    assert tmod.summary_comment_text(entry, "just a string") == ""


def test_read_turn_blocks_yields_summary_items_in_file_order(tmp_path):
    p = tmp_path / "t.jsonl"
    _write(p, _textrow("m1", C1), _toolrow("m1", "Bash"),
           _think("m2", C2), _toolrow("m2", "Bash"),
           _think("m3", SECRET, display="summarized"), _toolrow("m3", "Bash"),
           _think("m4", ""), _toolrow("m4", "Read"))
    items, _off = tmod.read_turn_blocks(str(p), 0)
    assert items == [("text", C1, "m1"), ("tool", "Bash", "m1"),
                     ("summary", C2, "m2"), ("tool", "Bash", "m2"),
                     ("tool", "Bash", "m3"), ("tool", "Read", "m4")]


def test_the_answer_and_previews_still_read_text_blocks_only(tmp_path):
    """The answer must not change, nor anything that asks whether the turn
    said something: a summary is never part of them."""
    p = tmp_path / "t.jsonl"
    _write(p, _textrow("m1", C1), _toolrow("m1", "Bash"),
           _think("m2", C2), _toolrow("m2", "Bash"),
           _textrow("m3", ANSWER))
    assert tmod.read_turn_text(str(p), 0)[0] == f"{C1}\n\n{ANSWER}"
    assert tmod.extract_last_response(str(p)) == ANSWER
    assert tmod.last_real_assistant_text(str(p)) == ANSWER
    # A turn whose newest rows are summaries and tools: no text of its own.
    q = tmp_path / "q.jsonl"
    _write(q, _think("m1", C2), _toolrow("m1", "Bash"))
    assert tmod.extract_last_response(str(q)) is None
    assert tmod.last_real_assistant_text(str(q)) is None


# -- the busy card, hook live ----------------------------------------------------

def test_the_reported_turn_shows_all_three_comments_in_place(mk_bot, run_async, tmp_path):
    """The screenshot's turn: a text comment (hook) then two comments filed
    as thinking updates (transcript only), each before its own Bash row."""
    bot = mk_bot()
    sess = _sess(tmp_path)
    path = sess.stream_transcript_path
    _tool(bot, run_async, sess, "Bash: step one")
    _hook_text(bot, run_async, sess, C1, "m1")
    _write(path, _textrow("m1", C1), _toolrow("m1", "Bash"))
    _tool(bot, run_async, sess, "Bash: step two")
    _write(path, _think("m2", C2), _toolrow("m2", "Bash"))
    _sync_anchors_from_transcript(sess)
    _tool(bot, run_async, sess, "Bash: step three")
    _write(path, _think("m3", C3), _toolrow("m3", "Bash"))
    _sync_anchors_from_transcript(sess)
    _sync_anchors_from_transcript(sess)          # a second read adds nothing

    assert sess.stream_commentary == [(0, C1), (1, C2), (2, C3)]
    for final in (False, True):
        rows = _rows(build_stream_card_ex(sess, "Working", final=final)[0])
        assert [r for r in rows if r.startswith(">")] == [f"> {C1}", f"> {C2}", f"> {C3}"]
        assert _at(rows, C1) < _at(rows, "step one") < _at(rows, C2)
        assert _at(rows, C2) < _at(rows, "step two") < _at(rows, C3)
        assert _at(rows, C3) < _at(rows, "step three")


def test_real_thinking_text_never_reaches_the_card(mk_bot, run_async, tmp_path):
    bot = mk_bot()
    sess = _sess(tmp_path)
    _tool(bot, run_async, sess, "Bash: one")
    _write(sess.stream_transcript_path,
           _think("m1", SECRET, display="summarized"), _toolrow("m1", "Bash"))
    _tool(bot, run_async, sess, "Bash: two")
    _write(sess.stream_transcript_path,
           _think("m2", SECRET, display=None), _toolrow("m2", "Bash"))
    _tool(bot, run_async, sess, "Bash: three")
    _write(sess.stream_transcript_path,      # updates asked for, real thinking sent back
           _think("m3", SECRET, stays=None), _toolrow("m3", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == []
    card = build_stream_card_ex(sess, "Working", final=True)[0]
    assert "weigh whether" not in card
    assert sess.stream_tool_cursor == 3


def test_summary_before_the_hook_sentence_of_its_message_goes_above_it(
    mk_bot, run_async, tmp_path,
):
    """A message holding a summary, then text, then a tool: the hook hands
    over the text first; the summary is put in front of it, and the hook
    handler's block index follows, so a later chunk still grows the text."""
    bot = mk_bot()
    sess = _sess(tmp_path)
    _tool(bot, run_async, sess, "Bash: one")
    _hook_text(bot, run_async, sess, "First part.", "m1", final=False)
    _write(sess.stream_transcript_path, _think("m1", C2), _textrow("m1", "First part."),
           _toolrow("m1", "Bash"))
    assert _sync_anchors_from_transcript(sess) is True
    assert sess.stream_commentary == [(0, C2), (0, "First part.")]
    assert sess.stream_block_index == {"m1": 1}
    _hook_text(bot, run_async, sess, " Second part.", "m1")
    assert sess.stream_commentary == [(0, C2), (0, "First part. Second part.")]


def test_summary_after_the_text_of_its_message_stays_below_it(mk_bot, run_async, tmp_path):
    bot = mk_bot()
    sess = _sess(tmp_path)
    _tool(bot, run_async, sess, "Bash: one")
    _hook_text(bot, run_async, sess, C1, "m1")
    _write(sess.stream_transcript_path, _textrow("m1", C1), _think("m1", C2),
           _toolrow("m1", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == [(0, C1), (0, C2)]
    assert sess.stream_block_index == {"m1": 0}


def test_a_hook_chunk_grows_its_own_block_not_a_summary_added_after_it(
    mk_bot, run_async, tmp_path,
):
    """The hook grows the block its message started (by its index), not
    whatever is last: a summary read meanwhile must stay whole."""
    bot = mk_bot()
    sess = _sess(tmp_path)
    _tool(bot, run_async, sess, "Bash: one")
    _hook_text(bot, run_async, sess, "Start.", "m2", final=False)
    _write(sess.stream_transcript_path, _think("m1", C2), _toolrow("m1", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary[-1] == (0, C2)
    _hook_text(bot, run_async, sess, " More.", "m2")
    assert (0, C2) in sess.stream_commentary
    assert sess.stream_commentary[sess.stream_block_index["m2"]][1] == "Start. More."


def test_a_summary_whose_message_has_no_matched_tool_goes_at_the_cursor(tmp_path):
    """Its message's tool line not readable yet (or unmatched): the comment
    goes where the walk stands, above the next rows."""
    sess = _sess(tmp_path)
    sess.record_tool("Bash: one", True)
    sess.record_tool("Bash: two", False)
    _write(sess.stream_transcript_path, _toolrow("m1", "Bash"), _think("m2", C2))
    assert _sync_anchors_from_transcript(sess) is True
    assert sess.stream_commentary == [(1, C2)]
    # Left message m2 for m3 before any tool of m2: placed at the cursor too.
    _write(sess.stream_transcript_path, _think("m3", C3), _textrow("m4", "x"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == [(1, C2), (1, C3)]


def test_a_summary_left_behind_is_placed_before_the_next_message_claims_a_row(tmp_path):
    """A summary whose message had no tool line, followed by the next
    message's matched tool: it goes above that row, not below it."""
    sess = _sess(tmp_path)
    sess.record_tool("Bash: one", True)
    sess.record_tool("Bash: two", False)
    _write(sess.stream_transcript_path, _toolrow("m1", "Bash"), _think("m2", C2),
           _toolrow("m3", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == [(1, C2)]
    assert sess.stream_tool_cursor == 2


def test_a_summary_with_paragraphs_becomes_one_row_each(tmp_path):
    sess = _sess(tmp_path)
    sess.record_tool("Bash: one", False)
    _write(sess.stream_transcript_path, _think("m1", f"{C2}\n\n{C3}"), _toolrow("m1", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == [(0, C2), (0, C3)]


def test_summaries_are_read_while_a_job_waits(mk_bot, run_async, tmp_path):
    """A turn with a goal or an open background job: the waiting frame's
    tick still scans the transcript, and a summary shows."""
    bot = mk_bot()
    bot._edit_busy_rich = AsyncMock(return_value=True)
    bot._app.bot.send_chat_action = AsyncMock()
    sess = _sess(tmp_path, busy_msg_id=42)
    sess.record_tool("Bash: one", False)
    sess.stream_dirty = False
    _write(sess.stream_transcript_path, _think("m1", C2), _toolrow("m1", "Bash"))
    tmod._PREFETCHED.clear()
    run_async(bot._animate_tick(sess, "Working", True))
    assert sess.stream_commentary == [(0, C2)]
    assert sess.stream_dirty is True


# -- the transcript fallback (hook not live yet, e.g. after a restart) ------------------

def test_the_fallback_shows_summaries_and_never_real_thinking(tmp_path):
    sess = _sess(tmp_path, hook_live=False)
    sess.record_tool("Bash: one", True)
    sess.record_tool("Bash: two", True)
    sess.record_tool("Bash: three", True)
    _write(sess.stream_transcript_path,
           _textrow("m1", C1), _toolrow("m1", "Bash"),
           _think("m2", C2), _toolrow("m2", "Bash"),
           _think("m3", SECRET, display="summarized"), _toolrow("m3", "Bash"))
    assert _read_stream_text(sess) is True
    assert sess.stream_commentary == [(0, C1), (1, C2)]
    assert _read_stream_text(sess) is False
    assert sess.stream_commentary == [(0, C1), (1, C2)]


def test_after_the_hook_turns_live_a_fallback_read_line_is_not_read_again(
    mk_bot, run_async, tmp_path,
):
    """A daemon restart: the fallback reads the summary; then the hook
    proves itself live and the structure scan takes over from the same
    offset, so the comment is not added twice."""
    bot = mk_bot()
    sess = _sess(tmp_path, hook_live=False)
    _tool(bot, run_async, sess, "Bash: one")
    _write(sess.stream_transcript_path, _think("m1", C2), _toolrow("m1", "Bash"))
    _read_stream_text(sess)
    _tool(bot, run_async, sess, "Bash: two")
    _hook_text(bot, run_async, sess, C3, "m2")
    _write(sess.stream_transcript_path, _textrow("m2", C3), _toolrow("m2", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert [t for _a, t in sess.stream_commentary] == [C2, C3]


# -- other places that show Claude's comments ----------------------------------------

def test_the_mini_app_timeline_shows_summaries_in_place(tmp_path):
    sess = _sess(tmp_path)
    sess.record_tool("Bash: one", True)
    sess.record_tool("Bash: two", False)
    _write(sess.stream_transcript_path, _toolrow("m1", "Bash"),
           _think("m2", C2), _toolrow("m2", "Bash"))
    _sync_anchors_from_transcript(sess)
    kinds = [(r["kind"], r["text"]) for r in build_timeline(sess)]
    assert kinds == [("tool", "Bash: one"), ("commentary", C2), ("tool", "Bash: two")]


# -- an adopted card after a daemon restart --------------------------------------------

def _adopt(mk_bot, tmp_path, *, transcript=True):
    bot = mk_bot()
    bot._resume_animation_if_dead = lambda *a, **k: None
    sess = bot.registry.get_or_create("claude-dev")
    sess.label = "dev"
    sess.status = Status.UNKNOWN
    sess.busy_msg_id = 42
    if transcript:
        p = tmp_path / "t.jsonl"
        _write(p, _textrow("m0", "said before the restart"), _toolrow("m0", "Bash"))
        sess.transcript_path = str(p)
    return bot, sess


def test_an_adopted_card_reads_its_transcript_from_the_adoption_on(mk_bot, tmp_path):
    """After a restart the running turn's card is adopted; the turn's
    transcript is read from its end, card and queue scan alike, so a
    summary written afterwards shows and nothing older is replayed."""
    bot, sess = _adopt(mk_bot, tmp_path)
    size = (tmp_path / "t.jsonl").stat().st_size
    bot._adopt_running_card(sess.name, sess)
    assert sess.stream_transcript_path == sess.transcript_path
    assert sess.stream_offset == size
    assert sess.queue_scan_offset == size
    sess.record_tool("Bash: two", False)
    _write(sess.transcript_path, _think("m1", C2), _toolrow("m1", "Bash"))
    _read_stream_text(sess)
    assert sess.stream_commentary == [(0, C2)]


def test_an_adopted_card_without_a_readable_transcript_reads_nothing(mk_bot, tmp_path):
    bot, sess = _adopt(mk_bot, tmp_path, transcript=False)
    sess.transcript_path = str(tmp_path / "missing.jsonl")
    bot._adopt_running_card(sess.name, sess)
    assert sess.stream_transcript_path == ""
    assert sess.stream_offset == 0


def test_an_adopted_card_keeps_a_path_already_pinned(mk_bot, tmp_path):
    bot, sess = _adopt(mk_bot, tmp_path)
    sess.stream_transcript_path = "/pinned/elsewhere.jsonl"
    sess.stream_offset = 7
    bot._adopt_running_card(sess.name, sess)
    assert sess.stream_transcript_path == "/pinned/elsewhere.jsonl"
    assert sess.stream_offset == 7


# -- review 1 -------------------------------------------------------------------------

UUID_A = "3b9d6c3e-0d55-4f1e-9a57-6f0f3c1d2a11"     # a hook id the transcript never names


def test_summary_goes_above_its_sentence_when_the_hook_id_matches_nothing(
    mk_bot, run_async, tmp_path,
):
    """Claude Code 2.1.358: the hook names the message with a UUID of its
    own. [summary, text, tool], hook first: the summary still goes in front
    of its message's sentence, found as the newest hook block at its row
    with its words."""
    bot = mk_bot()
    sess = _sess(tmp_path)
    _tool(bot, run_async, sess, "Bash: one")
    _hook_text(bot, run_async, sess, "First  part.", UUID_A)
    _write(sess.stream_transcript_path, _think("msg_1", C2), _textrow("msg_1", "First part."),
           _toolrow("msg_1", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == [(0, C2), (0, "First  part.")]
    assert sess.stream_block_index == {UUID_A: 1}


@pytest.mark.parametrize("hook_words,hook_row", [
    ("Other words.", 1),      # the newest hook block is another sentence
    ("First part.", 0),       # same words, but at another row than this message's
], ids=["other-words", "other-row"])
def test_summary_is_appended_when_its_sentence_is_not_surely_found(
    tmp_path, hook_words, hook_row,
):
    sess = _sess(tmp_path)
    sess.record_tool("Bash: one", True)
    sess.record_tool("Bash: two", False)
    sess.stream_commentary = [(hook_row, hook_words)]
    sess.stream_block_index = {UUID_A: 0}
    _write(sess.stream_transcript_path, _toolrow("msg_0", "Bash"),
           _think("msg_1", C2), _textrow("msg_1", "First part."), _toolrow("msg_1", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary[-1] == (1, C2)


def test_only_the_newest_hook_block_counts(tmp_path):
    """An older hook block with the same words at the same row is not this
    message's sentence when a newer hook block exists."""
    sess = _sess(tmp_path)
    sess.record_tool("Bash: one", False)
    sess.stream_commentary = [(0, "Done."), (0, "Something newer.")]
    sess.stream_block_index = {"u1": 0, "u2": 1}
    _write(sess.stream_transcript_path, _think("msg_1", C2), _textrow("msg_1", "Done."),
           _toolrow("msg_1", "Bash"))
    _sync_anchors_from_transcript(sess)
    assert sess.stream_commentary == [(0, "Done."), (0, "Something newer."), (0, C2)]


def test_a_summary_in_the_answer_message_is_on_the_card(mk_bot, run_async, tmp_path):
    """[summary, answer text] with no tool: the summary is a comment, shown
    after the last row on the live and the finished card; the answer text
    is not."""
    bot = mk_bot()
    sess = _sess(tmp_path)
    _tool(bot, run_async, sess, "Bash: one")
    _write(sess.stream_transcript_path, _toolrow("msg_0", "Bash"))
    _sync_anchors_from_transcript(sess)
    _hook_text(bot, run_async, sess, ANSWER, UUID_A)
    _write(sess.stream_transcript_path, _think("msg_1", C3), _textrow("msg_1", ANSWER))
    _sync_anchors_from_transcript(sess)
    for final in (False, True):
        rows = _rows(build_stream_card_ex(sess, "Working", final=final)[0])
        assert rows[-1] == f"> {C3}", rows
        assert not any(ANSWER in r for r in rows), rows


def test_the_answer_trim_walks_past_a_summary(tmp_path):
    from aipager.bot.notify import _drop_answer_tail
    sess = _sess(tmp_path)
    sess.stream_commentary = [(0, C1), (1, ANSWER), (1, C3)]
    sess.stream_summary_texts = {C3}
    sess.stream_block_index = {"u1": 0, "u2": 1, "u3": 2}
    _drop_answer_tail(sess, ANSWER)
    assert sess.stream_commentary == [(0, C1), (1, C3)]
    assert sess.stream_block_index == {"u1": 0, "u3": 1}


def test_the_fallback_marks_summaries_as_comments(tmp_path):
    sess = _sess(tmp_path, hook_live=False)
    _write(sess.stream_transcript_path, _think("m1", f"{C2}\n\n{C3}"))
    _read_stream_text(sess)
    assert sess.stream_summary_texts == {C2, C3}


def test_an_agents_row_is_never_the_parents_comment():
    entry = {"thinkingDisplay": "updates", "staysIfReplyIsCut": True, "isSidechain": True}
    assert tmod.summary_comment_text(entry, {"type": "thinking", "thinking": C2}) == ""


def test_the_turn_resets_clear_the_summary_marks(mk_bot, run_async, tmp_path):
    bot = mk_bot()
    bot.send_busy = AsyncMock(return_value=0)
    bot._animate_busy = AsyncMock()
    bot._app.bot.send_chat_action = AsyncMock()
    sess = _sess(tmp_path)
    sess.stream_summary_texts = {C2}
    run_async(bot._send_busy_and_animate(sess))
    assert sess.stream_summary_texts == set()


def test_the_finish_clears_the_summary_marks(mk_bot, run_async, tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from aipager import preferences as prefs

    async def _fake_post(method, payload, **_kw):
        return {"ok": True, "result": {"message_id": 999}}

    monkeypatch.setattr("aipager.bot.rich_message._post", _fake_post)
    bot = mk_bot()
    bot._app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=1))
    bot._app.bot.delete_message = AsyncMock()
    bot._maybe_update_bot_name = AsyncMock()
    sess = _sess(tmp_path, busy_msg_id=42)
    sess.status = Status.IDLE
    prefs.set_preference(sess.scope_chat_id, "layout", "card")
    sess.record_tool("Bash: one", True)
    sess.stream_commentary = [(0, C2)]
    sess.stream_summary_texts = {C2}
    run_async(bot.notify(sess, "idle_prompt", {"summary": "the answer"}))
    assert sess.stream_summary_texts == set()
