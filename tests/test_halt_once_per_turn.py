"""A safety halt belongs to the turn whose call was refused (review
rev-iter1-001 of roadmap 8.158). Parallel tool calls of one message are all
refused before the transcript shows the first refusal, so each sends its
own block. Only the first halts; a block of a turn already halted, or one
that came in before another turn began, is audited only: no key, no card
written, no message dropped. A real refusal in the new turn still halts
it, and a block whose turn cannot be told halts what runs, unless a Stop
or a halt already ended that very turn. The same for a Stop pressed twice."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aipager.state import Status, TrackedSession

REASON = "Bash is in this role's deny_tools"
OLD_CARD, NEW_CARD = 42, 77


@pytest.fixture
def world(mk_bot, monkeypatch):
    bot = mk_bot()
    sess = TrackedSession(name="claude-web", label="web", status=Status.IDLE)
    sess.scope_chat_id = -1
    bot.registry._sessions[sess.name] = sess
    bot.registry.transition(sess.name, Status.BUSY)
    sess.busy_msg_id = OLD_CARD
    sess.turn_sender_id = 11
    keys = AsyncMock(return_value=True)
    monkeypatch.setattr("aipager.dtach.inject.send_keys", keys)
    monkeypatch.setattr("aipager.dtach.inject.discard_queued_input",
                        AsyncMock(return_value=True))
    dropped: list = []

    async def mark(_s, entries):
        dropped.extend(e["msg_id"] for e in entries)
    bot._mark_not_delivered = mark
    edits: list = []
    w = SimpleNamespace(bot=bot, sess=sess, keys=keys, dropped=dropped, edits=edits,
                        on_edit=None)

    async def edit(msg_id, text, chat_id=None):
        edits.append(msg_id)
        if w.on_edit is not None:
            hook, w.on_edit = w.on_edit, None
            await hook()
        return True
    bot._edit_busy_raw = edit
    return w


def escapes(w):
    return sum(1 for c in w.keys.await_args_list if c.args[1] == "Escape")


def new_turn(w, *, sender=33, preserve=False, card=NEW_CARD):
    """A message (or a continuation) starts the next turn: its card, and a
    message of somebody else waiting behind it."""
    w.bot.registry.transition(w.sess.name, Status.BUSY, preserve_job_state=preserve)
    w.sess.busy_msg_id, w.sess.turn_sender_id = card, sender
    assert w.sess.queue_prompt("waits behind the new turn", 9, "", 44)


def halt(w, mark, entries):
    return w.bot._halt_for_safety(w.sess, REASON, turn_mark=mark, turn_entries=entries)


def _new_turn_untouched(w):
    assert w.sess.status is Status.BUSY and w.sess.busy_msg_id == NEW_CARD
    assert 9 not in w.dropped and [e[1] for e in w.sess.pending_queue] == [9]


@pytest.mark.parametrize("late", ["mark", "entries", "both"])
def test_a_second_block_of_the_halted_turn_leaves_the_next_turn_alone(world, run_async, late):
    """The reviewer's probe: halt 1 goes IDLE, a member's message starts the
    next turn, then the second refused call of the halted turn is handled."""
    w = world
    a_entries = w.sess.turn_entries
    results = []

    async def meanwhile():
        new_turn(w)
        results.append(await halt(w, "A" if late != "entries" else None,
                                  a_entries if late != "mark" else None))
    w.on_edit = meanwhile
    assert run_async(halt(w, "A", a_entries)) is True
    assert results == [False]
    assert escapes(w) == 2 and w.edits == [OLD_CARD]
    _new_turn_untouched(w)


def test_several_refused_calls_of_one_message_halt_once(world, run_async):
    w = world
    e = w.sess.turn_entries

    async def three():
        return await asyncio.gather(*(halt(w, "A", e) for _ in range(3)))
    assert sorted(run_async(three())) == [False, False, True]
    assert escapes(w) == 2 and w.edits == [OLD_CARD] and w.sess.status is Status.IDLE


@pytest.mark.parametrize("who", ["member", "owner"])
def test_a_real_refusal_in_the_next_turn_halts_it(world, run_async, who):
    """The next turn (a member's message, or the owner's that waited) is
    refused itself: it is halted, on its own card."""
    w = world
    assert run_async(halt(w, "A", w.sess.turn_entries)) is True
    new_turn(w, sender=33 if who == "member" else 11)
    assert run_async(halt(w, "B", w.sess.turn_entries)) is True
    assert escapes(w) == 4 and w.edits == [OLD_CARD, NEW_CARD]
    assert w.sess.status is Status.IDLE and 9 in w.dropped


def test_a_continuation_after_a_background_agent_is_a_turn_of_its_own(world, run_async):
    """A task-notification wakes Claude after the halt: a re-entry of the
    job (no new turn_key), but a turn the halt did not end."""
    w = world
    key = w.sess.turn_key
    assert run_async(halt(w, "A", w.sess.turn_entries)) is True
    new_turn(w, preserve=True)
    assert w.sess.turn_key == key
    stale = run_async(halt(w, "A", w.sess.turn_entries))
    assert stale is False and w.sess.status is Status.BUSY
    assert run_async(halt(w, "C", w.sess.turn_entries)) is True
    assert escapes(w) == 4 and w.edits == [OLD_CARD, NEW_CARD]


def test_a_block_whose_turn_cannot_be_told_halts_what_runs(world, run_async):
    """No mark and no count (an older hook): it halts the turn running now,
    unless a halt already ended that very turn; the next turn is halted."""
    w = world
    assert run_async(halt(w, None, None)) is True
    assert run_async(halt(w, None, None)) is False
    new_turn(w)
    assert run_async(halt(w, None, None)) is True
    assert escapes(w) == 4


def test_a_block_after_a_stop_of_its_turn_says_so_once(world, run_async):
    """A Stop ended the turn, then the turn's own refusal comes in (its
    mark is new to the halts): the notice says why, no key is pressed into
    the idle session, and a second such block does nothing."""
    w = world
    assert run_async(w.bot._stop_session_core(w.sess)).ok
    assert escapes(w) == 2
    assert run_async(halt(w, "A", w.sess.turn_entries)) is True
    assert run_async(halt(w, "A", w.sess.turn_entries)) is False
    assert escapes(w) == 2


# ---- Stop pressed twice ---------------------------------------------------

def test_stop_pressed_twice_stops_once(world, run_async):
    w = world

    async def twice():
        return await asyncio.gather(w.bot._stop_session_core(w.sess),
                                    w.bot._stop_session_core(w.sess))
    outs = run_async(twice())
    assert sorted(o.ok for o in outs) == [False, True]
    assert [o.reason for o in outs if not o.ok] == ["stale"]
    assert escapes(w) == 2 and w.edits == [OLD_CARD]


def test_a_second_stop_during_the_line_never_stops_the_next_turn(world, run_async):
    w = world
    seconds = []

    async def meanwhile():
        new_turn(w, card=None)          # its card is not sent yet
        w.sess.busy_msg_id = None
        seconds.append(w.sess.tap_is_for_this_turn(OLD_CARD))
    w.on_edit = meanwhile
    assert run_async(w.bot._stop_session_core(w.sess)).ok
    assert seconds == [False]
    assert w.sess.status is Status.BUSY and escapes(w) == 2


def test_a_stop_of_the_next_turn_still_works(world, run_async):
    w = world
    assert run_async(w.bot._stop_session_core(w.sess)).ok
    new_turn(w)
    assert w.sess.tap_is_for_this_turn(NEW_CARD)
    assert run_async(w.bot._stop_session_core(w.sess)).ok
    assert escapes(w) == 4 and w.edits == [OLD_CARD, NEW_CARD]


# ---- the turn reaches the halt: hook, receiver, notify ---------------------

def test_the_hook_sends_the_turns_mark():
    from aipager import policy_snapshot as ps
    from aipager.dtach import notify_hook
    s = "claude-marked"
    assert notify_hook._turn_mark(s) == {}
    ps.mark_turn_open(s)
    mark = ps.turn_open_mark(s)
    assert mark and notify_hook._turn_mark(s) == {"turn_mark": mark}
    ps.clear_turn_open(s)
    ps.mark_turn_open(s)
    assert ps.turn_open_mark(s) not in (None, mark)      # a new turn, a new mark


def test_the_receiver_says_which_turn_the_block_is_for(run_async):
    import json

    from aipager.dtach import hook_receiver as hr
    from aipager.state import SessionRegistry
    registry = SessionRegistry()
    notify_fn = AsyncMock()
    recv = hr.HookReceiver(registry, notify_fn)
    sess = registry.get_or_create("claude-jim")
    sess.turn_entries = 5
    for mark in ("1798700000.25", 7, "x" * 100):
        run_async(recv._on_datagram(json.dumps({
            "hook_event_name": "safety_blocked", "session": "claude-jim",
            "tool": "Bash", "reason": REASON, "turn_mark": mark}).encode()))
    got = [c.args[2] for c in notify_fn.await_args_list if c.args[1] == "safety_blocked"]
    assert [(g["turn_mark"], g["turn_entries"]) for g in got] == [
        ("1798700000.25", 5), (None, 5), ("x" * 64, 5)]


@pytest.mark.parametrize("told", ["both", "mark", "entries"])
def test_a_second_block_is_audited_but_not_halted(world, run_async, monkeypatch, told):
    import aipager.audit as audit_mod
    w = world
    audited = []
    monkeypatch.setattr(audit_mod, "append", lambda **k: audited.append(k["reason"]))
    ctx = {"tool": "Bash", "reason": REASON}
    if told != "entries":
        ctx["turn_mark"] = "A"
    if told != "mark":
        ctx["turn_entries"] = w.sess.turn_entries
    run_async(w.bot.notify(w.sess, "safety_blocked", dict(ctx)))
    new_turn(w)
    run_async(w.bot.notify(w.sess, "safety_blocked", dict(ctx)))
    assert audited == [REASON, REASON]
    assert escapes(w) == 2
    _new_turn_untouched(w)


def test_a_stop_command_for_a_stopped_turn_says_so(world, run_async, mk_update):
    """/stop while the Stop (or a safety stop) of this very turn runs: one
    short sentence, never silence; the next turn is not touched."""
    from aipager import i18n
    from aipager.bot.handlers import ALREADY_STOPPED
    w = world
    w.bot.registry.last_active_session = w.sess.name
    w.sess.stopped_entries = w.sess.turn_entries        # a Stop of it runs
    update = mk_update("/stop")
    w.sess.scope_chat_id = update.effective_chat.id
    run_async(w.bot._handle_stop_cmd(update, None))
    texts = [c.args[0] for c in update.message.reply_text.await_args_list]
    assert texts == [i18n.get("en").html(ALREADY_STOPPED, session="web")]
    assert texts == ["<b>web</b> is already stopped."]
    assert escapes(w) == 0 and w.sess.status is Status.BUSY
