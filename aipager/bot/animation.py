"""Telegram bot — python-telegram-bot v22 async Application.

Single owner of all Telegram communication. Handles:
- CallbackQuery (button taps) → dtach_inject.send_keys()
- Message replies → dtach_inject.send_text_and_enter()
- /status command → show all sessions
- /<label> <prompt> → direct send to session
"""

from __future__ import annotations

import asyncio
import html as html_mod
import logging
import os
import random
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING

import httpx
from telegram.error import RetryAfter

from aipager import agent_tree, bg_shells, flood_policy, i18n, preferences
from aipager.bot import (card_rows, claude_bidi, job_wait, question_form, rm_refusal,
                         usage_note)
from aipager.bot.divider import DIVIDER_SEP, without_dividers
from aipager.bot.footer import footer, without_last_footer
from aipager.i18n import Msg, Plural, Safe, Span
from aipager.bot.keyboards import LOADING, PERM_NEEDED
from aipager.clockfmt import elapsed as clock
from aipager.config import (
    BUSY_EDIT_INTERVAL, CARD_CADENCE_FLOOR_GROUP, CARD_CADENCE_FLOOR_PRIVATE,
    CARD_RETRY_WAKE, CARD_STATE_BYPASS_MIN_GAP,
    CARD_STARVATION_BLOCK_TIMEOUT, COMPACT_ANIMATE_INTERVAL_SECONDS,
    COMPACT_ANIMATE_MAX_TICKS, FLOOD_WARNED_CEILING, FLOOD_WARNING_HOURS,
    SELF_WOKEN_CARD_DELAY, SPINNER_VERBS,
    STREAM_EDIT_INTERVAL, TELEGRAM_MAX_RETRY_AFTER,
    TYPING_INDICATOR_INTERVAL, TYPING_RETRY_WAKE,
)
from aipager.bot.flood import MUTE, FloodMuted, _key as _chat_key
from aipager.bot.flood_budget import (
    PRIORITY_ESSENTIAL,
    PRIORITY_INSTANT,
    PRIORITY_ORNAMENT,
    FloodSkipped,
    SendNotWanted,
    rate_limit_args as _rl_args,
    _retry_after_seconds as _retry_after_secs,
    card_interval,
    is_group_chat,
    small_429_wait,
)
from aipager.bot.rich_message import (
    edit_message_text_rich,
    get_rate_limiter,
    RichMessageBlocked,
    RichMessageFallbackRequired,
    RichMessageFloodBanned,
    RichMessageGone,
    send_rich_message,
)
from aipager import policy_snapshot
from aipager import transcript as transcript_mod
from aipager.transcript import read_queue_events, read_turn_blocks, read_turn_stream
from aipager.state import Status, TrackedSession

# Pure-function helpers and constants live in aipager.bot.transport
# now. Re-export the names this module uses internally so the
# TelegramBot class body below (and any external consumers like the
# tests) keeps working without changes.
from aipager.bot.transport import (  # noqa: F401
    ACTION_VERBS,
    document_upload,
    edit_text,
    TELEGRAM_BOT_DOWNLOAD_LIMIT_BYTES,
    TELEGRAM_MAX_DOC_BYTES,
    TELEGRAM_MAX_TEXT_LEN,
    TruncationFailed,
    _build_diff_block,
    _detect_api_error,
    _DIFF_MAX_CHARS,
    _DIFF_MAX_LINES,
    _ERROR_PATTERNS,
    _format_perm_detail,
    _PERM_DETAIL_CHARS,
    _extract_retry_after,
    _is_bot_blocked,
    _log_blocked_once,
    _MAX_TRUNCATIONS,
    _md_safe_boundaries,
    _message_chat_id,
    _PERSONAL_MODE_SENTINEL,
    _RETRY_AFTER_RE,
    _safe_truncate,
    _send_with_retry,
    _TRUNC_SUFFIX,
    _truncate_diff,
    resolve_chat_id,
    resolve_chat_id_int,
)

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)

# The wait before the one retry of a moved card's old-card delete after a
# small 429 (a seam: tests replace this attribute, never asyncio itself).
_card_retry_sleep = asyncio.sleep

# `_send_card_copy`'s "refused": the chat is muted or the bot is blocked, so
# the card does not move at all (None means "try the two-step copy").
_COPY_REFUSED = object()

# Strong references to the card steps a message's handler starts in the
# background (`_card_for_injected`, for every injected message, whether it
# starts a turn or is queued behind one), so none is collected mid-flight.
_CARD_TASKS: set = set()


def _card_task_done(task: "asyncio.Task") -> None:
    _CARD_TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.warning("busy card step for an injected message failed",
                    exc_info=exc)

_RICH_LIMIT = 32_768  # UTF-8 byte ceiling for rich messages
# Whole-card CHARACTER ceiling — not bytes, a distinct unit from
# _RICH_LIMIT above, and specifically Python's own len() (code points),
# confirmed against emoji-dense content: three live cards all measured
# 8,600 Python-len() characters but diverging UTF-16-unit/byte counts
# (8,600/8,600/8,605 -> 8,600/8,742/9,601 -> 8,600/9,508/11,329) all
# rendered WHOLE — Telegram's fold counts code points specifically, not
# UTF-16 units or bytes, so this budget must be (and is) checked as
# plain len(card), never an encoded length. Operator-pinned at 8,800
# after live cards at 8,002 / 8,600 / 8,800 characters rendered whole and
# 8,952 / 9,102 folded (measured cliff ~8,900-8,950). Folding never buys
# capacity — hidden text counts identically whether visible or behind a
# tap — it only buys readability. Both this and _RICH_LIMIT are checked
# against the REAL assembled string in the same pass (see _fit_sections);
# whichever binds first wins (at 8,800 characters of dense multi-byte
# content the byte ceiling can bind first, ~35 KB, so both are real).
#
# Block STRUCTURE, independently of total size, is what governs how much
# of a folding message shows before Telegram's own fold: the same
# ~8,900-character content folded almost immediately as one unbroken
# paragraph; folded just as early when rows were joined by single
# newlines (Telegram silently merges those into a handful of blocks); but
# showed roughly 50 rows before folding when rows were separated by a
# blank line, each becoming its own paragraph block. That is the
# live-measured reason every row — inside a <details> block or in the
# visible flow — must be its own blank-line-separated block (_ROW_SEP,
# below), never joined by a bare newline.
_CARD_CHAR_BUDGET = 8_800
# Fewer than this many rows in a foldable section never folds — a tap for
# two lines is worse than showing them.
_FOLD_MIN_ROWS = 3
# Rows are separated by a blank line: Telegram's rich markdown collapses a
# single newline into a space, which would run the whole timeline together.
# The SAME separator is used for rows inside a <details> block — a bare
# newline there would let Telegram silently merge them into far fewer
# blocks (live-confirmed — see _CARD_CHAR_BUDGET's own comment above for
# the measured block-structure evidence).
_ROW_SEP = "\n\n"
# How long a batch of tool rows waits for the sentence that introduced it.
# The MessageDisplay hook flushes a short preamble at message end, measured
# 20-515 ms after the batch's first PreToolUse, so this is generous. It only
# runs out when the message called tools without saying anything.
_BATCH_HOLD_SECS = 1.5
# Claude's prose renders as a blockquote; tool rows render monospace. The
# quote marker is also how the shedding pass tells the two apart.
_QUOTE_MARK = "> "
# Prefix of the row SubagentStart adds for a Task — see _match_tool_row.
_SUBAGENT_MARK = "\U0001f916 "
# Header verb for the one last render after the turn ends.
FINAL_VERB = "Done"

#: The card's verbs: callers pass the English constants ("Working",
#: "Done", "Waiting") as ids; the card shows each one's key. An unknown
#: verb is shown as passed.
_VERB_MSGS = {
    "Working": Msg("card.verb.working", "Working", note="Busy card: Claude is working"),
    FINAL_VERB: Msg("card.verb.done", "Done", note="Busy card: the turn is over"),
    "Waiting": Msg("card.verb.waiting", "Waiting",
                   note="Busy card: Claude waits for an answer to a prompt"),
}
#: The busy card's rotating verb in a chat that is not English: a short
#: list of its own in each language (the operator, 2026-10-10: the English
#: words showed in every language). An English chat keeps the whole
#: SPINNER_VERBS list, byte for byte (:func:`spinner_verbs`).
SPINNER_MSGS: tuple[Msg, ...] = (
    Msg("card.verb.spin_thinking", "Thinking",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_reasoning", "Reasoning",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_pondering", "Pondering",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_considering", "Considering",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_analyzing", "Analyzing",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_processing", "Processing",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_evaluating", "Evaluating",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_calculating", "Calculating",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_examining", "Examining",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_investigating", "Investigating",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_formulating", "Formulating",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
    Msg("card.verb.spin_crafting", "Crafting",
        note="The busy card's rotating word while Claude works: short, light, the "
             "present-progressive or noun form"),
)
_SPIN_BY_ENGLISH = {str(m): m for m in SPINNER_MSGS}
_SPIN_INDEX = {verb: i for i, verb in enumerate(SPINNER_VERBS)}


def spinner_verbs(tr) -> list[str]:
    """The verb ids a card in *tr*'s language rotates through: every one
    of SPINNER_VERBS in English, the short translated list
    (:data:`SPINNER_MSGS`) in any other language."""
    if tr.code == "en":
        return list(SPINNER_VERBS)
    return [str(m) for m in SPINNER_MSGS]


CARD_STATUS = Msg("card.status", "{mark} **{session}** · {verb}",
                  note="The busy card's last line: a mark, the session's name (bold), what "
                       "it is doing; the clock and counts follow",
                  eg={"mark": "⏳", "session": "x1", "verb": "Working"})
WAITING_STATE = Msg("card.waiting.state", "🔄 **{session}** · {phrase}",
                    note="The busy card's last line while Claude's turn ended but its "
                         "background agents still run, or while the job finishes; "
                         "{phrase} says what it waits for, or the finishing words",
                    eg={"session": "x1", "phrase": "waiting for 2 agents"})
WAITING_WORKING = Msg("card.waiting.working", "🔄 **{session}** · {agents} still working",
                      note="The busy card's last line while background agents or shells run",
                      eg={"session": "x1", "agents": "2 agents (Explore), 1 shell"})
FINISHING = Msg("card.finishing", "finishing up",
                note="A background job between its last agent and Claude's wake-up")
SHELLS = Plural("card.shells", one="{n} shell", other="{n} shells",
                note="How many background shell commands are running")
FOLD = Plural("card.fold", one="▸ {n} tool call", other="▸ {n} tool calls",
              note="A folded group of tool calls on the busy card; a tap opens it")
THINKING = Msg("card.thinking", "⚙️ <b>{session}</b> · Thinking…",
               note="The busy card's first text, before anything happened",
               eg={"session": "x1"})
COMPACTING = Msg("card.compacting", "🔄 <b>{session}</b> · Compacting{dots}",
                 note="While Claude Code compacts the conversation; {dots} are 1 to 3 dots",
                 eg={"session": "x1", "dots": ".."})
PAUSED_MD = Msg("flood.card_paused", "⏳ **{session}** · working (updates paused)",
                note="The busy card while Telegram limits this chat: still working, the "
                     "card is not updated", eg={"session": "x1"})
PAUSED_HTML = Msg("flood.card_paused_html", "⏳ <b>{session}</b> · working (updates paused)",
                  note="The busy card while Telegram limits this chat: still working, the "
                       "card is not updated", eg={"session": "x1"})
LEGACY_HEAD = Msg("card.legacy.head", "⚙️ <b>{session}</b> · {verb}…",
                  note="The plain busy card's first line; the clock follows",
                  eg={"session": "x1", "verb": "Working"})
LEGACY_AGENTS = Plural("card.legacy.agents", one="({n} agent)", other="({n} agents)",
                       note="After the turn's cost: how many agents it started")
LEGACY_EARLIER = Plural("card.legacy.earlier", one="✅ <i>{n} earlier tool</i>",
                        other="✅ <i>{n} earlier tools</i>",
                        note="The plain busy card: finished tool calls not shown")


def _verb(tr, verb: str, kind: str = "md") -> str:
    """The shown form of a card verb id. A spinner verb is the chat's
    language's own (:data:`SPINNER_MSGS`), and in English exactly the
    word passed."""
    msg = _VERB_MSGS.get(verb)
    if msg is None and verb in _SPIN_INDEX and tr.code != "en":
        msg = (_SPIN_BY_ENGLISH.get(verb)
               or SPINNER_MSGS[_SPIN_INDEX[verb] % len(SPINNER_MSGS)])
    if msg is None:
        if verb not in _SPIN_INDEX:
            log.debug("card verb %r has no key; shown as passed", verb)
        return {"md": _md_escape, "html": html_mod.escape}.get(kind, str)(verb)
    return getattr(tr, kind)(msg)
# Delay before the animate task's first tick: short so a fresh card gets
# its first real render quickly, before the regular stream cadence.
FIRST_TICK_DELAY = 1.5

# The wait a self-woken turn's deferred card sleeps before it is sent
# anyway (roadmap 8.32, `SELF_WOKEN_CARD_DELAY`). A module attribute so
# tests replace THIS and never patch asyncio.sleep, which is the global
# module — patching it through a module path has hung this suite twice
# (see CLAUDE.md). Same pattern as notify._finish_sleep.
_lazy_card_sleep = asyncio.sleep

# The wait between ``_animate_compact``'s dot ticks. A seam for the same
# reason: tests replace THIS, never ``asyncio.sleep``.
_compact_sleep = asyncio.sleep

# Card starts waiting on a previous turn's finish (roadmap 8.57), kept
# referenced until done so the loop cannot collect them mid-wait.
_GATED_CARDS: set = set()

# The longest a NEWER turn's card waits for the previous turn's finish to
# dispose of that turn's card and answer (roadmap 8.57). The finish is
# normally done in well under this even behind a flood-delayed answer; the
# bound only keeps a wedged finish from leaving a turn cardless.
FINISH_GATE_TIMEOUT = 30.0

# The sentinel `stream_last_rendered` carries while a chat is in minimal
# mode (8.27 R3). It is deliberately NOT the rendered text: the text
# contains the session label, so comparing against the text would re-send
# the line whenever a session is renamed, and a chat at 0.05 calls/s
# cannot afford an edit it does not need. Any real render replaces it, so
# leaving minimal mode re-animates normally on the next tick.
_PAUSED_CARD_TEXT = "\x00minimal-mode-paused"
# Ceiling on the session monitor's forced stale-card refresh. The refresh
# runs on the monitor's own loop, under the per-session edit lock; the
# HTTP call beneath is bounded (15s httpx timeout, one 429 retry) so this
# only matters if something upstream wedges — and then the monitor must
# get its 2s cadence back rather than hang with the card.
CARD_REFRESH_TIMEOUT = 20.0

# The one chat action this daemon sends (roadmap 8.24). Telegram's
# documented contract is that the status "is set for 5 seconds or less
# (when a message arrives from your bot, Telegram clients clear its typing
# status)", so it has to be re-sent every TYPING_INDICATOR_INTERVAL to
# stay lit, which `_animate_typing` does unconditionally — the schedule
# does NOT assume anything about what else clears the status. Whether a
# card EDIT clears it is not established: the 2026-09-12 probe saw the
# bubble lit while edits were being refused, never while one landed. The
# unconditional resend is what makes that question moot.
#
# Since 8.30 it is sent by ONE loop per CHAT, not one per busy session
# (the bubble is chat-level in every client: two sessions in one DM sent
# it twice for one bubble, ~5,400 uncounted calls on testbox), and it is
# BUDGETED as the lowest ornament — see `flood_budget.CHAT_ACTION_ENDPOINT`.
TYPING_ACTION = "typing"
# A 429 on the chat action gets ONE INFO line per chat per hour (R4) here;
# the limiter's own WARNING (`note_typing_429`) is what records it, arms
# the chat's warning regime and blocks the bubble for its retry_after. It
# must not become a log line per refresh either.
_TYPING_429_LOG_INTERVAL = 3600.0
# chat id -> monotonic stamp of the last such line. Module level, like
# `transport._LAST_BLOCKED_LOG_TS`, and LOG-ONLY state: a stale entry can
# cost at most one suppressed INFO line, never a suppressed call. Keyed
# through `flood._key`, so the same chat reached as an int (a scoped
# session) and as a str (the legacy CHAT_ID fallback) earns one line an
# hour between them rather than one each.
_TYPING_429_LOGGED: dict = {}


def _log_typing_429_once(chat, label: str, exc: Exception) -> None:
    """One INFO line per chat per hour for a SMALL 429 on the typing
    action.

    Since 8.30 the bubble is metered with the chat's messages, so a 429 on
    it is a warning about the CHAT: the limiter (``note_typing_429``) puts
    the chat in its six-hour warning regime — the earned rate capped at
    ``FLOOD_WARNED_CEILING`` (0.5/s) and climbing back on the slow
    schedule, which slows the busy card too — and refuses the bubble for
    the ``retry_after``. What it does NOT do is defer the chat or bump the
    card's backoff (Q5). INFO, not WARNING, because the limiter already
    logged the regime and there is nothing for the operator to do.

    A BAN (``retry_after`` past ``TELEGRAM_MAX_RETRY_AFTER``) is not
    logged here: :meth:`_send_typing` arms the flood mute for it, and the
    mute logs its own WARNING, exactly as for a ban on any other call.
    """
    key = _chat_key(chat)
    now = time.monotonic()
    last = _TYPING_429_LOGGED.get(key)
    if last is not None and (now - last) < _TYPING_429_LOG_INTERVAL:
        return
    _TYPING_429_LOGGED[key] = now
    log.info(
        "[%s] Telegram rate-limited the typing indicator for chat %s (%s) — "
        "the chat is in a %gh warning regime (rate capped at %g/s, card "
        "updates slower) and the bubble waits out the retry_after",
        label, chat, exc, FLOOD_WARNING_HOURS, FLOOD_WARNED_CEILING,
    )


async def send_typing_action(bot, chat, label: str) -> bool:
    """The one place aipager sends a chat action (the typing bubble):
    the busy card's :meth:`_send_typing` and ``/usage`` while it asks
    Claude Code for plan limits (``usage_cmd``). *bot* is the app's
    limiter-bound bot; *label* names the sender in logs. The callers do
    their own gates (BUSY, the mute) first. Never raises. Returns whether
    a call reached Telegram (answered or refused BY Telegram).

    SKIP KIND, ORNAMENT (8.30); a BAN answered to it mutes the chat; a
    small 429 is logged once per chat per hour (see :meth:`_send_typing`).
    """
    try:
        await bot.send_chat_action(
            chat_id=chat, action=TYPING_ACTION,
            # SKIP + ORNAMENT (8.30): the most disposable thing this
            # daemon sends, and never worth a wait.
            rate_limit_args=_rl_args(kind="skip",
                                     priority=PRIORITY_ORNAMENT),
        )
    except FloodSkipped:
        log.debug("[%s] typing indicator skipped — chat budget short",
                  label)
        return False
    except FloodMuted:
        return False
    except RetryAfter as exc:
        secs = _retry_after_secs(exc)
        if secs > TELEGRAM_MAX_RETRY_AFTER:
            # A BAN, answered to the bubble. Since 8.30 the bubble is
            # metered with the chat's messages, so this is a ban on
            # the CHAT: arm the mute exactly as `transport` and
            # `rich_message` do for theirs (review rev-iter1-001).
            # Before this, `note_ban` dropped the rate — which only
            # suspended ORNAMENTS — and the next answer went straight
            # into the ban.
            MUTE.mute(chat, secs, source="sendChatAction")
        else:
            _log_typing_429_once(chat, label, exc)
    except Exception:
        log.debug("[%s] typing indicator failed", label, exc_info=True)
    return True


def card_age_decay_enabled(sess: TrackedSession) -> bool:
    """Does this session's busy card decay with turn age (8.30 R4)?

    The ``card_age_decay`` preference, resolved per call — the scope's
    /settings value with this session's own override applied
    (``resolve_preferences``, never ``get_preferences``, so a per-session
    choice takes effect), like ``NotifyMixin._diff_preview_enabled``. On
    by default. Never cached, so a toggle flipped mid-turn takes effect on
    the next edit.

    The ONE place the answer comes from, so the animator's edit gate, the
    card's elapsed unit, the loop's wake and the session monitor's
    stale-card watchdog can never disagree about a card's tier.
    """
    return preferences.resolve_preferences(
        sess.scope_chat_id or 0, sess.preference_overrides(),
    ).card_age_decay


#: How far past an age-tier edit's due time the card loop wakes for it
#: (`_card_wake`): a timer that fires a hair early must find the gate open.
_WAKE_SLACK = 0.01


def card_age(sess: TrackedSession, now: float) -> float:
    """Seconds this card's turn has been running at *now*, or ``0.0``.

    Anchored on ``busy_started_at`` — the elapsed counter's own anchor,
    shifted forward while a permission prompt waits — so the tier a card
    is in and the counter it shows are measured from the same instant.
    """
    started = sess.busy_started_at
    if not started:
        return 0.0
    return max(now - started, 0.0)


# ── Module-level pure helpers ────────────────────────────────────────────────

def _md_escape(text: str) -> str:
    """Neutralise markdown metacharacters so a path or glob can't reformat the card."""
    return re.sub(r"([*_`\[\]])", r"\\\1", text)


def _mono(text: str) -> str:
    """Wrap *text* in a code span, sized so its own backticks can't break out.

    A code span is delimited by a run of backticks longer than any run inside
    it, and content that starts or ends with a backtick needs a space of
    padding. Backslash escapes do not apply inside a span, so the text goes in
    verbatim — which is the point: a tool summary is full of globs and paths.
    """
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _quote(text: str) -> str:
    """Render *text* as a blockquote, marking every line.

    Lazy continuation would carry an unmarked line into the quote anyway, but
    only until the first blank line — marking each one keeps a multi-paragraph
    block whole.
    """
    return "\n".join(f"{_QUOTE_MARK}{line}" for line in text.split("\n"))


def _find_tool_row(sess: TrackedSession, tool_name: str, cursor: int) -> int | None:
    """Index of the first ``tool_history`` row at or after *cursor* that a
    transcript ``tool_use`` block named *tool_name* produced, or ``None``.

    Rows are ``"Bash: ..."``-shaped for the tools that get a summary and the
    bare tool name for the rest, so a prefix test identifies both. One
    matcher for the transcript fallback's cursor walk and the exact-anchor
    scan, so the two can never disagree about which row a block is.
    """
    history = sess.tool_history
    for i in range(cursor, len(history)):
        summary = history[i][0]
        if summary == tool_name or summary.startswith(f"{tool_name}:"):
            return i
    return None


def _advance_tool_cursor(
    sess: TrackedSession, tool_name: str, cursor: int,
) -> int:
    """Walk *cursor* past the ``tool_history`` row produced by *tool_name*.

    A Task also grows a "🤖 agent" row from SubagentStart, which belongs to
    the Task's tool_use block rather than to one of its own — so the cursor
    steps over those too, keeping later prose below the agent it followed.

    Returns *cursor* unchanged when the row is not there yet, so a transcript
    that has run ahead of the hooks can never walk the cursor off the end.
    """
    history = sess.tool_history
    i = _find_tool_row(sess, tool_name, cursor)
    if i is None:
        return cursor
    i += 1
    while i < len(history) and history[i][0].startswith(_SUBAGENT_MARK):
        i += 1
    return i


def _pop_queued_target(sess: TrackedSession, content: str) -> dict | None:
    """Remove and return the queued target a transcript ``queue-operation``
    line is about, or ``None``.

    The line's ``content`` carries the injected text verbatim (the
    ``[via Telegram · @owner]`` prefix and any reply-context framing
    included), so the user's own text is a substring of it. Among the
    targets whose text appears in *content* the LONGEST wins, oldest
    first on a tie: a short message ("ok") is a substring of a longer
    one ("ok let's go with plan B") and a bare first-match would pop
    the wrong target and strand the real one (review rev-iter1-001).
    Pure apart from the pop."""
    from aipager import invisible
    # A message sent by a second Enter (roadmap 8.124) was queued without
    # the invisible character Claude Code removed: those do not count.
    content = invisible.without_context_dependent(content)
    best: int | None = None
    best_len = 0
    for i, target in enumerate(sess.queued_targets):
        text = invisible.without_context_dependent(target.get("raw_text") or "")
        if text and text in content and len(text) > best_len:
            best, best_len = i, len(text)
    return sess.queued_targets.pop(best) if best is not None else None


def _exact_anchors_available(sess: TrackedSession) -> bool:
    """Whether the transcript can place this session's hook-delivered
    sentences exactly: the hook is live (so the transcript is not being
    read for TEXT — see :func:`_read_stream_text`'s duplication guard) and
    the turn pinned a transcript path to scan."""
    return bool(sess.stream_hook_live and sess.stream_transcript_path)


def _expire_tool_batch(sess: TrackedSession) -> None:
    """Give up waiting for prose that is not coming, and stop waiting again.

    A message can call tools without saying anything. Its rows would otherwise
    stay held, and worse, the next message's prose would anchor above them and
    claim tools it never introduced. Advancing the floor here settles them
    where they are, so the next block lands below.

    A FALLBACK only, for a session whose transcript cannot be scanned. When
    it can, :func:`_sync_anchors_from_transcript` settles a silent message
    the moment its round is readable and never a moment sooner — the clock
    cannot tell a silent message from a multi-tool message whose sentence
    arrives at message END, seconds after its first row, and guessing wrong
    put every such sentence below (or in the middle of) its own rows
    ("transcript-exact-sentence-anchors"). The hold in
    :func:`_build_sections` still stops withholding rows on its own clock,
    so the live card keeps drawing them promptly either way.
    """
    if sess.stream_batch_since is None:
        return
    if _exact_anchors_available(sess):
        return
    if time.monotonic() - sess.stream_batch_since < _BATCH_HOLD_SECS:
        return
    sess.stream_anchor_floor = len(sess.tool_history)
    sess.stream_batch_since = None


def _queue_line_mono(stamp: object, now_mono: float) -> float | None:
    """A queue line's ``timestamp`` (Claude Code's ISO wall clock) on the
    monotonic clock, given *now_mono*; None when it cannot be read."""
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        wall = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return now_mono - (time.time() - wall)


#: One lock per transcript: its reads run one at a time, in the order they
#: were asked for (roadmap 8.175).
_PREFETCH_LOCKS: dict[str, asyncio.Lock] = {}


async def prefetch_transcript(sess: TrackedSession) -> None:
    """Read the turn's pinned transcript from both its offsets in a thread,
    so the next :func:`_sync_anchors_from_transcript` / :func:`_read_stream_text`
    takes the lines without touching the file on the event loop (roadmap
    8.175: a transcript can be gigabytes of screenshots; a read there takes
    ``transcript_io.LOOP_READ_BYTES`` at most). One such read per
    transcript at a time, in the order asked: a second call waits for the
    first, then reads from the offsets as they are then. Taps are handled
    meanwhile. Never raises."""
    from aipager import claude_jobs
    path = sess.stream_transcript_path
    if not path:
        return
    lock = _PREFETCH_LOCKS.get(path)
    if lock is None:
        lock = _PREFETCH_LOCKS[path] = asyncio.Lock()
    async with lock:
        try:
            await claude_jobs.off_loop(transcript_mod.prefetch, path,
                                       (sess.stream_offset, sess.queue_scan_offset))
        except Exception:  # noqa: BLE001 - the readers read for themselves then
            log.debug("[%s] transcript prefetch failed", sess.label, exc_info=True)


def _scan_queue_operations(sess: TrackedSession) -> None:
    """Read the turn's new ``queue-operation`` lines and act on them
    (design.md "turn anchor follows consumption" R4; roadmap 8.47).

    A message absorbed mid-turn, or delivered to a running background
    agent, is what moves the reply target here —
    `enqueue`/`dequeue`/bare `remove` are ignored on purpose (R7: an
    aipager-side discard is handled by the stop path; a `dequeue` — the
    message popped as the NEXT turn — fires no hook at all, so the finish
    path starts that turn itself from the still-queued target, R8, and the
    line is confirmation only). The one exception is a `dequeue` right after
    a Send now press, before any Stop: Claude cancelled the step and took
    the oldest queued message there and then (roadmap 8.64).

    Runs from :func:`_sync_anchors_from_transcript` — every tick, the
    first MessageDisplay chunk of each message, and the finish path —
    whether or not the
    MessageDisplay hook is known live, from its OWN offset
    (``queue_scan_offset``). It used to ride the structure scan, which is
    inert until the hook is known live, and shares ``stream_offset`` with
    the prose fallback that drops queue lines: after a daemon restart, in a
    turn with no preamble prose, an ``absorbed_mid_turn`` line was read past
    and lost, and the finish path started a phantom next turn for the
    absorbed message (seen live on Claude Code 2.1.283, 2026-09-26).
    """
    if not sess.stream_transcript_path:
        return
    events, sess.queue_scan_offset = read_queue_events(
        sess.stream_transcript_path, sess.queue_scan_offset,
    )
    for operation, reason, content, stamp in events:
        if (operation == "enqueue" and content
                and "<cross-session-message" in content):
            # A message from another session queued into this turn
            # ("peer message authority"): narrow the turn to its proven
            # rights at once, in case no UserPromptSubmit does it first.
            if policy_snapshot.narrow_for_peer_join(sess.name, content):
                log.info("[%s] turn narrowed: a message from another "
                         "session joined it", sess.label)
        if content and "<task-notification>" in content:
            # A background shell that ended while this turn ran: Claude
            # Code queues its notification (`enqueue`, then an
            # `absorbed_mid_turn` remove) and fires no hook for it, so
            # this line is the only prompt sign of the end. Read from
            # every operation; an id already ended is gone, so a repeat
            # changes nothing.
            now = time.monotonic()
            for task_id, status, exit_code in \
                    bg_shells.parse_shell_ends(content):
                sess.end_bg_shell(task_id, status, now, exit_code)
            # An agent's notification taken mid-turn fires no
            # UserPromptSubmit either: its still-running note (it stopped
            # with work of its own still going, and resumes later) is read
            # here too, or the agent would show done within the settle.
            # Logged only when it revives the agent: the note is read from
            # both the enqueue and the remove line, and an agent already
            # running (a waiting parent) changes nothing.
            # A notification queued before its agent's latest start is
            # about an older stop (it resumed since): its enqueue line
            # dates it, for its later remove line and prompt too.
            noted_at = _queue_line_mono(stamp, now)
            for agent_id, note in agent_tree.still_running_notes(content):
                was_running = agent_id in sess.bg_agents
                if (sess.bg_agent_still_running(agent_id, now, note=note,
                                                noted_at=noted_at,
                                                queued=operation == "enqueue")
                        and not was_running):
                    log.info("[%s] agent %s stopped with work of its own "
                             "still running (taken mid-turn) - counted as "
                             "running again", sess.label, agent_id)
        if operation == "remove" and reason in (
            "absorbed_mid_turn", "delivered_to_agent",
        ):
            # A message queued while this turn ran was recorded as a
            # queued target at its submit-time pick-up (the hook
            # already deleted its note then); this line is the moment
            # Claude actually consumed it
            # ("anchor-on-transcript-consumption"). The on-disk note
            # match stays as the fallback for a note no pick-up ever
            # consumed.
            target = _pop_queued_target(sess, content or "")
            if target is not None:
                sess.stream_consumed_notes.append(target)
            else:
                consumed = policy_snapshot.consume_notes_matching(
                    sess.name, content or "",
                )
                if consumed:
                    sess.stream_consumed_notes.extend(consumed)
        elif operation == "dequeue" and sess.send_now_take_open():
            # Roadmap 8.64: a Send now that Claude Code answered by
            # cancelling the running step, not backgrounding it. It then
            # takes its OLDEST queued message as a new prompt at once, with
            # no hook: this nameless dequeue is the only trace. Consumed
            # like an absorption (reply target, 👍, its line), or the
            # finish path would start it again as the next turn. Outside a
            # fresh press a dequeue stays the ordinary next-turn pop (R8).
            # Like R8's own pop at the Stop, this assumes the head of
            # Claude's queue is the oldest Telegram target; a terminal-typed
            # message or a task notification queued ahead of it would be
            # misread (accepted, as for R8).
            if sess.queued_targets:
                sess.stream_consumed_notes.append(sess.queued_targets.pop(0))
        elif operation == "popAll":
            # Escape pulled Claude Code's queue back into the input
            # box: this message is no longer queued, so it is not the
            # next turn's prompt — drop the target, or the finish path
            # starts a phantom turn for it. Its reaction stays 👀: the
            # text can be edited and resubmitted from the terminal
            # (measured: the one popAll on record was re-enqueued
            # 4.5 s later), and no hook would then name it. A bare
            # `remove` stays ignored: older Claude Code wrote it for
            # an absorption too.
            _pop_queued_target(sess, content or "")


def _sync_anchors_from_transcript(sess: TrackedSession) -> bool:
    """Place hook-delivered sentences exactly, from the transcript's own
    message structure ("transcript-exact-sentence-anchors").

    Claude Code flushes an assistant message's lines — its text block and
    its tool_use blocks, all sharing ``message.id`` — together, once that
    message's tool-result round ends. That is the ground truth for "which
    rows did this sentence introduce": the MessageDisplay hook delivers
    the sentence (with the same ``message_id``) only at message end, after
    the rows have landed, so arrival order alone cannot say.

    Walks the newly flushed lines from ``stream_offset``. A text line
    marks its message as pending; that message's first tool_use line is
    matched to a row (name order, from ``stream_tool_cursor`` — the same
    rule the transcript fallback has always used) and that row index
    becomes the message's exact anchor: recorded in
    ``stream_exact_anchor`` for a sentence not yet delivered, and written
    into the block ``stream_block_index`` names when it already is. Every
    matched tool line advances the cursor (stepping over the 🤖 rows a
    SubagentStart adds after an Agent row); an unmatched one is skipped —
    the transcript cannot legitimately run ahead of PreToolUse. Afterwards
    the floor is at least the cursor, so the next sentence cannot claim a
    flushed message's rows, and the batch is settled once every row is
    attributed (left open otherwise — the rows past the cursor are the
    next message's, mid-hold).

    Returns True when an existing block moved or a comment was added (the
    card needs a redraw). Never reads a text block into the card: while
    the hook is live the transcript is read only for STRUCTURE, except
    for comments filed as thinking "updates" (roadmap 8.177), which the
    hook never delivers and which are placed like a hook sentence. Inert when the hook is not live (the
    fallback owns the cursor and offset then) or no transcript is pinned —
    except for the queue scan (:func:`_scan_queue_operations`), which runs
    first, always, from its own offset.
    """
    _scan_queue_operations(sess)
    if not _exact_anchors_available(sess):
        return False
    items, sess.stream_offset = read_turn_blocks(
        sess.stream_transcript_path, sess.stream_offset,
    )
    if not items:
        return False
    changed = False
    cursor = sess.stream_tool_cursor
    pending: str | None = None
    # Roadmap 8.177: comments filed as thinking "updates" never reach the
    # MessageDisplay hook, so the transcript is their only source and they
    # are read here as TEXT (the one exception to "structure only": the
    # hook cannot deliver them, so nothing is shown twice). Each waits for
    # its message's first matched tool row, like a hook sentence's exact
    # anchor; (message id, text, whether it came before that message's
    # text block in this read). They wait for the next matched tool row
    # (their own message's, or the next one's when theirs has none: where
    # its rows would have been), else the walk's end.
    summaries: list[tuple[str, str, bool]] = []
    texts_of: dict[str, str] = {}

    def place_summaries(row: int) -> None:
        nonlocal changed
        for smid, text, before_text in summaries:
            _add_summary_comment(sess, smid, row, text,
                                 texts_of.get(smid, "") if before_text else "")
            changed = True
        summaries.clear()

    for kind, value, mid in items:
        if kind == "queue":
            # Queue lines are handled by `_scan_queue_operations` from its
            # own offset (roadmap 8.47). Skipped FIRST so a queue item never
            # reaches `_find_tool_row` (which would otherwise stringify its
            # 4-tuple `value` into a bogus tool-name match) and never
            # disturbs `pending`/`cursor` state.
            continue
        if kind == "summary":
            summaries.append((mid, value, mid not in texts_of))
            continue
        if kind == "text":
            texts_of.setdefault(mid, value)
            pending = mid if mid and mid not in sess.stream_exact_anchor else None
            continue
        if pending is not None and mid != pending:
            # A text-only message (the answer, or one whose tool lines all
            # went unmatched) never borrows the NEXT message's first row.
            pending = None
        row = _find_tool_row(sess, value, cursor)
        if row is None:
            continue
        if summaries:
            place_summaries(row)
        if pending is not None:
            sess.stream_exact_anchor[pending] = row
            idx = sess.stream_block_index.get(pending)
            if idx is not None and 0 <= idx < len(sess.stream_commentary):
                anchor, text = sess.stream_commentary[idx]
                if anchor != row:
                    sess.stream_commentary[idx] = (row, text)
                    changed = True
            pending = None
        cursor = _advance_tool_cursor(sess, value, cursor)
    if summaries:
        place_summaries(cursor)
    sess.stream_tool_cursor = cursor
    if cursor > sess.stream_anchor_floor:
        sess.stream_anchor_floor = cursor
    if cursor >= len(sess.tool_history):
        sess.stream_batch_since = None
    return changed


class SummaryText(str):
    """The text of a card block that is a comment Claude Code filed as a
    thinking update (roadmap 8.177): the mark travels with the block, not
    with its words, so an answer that happens to say the same words is
    never taken for one. Never part of the answer."""

    __slots__ = ()


def _own_hook_block(sess: TrackedSession, mid: str, anchor: int,
                    sentence: str) -> int | None:
    """The hook-made block holding *mid*'s own sentence, or None.

    By id when the hook's message_id is the transcript's ``message.id``
    (older Claude Code). Claude Code 2.1.358's hook names messages with a
    UUID of its own that the transcript never carries, so then only the
    NEWEST hook block counts, and only when it sits at this message's row
    (*anchor*) and holds exactly its sentence (*sentence*, spacing aside):
    the hook fires at message end, before the round is written, so a
    message whose round is being read has no newer hook block. Anything
    less sure gives None (the comment is then appended: at worst just
    below the sentence, never in another message's place)."""
    idx = sess.stream_block_index.get(mid) if mid else None
    if idx is not None:
        return idx if 0 <= idx < len(sess.stream_commentary) else None
    if not sentence.strip() or not sess.stream_block_index:
        return None
    idx = max(sess.stream_block_index.values())
    if not 0 <= idx < len(sess.stream_commentary):
        return None
    at, words = sess.stream_commentary[idx]
    if at != anchor or " ".join(words.split()) != " ".join(sentence.split()):
        return None
    return idx


def _add_summary_comment(sess: TrackedSession, mid: str, anchor: int,
                         text: str, sentence: str) -> None:
    """Add a comment Claude Code filed as a thinking "update" (roadmap
    8.177) to the card's commentary at *anchor*, one row per paragraph.

    Normally appended. When the comment came before its message's own
    sentence (*sentence*: that text, "" when the comment came after it or
    the message has none) and the hook has already delivered that
    sentence (:func:`_own_hook_block`), it goes in front of it, and the
    block indexes the hook handler keeps (``stream_block_index``) shift
    with it. Every block's text is a :class:`SummaryText`: it is a comment
    even where it sits past the last tool row (the answer's own message),
    see :func:`_build_sections` and ``_drop_answer_tail``."""
    blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    if not blocks:
        return
    blocks = [SummaryText(b) for b in blocks]
    idx = _own_hook_block(sess, mid, anchor, sentence) if sentence else None
    if idx is None:
        sess.stream_commentary.extend((anchor, b) for b in blocks)
        return
    sess.stream_commentary[idx:idx] = [(anchor, b) for b in blocks]
    for key, at in list(sess.stream_block_index.items()):
        if at >= idx:
            sess.stream_block_index[key] = at + len(blocks)


def _read_stream_text(sess: TrackedSession) -> bool:
    """Append new assistant text blocks to ``sess.stream_commentary``.

    Each block is anchored to the tool row that follows it in the transcript,
    which is what places it between the right tool rows when the card is
    rendered. The anchor comes from the transcript's byte order rather than
    from ``len(sess.tool_history)`` at read time, because Claude Code fires
    PreToolUse *before* it flushes the assistant entry: by the time the prose
    is readable the row it introduces has usually already been appended, and
    anchoring on the live length pushed every comment one row too late.

    Returns True when new text arrived, False otherwise.

    # Thinking stays out of the card: it is reasoning never written for a
    # reader. The one exception is a comment Claude Code files as a
    # thinking "update" (roadmap 8.177): read_turn_stream yields it as a
    # "summary" item only when the row proves it (transcript.
    # summary_comment_text), and it is shown like any other comment.
    """
    if sess.stream_hook_live:
        # The MessageDisplay hook is wired for this session and is already
        # delivering the same prose, sooner. Reading here too would print
        # every sentence twice. Duplication is impossible in the other
        # direction: a message's transcript entry is not flushed until its
        # tool-result round ends, seconds after the hook has streamed it, so
        # the flag is always latched before the text becomes readable here.
        return False
    if not sess.stream_transcript_path:
        return False
    items, sess.stream_offset = read_turn_stream(
        sess.stream_transcript_path, sess.stream_offset,
    )
    added = False
    for kind, value in items:
        if kind == "tool":
            sess.stream_tool_cursor = _advance_tool_cursor(
                sess, value, sess.stream_tool_cursor,
            )
            continue
        # A text block can hold several paragraphs; split them so each becomes
        # its own row rather than one run-on paragraph.
        for block in value.split("\n\n"):
            block = block.strip()
            if block and kind == "summary":
                block = SummaryText(block)
            if block:
                sess.stream_commentary.append((sess.stream_tool_cursor, block))
                added = True
    return added


def _build_sections(
    sess: TrackedSession, *, final: bool = False, tr=None,
) -> list[tuple[str, list[str], list[str] | None]]:
    """The timeline as chronological SECTIONS: ``("prose", [quote rows],
    None)``, ``("run", [tool rows], None)``, ``("agent-run", [a single
    LIVE agent row], tools)`` and ``("agent-settled", [a single settled
    agent row], tools)`` alternating ("collapse-busy-card-timeline").
    Sections — not a flat row list — because per-section folding treats
    each independently: commentary never folds, an older run's own tool
    calls fold into that run's own `<details>` block, and an agent's row
    (live or settled) is never itself wrapped or dropped while its
    ``tools`` list — sourced live from ``active_subagents[id]["tools"]``
    or, once settled, from the matching ``finished_subagents`` entry via
    its ``history_idx`` — feeds that agent's OWN nested fold once it has
    4+ calls, the newest always outside it (:func:`_render_section`'s
    job, not this function's).

    ``agent_tools`` is ``None`` for ``"prose"``/``"run"`` sections (not
    applicable) and the agent's own raw tool-call summary list (verbatim
    strings, possibly empty) for ``"agent-run"``/``"agent-settled"``.

    Keeps the batch-hold (a run whose introducing sentence hasn't arrived
    yet is withheld) and the answer-filter (a hook-streamed block with no
    tool row at or after its anchor is the final answer, which belongs in
    the answer message) exactly as before. The fixed visible-tools window
    and the commentary character budget are gone: what fits is decided by
    :func:`_fit_sections`'s dual char/byte budget.

    Rows are drawn in *tr*'s language (the session's chat's when None) by
    :mod:`aipager.bot.card_rows`: stored rows stay English, English
    renders them byte for byte, and tool summaries are never translated.
    """
    if tr is None:
        tr = i18n.for_sess(sess)

    def row(summary) -> str:
        return card_rows.render_md(tr, summary)

    own = _own_row(tr)
    # Claude's commentary keeps its own direction inside the card's
    # (`claude_bidi.prose`): the direction *tr* renders in.
    card_rtl = bool(tr.rtl or tr.ltr_in_rtl)

    def prose(text: str) -> str:
        return _quote(claude_bidi.prose(text, card_rtl))

    history = sess.tool_history
    if (not final and sess.stream_hook_live
            and sess.stream_batch_since is not None
            and time.monotonic() - sess.stream_batch_since < _BATCH_HOLD_SECS):
        history = history[:sess.stream_anchor_floor]

    commentary = sess.stream_commentary
    if sess.stream_hook_live:
        # A block with no tool row at or after it is the answer (it goes
        # out as its own message), except a comment filed as a thinking
        # update in the answer's own message (roadmap 8.177): the answer
        # never holds it, so the card shows it, after the last row.
        commentary = [(a, t) for a, t in commentary
                      if a < len(history)
                      or (a >= len(sess.tool_history) and isinstance(t, SummaryText))]

    by_anchor: dict[int, list[str]] = {}
    for anchor, text in commentary:
        slot = min(max(anchor, 0), len(history))
        by_anchor.setdefault(slot, []).append(text)

    # idx -> the full active_subagents info dict (not just started_at) so
    # the renderer has type/activity/tool_count/tools available too
    # ("agent activity rows on the busy card").
    subagent_live: dict[int, dict] = {}
    for info in sess.active_subagents.values():
        idx = info.get("history_idx")
        if idx is not None:
            subagent_live[idx] = info

    # idx -> the finished_subagents entry whose archived row lives at that
    # tool_history index — the new "history_idx" link (this feature's one
    # state addition) lets a SETTLED row find its own nested-fold tools.
    finished_by_idx: dict[int, dict] = {}
    for entry in sess.finished_subagents:
        idx = entry.get("history_idx")
        if idx is not None:
            finished_by_idx[idx] = entry

    # idx -> the job's running background shell whose launch row lives
    # there: drawn as a live shell row instead of the launch's summary.
    shell_live: dict[int, dict] = {}
    for task_id in sess.job_shell_ids():
        entry = sess.bg_shells[task_id]
        idx = entry.get("history_idx")
        if idx is not None:
            shell_live[idx] = entry

    sections: list[tuple[str, list[str], list[str] | None]] = []

    def _push(kind: str, row: str, agent_tools: list[str] | None = None) -> None:
        # Agent sections (live or settled) NEVER merge with the previous
        # section, even when it is the same kind — two adjacent agents
        # must not share one tools list.
        if (sections and sections[-1][0] == kind
                and kind not in ("agent-run", "agent-settled")):
            sections[-1][1].append(row)
        else:
            sections.append((kind, [row], agent_tools))

    for i, (summary, done) in enumerate(history):
        for text in by_anchor.pop(i, ()):
            _push("prose", prose(text))
        if done == "failed":
            _push("run", own("❌", row(summary)))
        elif done == bg_shells.STOPPED:
            _push("run", own("⏹", row(summary)))
        elif done:
            settled = finished_by_idx.get(i)
            if summary.startswith(_SUBAGENT_MARK) and settled is not None:
                # A SETTLED agent row — its own section kind
                # ("agent-settled", not "run") so it is never merged into
                # a plain run section and is protected exactly like a
                # live agent's section. An aged-out entry (past
                # FINISHED_SUBAGENTS_CAP, no match here) falls through to
                # the plain "run" branch below — "same section rules as
                # any other run" per design.
                _push("agent-settled", own("✅", row(summary)),
                      list(settled.get("tools", [])))
            else:
                _push("run", own("✅", row(summary)))
        else:
            info = subagent_live.get(i)
            if info is not None:
                # A LIVE agent row — its own section kind ("agent-run", not
                # "run") so it is never itself folded or dropped while the
                # agent it represents is still active. Once settled it is
                # pushed as "agent-settled" above (the `elif done:` branch),
                # not merged into an ordinary run.
                if final:
                    # A card settled while its agent still runs (a newer
                    # turn's card carries the agent on): a snapshot, so no
                    # counter that would sit frozen under the settled
                    # status (review rev-iter2-002).
                    live = card_rows.live_agent_final(tr, info)
                else:
                    live = card_rows.live_agent(tr, info, _card_unit(sess, final))
                _push("agent-run", own("⏳", live),
                      list(info.get("tools", [])))
            elif i in shell_live:
                shell = shell_live[i]
                if final:
                    # Settled while the shell still runs: no frozen counter.
                    live = card_rows.live_shell_final(tr, shell["label"])
                else:
                    live = card_rows.live_shell(tr, shell["label"], shell["started"],
                                                _card_unit(sess, final))
                _push("run", own("⏳", live))
            else:
                _push("run", own("⏳", row(summary)))
    for slot in sorted(by_anchor):
        for text in by_anchor[slot]:
            _push("prose", prose(text))
    return sections


def _tool_fold_summary(n: int, tr=None) -> str:
    """A `<details>` block's `<summary>` text — ``"▸ N tool call(s)"``.
    ONE number: commentary never folds, so there is nothing else to
    count. Used for both an older run's own fold and an agent's nested
    fold — same shape either way. Pure. In *tr*'s language (English when
    None)."""
    return (tr or i18n.get("en")).n(FOLD, n, kind="md")


_DETAILS_PREFIX = "<details><summary>"
_DETAILS_MID = "</summary>"
_DETAILS_SUFFIX = "</details>"


def _build_details_block(summary: str, rows: list[str]) -> str:
    """Wrap *rows* (verbatim, chronological oldest-first) behind one
    tappable block: ``<details><summary>`` + *summary* + ``</summary>`` +
    a blank line + rows joined by blank lines + a blank line +
    ``</details>``. Every row is its OWN blank-line-separated block —
    never joined by a bare newline — matching ``_ROW_SEP``'s row-
    separation convention at the top level of the card (live-confirmed:
    rows separated by a blank line render one per line inside a block,
    once expanded). Never emits an ``open`` attribute: `<details>` always
    renders collapsed on this client regardless of the flag, and an
    expanded block survives a later ``editMessageText`` edit (live-
    verified), so no live-vs-settled distinction is needed. Pure."""
    return (
        f"{_DETAILS_PREFIX}{summary}{_DETAILS_MID}{_ROW_SEP}"
        f"{_ROW_SEP.join(rows)}{_ROW_SEP}{_DETAILS_SUFFIX}"
    )


_DETAILS_BLOCK_RE = re.compile(
    r"<details><summary>(.*?)</summary>.*?</details>", re.DOTALL,
)


def _strip_details_tags(markdown: str) -> str:
    """Replace EVERY `<details>...</details>` span with just its own
    captured `<summary>` text — tags gone, collapsed content gone, only
    each summary line (e.g. ``"▸ 8 tool calls"``) survives as a plain
    line, in its original chronological position. A card can carry
    several independent blocks (one per folded section, plus any agent
    nested folds); ``re.sub`` replaces every non-overlapping match by
    default, so all of them are stripped, not just the first. Used only
    by the plain-text degradation arm of
    :meth:`AnimationMixin._edit_busy_rich` — belt-and-suspenders against
    ever emitting raw `<details>`/`<summary>` markup into a message
    Telegram will render as literal, unrendered text. Pure."""
    return _DETAILS_BLOCK_RE.sub(r"\1", markdown)


_WHOLE_CODE_SPAN = re.compile(r"(`+)[^\n]*\1")


def _own_row(tr):
    """How a card row built in code, a mark and its text (``own("✅",
    body)``), is put together in *tr*: ``"✅ body"``. In the in-RTL twin
    of a left-to-right language (an English chat, Claude's text Persian:
    :attr:`~aipager.i18n.core.Tr.ltr_in_rtl`) the row is marked at both
    ends with U+200E (:meth:`~aipager.i18n.core.Tr.line`) and a body that
    is one whole code span is isolated from outside it, so the mark stays
    first on Telegram Desktop and Web and a Persian word inside the span
    cannot pull the rest of the row around it; nothing ever goes inside
    the span. A body rendered in the twin (a non-English row) loses its
    own end marks first, so the row carries one mark at each end. Claude's
    prose quotes never go through it. In a left-to-right rendering, a
    row whose first strong letter is Claude's right-to-left text (a
    Persian question) starts with U+200E (:func:`claude_bidi.row`), so
    every app lays it out left to right like the card's other rows."""
    if tr is not None and tr.ltr_in_rtl:
        def own(mark: str, body: str) -> str:
            body = tr.bare(body)
            if _WHOLE_CODE_SPAN.fullmatch(body):
                body = tr.isolate(body)
            return str(tr.line(f"{mark} {body}", kind="md"))
        return own
    if tr is not None and not tr.rtl:
        return lambda mark, body: claude_bidi.row(tr, f"{mark} {body}")
    return lambda mark, body: f"{mark} {body}"


def _render_agent_tool_rows(tools: list[str], tr=None) -> list[str]:
    """An agent's own attributed tool-call summaries, formatted the same
    way an ordinary tool row is (a checkmark plus a code span) — these
    are historical, already-attributed calls; no per-call done/failed
    state is tracked for them (``record_agent_tool`` appends on
    PreToolUse, with no separate completion event), so every row gets the
    same settled-looking mark. Marked like the card's other rows in *tr*
    (:func:`_own_row`). Pure."""
    own = _own_row(tr)
    return [own("✅", _mono(t)) for t in tools]


def _render_section(
    kind: str, rows: list[str], agent_tools: list[str] | None, *,
    is_newest_run: bool, tr=None,
) -> str:
    """Step A: a section's rendered form, decided once, independent of
    the card's budget (design.md's per-section fold rules):

    - ``"prose"`` never folds — commentary is the narrative.
    - ``"run"``: the newest run is never wrapped regardless of size
      (rule 3); otherwise folds behind its own `<details>` block once it
      has ``_FOLD_MIN_ROWS`` or more rows (rule 4), else stays plain.
    - ``"agent-run"``/``"agent-settled"``: the agent's own row (``rows[0]``)
      always stays plain and visible. Its own tool calls, if any, render
      directly beneath it — all but the newest folded behind their own
      nested `<details>` block once those reach ``_FOLD_MIN_ROWS``
      (design.md rule 5), the newest always a plain row after the fold,
      else all shown plain inline (rule 4's "a tap for two lines is worse
      than showing them" is stated as a general threshold rule, not
      scoped to ordinary run sections only — so fewer than three of an
      agent's own tool calls are shown plain rather than silently
      dropped).

    No section's form ends with a `<details>` block that could end the
    card body ("never end with collapse", 2026-10-24): an agent's fold is
    always followed by its newest call, and a folded ``"run"`` is never
    the newest run, so the newest run (never wrapped, never dropped by
    :func:`_fit_sections`) always comes after it. The divider above the
    status line therefore always follows a plain row, never Telegram's
    own line under a fold. aipager's other dividers cannot follow a fold
    either: the merged layout's comes after the card's status line, and
    the one above an answer's agents block comes after Claude's answer
    (or that merged message), which aipager never wraps in `<details>`.

    Pure."""
    if kind == "prose":
        return _ROW_SEP.join(rows)
    if kind == "run":
        if is_newest_run or len(rows) < _FOLD_MIN_ROWS:
            return _ROW_SEP.join(rows)
        return _build_details_block(_tool_fold_summary(len(rows), tr), rows)
    # "agent-run" / "agent-settled"
    agent_row = rows[0]
    tools = agent_tools or []
    if not tools:
        return agent_row
    tool_rows = _render_agent_tool_rows(tools, tr)
    # The newest call always stays plain AFTER the fold (operator,
    # 2026-10-24: "never end with collapse"). Telegram draws its own line
    # under every `<details>` block, so a card whose last section ended
    # in one showed that line right above aipager's divider: two lines
    # over the status line. The fold counts only the calls it holds, and
    # folds only when those alone reach _FOLD_MIN_ROWS.
    folded, newest = tool_rows[:-1], tool_rows[-1]
    if len(folded) >= _FOLD_MIN_ROWS:
        nested = (f"{_build_details_block(_tool_fold_summary(len(folded), tr), folded)}"
                  f"{_ROW_SEP}{newest}")
    else:
        nested = _ROW_SEP.join(tool_rows)
    return f"{agent_row}{_ROW_SEP}{nested}"


def _chop_to_fit(body: str, char_budget: int, byte_budget: int) -> str:
    """Chop *body*'s head to fit BOTH budgets, keeping the tail — the
    pre-feature byte backstop's own recency-keeping shape, just checking
    both units. The direct slice below is a fast, single-shot computation
    (never a per-character loop over the whole string); the trailing
    ``while`` is a bounded, defensive re-verification against the REAL,
    measured string — this function never returns a value without having
    actually checked it against both real bounds, rather than trusting
    the slicing arithmetic in isolation."""
    if char_budget <= 0 or byte_budget <= 0:
        return ""
    if len(body) > char_budget:
        body = "…" + body[-(char_budget - 1):] if char_budget > 1 else body[-1:]
    body_bytes = body.encode("utf-8")
    if len(body_bytes) > byte_budget:
        skeleton_bytes = len("…".encode("utf-8"))
        tail_budget = byte_budget - skeleton_bytes
        if tail_budget > 0:
            kept_tail = body_bytes[-tail_budget:].decode("utf-8", errors="ignore")
            body = "…" + kept_tail
        else:
            body = body_bytes[-byte_budget:].decode("utf-8", errors="ignore")
    # Defensive final verification against the REAL measured string. The
    # slicing above should already satisfy both bounds; this loop is the
    # actual guarantee — it removes one head character at a time and
    # re-measures for real, so no code path here can exit having only
    # trusted an estimate. Bounded: each iteration strictly shrinks the
    # string, and in practice this never iterates more than a handful of
    # times (correcting the "…" marker's own contribution, if anything).
    while body and (len(body) > char_budget or len(body.encode("utf-8")) > byte_budget):
        body = body[1:]
    if len(body) > char_budget or len(body.encode("utf-8")) > byte_budget:
        return ""
    return body


def _fit_sections(
    sections: list[tuple[str, list[str], list[str] | None]],
    reserve_chars: int, reserve_bytes: int, tr=None,
) -> tuple[str, bool]:
    """Fit the timeline under BOTH the character and byte budgets,
    per-section (design.md's "Algorithm"):

    - **Step A** — render each section's form once, via
      :func:`_render_section`, independent of the budget; cache each
      section's string so it is produced exactly once per section.
    - **Step B** — assemble the FULL candidate body string and measure
      it for real (``len()`` for characters — Telegram's fold is
      confirmed to count Python `len()` code points specifically, not
      UTF-16 units or bytes, live-measured against emoji-dense content;
      ``len(body.encode("utf-8"))`` for bytes). If both real, measured
      bounds already hold, done: this is the common case (a short turn
      renders exactly as before, no dropped content at all). Otherwise
      walk sections oldest-first: skip (never stop at) an agent section
      (live or settled) — a still-live agent can sit anywhere in the
      timeline, and skipping past it must not stop shedding newer
      sections if the budget still demands it; stop at the newest prose
      section, the newest run, or the physically last section (review
      rev-iter1-001: a trailing prose section after the newest run must
      not make the run eligible); otherwise drop the whole section
      (commentary included), REASSEMBLE the candidate body from the
      remaining sections, and measure THAT real string again — never
      inferred from a cached-length running sum, which is exactly the
      class of bug ("measured the wrong quantity while believing itself
      safe") this design replaces. Cached per-section lengths from Step A
      are used only to build each candidate string quickly, never as the
      GO/NO-GO signal on their own; the actual pass/fail decision always
      comes from measuring the real candidate. At most one reassemble+
      measure per SECTION dropped (not per row), so this stays cheap.
    - If the protected floor that remains still exceeds either real,
      measured bound, fall straight to the raw tail-keeping chop. The
      newest run and the newest prose are NEVER dropped wholesale to make
      room (design.md rule 7): a card that keeps its agent row but shows
      no tool rows at all, while its own status line still counts them,
      is worse than one whose head was cut.


    ``dropped`` is True only when a whole section was actually removed or
    the raw chop fired — never merely because some section's own content
    got wrapped in a `<details>` fold. Folding is presentation, not loss.

    Pure and deterministic. Returns ``(body, dropped)`` — the fully
    assembled body string, every fold already in its own chronological
    position, verified to satisfy both real, measured bounds (or empty,
    if even that is impossible at the given reserve sizes).
    """
    char_budget = _CARD_CHAR_BUDGET - reserve_chars
    byte_budget = _RICH_LIMIT - reserve_bytes

    kinds = [k for k, _r, _a in sections]
    all_runs = [i for i, k in enumerate(kinds) if k == "run"]
    newest_run = all_runs[-1] if all_runs else -1
    last_prose = max((i for i, k in enumerate(kinds) if k == "prose"), default=-1)

    # Step A — render each section's own form exactly once.
    texts: list[str] = [
        _render_section(kind, rows, agent_tools, is_newest_run=(i == newest_run), tr=tr)
        for i, (kind, rows, agent_tools) in enumerate(sections)
    ]

    n = len(sections)
    if n == 0:
        return "", False

    def _body(indices: list[int]) -> str:
        return _ROW_SEP.join(texts[i] for i in indices)

    def _fits(body: str) -> bool:
        return len(body) <= char_budget and len(body.encode("utf-8")) <= byte_budget

    kept = list(range(n))
    body = _body(kept)
    if _fits(body):
        return body, False

    # Step B — drop whole oldest sections, reassembling and measuring the
    # REAL candidate string after each drop (never a running-sum estimate).
    kept_flags = [True] * n
    dropped_any = False
    start = 0
    while start < n:
        if kinds[start] in ("agent-run", "agent-settled"):
            start += 1
            continue
        if start == last_prose or start == newest_run or start >= n - 1:
            # Step PAST a protected section, never stop at it (review
            # rev-iter3-001). Stopping here left later, genuinely
            # droppable sections in place — and the raw chop then landed
            # inside one of their own <details> spans, emitting a
            # dangling </details>. The protected sections themselves are
            # still never dropped; they are simply not a wall.
            start += 1
            continue
        kept_flags[start] = False
        dropped_any = True
        start += 1
        body = _body([i for i in range(n) if kept_flags[i]])
        if _fits(body):
            return body, True

    # The protected floor alone still exceeds a real, measured bound —
    # the raw chop always runs here; no path above returns without this
    # final string having actually been verified.
    body = _body([i for i in range(n) if kept_flags[i]])
    if not _fits(body):
        dropped_any = True
        # An agent row sits chronologically BEFORE the newest prose/run, so
        # a plain tail-keeping chop deletes it outright — the operator would
        # lose the only sign that a background agent is running, which is
        # exactly what the agent rows exist to show (review rev-iter1-006).
        # Keep those rows (never their nested folds, which are the bulky
        # part) and chop the NON-agent remainder — never the whole body,
        # which would still carry the agent's own section and duplicate it.
        agent_idx = [i for i in range(n) if kept_flags[i]
                     and kinds[i] in ("agent-run", "agent-settled")]
        agent_rows = [texts[i].split(_ROW_SEP, 1)[0] for i in agent_idx]
        head = _ROW_SEP.join(agent_rows)
        if agent_rows and _fits(head):
            # Assemble from the NON-agent sections only (review
            # rev-iter2-001): including the agent's own section here would
            # repeat the row already kept above it.
            #
            # No textual "repair" of the chopped result is attempted. Once
            # Step B steps past protected sections rather than stopping at
            # them (review rev-iter3-001), the only non-agent sections that
            # can survive to here are the newest prose and the newest run —
            # and neither is ever wrapped in a fold, so this cut cannot land
            # inside one. A scan for a "dangling" close tag was tried and
            # removed: it could not tell markup from a tool row whose own
            # text merely contained `</details>`, and destroyed most of the
            # card when one did (review rev-iter4-001).
            reserve = len(head) + len(_ROW_SEP)
            reserve_b = len(head.encode("utf-8")) + len(_ROW_SEP.encode("utf-8"))
            rest = _body([i for i in range(n)
                          if kept_flags[i] and i not in set(agent_idx)])
            tail = _chop_to_fit(
                rest, char_budget - reserve, byte_budget - reserve_b,
            )
            body = f"{head}{_ROW_SEP}{tail}" if tail else head
        else:
            # Fallback: even the bare agent rows do not fit, so the whole
            # body is cut. This is the ONE path where the cut can still
            # land inside a fold and leave a `</details>` without its
            # opener — reachable only with ~155+ simultaneously kept agent
            # sections carrying long type names, which is past both
            # ACTIVE_SUBAGENTS_CAP and FINISHED_SUBAGENTS_CAP combined and
            # is what state.py calls a runaway. Accepted as the same
            # severity class design.md already carries for the raw chop
            # (review rev-iter5): the alternative needs offset tracking
            # through the cut, and two rounds proved a textual repair
            # cannot tell markup from row content.
            body = _chop_to_fit(body, char_budget, byte_budget)
    return body, dropped_any


def _assemble_card(body: str, status: str) -> str:
    """Join the card's parts, status LAST ("status-line-at-card-bottom"),
    with Telegram's divider line between them (a blank line on both
    sides: rich markdown collapses a single newline into a space, and a
    ``---`` right under a line would make it a heading). The status line
    is small text, a footer block (operator, 2026-10-15: what is under the
    divider is footer text). A card with no body is its status line
    alone."""
    status = footer(status)
    return f"{body}{DIVIDER_SEP}{status}" if body else status


def _elapsed_str(started_at: float, unit: str = "s") -> str:
    """The clock since *started_at*: ``"0:45"``, ``"2:05"``, and in a
    decayed card's unit (8.30) 30 s steps, ``"23:30"`` / ``"1:23:00"``.
    One formatter (``aipager.clockfmt``) so every surface, the Mini App
    included, reads elapsed time alike."""
    return clock(time.monotonic() - started_at, unit)


def _agent_live_row(info: dict, unit: str = "s") -> str:
    """``"🤖 <name> · <activity or 'starting'> · <elapsed>"`` — the LIVE
    agent row text ("agent activity rows on the busy card"), shared
    verbatim by both card renderers. Each caller applies its OWN
    destination escaping to the whole returned string exactly as it
    already does for every other tool summary: the rich card wraps it in
    :func:`_mono` (a code span — `_md_escape` would show literal
    backslashes inside one, not protect anything), the legacy card wraps
    it in ``html.escape``. Pure — no I/O, no mutation.

    ``unit`` is the card's elapsed unit (8.30 "other counters"): at the
    30 s tiers an agent row moves in 30 s steps like the status line,
    rather than counting seconds that would sit frozen between refreshes.

    ``<name>`` is the row's card label (a helper's ``"<top> › <type>"``,
    ``TrackedSession.agent_card_label``), else its type.
    """
    agent_type = info.get("card_label") or info.get("type") or "agent"
    activity = info.get("activity") or "starting"
    elapsed = _elapsed_str(info.get("started_at", time.monotonic()), unit)
    return f"{_SUBAGENT_MARK}{agent_type} · {activity} · {elapsed}"


def _card_rtl(sess: TrackedSession, tr=None) -> bool:
    """The card's ONE direction: the chat's language's (operator,
    2026-10-17), whatever language Claude or the prompt is written in.
    The card is mostly aipager's own lines, so an English chat's card
    reads left to right and a Persian or Arabic chat's right to left;
    Claude's words on it keep their own direction
    (:mod:`aipager.bot.claude_bidi`). A message that carries Claude's
    ANSWER (the merged layout's finished card) is not a card: it takes
    the answer's direction (``Notifier._answer_rtl``, design 5.7 rule
    5) and passes it to :func:`build_stream_card_ex` itself."""
    tr = tr or i18n.for_sess(sess)
    return tr.language_rtl


def card_tr(sess: TrackedSession, tr=None, *, rich: bool = True):
    """*tr* (the session's chat's when None) in the card's direction
    (:func:`_card_rtl`, the chat language's own): what draws aipager's
    own lines on the card. *rich* ``False`` for a card sent as HTML (no
    ``is_rtl``)."""
    tr = tr or i18n.for_sess(sess)
    return tr.directed(_card_rtl(sess, tr), rich=rich)


def _card_unit(sess: TrackedSession, final: bool) -> str:
    """The unit this render's live counters use: the card's current tier
    unit, or true seconds for the settled final card."""
    if final:
        return "s"
    unit = getattr(sess, "card_elapsed_unit", "s")
    return unit if unit in ("s", "m", "h") else "s"


def _status_line(
    sess: TrackedSession, verb: str, *, final: bool = False,
    waiting: bool = False, tr=None,
) -> str:
    """The card's LAST line — its only always-visible position.

    Telegram renders a long message fully expanded and parks the viewport
    at its END, so a status at the TOP scrolls out of sight exactly when a
    turn grows long enough to need it ("status-line-at-card-bottom"). One
    helper for all three frames — ordinary busy, background-waiting, and
    the settled final card — so the waiting variant and the busy variant
    can never drift apart the way a separate header and footer did.

    Never shed: the caller appends it after :func:`_fit_sections` has
    already fitted the timeline around a reserve computed from this exact
    string, and the byte backstop truncates the body's HEAD, keeping the
    tail this line sits at the end of.
    """
    if tr is None:
        tr = i18n.for_sess(sess)
    label = sess.label
    # The card's tier unit (8.30): true seconds for the first ten minutes
    # of a turn, then 30 s steps — matching how often the card is now
    # refreshed, so a slow card still shows a counter that MOVES.
    unit = _card_unit(sess, final)

    def _clock(started: float) -> str:
        return tr.clock(time.monotonic() - started, unit)

    if waiting and not final:
        # The card follows the job (agents, job shells, the grace window).
        # With agents running it says what the bar, /status and the Mini
        # App say ("waiting for 2 agents", roadmap 8.121; each agent's
        # type is on its own row above). With only the job's shells, or
        # nothing left running, it keeps its own words: those states are
        # idle everywhere else.
        agents = sess.job_agent_count()
        shells = len(sess.job_shell_ids())
        if agents:
            line = tr.md(WAITING_STATE, session=label,
                         phrase=Safe(job_wait.phrase(tr, agents, kind="md")))
        elif shells:
            line = tr.md(WAITING_WORKING, session=label,
                         agents=Safe(tr.n(SHELLS, shells, kind="md")))
        else:
            line = tr.md(WAITING_STATE, session=label, phrase=Safe(tr.md(FINISHING)))
        if sess.busy_started_at:
            line += f" · {_clock(sess.busy_started_at)}"
        return claude_bidi.row(tr, tr.line(line, kind="md"))

    # ── Segments: state, label, verb, then the turn's live stats ──
    # Joined with " · " in every language (punctuation between stats).
    parts: list[str] = []
    if sess.busy_started_at:
        # Shown from the first second. Hiding it below 2s left the card
        # reading "⏳" with no number, then jumping straight to "5s".
        parts.append(_clock(sess.busy_started_at))

    if sess.cost_baseline is not None and sess.last_cost_usd > 0:
        delta = sess.last_cost_usd - sess.cost_baseline
        if delta > 0.001:
            parts.append(tr.num(f"${delta:.2f}"))

    if sess.tool_history:
        tally: dict[str, int] = {}
        for summary, _done in sess.tool_history:
            # Agent rows (live "🤖 <type>" or settled "🤖 <type> · N tool
            # calls · elapsed") never contribute a "🤖 ×N" tally segment —
            # their tool calls are counted on the agent's own row, not the
            # parent's tally ("agent activity rows on the busy card"
            # requirement 3). The parent's own Task/Agent tool call is a
            # different summary shape ("Agent: <description> (<type>)",
            # no 🤖 prefix) and keeps tallying normally.
            if summary.startswith(_SUBAGENT_MARK):
                continue
            # Summaries are "Read: /path", "Grep: pat in dir" or "🤖 agent-type".
            # Everything before the colon is the tool name; without one, the
            # first word stands in.
            head = summary.split(":", 1)[0] if ":" in summary else summary
            words = head.split()
            name = words[0][:20] if words else ""
            if summary.startswith(bg_shells.SHELL_ROW_PREFIX):
                # A background shell's settled row is still the Bash call
                # that launched it, as its live row was.
                name = "Bash"
            if not name:
                continue
            tally[name] = tally.get(name, 0) + 1
        # Tool names as they are; the count in the language's digits.
        parts.extend(f"{n} ×{tr.num(c)}" for n, c in tally.items())

    mark = "✅" if final else "⏳"
    line = tr.md(CARD_STATUS, mark=Safe(mark), session=label,
                 verb=Safe(_verb(tr, verb)))
    if parts:
        line += " · " + " · ".join(parts)
    # Right to left at both ends in a right-to-left card, whatever its
    # last part (a clock, a tally); left to right at both ends in the
    # in-RTL twin (a merged Persian answer in an English chat). In a
    # left-to-right card, a session name in Persian first would lay the
    # line out right to left on iPhone and Android: U+200E first then.
    return claude_bidi.row(tr, tr.line(line, kind="md"))


def build_stream_card_ex(
    sess: TrackedSession, verb: str, *, final: bool = False,
    waiting: bool = False, tr=None, rtl: bool | None = None,
) -> tuple[str, bool]:
    """Build the streaming busy-card markdown. Pure: no I/O, no mutation.

    ``final`` builds the finished card left behind after the turn: uncapped
    rows, a settled ✅ in the header, and tool rows shed oldest-first if the
    card is somehow still over the ceiling.

    ``waiting`` (design.md "model Claude Code background-agent jobs")
    swaps ONLY the status line — mark, verb and stats replaced by the
    background-job waiting presentation (agent count/type(s), elapsed) —
    while reusing the unchanged timeline assembly. Mutually exclusive with
    ``final`` in practice (a waiting job is never the settled finished
    card); ``final`` wins if both are somehow passed, since the settled
    card is the more truthful state once composed together.

    The card reads: prose and per-section `<details>` folds interleaved in
    chronological order → blank line → status line
    ("status-line-at-card-bottom").

    Returns ``(card, dropped)`` — the card string (always ≤ 8,800
    characters AND ≤ 32,768 UTF-8 bytes, whichever binds first) and
    whether a whole section was genuinely dropped or the raw chop fired
    ("collapse-busy-card-timeline": the renderer reports truncation,
    callers never re-derive it; folding a section's own content behind a
    tap is presentation, not loss, and never sets this). The plain
    :func:`build_stream_card` wrapper keeps the historical str-only
    signature for every existing call site and test.

    Drawn in the card's direction (:func:`card_tr`), or in *rtl* when the
    caller decided the message's direction itself (the merged answer,
    whose direction is the answer's).
    """
    if tr is None:
        tr = i18n.for_sess(sess)
    tr = tr.directed(_card_rtl(sess, tr) if rtl is None else rtl)
    status = _status_line(sess, verb, final=final, waiting=waiting, tr=tr)
    # A turn another Claude session started: who sent it, on top
    # ("peer message authority", display only).
    from aipager.bot import peer_notice
    peer_line = peer_notice.card_line(tr, getattr(sess, "peer_from", None))
    if peer_line:
        peer_line = claude_bidi.row(tr, peer_line)
    # A plan limit at 90% or more (roadmap 8.131): one row per window,
    # right above the divider, from the windows the edit path stamped
    # (`usage_note.windows_for`: a private chat whose person may see plan
    # usage, the session's own sign-in). Never on the finished card: it
    # stays on screen, and "resets in 3 h" would turn false.
    note_block = ""
    if not final:
        note_rows = usage_note.card_rows(tr, getattr(sess, "card_usage_windows", None),
                                         now=time.time())
        note_block = _ROW_SEP.join(claude_bidi.row(tr, tr.line(row, kind="md"))
                                   for row in note_rows)

    # Reserve: the status line plus the divider above it
    # (`_assemble_card`), so the fitter's budget is exactly what the BODY
    # may use — both units, since _fit_sections enforces the char and
    # byte ceilings in the same pass (no separate outer byte pass here).
    # The peer line and its join are reserved the same way.
    # Measured as drawn: a footer block, its HTML longer than the line.
    drawn = footer(status)
    reserve_chars = len(drawn) + len(DIVIDER_SEP)
    reserve_bytes = (len(drawn.encode("utf-8"))
                     + len(DIVIDER_SEP.encode("utf-8")))
    if peer_line:
        reserve_chars += len(peer_line) + len(_ROW_SEP)
        reserve_bytes += (len(peer_line.encode("utf-8"))
                          + len(_ROW_SEP.encode("utf-8")))
    if note_block:
        reserve_chars += len(note_block) + len(_ROW_SEP)
        reserve_bytes += (len(note_block.encode("utf-8"))
                          + len(_ROW_SEP.encode("utf-8")))

    sections = _build_sections(sess, final=final, tr=tr)
    body, dropped = _fit_sections(sections, reserve_chars, reserve_bytes, tr=tr)
    if note_block:
        body = f"{body}{_ROW_SEP}{note_block}" if body else note_block

    raw = _assemble_card(body, status)
    if peer_line:
        raw = f"{peer_line}{_ROW_SEP}{raw}"
    return raw, dropped



def final_card_has_timeline(sess: TrackedSession) -> bool:
    """Would the FINISHED card show anything above its status line?

    The card model's own answer, not a re-derivation: true exactly when
    :func:`_build_sections` (``final=True``) yields at least one section
    for the card to keep. That counts

    * a tool row of the parent turn (done, failed or still in flight),
    * a subagent row (``🤖 …``, live or settled — it lives in
      ``tool_history`` too), with its nested tool calls,
    * a prose row the card would keep: with the MessageDisplay hook live,
      a sentence anchored ABOVE a tool row (a sentence with no row after
      it is the answer, and is filtered out); on the transcript fallback,
      any commentary block still left after the finish path's
      ``_drop_answer_tail`` has trimmed the trailing blocks that merely
      repeat the answer.

    Nothing else is a row: the status line's stats (elapsed, cost, the
    tool tally), a compaction, a permission prompt or the paused-card line
    are not timeline content. A turn for which this is False leaves a card
    that says only "✅ label · Done · Ns" — the same fact the answer's own
    first line can carry (roadmap 8.32). Pure; call it AFTER
    ``_drop_answer_tail`` so it sees what the final render would.
    """
    return bool(_build_sections(sess, final=True, tr=i18n.get("en")))


def build_stream_card(
    sess: TrackedSession, verb: str, *, final: bool = False,
    waiting: bool = False, tr=None,
) -> str:
    """Historical str-returning wrapper over :func:`build_stream_card_ex`."""
    card, _ = build_stream_card_ex(sess, verb, final=final, waiting=waiting, tr=tr)
    return card


def _fmt_duration(seconds: float) -> str:
    """``"0:00"`` / ``"1:05"`` — the clock in true seconds, like
    :func:`_elapsed_str`, but over an already-computed duration (an
    agent's own frozen ``elapsed``, not "now minus started_at") for
    :func:`build_full_log`'s AGENTS section."""
    return clock(seconds)


def _log_code(text: str) -> str:
    """A tool summary for the full log: :func:`_mono` (a code span, so a
    ``*``, ``_``, ``#`` or ``<`` in a command shows as typed and its own
    backticks get a longer fence) on one line. A line break would let the
    next line start a heading or a list item and escape the span, so
    breaks become spaces; an empty summary is a span of one space."""
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return _mono(text) if text else "` `"


LOG_TITLE = Msg("log.title", "# {session} - full log",
                note="The full-log file's heading (Markdown); {session} is the session's name",
                eg={"session": "x1"})
LOG_MEMORY = Plural(
    "log.memory",
    one="_Memory holds the most recent {n} tool rows; older rows of very long turns may "
        "already be gone._",
    other="_Memory holds the most recent {n} tool rows; older rows of very long turns may "
          "already be gone._",
    note="Under the full log's heading, in italics (keep the _ at both ends). The English "
         "says rows even for 1")
LOG_AGENTS = Msg("log.agents", "## Agents", note="A heading of the full-log file (Markdown)")
LOG_AGENT = Plural("log.agent", one="- 🤖 {agent} ({clock}, {n} tool call)",
                   other="- 🤖 {agent} ({clock}, {n} tool calls)",
                   note="One agent in the full log: its type (code), how long it ran, how "
                        "many tool calls (a Markdown list item: keep the - at the start)",
                   eg={"agent": "Explore", "clock": "1:05"})
LOG_FINAL = Msg("log.final_answer", "## Final answer",
                note="A heading of the full-log file (Markdown)")


def build_full_log(
    label: str,
    tool_history: list,
    commentary: list,
    answer: str,
    *,
    agents: list[dict] | None = None,
    tr=None,
) -> str:
    """The complete play-by-play for the full-log attachment, as Markdown
    so Telegram can show the ``.md`` file itself ("layered-card-shedding"
    requirement 2): every commentary block and every tool row still held
    in memory, chronological, then the full answer. Pure — operates on
    snapshots the caller captured BEFORE the close path reset the
    streaming state.

    Layout: a ``# <label> - full log`` heading and the memory note in
    italics; each tool row its own list item (``- ✅`` done, ``- ❌``
    failed, ``- ⏳`` still running) with the summary as inline code, so a
    command shows literally and consecutive rows never run together into
    one paragraph; each commentary block a ``>`` blockquote, set off from
    the list by blank lines; then ``## Agents`` and ``## Final answer``
    with the answer verbatim.

    ``agents`` (trailing keyword, "agent activity rows on the busy card"):
    a list of ``{type, elapsed, tool_count, tools}`` dicts in
    chronological (start) order, every agent seen this turn (active and
    finished). Adds the ``## Agents`` section after the tool rows and
    before the final answer; omitted entirely when ``None``/empty.
    """
    tr = tr or i18n.get("en")
    by_anchor: dict[int, list[str]] = {}
    for anchor, text in commentary:
        slot = min(max(anchor, 0), len(tool_history))
        by_anchor.setdefault(slot, []).append(text)
    lines: list[str] = [
        tr.md(LOG_TITLE, session=Safe(label)),
        "",
        tr.n(LOG_MEMORY, len(tool_history), kind="md"),
        "",
    ]

    def _add_quote(text: str) -> None:
        # Blank lines on both sides: a quote never glues onto the list
        # item above it, and the next row starts a fresh list item. A lone
        # CR is a line break to a Markdown viewer, so it is turned into
        # one here: otherwise the line after it escapes the quote.
        if lines[-1] != "":
            lines.append("")
        lines.append(_quote(text.replace("\r\n", "\n").replace("\r", "\n")))
        lines.append("")

    for i, (summary, done) in enumerate(tool_history):
        for text in by_anchor.pop(i, ()):
            _add_quote(text)
        mark = "\u274c" if done == "failed" else ("\u2705" if done else "\u23f3")
        lines.append(f"- {mark} {card_rows.render_md(tr, str(summary), code=_log_code)}")
    for slot in sorted(by_anchor):
        for text in by_anchor[slot]:
            _add_quote(text)
    if agents:
        if lines[-1] != "":
            lines.append("")
        lines += [tr.md(LOG_AGENTS), ""]
        for agent in agents:
            agent_type = agent.get("type", "agent")
            lines.append(tr.n(
                LOG_AGENT, agent.get("tool_count", 0), kind="md",
                agent=Span(_log_code(str(agent_type))),
                clock=Safe(tr.clock(agent.get("elapsed", 0.0)))))
            for tool_summary in agent.get("tools", []):
                lines.append(f"  - {_log_code(str(tool_summary))}")
    if answer:
        if lines[-1] != "":
            lines.append("")
        lines += [tr.md(LOG_FINAL), "", answer]
    return "\n".join(lines)


def _card_edit_lock(sess: TrackedSession) -> asyncio.Lock:
    """The per-session lock every busy-card edit is built and posted
    under (``AnimationMixin._edit_busy_rich``). A finish that writes the card
    itself (the merged layout's final, a compaction deadline's last
    text) takes it too, so an edit queued or in flight before the
    finish lands before it, and one that gets the lock afterwards
    finds ``busy_msg_id`` retired and sends nothing. A leaf lock: it
    is taken inside ``animate_lock`` (the tick), never the other way
    round, and nothing awaited under it waits on the animator. Not
    re-entrant: a holder must not call ``_edit_busy_rich``.

    The price is deliberate: a finish may wait behind ONE card edit that
    already holds the lock, including that ORNAMENT's token reserve
    (about 2 s per token at a 0.5/s chat rate). The outbound gate's "an
    answer never waits behind an ornament" holds between calls in the
    queue, not for an edit already being sent for the same card; letting
    the answer overtake it is exactly what put a stale "Working" frame
    over a merged answer (2026-10-02). Do not move a finish out of this
    lock to win that time back."""
    lock = getattr(sess, "_stream_edit_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        sess._stream_edit_lock = lock
    return lock


def _question_html(tr, perm: dict, *, budget: int) -> str:
    """The open question on the card: Claude's whole question and each
    option's whole description, within *budget* shown characters."""
    question = perm.get("question")
    return question_form.render(
        tr, question if isinstance(question, str) else "?",
        perm.get("options") or [], lead="❓ ", budget=budget)


class AnimationMixin:
    """Mixin for TelegramBot — see :mod:`aipager.bot` overview."""

    async def _safe_edit_callback(
        self, query, text: str, *,
        parse_mode: str | None = None,
        reply_markup=None,
    ) -> None:
        """Edit the message tied to a callback query, swallowing
        edit-failed errors (message gone, identical content, etc.).

        Routed through ``transport.edit_text`` rather than calling
        ``query.edit_message_text`` directly (8.26 R2). A call on a PTB
        UPDATE OBJECT is not gated by anything: ``query`` is not the
        daemon's limiter-bound ``ExtBot``, so the chokepoint underneath
        never sees it, and the static sweep names it an offender for
        exactly that reason. The seam resolves the chat, returns the
        falsy ``MUTED`` sentinel while it is banned, and passes the call
        through untouched otherwise — which is also what deletes the
        hand-written mute check this function used to carry.

        This is the busy card's callback edit: a permission answer or a
        multi-select toggle, the most common tap on this product.
        """
        try:
            await edit_text(
                query, text, parse_mode=parse_mode, reply_markup=reply_markup,
            )
        except Exception:
            log.debug("callback edit failed (probably no-op)", exc_info=True)

    # ── the "typing…" indicator (roadmap 8.24) ──────────────────────────

    def _typing_chat(self, sess: TrackedSession):
        """The chat to light a "typing…" bubble in, or ``None``.

        Pure gate — no stamps, no side effects, nothing a cadence decision
        could read (R3). In order: the feature is on
        (``TYPING_INDICATOR_INTERVAL > 0`` — 0, or a negative value,
        disables it outright), there is an application to send through, the
        session is genuinely BUSY (never IDLE/INTERACTIVE/GONE, so a
        background job's waiting card shows no phantom bubble — R5), the
        chat resolves, and the chat is not flood-MUTED (a mute is a real
        ban; poking it is a fresh violation — R5).

        The once-per-interval bound is NOT here: it belongs to
        :meth:`_animate_typing`, which is the only caller and whose sleep
        IS the schedule. A second bound here would be worse than
        redundant — the task wakes exactly one interval after it last sent,
        so a gate comparing "elapsed < interval" would refuse that wake by
        a few microseconds and halve the real refresh rate.
        """
        if TYPING_INDICATOR_INTERVAL <= 0:
            return None
        if not self._app or sess.status is not Status.BUSY:
            return None
        chat = resolve_chat_id(sess)
        if not chat or MUTE.is_muted(chat):
            return None
        return chat

    async def _send_typing(self, sess: TrackedSession, chat) -> bool:
        """Send the chat action. Never raises, never waits on the chat's
        send budget. Returns whether a call reached Telegram (answered or
        refused BY Telegram) — ``False`` when nothing was sent.

        SKIP KIND, ORNAMENT (8.30 R1/R2). ``sendChatAction`` is budgeted
        again, as the chat's lowest ornament: the limiter admits it only
        with a token more to spare than a card edit needs, refuses it
        while the rolling hour has shed it or a 429 on it is still
        running, and suspends it in minimal mode — every one of those a
        ``FloodSkipped``, which is "nothing sent, try next refresh". It
        was exempt from 8.24 to 8.30, and on 2026-09-23 it earned the testbox
        DM a 429 of its own.

        The BUSY status and the mute are re-checked HERE, at send time, and
        not only in :meth:`_typing_chat`: between the gate and the await,
        the turn can end and — more to the point — another coroutine's
        answer can arm the flood mute, and every call into a live ban is a
        fresh violation that extends it (R5). Fail-closed, and it costs a
        dict lookup.

        A small 429 is logged once per chat per hour and dropped (R4; the
        limiter has already started the chat's warning regime). A BAN
        arms the flood mute, as every other path does for its own: the
        bubble is metered with the chat's messages, so a ban on it is a
        ban on the chat, and the next answer must not go into it. Anything
        else goes to debug: the indicator is an ornament, and its caller is
        a background task whose only job is this call.
        """
        if sess.status is not Status.BUSY or MUTE.is_muted(chat):
            return False
        return await send_typing_action(self._app.bot, chat, sess.label)

    def _typing_key(self, sess: TrackedSession):
        """The normalised chat a session's bubble belongs to, or ``None``.

        Keyed through ``flood._key``, like the mute and the once-an-hour
        log, so a chat reached as an ``int`` (a scoped session) and as the
        legacy ``str`` ``CHAT_ID`` is ONE chat with ONE loop.
        """
        chat = resolve_chat_id(sess)
        if not chat:
            return None
        return _chat_key(chat)

    def _typing_state(self) -> tuple[dict, dict]:
        """``(chat -> its typing task, chat -> monotonic stamp of the last
        refresh that reached Telegram)``, created on first use. Per BOT, so
        a test's fresh bot starts clean."""
        tasks = getattr(self, "_typing_tasks", None)
        if tasks is None:
            tasks = self._typing_tasks = {}
        sent = getattr(self, "_typing_sent_at", None)
        if sent is None:
            sent = self._typing_sent_at = {}
        return tasks, sent

    def _typing_sessions(self, key, sess: TrackedSession) -> list:
        """Every session whose bubble is chat *key*'s, *sess* first — the
        caller is included even if the registry does not know it, but only
        while it still resolves to *key*: a session that has MOVED to
        another chat is that chat's loop's business, and a loop that kept
        it would send a second bubble into the new chat beside that chat's
        own loop."""
        out = [sess] if self._typing_key(sess) == key else []
        for other in self.registry.all_sessions().values():
            if other is not sess and self._typing_key(other) == key:
                out.append(other)
        return out

    def _typing_period(self, members: list, now: float) -> float:
        """Seconds between this chat's bubbles right now (8.30, operator
        ruling #2): ``flood_policy.typing_interval`` on the age of the
        OLDEST busy turn among *members* — 4.5 s for ten minutes, 15 s
        after — so an hour-plus turn does not spend the
        hour's ornament share on the bubble and have it shed for forty
        minutes at a time.

        The bubble is the CHAT's, so it takes the preference of every
        session lighting it: if any busy session in the chat has
        ``card_age_decay`` off, the bubble keeps ``TYPING_INDICATOR_INTERVAL``
        (that operator asked for today's pace). No busy member — nothing
        to light — is the base interval too.
        """
        busy = [m for m in members if m.status is Status.BUSY]
        if TYPING_INDICATOR_INTERVAL <= 0 or not busy:
            return TYPING_INDICATOR_INTERVAL
        enabled = all(card_age_decay_enabled(m) for m in busy)
        oldest = max(card_age(m, now) for m in busy)
        return flood_policy.typing_interval(oldest, enabled,
                                            base=TYPING_INDICATOR_INTERVAL)

    def _typing_retry_soon(self, sess: TrackedSession) -> bool:
        """After a bubble that did not go out: is it worth retrying in
        ``TYPING_RETRY_WAKE`` rather than a whole interval?

        Only when the refusal was the budget's MOMENT, not its POLICY: the
        session is still BUSY, the chat is not muted, and the limiter
        would admit a bubble at all (``pacing_for``'s ``typing`` — not
        shed by the hour, not blocked by a 429 on it, not in minimal
        mode). A refusal on any of those lasts minutes, and retrying it
        every half second would only count refusals.
        """
        if sess.status is not Status.BUSY:
            return False
        chat = resolve_chat_id_int(sess)
        if chat is None or MUTE.is_muted(chat):
            return False
        limiter = get_rate_limiter()
        if limiter is None:
            return False
        return bool(limiter.pacing_for(chat).get("typing", False))

    def _typing_live(self, sess: TrackedSession) -> bool:
        """Is this session's chat's typing loop running right now?

        The card cadence reserves the bubble's share only for a chat that
        has a bubble (:meth:`_card_pacing`): a card started without one —
        or after it ended — keeps the whole chat to itself.
        """
        key = self._typing_key(sess)
        if key is None:
            return False
        tasks, _sent = self._typing_state()
        task = tasks.get(key)
        return task is not None and not task.done()

    async def _animate_typing(self, sess: TrackedSession) -> None:
        """Background task: keep a CHAT's "typing…" bubble lit for as long
        as any busy card in it is live (roadmap 8.24; per chat since 8.30).

        ONE LOOP PER CHAT (8.30 R2). The bubble is chat-level in every
        Telegram client, and one loop per busy SESSION sent it twice for
        one bubble whenever two sessions shared a DM — on testbox, for three
        hours. So the first call for a chat registers itself as that
        chat's loop, and a call for a chat whose loop is already live
        returns at once: calling this once per session yields one loop per
        chat. The loop outlives the session that started it for as long as
        ANY session in the chat keeps a live card, and it sends while at
        least one of them is BUSY — from the first second of the turn
        (operator ruling 2026-09-23): the cards reserve the bubble's share
        of the chat in their own cadence (:meth:`_card_pacing`) rather
        than the bubble waiting for room beside them. A bubble the budget
        refuses for a token a card edit just took is retried
        ``TYPING_RETRY_WAKE`` later (:meth:`_typing_retry_soon`).

        Its OWN task and its OWN clock, deliberately not the card's. The
        first version of 8.24 offered the indicator from inside
        ``_animate_tick``, which put it on the animator's wake grid (5.28
        to 6.6 s, past Telegram's 5 s expiry) and put a Telegram round
        trip on a card path (review rev-iter1-001/003). Here the period is
        :meth:`_typing_period` (``TYPING_INDICATOR_INTERVAL`` for a young
        turn, decaying with the oldest turn's age), measured from the start of
        each refresh, and a per-chat stamp of the last refresh that
        reached Telegram means a RESTARTED loop — a card restarted by the
        watchdog, the next turn's card — never sends sooner than one
        interval after the previous one.

        Liveness is ``busy_card_should_animate()`` — the SAME rule the
        animator, the watchdog and the resume path share — widened only by
        a self-woken turn's armed deferral (roadmap 8.32), whose card does
        not exist yet but whose session is working. The loop outlives an
        interim IDLE while a background job is open, as ``_animate_busy``
        does: the send gate (BUSY-only) keeps a waiting card dark, and the
        continuation gets its bubble back without a restart.
        """
        if TYPING_INDICATOR_INTERVAL <= 0:
            return
        key = self._typing_key(sess)
        if key is None:
            return
        tasks, sent_at = self._typing_state()
        me = asyncio.current_task()
        live = tasks.get(key)
        if live is not None and live is not me and not live.done():
            return          # this chat already has its loop
        tasks[key] = me
        try:
            while True:
                members = self._typing_sessions(key, sess)
                # A self-woken turn's deferred card (roadmap 8.32) keeps the
                # chat's bubble lit before the card exists.
                if not any(m.busy_card_should_animate() or m.lazy_card_at
                           for m in members):
                    break
                started = time.monotonic()
                # The period in force NOW: it decays with the age of the
                # chat's oldest busy turn (8.30, operator ruling #2).
                period = self._typing_period(members, started)
                last = sent_at.get(key)
                if last is not None and started - last < period:
                    # Never sooner than one interval after the chat's last
                    # refresh, whichever loop sent it.
                    await asyncio.sleep(period - (started - last))
                    continue
                sender = next(
                    (m for m in members if self._typing_chat(m) is not None),
                    None)
                sent = False
                if sender is not None:
                    chat = self._typing_chat(sender)
                    if chat is not None and await self._send_typing(sender, chat):
                        sent_at[key] = started
                        sent = True
                # Sleep the REMAINDER of the interval, so a slow round trip
                # cannot push the next refresh past Telegram's 5 s expiry.
                # Never negative, and it cannot spin: the send awaits.
                pause = max(period - (time.monotonic() - started), 0.0)
                if not sent and sender is not None and self._typing_retry_soon(sender):
                    # Refused for want of a token or a window slot THIS
                    # second — a card edit landed just before (the bubble
                    # needs one more of each than a card, `_TYPING_RESERVE`).
                    # The cadence has reserved the bubble's share, so the
                    # room is back within a token's refill: try again then,
                    # not a whole interval later with the bubble dark.
                    pause = min(pause, TYPING_RETRY_WAKE)
                await asyncio.sleep(pause)
        except asyncio.CancelledError:
            pass
        finally:
            if tasks.get(key) is me:
                del tasks[key]

    def _start_typing(self, sess: TrackedSession) -> None:
        """Make sure this session's CHAT has its typing loop, and point
        ``sess.typing_task`` at it (8.30: one loop per chat).

        Called from :meth:`_start_animation` and nowhere else: that is the
        one place a busy card starts ticking — the fresh card in
        ``_send_busy_and_animate``, the watchdog's restart and the resume
        path. A re-anchor reuses ``send_busy`` and does not come here, so
        it never restarts the schedule.

        This session's own claim is released FIRST (:meth:`_stop_typing`),
        so a restart REPLACES the loop when this is the chat's only card
        and joins the running loop when another card in the chat still
        animates — never a second loop for one chat.
        """
        self._stop_typing(sess)
        if TYPING_INDICATOR_INTERVAL <= 0:
            return
        key = self._typing_key(sess)
        tasks, _sent = self._typing_state()
        live = tasks.get(key) if key is not None else None
        if live is not None and not live.done():
            sess.typing_task = live
            return
        task = asyncio.create_task(self._animate_typing(sess))
        if key is not None:
            tasks[key] = task
        sess.typing_task = task

    def _stop_typing(self, sess: TrackedSession) -> None:
        """Release this session's claim on its chat's typing loop, and
        cancel the loop unless ANOTHER session in the chat still has a live
        card. Called from :meth:`_stop_animation`, so every path that takes
        a busy card down takes the bubble down with it — unless the bubble
        is still another card's.
        """
        task = sess.typing_task
        sess.typing_task = None
        key = self._typing_key(sess)
        tasks, _sent = self._typing_state()
        loop_task = tasks.get(key) if key is not None else None
        # A self-woken turn's armed deferral (roadmap 8.32) wants the
        # bubble too: its card does not exist yet, but its session works.
        still_wanted = key is not None and any(
            other is not sess
            and (other.busy_card_should_animate() or other.lazy_card_at)
            and self._typing_key(other) == key
            for other in self.registry.all_sessions().values()
        )
        if still_wanted:
            if task is not None and task is not loop_task and not task.done():
                task.cancel()           # a stale task of this session's own
            return
        for victim in (task, loop_task):
            if victim is not None and not victim.done():
                victim.cancel()
        if key is not None and loop_task is not None and tasks.get(key) is loop_task:
            # Forgotten NOW, not when the cancelled task gets round to its
            # `finally`: a restart in the same tick must start a fresh loop
            # rather than find this one "live".
            del tasks[key]

    # ── Notification methods (called by hook_receiver and session_monitor) ──

    async def send_busy(
        self, sess: TrackedSession, *,
        reply_to: int | None = None, disable_notification: bool = False,
        priority: str = PRIORITY_ORNAMENT, wanted=None,
    ) -> int | None:
        """Send initial 'Working...' message and start animation. Returns message_id.

        Sends the card and nothing else — in particular no chat action:
        the "typing…" bubble is :meth:`_animate_typing`'s, started by
        :meth:`_start_animation` right after this returns, because this
        function is also a CARD path (see the note at the end of the body).

        ``reply_to``/``disable_notification``/``priority`` (design.md
        "turn anchor follows consumption") let the card's move reuse this
        send for its two-step FALLBACK only (the move itself is one
        complete ``sendRichMessage``, :meth:`_send_card_copy`):
        ``reply_to`` defaults to ``sess.trigger_msg_id`` (today's
        behaviour, unchanged for every existing call site), and a
        successful send records ``sess.busy_card_trigger`` — which
        message THIS card currently replies to — so a later mismatch
        against ``trigger_msg_id`` (R3) can be detected.

        ``wanted``: the limiter asks it while the card waits for room in
        the chat's pace, and drops the card unsent once it says False
        (:meth:`_open_busy_card`: the session ended meanwhile).
        """
        if not self._app:
            return None
        target = reply_to if reply_to is not None else sess.trigger_msg_id
        text = card_tr(sess, rich=False).html(THINKING, session=sess.label)
        try:
            msg = await self._app.bot.send_message(
                resolve_chat_id(sess), text, parse_mode="HTML",
                reply_to_message_id=target,
                reply_markup=self._build_stop_keyboard(sess),
                disable_notification=disable_notification,
                # ORNAMENT (8.26 R3): the card's creation. It is the
                # single largest consumer of a chat's budget (~95 % of
                # outbound volume against the answer's ~5 %), so it is
                # the first thing pressure sheds. The card's move passes
                # INSTANT for its two-step fallback
                # (`_reanchor_busy_card_locked`).
                rate_limit_args=_rl_args(priority=priority, wanted=wanted),
            )
            # Read INSIDE the try, as this always has been: a send that
            # answers something without a `message_id` (a stub, a mocked
            # transport, a future API change) is a FAILED send, and the
            # ``except`` below is what turns it into ``None`` for the
            # caller rather than an AttributeError out of the card path.
            msg_id = msg.message_id
            # Only once the card really exists: a failed send recording
            # its target would make the card look moved when it was not,
            # and it would never be moved again.
            sess.busy_card_trigger = target
        except FloodMuted:
            # The gate refused it (8.26 R1, row A): the chat is banned and
            # this card is an ornament. No card, no crash, no traceback —
            # ABOVE the arm below, which would log a WARNING with a stack
            # trace at card cadence for a refusal that is entirely
            # expected. `None` is the caller's existing "no card" value,
            # so nothing downstream changes. This is the site whose
            # missing mute check cost 9.5 hours on 2026-09-15.
            log.debug("[%s] busy card not sent — chat flood-muted", sess.label)
            return None
        except SendNotWanted:
            # Withdrawn while it waited for room: its session ended (the
            # caller's `wanted`). Nothing was sent and nothing is owed.
            log.info("[%s] busy card dropped unsent - the session ended "
                     "while it waited for the chat's pace", sess.label)
            return None
        except FloodSkipped:
            # The budget's refusal (roadmap 8.17c): the chat is in minimal
            # mode — which a ban always leaves it in for a while after the
            # lift — and the card is an ornament. As expected as the mute
            # above and just as transient, so no stack trace either: the
            # generic arm below logged one per prompt for the whole
            # post-ban recovery. The caller owes the card
            # (`_open_busy_card`).
            log.debug("[%s] busy card not sent — ornaments suspended",
                      sess.label)
            return None
        except Exception:
            log.warning("Failed to send busy message", exc_info=True)
            return None
        # NO CHAT ACTION HERE, and that is a fix rather than an omission
        # (review rev-iter1-001). The "typing…" bubble a fresh card earns
        # is sent by `_animate_typing`, whose task `_start_animation`
        # begins the moment this function returns — see `_start_typing`.
        # Sending it from here would put a Telegram round trip on a CARD
        # path: this function is also the card move's fallback send, which
        # runs inside `_animate_tick` and holds `sess.animate_lock`, so an
        # awaited action here delays the move's fill-in edit, the old
        # card's delete and `track_message` behind it — exactly what R2
        # and R3 forbid. (The ordering that mattered is preserved for
        # free: the task's first refresh happens after this send, and
        # Telegram clears a typing status when a message from the bot
        # arrives, so an action sent BEFORE the card would be cancelled by
        # the card itself.)
        return msg_id

    @staticmethod
    def _fmt_tokens(n: int) -> str:
        """Format token count: 1.2k, 15k, 150k, etc."""
        if n >= 100_000:
            return f"{n // 1000}k"
        if n >= 1_000:
            return f"{n / 1000:.1f}k"
        return str(n)

    def _build_busy_text(self, label: str, verb: str, sess: TrackedSession,
                         tr=None) -> str:
        """Build the animated busy message text with tool history (the
        plain HTML card, and the text of an inline prompt). In *tr*'s
        language (the session's chat's when None); stored rows and tool
        summaries are shown as they are. In the card's direction
        (:func:`card_tr`) when *tr* is None: an inline permission or
        question prompt drawn into the card follows it too, since one
        message has one direction (a prompt sent as its own message keeps
        the chat's)."""
        if tr is None:
            tr = card_tr(sess, rich=False)
        elapsed = ""
        if sess.busy_started_at:
            now = time.monotonic()
            secs = int(now - sess.busy_started_at)
            unit = self._card_elapsed_unit(sess, now)
            if unit != "s":
                # A decayed card (8.30): the same tier unit as the rich card.
                elapsed = f" {tr.clock(secs, unit)}"
            elif secs >= 2:
                elapsed = f" {tr.clock(secs)}"
        text = tr.html(LEGACY_HEAD, session=label, verb=Safe(_verb(tr, verb, "html"))) + elapsed
        # Live cost delta this turn (item 4.6) + subagent count (item 4.5).
        # Only shown when there's a positive delta — sessions that haven't
        # cost anything yet don't get a misleading "$0.00".
        if sess.cost_baseline is not None and sess.last_cost_usd > 0:
            cost_delta = sess.last_cost_usd - sess.cost_baseline
            if cost_delta > 0.001:
                n_agents = sess.subagent_count_this_turn
                agent_note = (f" {tr.n(LEGACY_AGENTS, n_agents)}" if n_agents > 0 else "")
                text += f" · 💰 {tr.num(f'${cost_delta:.2f}')}{agent_note}"
        # The head is one line built from pieces: right to left at both
        # ends in a right-to-left card, whatever it ends with.
        text = tr.line(text, kind="html")
        perm = sess.pending_permission
        question = perm if perm and perm.get("ask_question") else None
        if question is not None:
            # Claude's whole question: the tool history gives way first
            # (fewer rows shown), then question_form shortens the form.
            form_len = question_form.shown_len(_question_html(
                tr, question, budget=question_form.UNLIMITED))
            visible_rows = 15
            while visible_rows > 0 and (
                    question_form.shown_len(text + self._history_html(
                        sess, tr, visible_rows)) + 2 + form_len
                    > TELEGRAM_MAX_TEXT_LEN):
                visible_rows -= 1
            text += self._history_html(sess, tr, visible_rows)
            text += "\n\n" + _question_html(
                tr, question,
                budget=TELEGRAM_MAX_TEXT_LEN - question_form.shown_len(text) - 2)
            return text
        text += self._history_html(sess, tr, 15)
        # Append inline permission display if active
        if perm:
            tool_info = perm.get("tool_info") or {}
            tool_summary = perm.get("tool_summary", str(PERM_NEEDED))
            if tr.code != "en" and ("tool_summary" not in perm
                                    or perm.get("tool_info") is None):
                # No tool details: the words, not a stored summary.
                text += f"\n\n🔐 {tr.html(PERM_NEEDED)}"
            elif tr.code != "en" and tool_info.get("name") == "AskUserQuestion":
                # The question has not arrived: the tool's name as it is.
                text += "\n\n🔐 " + tr.html(
                    LOADING, tool=Span(f"<code>{tool_info['name']}</code>"))
            else:
                text += f"\n\n🔐 <code>{html_mod.escape(tool_summary)}</code>"
            # The real command / path (hook_receiver's ``detail``), not
            # only Claude's own description of it: approving a shell
            # command on the model's summary of itself is a weak check.
            # Skipped when the summary already spells it out (a short
            # command with no description, a bare file path).
            text += _format_perm_detail(
                tool_summary, tool_info.get("detail") or "", tr=tr)
            # When Claude Code refuses a risky removal by itself (8.128).
            text += rm_refusal.clock_line_html(tr, tool_info)
        return text

    def _history_html(self, sess: TrackedSession, tr, max_visible: int) -> str:
        """The card's tool rows, the last *max_visible* of them, under an
        "earlier" line counting the finished ones not shown."""
        text = ""
        history = sess.tool_history
        if len(history) <= max_visible:
            visible = history
            hidden_done = 0
        else:
            # Count done tools that will be hidden
            hidden = history[:len(history) - max_visible]
            hidden_done = sum(1 for _, d in hidden if d)
            visible = history[len(history) - max_visible:]
        if hidden_done:
            text += f"\n{tr.n(LEGACY_EARLIER, hidden_done)}"
        # Build a map of history_idx → the full info dict for live agent
        # rows (same widening as _build_sections's subagent_live — "agent
        # activity rows on the busy card").
        _subagent_live: dict[int, dict] = {}
        for info in sess.active_subagents.values():
            idx = info.get("history_idx")
            if idx is not None:
                _subagent_live[idx] = info
        # Compute offset into tool_history for visible slice indices
        _vis_offset = len(history) - len(visible)
        for i, (summary, done) in enumerate(visible):
            if done == "failed":
                text += f"\n❌ <code>{html_mod.escape(summary)}</code>"
            elif done:
                text += f"\n✅ <code>{html_mod.escape(summary)}</code>"
            else:
                info = _subagent_live.get(_vis_offset + i)
                display = (_agent_live_row(info, self._card_elapsed_unit(sess))
                           if info is not None else summary)
                text += f"\n⏳ <code>{html_mod.escape(display)}</code>"
        return text

    async def _edit_busy_raw(self, msg_id: int, text: str,
                             reply_markup=None, *, chat_id,
                             kind: str = "blocking",
                             priority: str = PRIORITY_ORNAMENT) -> bool | None:
        """Edit busy message with pre-built text.

        ``chat_id`` is the chat the busy message lives in, and is
        required: every caller passes ``chat_id=resolve_chat_id(sess)``.
        There is no default on purpose (roadmap 8.81): the old fallback to
        the install's ``CHAT_ID``, which is a group's id on a DM+group
        install, aimed a DM card's edits at the group and left the DM card
        frozen.

        ``kind="skip"`` makes the edit skippable by the per-chat budget
        (roadmap 8.21): it returns False without touching Telegram when the
        chat cannot afford the call right now. No caller passes it today;
        the parameter exists so the two sibling card editors behave
        identically and a future skippable caller cannot land here by
        accident with the wrong semantics.

        Returns True on success, False on transient error,
        None on permanent failure (message gone).
        """
        if not self._app:
            return False
        # Flood-muted (roadmap 8.17b): skip the attempt. False, never
        # None — the mute is transient, while None means "message gone"
        # and makes every caller that inspects the result drop
        # ``busy_msg_id`` and lose the card for good.
        if MUTE.is_muted(chat_id):
            return False
        # ORNAMENT (8.26 R3) BY DEFAULT: a card edit is a card edit.
        # `kind` says "may this be refused when the budget is momentarily
        # short"; `class` says "how much is it worth". The animator
        # escalates kind skip -> blocking after two refusals so a card is
        # slow but never frozen, and the class is what keeps that
        # escalated edit from taking an answer's last token.
        #
        # `priority` is overridable for exactly one caller (8.29 T3):
        # `_render_paused_card`, whose whole job is to explain that
        # ornaments have been suspended. Sent as an ornament it is refused
        # by the suspension it exists to announce, and the user is left
        # with a card frozen mid-animation and no reason — which reads as
        # a hung bot, the state the operator paged about.
        extra = {"rate_limit_args": _rl_args(kind=kind, priority=priority)}
        try:
            await self._app.bot.edit_message_text(
                text, chat_id=chat_id, message_id=msg_id,
                parse_mode="HTML", reply_markup=reply_markup, **extra,
            )
            return True
        except FloodSkipped:
            # Before the generic arm below, whose string-matching ladder
            # would classify it by accident. False, never None: the budget
            # is transient, while None means "message gone" and costs the
            # card for good.
            return False
        except FloodMuted:
            # The gate refused the edit (8.26 R1). FALSE, NEVER NONE, for
            # exactly the reason above: a mute is transient and the card
            # must survive it. Returning None here would make every caller
            # that inspects the result drop ``busy_msg_id`` and lose the
            # card for good — over a ban that lifts by itself.
            return False
        except Exception as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return True
            if "message to edit not found" in err:
                return None  # permanent: message deleted
            log.debug("Edit busy failed: %s", e)
            return False  # transient: rate-limit, network, etc.

    async def _edit_busy_rich(
        self, sess: TrackedSession, verb: str, *, final: bool = False,
        waiting: bool = False, kind: str = "blocking",
        priority: str = PRIORITY_ORNAMENT,
    ) -> bool | None:
        """Edit the busy message with the streaming card.

        ``final`` renders the settled card the turn leaves behind: uncapped
        rows and no Stop button.

        ``waiting`` (design.md "model Claude Code background-agent jobs")
        forwards to :func:`build_stream_card_ex` — the status line becomes
        the background-job waiting presentation while the Stop button and the
        rest of the edit logic stay exactly as they are for an ordinary
        busy card, since the session genuinely can still be interrupted.

        ``kind="skip"`` (roadmap 8.21) offers the edit to the per-chat
        budget as skippable: if the chat cannot afford a call right now
        the edit is refused with no Telegram call at all, and this returns
        False with every card stamp left untouched, so the next tick
        re-renders exactly the same content. The animation tick passes
        "skip" for ordinary ticks and "blocking" once a card has been
        refused for two intervals, so a card can be slow but never frozen.

        Returns
        -------
        True   — success; ``last_tool_edit_at`` and ``stream_last_rendered``
                 updated, ``stream_dirty`` cleared.
        False  — transient failure, or a skipped edit; caller should retry
                 on the next tick.
        None   — permanent failure (blocked or message gone); caller must stop
                 animating.
        """
        if not sess.busy_msg_id or sess.busy_msg_id < 0:
            return False
        # Serialise edits per session. The POST below is a suspension point, so
        # without this a hook-driven edit can start while the animation loop's
        # edit is still in flight; Telegram then rejects the first one with
        # 400 "canceled by new edit message request". The waiter re-renders
        # inside the lock, so a burst collapses into the dedupe below instead
        # of racing.
        async with _card_edit_lock(sess):
            # Re-checked under the lock: while this edit waited, a racing
            # finish may have taken the card away (8.32's tool-less path
            # clears busy_msg_id and deletes the card; seen live 2026-09-26
            # as a TypeError from int(None) on a superseded card's close;
            # the merged finish retires it under this same lock).
            if not sess.busy_msg_id or sess.busy_msg_id < 0:
                return None
            if not final and sess.busy_msg_id == sess.card_settled_msg_id:
                # The card was rendered finished and its finish has not
                # retired `busy_msg_id` yet (a final move deleting the old
                # copy, a superseded card's log attachment): a busy frame
                # now would put "Working" and a Stop button back on it.
                return None
            if (not final and sess.status == Status.INTERACTIVE
                    and (sess.pending_permission or sess.extra_prompts
                         or (sess.pending_prompt_msg or {}).get("promoted"))):
                # The card holds an open prompt (its question and buttons,
                # inline): a busy frame now would draw over them. A
                # background agent keeps working while Claude waits, and
                # its rows reached this edit (live 2026-10-15). The same
                # while other prompts stay open after the card's own closed
                # (roadmap 8.120): the card shows Waiting, not Working. Nothing is
                # sent and nothing is stamped, so the first frame after
                # the answer carries them (transient, as a skipped edit).
                return False
            # The tier unit every live counter renders in (8.30), set
            # BEFORE the build so the renderer itself stays pure.
            sess.card_elapsed_unit = (
                "s" if final else self._card_elapsed_unit(sess))
            # The near-limit note's windows (roadmap 8.131), asked again
            # on every edit so an access change shows at the next frame.
            sess.card_usage_windows = (
                None if final else usage_note.windows_for(self, sess))
            markdown, hid = build_stream_card_ex(
                sess, verb, final=final, waiting=waiting,
            )
            # The close path reads this to decide the full-log attachment
            # ("layered-card-shedding" requirement 2) — the renderer
            # reports truncation, callers never re-derive it.
            sess.last_card_truncated = hid
            # Dedupe: skip the POST when nothing changed since the last render.
            # Primary guard against the "message is not modified" 400. The
            # final render is exempt — it has to go out even if the text
            # matches, or the Stop button would stay attached to a done turn.
            if not final and markdown == sess.stream_last_rendered:
                return True
            is_rtl = _card_rtl(sess)
            # Omitting reply_markup on editMessageText clears the keyboard,
            # which is how the Stop button comes off the finished card.
            reply_markup = (
                None if final else self._build_stop_keyboard(sess).to_dict()
            )
            edited_id = int(sess.busy_msg_id)
            try:
                result = await edit_message_text_rich(
                    int(resolve_chat_id(sess)),
                    edited_id,
                    markdown,
                    is_rtl=is_rtl,
                    reply_markup=reply_markup,
                    kind=kind,
                    # 8.26 R3: the card is an ORNAMENT — except for the
                    # ONE edit that brings it back from minimal mode
                    # (8.29 T3), which is the card telling the truth about
                    # its own state and must not be shed.
                    priority=priority,
                )
            except FloodSkipped:
                # The chat's budget was short and this edit was skippable,
                # so NOTHING was sent. Transient: False, never None. Every
                # stamp is deliberately left alone — `last_tool_edit_at`
                # so the debounce still lets the next tick through,
                # `stream_last_rendered` / `stream_dirty` so the dedupe
                # below does not suppress the re-render (same reasoning as
                # the RichMessageFallbackRequired arm). `card_skipped_since`
                # marks the START of this run of refusals, not the latest
                # one, so the starvation guard measures the whole run.
                if not sess.card_skipped_since:
                    sess.card_skipped_since = time.monotonic()
                log.debug("[%s] busy-card edit skipped — chat budget short",
                          sess.label)
                return False
            except RichMessageBlocked:
                log.warning("[%s] editMessageText blocked — stopping animation", sess.label)
                return None
            except RichMessageGone:
                if sess.busy_msg_id != edited_id:
                    # The card moved while this edit was out
                    # (`_reanchor_busy_card_locked` deletes the old copy):
                    # the live card is the new one. Transient: the next
                    # tick edits it.
                    log.debug("[%s] editMessageText: old card %s gone after "
                              "a move", sess.label, edited_id)
                    return False
                log.debug("[%s] editMessageText: message gone — clearing busy_msg_id",
                          sess.label)
                sess.busy_msg_id = 0
                return None
            except RichMessageFloodBanned:
                # Telegram has flood-banned this chat, or still has it
                # muted: stop exactly as on a block. Every further edit
                # is a skipped send and a plain-text degrade would be a
                # fresh violation. Debug only — flood.py logs the mute
                # once, never per skipped edit.
                log.debug("[%s] editMessageText flood-banned — stopping animation",
                          sess.label)
                return None
            except RichMessageFallbackRequired:
                # Defensive: edit_message_text_rich structurally cannot
                # raise this today (research.md gotcha ~53/54) — it only
                # ever raises RichMessageBlocked/RichMessageGone or
                # returns None. This arm pins spec.md's mandatory
                # requirement 4 in case the transport layer changes later
                # ("currently unreachable is not the same as impossible"),
                # proven with a monkeypatch-raise test rather than
                # requiring the unreachable path to fire for real.
                # stream_last_rendered is deliberately left untouched so
                # the dedupe above does not suppress the NEXT tick's rich
                # attempt — the animation loop keeps trying rich again.
                log.warning(
                    "[%s] editMessageText raised RichMessageFallbackRequired "
                    "— degrading to a plain-text edit", sess.label,
                )
                try:
                    # Plain text has no divider: a "---" would show as
                    # it is, so it goes.
                    await self._app.bot.edit_message_text(
                        without_last_footer(
                            without_dividers(_strip_details_tags(markdown))),
                        chat_id=int(resolve_chat_id(sess)),
                        message_id=int(sess.busy_msg_id),
                        reply_markup=reply_markup,
                        rate_limit_args=_rl_args(
                            kind="skip", priority=PRIORITY_ORNAMENT),
                    )
                    if final:
                        sess.card_settled_msg_id = edited_id
                    return True
                except FloodSkipped:
                    # Same contract as the rich arm above: nothing sent,
                    # nothing stamped, try again next tick.
                    if not sess.card_skipped_since:
                        sess.card_skipped_since = time.monotonic()
                    return False
                except Exception:
                    log.debug("[%s] plain-text degrade edit failed", sess.label,
                              exc_info=True)
                    return False
            if result is None:
                # Transient failure (timeout, network, 429 exhausted, etc.)
                return False
            # Success
            sess.last_tool_edit_at = time.monotonic()
            sess.stream_last_rendered = markdown
            sess.stream_dirty = False
            # An edit landed, so the run of refusals (if any) is over.
            sess.card_skipped_since = 0.0
            # The frame state this edit showed: the next STATE change is
            # measured against it (8.30 Q2, `_card_edit_due`).
            sess.card_frame_state = self._card_frame_state(sess)
            if final:
                sess.card_settled_msg_id = edited_id
            return True

    async def _reanchor_busy_card(
        self, sess: TrackedSession, target_msg_id: int, *, final: bool,
    ) -> None:
        """R3/R5 (design.md "turn anchor follows consumption"): the live
        or about-to-be-finalised card is anchored to a stale message —
        Claude consumed a DIFFERENT one for this turn. Re-send the SAME
        timeline under ``target_msg_id`` instead: send new, then delete
        the old one (best-effort) — never the other order.

        Ordering rationale (send-then-delete, not delete-then-send): B8
        ("delete of the old card fails: new card still sent; old one
        left behind") is the observable contract. Sending FIRST
        guarantees the session always has a live card even if the delete
        fails, races, or the process is killed between the two calls —
        deleting first risks a window with NO live card at all if the
        send then fails.

        Never touches any of the per-turn-reset fields
        ``_send_busy_and_animate`` clears (``tool_history``,
        ``stream_commentary``, etc.) — the whole point of a re-anchor is
        the SAME timeline, under a different reply target.

        Takes ``sess.animate_lock`` for its whole body: this serialises
        against ``_send_busy_and_animate`` and against a second
        concurrent re-anchor call, which is also the B9 mechanism — see
        design.md's own discussion of the finish path's ``final=True``
        call always running strictly after ``_stop_animation``.
        """
        async with sess.animate_lock:
            if not final and (sess.busy_card_trigger == target_msg_id
                              or sess.trigger_msg_id != target_msg_id):
                # Another mover (the queue watcher, the tick or a hook)
                # got the lock first and moved it there, or the target
                # moved on while this one waited (a Stop popped the next
                # message as a new turn): a copy now would flash two cards
                # or drag the new turn's card back. A final move always
                # renders.
                return
            await self._reanchor_busy_card_locked(
                sess, target_msg_id, final=final)

    async def _reanchor_busy_card_locked(
        self, sess: TrackedSession, target_msg_id: int, *, final: bool,
    ) -> None:
        """:meth:`_reanchor_busy_card`'s body, for a caller that already
        holds ``sess.animate_lock`` (the turn-card step re-anchoring its
        own turn's card, roadmap 8.57).

        The move looks instant (operator, 2026-09-29: "when the copy went
        below, the old bussy card was still there for few second"): the
        copy goes out COMPLETE in one call (:meth:`_send_card_copy`), and
        the old card is deleted right after it lands
        (:meth:`_delete_moved_card`). Both are INSTANT: they never wait
        for a chat token and minimal mode does not stop them; a mute
        does. Only if the one-call copy is impossible (the rich API
        refused it) does the old two-step copy run: a bare frame, then the
        fill-in edit, both INSTANT too."""
        old_msg_id = sess.busy_msg_id
        if not old_msg_id or old_msg_id <= 0:
            # Nothing live (already gone, or a -1 claim from a
            # concurrently-interrupted send) — the caller's own
            # layout fallback (a standalone answer under the now-
            # correct trigger_msg_id) covers this degraded case.
            return
        verb = FINAL_VERB if final else "Working"
        waiting = (sess.status != Status.BUSY) if not final else False
        new_msg_id = await self._send_card_copy(
            sess, target_msg_id, verb=verb, final=final, waiting=waiting)
        if new_msg_id is _COPY_REFUSED:
            return
        if new_msg_id is None:
            log.info("[%s] card move: the one-call copy was refused, "
                     "sending it in two steps", sess.label)
            new_msg_id = await self._send_bare_card_copy(sess, target_msg_id)
            if not new_msg_id:
                log.warning("[%s] re-anchor send failed — keeping the stale "
                            "card", sess.label)
                return
            # NOT through `_card_edit_due`, deliberately — an intended
            # exemption from the turn-age cadence (8.30 Q3), like the
            # resume, paused-line and final edits: it is user-driven (one
            # per consumed mid-turn message) and fills in the card just
            # sent, which otherwise shows a bare frame until the next due
            # tick — up to a minute in an old turn.
            try:
                if await self._edit_busy_rich(
                    sess, verb, final=final, waiting=waiting,
                    priority=PRIORITY_INSTANT,
                ) is None:
                    self._stop_animation(sess)
            except Exception:
                log.debug("[%s] re-anchor timeline render failed", sess.label,
                          exc_info=True)
        self.registry.track_message(
            new_msg_id, sess.name, resolve_chat_id_int(sess) or 0,
        )
        deleted = await self._delete_moved_card(sess, old_msg_id)
        log.info("[%s] card moved under %s (%s -> %s)%s", sess.label,
                 target_msg_id, old_msg_id, new_msg_id,
                 "" if deleted else "; the old card was left behind")

    async def _send_card_copy(
        self, sess: TrackedSession, target_msg_id: int, *, verb: str,
        final: bool, waiting: bool,
    ) -> object:
        """Send the card's complete copy under *target_msg_id* in ONE
        call: what the old card shows (the render :meth:`_edit_busy_rich`
        would put on it, or the minimal-mode paused line), with its Stop
        button (none when *final*). Returns the new message id with
        ``busy_msg_id`` switched to it; ``_COPY_REFUSED`` when the card
        must not move (the chat is muted, the bot is blocked, or the copy
        may already be on screen though Telegram did not say so: a second
        copy would be the very duplicate card this avoids); None when the
        rich API refused it outright (the caller sends the two-step copy).

        No card-edit lock: an edit of the old card still in flight when it
        is deleted is answered "message gone", and :meth:`_edit_busy_rich`
        clears ``busy_msg_id`` only if it is still the card it edited."""
        chat_id = resolve_chat_id_int(sess)
        if chat_id is None:
            return None
        paused = not final and sess.stream_last_rendered == _PAUSED_CARD_TEXT
        sess.card_elapsed_unit = "s" if final else self._card_elapsed_unit(sess)
        sess.card_usage_windows = None if final else usage_note.windows_for(self, sess)
        tr = i18n.for_sess(sess)
        is_rtl = _card_rtl(sess, tr)
        if paused:
            paused_tr = tr.directed(is_rtl)
            markdown = claude_bidi.row(paused_tr, paused_tr.md(PAUSED_MD, session=sess.label))
            hid = False
        else:
            markdown, hid = build_stream_card_ex(
                sess, verb, final=final, waiting=waiting, tr=tr,
            )
        markup = None if final else self._build_stop_keyboard(sess).to_dict()
        try:
            sent = await send_rich_message(
                chat_id, markdown,
                is_rtl=is_rtl,
                reply_to_message_id=target_msg_id,
                reply_markup=markup,
                disable_notification=True,
                priority=PRIORITY_INSTANT,
            )
        except (RichMessageFloodBanned, FloodMuted):
            log.info("[%s] card not moved under %s: the chat is muted",
                     sess.label, target_msg_id)
            return _COPY_REFUSED
        except RichMessageBlocked:
            log.info("[%s] card not moved under %s: the bot is blocked",
                     sess.label, target_msg_id)
            return _COPY_REFUSED
        except RichMessageFallbackRequired as exc:
            cause = exc.__cause__
            if isinstance(cause, httpx.TransportError) and not isinstance(
                    cause, (httpx.ConnectError, httpx.ConnectTimeout)):
                # The request may have reached Telegram: the copy could be
                # on screen already.
                log.info("[%s] card not moved under %s: the copy's send "
                         "has an unknown outcome (%s)", sess.label,
                         target_msg_id, type(cause).__name__)
                return _COPY_REFUSED
            log.debug("[%s] one-call card copy refused", sess.label,
                      exc_info=True)
            return None
        except Exception:
            log.debug("[%s] one-call card copy failed", sess.label,
                      exc_info=True)
            return None
        new_msg_id = sent.get("message_id") if isinstance(sent, dict) else None
        if not new_msg_id:
            # Telegram said ok but named no message: it may be on screen.
            log.info("[%s] card not moved under %s: the copy was accepted "
                     "without a message id", sess.label, target_msg_id)
            return _COPY_REFUSED
        sess.busy_msg_id = new_msg_id  # the SAME "busy" stack entry
        sess.busy_card_trigger = target_msg_id
        # What a landed edit records (`_edit_busy_rich`); the paused
        # marker stays, so the tick does not re-send the paused line.
        sess.last_card_truncated = hid
        sess.last_tool_edit_at = time.monotonic()
        sess.stream_last_rendered = _PAUSED_CARD_TEXT if paused else markdown
        sess.stream_dirty = False
        sess.card_skipped_since = 0.0
        sess.card_frame_state = self._card_frame_state(sess)
        if final:
            # The finished card's copy: no late busy-card edit may land on
            # it before the finish retires `busy_msg_id`
            # (`_edit_busy_rich`).
            sess.card_settled_msg_id = new_msg_id
        if markup is not None and not sent.get("reply_markup"):
            # Telegram took the card but not its button: the next tick's
            # edit (which always carries it) must not be skipped as
            # "nothing changed".
            sess.stream_last_rendered = ""
            log.info("[%s] moved card came back without its Stop "
                     "button; the next edit adds it", sess.label)
        return new_msg_id

    async def _send_bare_card_copy(self, sess: TrackedSession,
                                   target_msg_id: int) -> int | None:
        """The two-step copy's first step: a bare frame under the target,
        INSTANT, with ``busy_msg_id`` switched to it. Nothing has been
        rendered on it, so ``stream_last_rendered`` is cleared: if the
        fill-in edit fails, the next tick re-renders it instead of
        skipping it as "nothing changed"."""
        new_msg_id = await self.send_busy(
            sess, reply_to=target_msg_id, disable_notification=True,
            priority=PRIORITY_INSTANT,
        )
        if not new_msg_id:
            return None
        sess.busy_msg_id = new_msg_id  # the SAME "busy" stack entry
        sess.stream_last_rendered = ""
        return new_msg_id

    async def _delete_moved_card(self, sess: TrackedSession,
                                 old_msg_id: int) -> bool:
        """Delete the card a move left behind, at once (INSTANT). A small
        429 is waited out once and the delete tried again; a mute or a
        ban-sized 429 gives up at once (B8: the old card stays). Never
        raises."""
        for attempt in (1, 2):
            try:
                await self._app.bot.delete_message(
                    chat_id=resolve_chat_id(sess), message_id=old_msg_id,
                    rate_limit_args=_rl_args(priority=PRIORITY_INSTANT),
                )
                return True
            except RetryAfter as exc:
                wait = small_429_wait(exc, resolve_chat_id_int(sess))
                if attempt == 2 or wait is None:
                    log.info("[%s] old card %s not deleted: Telegram %s",
                             sess.label, old_msg_id,
                             "asked to slow down twice" if wait is not None
                             else "muted the chat")
                    return False
                await _card_retry_sleep(wait)
            except (FloodMuted, FloodSkipped):
                log.info("[%s] old card %s not deleted: the chat is muted",
                         sess.label, old_msg_id)
                return False
            except Exception:
                log.info("[%s] old card %s not deleted (already gone?)",
                         sess.label, old_msg_id)
                log.debug("[%s] old card delete failed", sess.label,
                          exc_info=True)
                return False
        return False

    @staticmethod
    def _card_elapsed_unit(sess: TrackedSession, now: float | None = None) -> str:
        """The elapsed unit this card's tier renders in right now (8.30)."""
        if now is None:
            now = time.monotonic()
        return flood_policy.elapsed_unit(card_age(sess, now),
                                         card_age_decay_enabled(sess))

    @staticmethod
    def _card_frame_state(sess: TrackedSession) -> tuple:
        """What a card's frame SAYS, as opposed to what it shows: the
        session's status, whether it is waiting on a background job, and
        whether a prompt is open. A change here is a STATE change — the
        one kind of event allowed to bypass the age decay (8.30 Q2)."""
        waiting = sess.status is not Status.BUSY and sess.job_background_open()
        return (sess.status, bool(waiting), bool(sess.pending_permission))

    def _card_edit_due(
        self, sess: TrackedSession, now: float | None = None, *,
        base_gap: float,
    ) -> bool:
        """THE busy-card edit gate (8.30 R4/Q2/Q3): may this card be edited
        at *now*? Every card edit path asks it — the animator's tick with
        its chat interval, notify's hook-driven edits with
        ``STREAM_EDIT_INTERVAL``, the job interim and continuation with 0.

        The required gap is ``max(base_gap, age floor)``, where the floor
        grows with the turn's age (0 / 10 / 30 / 30 s from 0 / 2 / 10 /
        60 min, ``flood_policy.card_age_floor``; the hour tier was 60 s
        until 2026-10-09). Below two minutes it is
        0 and every path paces exactly as it did before 8.30.

        One exception, and only one: a STATE change — the card's frame
        state differs from the one its last landed edit showed — may go
        out before the floor, at most once per
        ``CARD_STATE_BYPASS_MIN_GAP``, and never faster than
        ``base_gap``. A new tool row, prose or a subagent event is NOT a
        state change: it marks the card dirty and rides the next due
        edit. On testbox 676 phantom SubagentStops reached this path in three
        hours; a bypass for events would have kept a four-hour card at a
        10 s cadence for its whole life.

        Stamps ``card_bypass_at`` when it grants a bypass, so the caller
        must call it only when it is about to edit.
        """
        if now is None:
            now = time.monotonic()
        lock = getattr(sess, "_stream_edit_lock", None)
        if lock is not None and lock.locked():
            # An edit is IN FLIGHT (it may be waiting on the chat's budget
            # for a second or more) and `last_tool_edit_at` is stamped
            # only when it lands. Admitting this one would queue a second
            # edit behind it on the lock, to go out the moment the first
            # lands — two edits for one due slot. The in-flight edit IS
            # this slot; whatever is new rides the next due edit.
            return False
        if base_gap > 0.0:
            # The hook paths' 1.2 s debounce is faster than the card's own
            # cadence. While typing's share is reserved in that cadence
            # (8.30 ruling, :meth:`_card_pacing`), a hook edit waits for
            # it too — otherwise a busy hook stream spends the very slots
            # reserved for the bubble. The state-change paths (base 0) are
            # untouched.
            interval, reserved = self._card_pacing(sess, streaming=True)
            if reserved:
                base_gap = max(base_gap, interval)
        floor = flood_policy.card_age_floor(card_age(sess, now),
                                            card_age_decay_enabled(sess))
        since = now - sess.last_tool_edit_at
        if since >= max(base_gap, floor):
            return True
        if floor <= base_gap or since < base_gap:
            # The age decay is not what is holding this edit back.
            return False
        stamped = sess.card_frame_state
        if stamped is None or stamped == self._card_frame_state(sess):
            return False
        if now - sess.card_bypass_at < CARD_STATE_BYPASS_MIN_GAP:
            return False
        sess.card_bypass_at = now
        return True

    def _card_interval(self, sess: TrackedSession, *, streaming: bool) -> float:
        """Seconds this session's busy card may take per edit (design §4.3).

        ``max(BASE, N x floor) x MARGIN x backoff``, where N is the number
        of BUSY sessions resolving to the SAME chat. The cards of a chat
        share the chat's 1/s budget instead of each assuming it owns one:
        two sessions streaming into one DM at 0.9 s apiece is what earned
        the 2026-09-11 ban.

        N is counted over ``all_sessions()`` filtered by
        ``resolve_chat_id_int`` — NOT the convenient ``all_sessions(chat)``,
        which in personal/legacy mode treats an unstamped (0) session as
        every chat's, so every legacy session would be counted into every
        chat (research D9).

        The pacing comes from the live limiter, read late on every call
        and never cached: caching a reference is how two budgets drift
        apart (the 8.17 failure). Since 8.27 that is the chat's EARNED
        rate and its sustained gap as well as the 429 backoff — one
        `pacing_for` read rather than three, so the card cannot pace
        itself against a rate it took one tick and a backoff it took the
        next.

        Telling the cadence about the earned rate is what makes a
        penalised chat animate SLOWLY instead of having every edit
        refused: without it a chat at 0.1 calls/s would ask for an edit
        every 1.3 s and be turned down twelve times out of thirteen.
        """
        return self._card_pacing(sess, streaming=streaming)[0]

    def _card_pacing(self, sess: TrackedSession, *,
                     streaming: bool) -> tuple[float, bool]:
        """``(the card interval, whether typing's share is reserved in
        it)`` — :meth:`_card_interval`'s one computation, with the second
        half the hook gate needs (:meth:`_card_edit_due`).

        TYPING ALWAYS SHOWS; THE YOUNG CARD YIELDS (8.30, operator ruling
        2026-09-23). While the chat's typing bubble is live — its loop is
        running, some session in the chat is BUSY (the bubble is sent for
        nothing else), the feature is on, and the limiter would admit a
        bubble at all (not shed by the hour, not blocked by a 429 on it,
        not in minimal mode) — one bubble per
        ``TYPING_INDICATOR_INTERVAL`` is reserved out of the chat's pacing
        before the cards divide it (``card_interval(typing_interval=)``) —
        the bubble's period IN FORCE (:meth:`_typing_period`, which decays
        with the chat's oldest busy turn).
        The cards and the bubble together then fit the chat's window, and
        a card never loses its slot to a bubble racing it. In a DM that
        slows a card in its first two minutes from 2.2 s to about 4 s;
        from two minutes on the turn-age floor (10 s and up) is slower
        still, so an older card's cadence is unchanged.
        """
        chat = resolve_chat_id_int(sess)
        base = STREAM_EDIT_INTERVAL if streaming else BUSY_EDIT_INTERVAL
        if chat is None:
            # Unresolvable chat: pace it as a lone private session rather
            # than not at all. No bubble goes to a chat that does not
            # resolve, so none is reserved.
            busy, group = 1, False
        else:
            busy = sum(
                1 for s in self.registry.all_sessions().values()
                if resolve_chat_id_int(s) == chat and s.status is Status.BUSY
            )
            group = is_group_chat(chat)
        limiter = get_rate_limiter()
        pacing = limiter.pacing_for(chat) if limiter is not None else {}
        reserved = (
            chat is not None and busy > 0 and TYPING_INDICATOR_INTERVAL > 0
            and pacing.get("typing", True) and self._typing_live(sess)
        )
        gap = pacing.get("sustained_min_gap")
        if reserved and pacing.get("typing_min_gap") is not None:
            # Planned against the window LESS the bubble's reserve: the
            # bubble is admitted only with `_TYPING_RESERVE` slots free, so
            # a plan that fills the window to its last two slots is a plan
            # in which every bubble is refused.
            gap = max(gap or 0.0, pacing["typing_min_gap"])
        typing_every = 0.0
        if reserved:
            # The rate IN FORCE for this chat's bubble (operator ruling
            # #2): a young card beside an hour-old turn reserves a 15 s
            # bubble's share, not a 4.5 s one's.
            typing_every = self._typing_period(
                self._typing_sessions(self._typing_key(sess), sess),
                time.monotonic())
        return card_interval(
            base=base, busy_sessions=busy, is_group=group,
            backoff=pacing.get("backoff", 1.0),
            chat_rate=pacing.get("rate"),
            sustained_min_gap=gap,
            typing_interval=typing_every,
        ), reserved

    def _card_wake(self, sess: TrackedSession) -> float:
        """Seconds until the animator's next ordinary wake.

        The card's streaming interval — the loop's wake also drives the
        transcript reads, which cost no Telegram call — EXCEPT that when
        the turn-age floor (8.30) is what holds the next edit back and it
        falls due sooner than a whole interval, the loop wakes when it
        falls due. Without that, a tier's gap is rounded UP to the wake
        grid: once typing's share is reserved in the interval (4.83 s in a
        DM), a 10 s tier would edit every 14.5 s and a 30 s one every
        33.8 s. ``_WAKE_SLACK`` past the due time, so a timer that fires a
        hair early (the loop's clock resolution) does not meet a gate that
        is not yet open and sleep again.
        """
        interval = self._card_interval(sess, streaming=True)
        now = time.monotonic()
        floor = flood_policy.card_age_floor(card_age(sess, now),
                                            card_age_decay_enabled(sess))
        if floor > interval:
            due = sess.last_tool_edit_at + floor - now + _WAKE_SLACK
            if 0.0 < due < interval:
                return due
        return interval

    def _first_tick_delay(self, sess: TrackedSession) -> float:
        """Delay before the animate task's first tick.

        A fresh card should render quickly, but never faster than the
        chat's own floor — in a group that is 3 s, and a 1.5 s first tick
        would spend a token the card is about to need again.
        """
        floor = (CARD_CADENCE_FLOOR_GROUP
                 if is_group_chat(resolve_chat_id_int(sess))
                 else CARD_CADENCE_FLOOR_PRIVATE)
        return max(FIRST_TICK_DELAY, floor)

    async def _animate_busy(self, sess: TrackedSession) -> None:
        """Background task: stream transcript text while session is BUSY.

        The loop condition widens from ``status == BUSY`` to ``status ==
        BUSY or job_background_open()`` (design.md "model Claude Code
        background-agent jobs"): the SAME task that has been ticking since
        the original prompt keeps ticking straight through the interim
        Stop, through however many phantom/PreToolUse blips land, through
        the ``<task-notification>`` continuation, until the real final
        Stop. Nothing new is started or stopped in between — this is what
        makes the duration anchoring and the Stop-button continuity fall
        out for free rather than needing bespoke bookkeeping.

        Each tick computes ``waiting = status != BUSY`` to pick the render
        frame and to skip the transcript-prose read / typing indicator
        while genuinely idle — a session sitting on an open background job
        isn't generating anything right now, so there is no new prose to
        stream and no "typing" to signal.
        """
        verbs = spinner_verbs(i18n.for_sess(sess))
        random.shuffle(verbs)
        idx = 0
        first_tick = True
        tick_failures = 0

        def _alive() -> bool:
            return bool(sess.busy_msg_id) and (
                sess.status == Status.BUSY or sess.job_background_open()
            )

        try:
            while _alive():
                # First tick early for a quick initial render, then the
                # chat's stream cadence. The loop wake also drives the
                # transcript read (`_read_stream_text`,
                # `_sync_anchors_from_transcript`) — a local file read that
                # costs no Telegram call now that nothing but the edit
                # itself is sent from here — so the loop keeps the
                # STREAMING interval while the edits themselves are paced
                # by `_animate_tick`'s gate. Both derive from the same
                # `_card_interval`, so they cannot drift; the TURN-AGE
                # floor (8.30) is applied at the gate only, so a card in
                # its 30 s tier still wakes every few seconds to read the
                # transcript, sync anchors and notice a state flip — none
                # of which is a Telegram call.
                #
                # A card whose last edit was REFUSED by the budget wakes
                # sooner (`CARD_RETRY_WAKE`) instead of sitting out a whole
                # interval. With N cards started by one burst of prompts
                # they tick in phase for ever, and the chat's burst is 3
                # against a 2-token skip reserve — so the third card of
                # every cluster is refused, and if its retry is a full
                # interval away it loses the next cluster too. Measured
                # with three sessions in one DM: 43 edits a minute, 14
                # refused and gaps up to 9.9 s, against 3.3 s flat once the
                # refusal is retried on the stream cadence. It cannot make
                # any card FASTER than its interval: `_animate_tick`'s
                # debounce is the gate, and it is unchanged.
                await asyncio.sleep(
                    self._first_tick_delay(sess) if first_tick
                    else min(self._card_interval(sess, streaming=True),
                             CARD_RETRY_WAKE) if sess.card_skipped_since
                    else self._card_wake(sess),
                )
                first_tick = False
                if not _alive():
                    break
                waiting = sess.status != Status.BUSY
                # One tick that raises must not end the task: the card would
                # sit frozen with its elapsed counter stopped, indistinguishable
                # from a wedged session. Logged with the traceback once per
                # task, then at debug so a persistently failing tick cannot
                # flood the log at stream cadence. CancelledError is a
                # BaseException and passes straight through to the outer
                # handler, so stopping the animation is unaffected.
                try:
                    result = await self._animate_tick(
                        sess, verbs[idx % len(verbs)], waiting,
                    )
                except Exception:
                    tick_failures += 1
                    if tick_failures == 1:
                        log.warning(
                            "[%s] busy-card tick raised — animation continues",
                            sess.label, exc_info=True,
                        )
                    else:
                        log.debug(
                            "[%s] busy-card tick raised again (%d)",
                            sess.label, tick_failures, exc_info=True,
                        )
                    continue
                if result is None:
                    break  # permanent failure
                if result:
                    idx += 1
        except asyncio.CancelledError:
            pass

    async def _render_paused_card(self, sess: TrackedSession) -> bool:
        """While the chat is in minimal mode, show ONE static line and
        stop animating. Returns True when minimal mode is in force.

        The line is the promise the card was making — "this session is
        working" — kept without the animation that was making it. It is
        sent **ESSENTIAL, not ORNAMENT** (8.29 T3 / ruling 1): minimal
        mode suspends ornaments, so an ornament here is refused by the
        very suspension it exists to explain. That is not theory — it is
        what shipped in iteration 1 and what two independent testers
        measured: ten ticks at ``FLOOD_MIN_RATE`` put ZERO requests on the
        wire, leaving a card frozen on its last animated frame with no
        explanation, indistinguishable from a hung bot.

        Sent ONCE per entry into minimal mode, not once per tick, and the
        dedupe is `sess.stream_last_rendered` — the same mechanism the
        streaming card already uses to avoid "message is not modified"
        400s. A chat at 0.05 calls/s cannot afford a repeated edit, and a
        static line repeated is not static.

        AND ONCE MORE WHEN MINIMAL MODE LIFTS, if the card is still live:
        the user was told the card was paused, so they have to be told it
        is not. That render is `sess.card_resume_due`, honoured by
        :meth:`_animate_tick` as one non-debounced ESSENTIAL edit of the
        ordinary animated frame — the card coming back to life IS the
        message, so there is no second line to write and nothing to
        dedupe against.
        """
        limiter = get_rate_limiter()
        if limiter is None:
            return False
        chat = resolve_chat_id_int(sess)
        if chat is None or not limiter.minimal_mode(chat):
            if sess.stream_last_rendered == _PAUSED_CARD_TEXT:
                # Cleared FIRST: whatever happens to the resume edit, this
                # session is no longer showing the paused line, and a
                # marker left behind would suppress the next entry's line.
                sess.stream_last_rendered = ""
                sess.card_resume_due = True
            return False
        if not sess.busy_msg_id or sess.busy_msg_id <= 0:
            return True          # nothing to edit; still minimal
        if sess.stream_last_rendered == _PAUSED_CARD_TEXT:
            return True          # already shown for this entry
        try:
            sent = await self._edit_busy_raw(
                sess.busy_msg_id,
                card_tr(sess, rich=False).html(PAUSED_HTML, session=sess.label),
                chat_id=resolve_chat_id(sess),
                priority=PRIORITY_ESSENTIAL,
            )
        except Exception:
            log.debug("[%s] paused-card line failed", sess.label, exc_info=True)
            return True
        if sent:
            sess.stream_last_rendered = _PAUSED_CARD_TEXT
        return True

    async def _animate_tick(
        self, sess: TrackedSession, verb: str, waiting: bool,
    ) -> bool | None:
        """One tick of :meth:`_animate_busy`, the part that can raise.

        Returns ``None`` on a permanent edit failure (the loop must stop),
        ``True`` when an edit was ATTEMPTED — landed or refused by the
        per-chat budget alike, since a refusal is transient and the verb
        may as well move on — and ``False`` only when the tick was
        debounced and no Telegram call was made at all.
        """
        if MUTE.is_muted(resolve_chat_id(sess)):
            # R3: the edit and the indicators below are all sends into a
            # flood ban, so this tick makes no Telegram call at all.
            #
            # FALSE, NEVER NONE (8.29 R7). Returning None ended
            # `_animate_busy`'s loop and the task died; the busy-card
            # watchdog then saw a BUSY session with no animate task and
            # restarted it every 20 s for the length of the ban — 348
            # restarts in 54 minutes on 2026-09-15, two log lines each,
            # against six actual HTTP refusals all day. Silencing only the
            # watchdog would not have been enough either: `notify.py`'s
            # tool_use path calls `_resume_animation_if_dead` as well.
            #
            # `False` means "no call made, no stamps touched": the loop
            # stays alive, keeps sleeping at the chat's cadence, and
            # resumes rendering by itself the moment the mute lifts. The
            # card stays as last rendered in the meantime.
            return False
        if await self._render_paused_card(sess):
            # MINIMAL MODE (8.27 R3): this chat's earned rate has fallen
            # under `FLOOD_MINIMAL_MODE_RATE_FLOOR`, so it can no longer
            # afford an animation — but it can still afford the ANSWER,
            # which is the whole point of shedding pixels first.
            #
            # The card's MOVE is not animation: it follows a message
            # Claude took, and the operator must see it at once (2026-09-
            # 29). The queue is read and the card moved (INSTANT; the copy
            # carries the paused line) even here; no timeline is rendered.
            await prefetch_transcript(sess)
            _sync_anchors_from_transcript(sess)
            self._sync_queued_lines(sess)
            await self._consume_and_reanchor(sess)
            #
            # FALSE, NEVER NONE. `None` ends `_animate_busy`'s loop and
            # kills the task; the watchdog then restarts it every 20 s for
            # as long as the condition lasts (348 restarts in 54 minutes,
            # measured 2026-09-15). `False` means "no Telegram call, no
            # stamps touched" — the loop stays alive, keeps sleeping at
            # the chat's new, much slower cadence, and resumes animating
            # by itself the moment the rate recovers.
            return False
        # The file is read in a thread, the lines taken below (8.175).
        await prefetch_transcript(sess)
        if not waiting:
            # A batch whose message said nothing settles here, so the
            # card stops holding it and the next prose lands below it.
            _expire_tool_batch(sess)
            # Read transcript on every tick regardless of debounce. New
            # prose is a real change, so it earns the fast cadence.
            if _read_stream_text(sess):
                sess.stream_dirty = True
        # The queue scan (`_scan_queue_operations`, first thing in the
        # call below) runs always, hook live or not (roadmap 8.47). With
        # the hook live the transcript is also read for STRUCTURE only —
        # a round that flushed since the last tick places (or corrects)
        # the sentence it belongs to, exactly. Run this — and the
        # absorption-consumption check right after it — EVEN WHILE
        # ``waiting`` (design.md "turn anchor follows consumption" R4/B5):
        # a background job's waiting frame must still re-anchor when a
        # message is delivered to the running agent, though nothing new
        # is being generated by the parent turn to stream. Both are cheap
        # no-ops when there's nothing new (`_sync_anchors_from_transcript`
        # returns early on an empty read).
        if _sync_anchors_from_transcript(sess):
            sess.stream_dirty = True
        # A message absorbed, delivered to an agent or pulled back by
        # popAll has just left Claude's queue (the scan above): its "⏳
        # Queued" line goes now, not after the re-anchor below, whose
        # sends the outbound gate can pace by seconds.
        self._sync_queued_lines(sess)
        await self._consume_and_reanchor(sess)
        # Choose the required minimum gap: the chat's own interval, which
        # scales with how many BUSY sessions share it and with any 429
        # backoff.
        interval = self._card_interval(sess, streaming=sess.stream_dirty)
        now = time.monotonic()
        # MINIMAL MODE HAS JUST LIFTED and this card's last render was the
        # static "updates paused" line (8.29 T3 / ruling 1). One edit, not
        # debounced and not skippable: the user was told the card was
        # paused, so they are owed the card coming back. Debounced it
        # could sit out an interval the chat no longer needs to take, and
        # as an ORNAMENT it could be refused outright by a budget that is
        # still tight seconds after the rate crossed back over the floor —
        # leaving the paused line on screen for a chat that is no longer
        # paused, which is worse than never having explained.
        #
        # Cleared BEFORE the attempt: one resume edit per lift, whether or
        # not it lands. A retry loop here would be an ornament-grade cost
        # on the exact chat that has just been in trouble.
        if sess.card_resume_due:
            sess.card_resume_due = False
            result = await self._edit_busy_rich(
                sess, verb, waiting=waiting, kind="blocking",
                priority=PRIORITY_ESSENTIAL,
            )
            return None if result is None else True
        if not self._card_edit_due(sess, now, base_gap=interval):
            # Debounced — by the chat's interval, or by the turn-age tier
            # on top of it (8.30) — and that means NO Telegram call at
            # all, of any kind. Until 8.21 this branch still fired a `sendChatAction`,
            # once per loop wake per BUSY session, which the debounce never
            # suppressed: at 0.9 s wakes it roughly DOUBLED the daemon's
            # real call rate into the chat and was the single most frequent
            # chat-scoped call in the incident.
            #
            # 8.24 brought the indicator back but deliberately NOT here:
            # it has its own task and its own 4.5 s clock
            # (`_animate_typing`), so the card loop neither sends it nor
            # paces it, and a wake is not a send in any branch.
            return False
        # An ordinary tick is skippable: a card edit is worth making only
        # if the chat can afford it now, and an answer must always find a
        # token left. But a card that is refused forever is a frozen card,
        # so once this run of refusals is two intervals old, make ONE
        # blocking attempt.
        starved = bool(sess.card_skipped_since) and (
            now - sess.card_skipped_since) >= 2 * interval
        if starved:
            # Bounded: this runs inside `sess._stream_edit_lock`, and the
            # stale-card watchdog RESTARTS a task that holds that lock for
            # CARD_REFRESH_TIMEOUT (20 s). Five seconds is generous against
            # a 1 token/s refill and only bites during a 429 deferral,
            # where not editing is the right answer anyway.
            try:
                result = await asyncio.wait_for(
                    self._edit_busy_rich(sess, verb, waiting=waiting,
                                         kind="blocking"),
                    timeout=CARD_STARVATION_BLOCK_TIMEOUT,
                )
            except asyncio.TimeoutError:
                # Treat as a skip and leave `card_skipped_since` set, so
                # the next tick blocks again rather than dropping back to
                # skipping forever.
                log.debug("[%s] starvation-guard card edit timed out after %.0fs",
                          sess.label, CARD_STARVATION_BLOCK_TIMEOUT)
                result = False
        else:
            result = await self._edit_busy_rich(sess, verb, waiting=waiting,
                                                kind="skip")
        if result is None:
            return None
        # NO TYPING INDICATOR ON THIS PATH EITHER (Case M, as amended by
        # roadmap 8.24): the bubble is real again, but it belongs to
        # `_animate_typing`'s own task, not to the card loop. The card's
        # cadence is the promise and the indicator is the ornament, so the
        # ornament gets neither a slot on the wake grid (which would
        # quantize its 4.5 s to 5.28-6.6 s, past Telegram's 5 s expiry) nor
        # a millisecond of the tick's own time.
        #
        # 8.21 removed this call from every branch on the grounds that it
        # was half of the chat's budget: measured over a simulated minute
        # with two sessions streaming into one DM, the BUDGETED indicator
        # cost 57 calls of which 49% of the card edits were refused. 8.24
        # brought it back EXEMPT from the per-chat budget on the evidence
        # of a live probe (chat actions answered 200 through an edit 429
        # window) — and on 2026-09-23 the uncounted bubble, one loop per
        # busy SESSION, earned the testbox DM a 429 of its own before a
        # 7-hour ban. Since 8.30 it is budgeted again as the chat's LOWEST
        # ornament, from ONE loop per chat, and shows from the first
        # second of every turn (operator ruling 2026-09-23): the card's
        # interval is computed with the bubble's share reserved out of the
        # chat (`_card_pacing`), so a young card edits a little slower and
        # the two together fit the chat's window.
        #
        # Why it is worth a call at all: the bubble is the one signal the
        # operator sees in the chat LIST without opening the chat.
        return True

    def _start_animation(self, sess: TrackedSession) -> None:
        """Start the spinner animation task, cancelling any existing one.

        Also (re)starts the session's "typing…" task (roadmap 8.24): the
        bubble is lit for as long as the card is, and this is the one place
        a card starts ticking — so the two cannot get out of step, and
        nothing else has to remember to start it.
        """
        self._stop_animation(sess)
        sess.animate_task = asyncio.create_task(self._animate_busy(sess))
        self._start_typing(sess)

    def _resume_animation_if_dead(
        self, sess: TrackedSession, *, reason: str,
    ) -> bool:
        """Restart the busy-card animation when the card is live but no task
        is ticking it. Returns True when a task was started.

        The primary caller is the ``tool_use`` path in notify.py: a
        permission answered in the terminal (rather than by a Telegram
        button) is invisible to aipager until the next PreToolUse moves
        the session INTERACTIVE → BUSY, and that transition used to leave
        the animation the prompt had stopped dead for the rest of the turn
        — the card repainted only on hook events, its elapsed counter
        frozen in between. The session monitor's watchdog calls this too,
        as the backstop for every other way the task can vanish.

        Same gate as the watchdog (``busy_card_should_animate`` plus the
        ``animate_lock`` check), so neither can restart a task that
        ``_send_busy_and_animate`` is stopping on purpose mid-send, or
        paint a busy frame over a permission prompt or a compaction card.
        """
        if not sess.busy_card_should_animate():
            return False
        if sess.animate_lock.locked() or sess.animation_running():
            return False
        log.info("[%s] busy-card animation not running — resuming (%s)",
                 sess.label, reason)
        self._start_animation(sess)
        return True

    async def _watchdog_busy_card(
        self, sess: TrackedSession, action: str, since: float,
    ) -> None:
        """Carry out one session-monitor watchdog decision
        (:func:`aipager.session_monitor.busy_card_watchdog_action`).

        ``"restart"`` re-arms the animation through the ordinary start
        path. ``"refresh"`` forces one :meth:`_edit_busy_rich` — the same
        lock, dedupe and rate stamps as every other edit, so Telegram's
        edit budget is respected and an unchanged card costs no POST — and
        reports at INFO only when an edit actually landed. A refresh that
        cannot even get through in ``CARD_REFRESH_TIMEOUT`` means the
        task holding the edit lock is wedged: it is replaced.

        The forced refresh is a SKIP caller (roadmap 8.21). A card that is
        stale because its chat is over budget must not be "fixed" by
        spending the budget: a skipped refresh returns False, leaves
        ``last_tool_edit_at`` alone, takes the "made no edit" branch below,
        and the session monitor simply re-arms in 20 s.
        """
        if action == "restart":
            self._resume_animation_if_dead(sess, reason="no animate task while BUSY")
            return
        if action != "refresh":
            log.debug("[%s] unknown busy_card_watchdog action %r", sess.label, action)
            return
        if not sess.busy_card_should_animate() or sess.animate_lock.locked():
            return
        before = sess.last_tool_edit_at
        waiting = sess.status != Status.BUSY
        try:
            result = await asyncio.wait_for(
                self._edit_busy_rich(sess, "Working", waiting=waiting,
                                     kind="skip"),
                timeout=CARD_REFRESH_TIMEOUT,
            )
        except asyncio.TimeoutError:
            log.warning(
                "[%s] forced stale-card refresh did not complete in %.0fs — "
                "restarting the busy-card animation", sess.label,
                CARD_REFRESH_TIMEOUT,
            )
            self._start_animation(sess)
            return
        if result is None:
            self._stop_animation(sess)
            return
        if result and sess.last_tool_edit_at != before:
            log.info("[%s] forced stale-card refresh (%.0fs since last edit)",
                     sess.label, since)
        else:
            log.debug("[%s] forced stale-card refresh made no edit (result=%s, "
                      "%.0fs since last edit)", sess.label, result, since)

    async def _animate_compact(self, sess: TrackedSession) -> None:
        """Dot animation while compacting: . → .. → ... → loop.

        Bounded three ways, because an unbounded edit loop is exactly the
        failure this feature exists to prevent:

        1. ``stack_top_kind()`` — the loop is tied to the stack that owns
           it, so whatever pops the compacting entry (the confirming hook,
           or the monitor's deadline sweeper) also ends the animation.
        2. ``COMPACT_ANIMATE_MAX_TICKS`` — a hard iteration ceiling, sized
           to comfortably outlast the deadline sweeper. This is the guard
           that holds even when the tick's sleep has been neutralised, as
           tests do through ``_compact_sleep``. Without it a leaked task
           spins free and grows an AsyncMock's ``mock_calls`` until the
           machine OOMs.
        3. The pre-existing ``busy_msg_id`` checks below, unchanged.
        """
        dots = [".", "..", "..."]
        idx = 0
        ticks = 0
        try:
            while sess.busy_msg_id and sess.busy_msg_id > 0:
                if sess.stack_top_kind() != "compacting":
                    break
                ticks += 1
                if ticks > COMPACT_ANIMATE_MAX_TICKS:
                    log.warning(
                        "[%s] compact animation exceeded %d ticks — stopping",
                        sess.label, COMPACT_ANIMATE_MAX_TICKS,
                    )
                    break
                await _compact_sleep(COMPACT_ANIMATE_INTERVAL_SECONDS)
                if not sess.busy_msg_id or sess.busy_msg_id < 0:
                    break
                dot = dots[idx % len(dots)]
                idx += 1
                text = i18n.for_sess(sess).html(COMPACTING, session=sess.label,
                                                 dots=Safe(dot))
                result = await self._edit_busy_raw(sess.busy_msg_id, text, chat_id=resolve_chat_id(sess))
                if result is None:
                    sess.busy_msg_id = None
                    break
        except asyncio.CancelledError:
            pass

    def _stop_animation(self, sess: TrackedSession) -> None:
        """Cancel the animation task if running — and the typing task with
        it (roadmap 8.24), so a card that stops ticking stops claiming the
        session is working."""
        if sess.animate_task and not sess.animate_task.done():
            sess.animate_task.cancel()
        sess.animate_task = None
        self._stop_typing(sess)

    async def _settle_card_text(self, sess: TrackedSession, text: str) -> bool:
        """Write *text* (HTML, no keyboard) as the busy card's last word and
        retire the card, both under the card-edit lock (:func:`_card_edit_lock`).

        For the close paths that end a card with a plain line instead of a
        final render ("Stopped", "Finished", a safety block): a busy-card
        edit queued or in flight before it lands first, and one that gets
        the lock afterwards finds ``busy_msg_id`` retired and sends
        nothing. Written outside the lock, such an edit (a tool hook
        right after the Escapes, a phantom SubagentStop) would land after
        the line and put "Working" and a live Stop button back on a card
        nothing settles again.

        Returns False, writing nothing, when there is no live card (the
        caller sends its own notice instead); True once the card was
        written to and retired, whatever the edit's outcome. The edit goes
        to the session's own chat (:func:`resolve_chat_id`), never to a
        caller-chosen one: the card lives where the session lives."""
        async with _card_edit_lock(sess):
            msg_id = sess.busy_msg_id
            if not msg_id or msg_id <= 0:
                return False
            try:
                await self._edit_busy_raw(msg_id, text, chat_id=resolve_chat_id(sess))
            finally:
                sess.busy_msg_id = None
            return True

    async def _take_card(self, sess: TrackedSession) -> int | None:
        """Retire the busy card now, under the card-edit lock, and return
        its message id (None when there is no live card): an edit queued or
        in flight before lands first, one that gets the lock afterwards
        finds ``busy_msg_id`` retired and sends nothing. For a close path
        that returns the session to IDLE before its last word on the card
        goes out (:meth:`_write_taken_card`, roadmap 8.158): a new turn
        started meanwhile gets a card of its own, never this one."""
        async with _card_edit_lock(sess):
            msg_id = sess.busy_msg_id
            sess.busy_msg_id = None  # also a -1 claim, as the close paths do
        if msg_id and msg_id > 0:
            # A second tap of its Stop is stale (tap_is_for_this_turn).
            sess.stopped_card_max = max(sess.stopped_card_max, msg_id)
            return msg_id
        return None

    async def _write_taken_card(self, sess: TrackedSession, msg_id: int | None,
                                text: str) -> bool:
        """Write *text* (HTML, no keyboard) on a card :meth:`_take_card`
        retired. No lock: no card edit reaches a retired card (each reads
        ``busy_msg_id`` under the lock), and one in flight landed before the
        take. False, writing nothing, when there was no card (the caller
        sends its own notice instead); True once it was written to, whatever
        the edit's outcome. To the session's own chat
        (:func:`resolve_chat_id`), as :meth:`_settle_card_text`."""
        if not msg_id:
            return False
        await self._edit_busy_raw(msg_id, text, chat_id=resolve_chat_id(sess))
        return True

    async def _close_superseded_card(self, sess: TrackedSession) -> None:
        """Settle the waiting card a genuinely new prompt is reclaiming.

        The reclaim branch of :meth:`_send_busy_and_animate` used to only
        forget the old card, which left it frozen in the chat reading
        "N agents still working" under a live Stop button — a status that
        was false the moment the new turn began, and a button whose tap
        would now interrupt the NEW turn. The old job's stream state (tool
        rows, commentary, start time, cost) is still intact here — the
        fresh-send reset runs only after the caller clears ``busy_msg_id``
        — so the card is rendered in its final form in place, the same
        ``FINAL_VERB, final=True`` edit the idle close makes in notify.py.

        Order matters: the old animate task is stopped FIRST (a cancel
        only — it touches none of the state rendered below). Left running,
        it could wake during the final edit's POST, still see the old
        ``busy_msg_id``, and re-arm the Stop button over the settled card.

        Nothing else goes out for the superseded job — its interim answers
        already went out as their own messages (roadmap 8.42) — except the
        full-log attachment, threaded under the old card, when the final render had
        to hide anything: the same ``last_card_truncated`` rule as the idle
        close ("layered-card-shedding" requirement 2).

        Best-effort on every step. A failed or refused edit, or a failed
        attachment, is logged and the caller proceeds to the new turn's
        card regardless.
        """
        old_msg_id = sess.busy_msg_id
        if not old_msg_id or old_msg_id < 0:
            return
        self._stop_animation(sess)
        try:
            kept = await self._edit_busy_rich(sess, FINAL_VERB, final=True)
        except Exception:
            log.info("[%s] superseded card %s: final render failed",
                     sess.label, old_msg_id, exc_info=True)
            return
        if kept is None:
            # Blocked, or the message is gone — nothing left to thread an
            # attachment under.
            log.debug("[%s] superseded card %s: final edit refused",
                      sess.label, old_msg_id)
            return
        if kept is False:
            log.info("[%s] superseded card %s: final edit failed — left as "
                     "last rendered", sess.label, old_msg_id)
        if not sess.last_card_truncated or not self._app:
            return
        label = sess.label
        try:
            content_bytes = build_full_log(
                label, list(sess.tool_history), list(sess.stream_commentary), "",
            ).encode("utf-8")
            if len(content_bytes) > TELEGRAM_MAX_DOC_BYTES:
                log.warning(
                    "[%s] superseded card %s: full log too large for Telegram "
                    "(%.1f MB) — not attached",
                    label, old_msg_id, len(content_bytes) / (1024 * 1024),
                )
                return
            filename = f"{label}_full_log.md"
            doc = await self._app.bot.send_document(
                resolve_chat_id(sess),
                document=document_upload(content_bytes, filename),
                filename=filename,
                reply_to_message_id=old_msg_id,
                # ORNAMENT (8.26 R3): card housekeeping again — the
                # superseded card's hidden rows. The turn's own answer and
                # its full-log attachment are ESSENTIAL and go out
                # separately; this one compensates a card that is already
                # being replaced.
                rate_limit_args=_rl_args(priority=PRIORITY_ORNAMENT),
            )
            self._track_attachment(sess, doc)
        except Exception:
            log.info("[%s] superseded card %s: full-log attachment failed",
                     label, old_msg_id, exc_info=True)

    async def _settle_orphan_card(self, sess: TrackedSession) -> None:
        """Settle a busy card nothing owns any more (roadmap 8.55/8.57 R2):
        its turn has ended and no path is left that would finish it, so it
        would otherwise show "Thinking…" and a live Stop button for good —
        a button whose tap now interrupts whatever turn runs next.

        Dispatched by the session monitor once ``card_orphaned`` has held
        for ``ORPHAN_CARD_GRACE_SECONDS``; re-checked here under the card
        lock. The layout decides, as for any finish (R6): ``card`` renders
        it final in place (no Stop button), ``replace`` and ``merged``
        delete it — their finish already sent the answer on its own. A
        refused call leaves the card for the next sweep; a gone message
        simply ends it.
        """
        async with sess.animate_lock:
            if not sess.card_orphaned(time.monotonic(), own_notify=1,
                                      own_lock=True):
                return
            msg_id = sess.busy_msg_id
            self._stop_animation(sess)
            if sess.card_turn_seq is None and self._app:
                # A card restored from disk (an adoption that no hook
                # confirmed): this process has none of its turn's rows, so
                # it gets the restart's own settled line, as at startup.
                outcome = await self._recover_busy_message(
                    self._app.bot, sess.name, sess, {sess.name})
                self.registry.mark_dirty()
                log.warning("[%s] restored busy card %s settled (%s) — no "
                            "hook confirmed its turn after the restart",
                            sess.label, msg_id, outcome)
                return
            layout = preferences.resolve_preferences(
                sess.scope_chat_id, sess.preference_overrides(),
            ).layout
            settled = False
            if layout == "card":
                try:
                    settled = await self._edit_busy_rich(
                        sess, FINAL_VERB, final=True) is not False
                except Exception:
                    log.debug("[%s] orphaned card %s: final render failed",
                              sess.label, msg_id, exc_info=True)
            elif self._app:
                try:
                    await self._app.bot.delete_message(
                        chat_id=resolve_chat_id(sess), message_id=msg_id,
                        rate_limit_args=_rl_args(priority=PRIORITY_ORNAMENT),
                    )
                    settled = True
                except Exception:
                    log.debug("[%s] orphaned card %s: delete failed",
                              sess.label, msg_id, exc_info=True)
            if not settled:
                log.info("[%s] orphaned busy card %s not settled yet — "
                         "retried on a later sweep", sess.label, msg_id)
                return
            sess.busy_msg_id = None
            sess.busy_card_trigger = None
            self.registry.mark_dirty()
            log.warning("[%s] orphaned busy card %s settled (%s) — its turn "
                        "had ended and nothing else would have closed it",
                        sess.label, msg_id, layout)

    def _cancel_lazy_card(self, sess: TrackedSession) -> None:
        """Forget a self-woken turn's deferred card (roadmap 8.32): clear
        the mark and cancel its timer — unless the caller IS that timer,
        which must not cancel itself mid-send.

        A cancel can never land in the middle of the card's send: the
        timer clears itself from ``lazy_card_task`` (through this very
        method, under ``sess.animate_lock``) before it sends. Callers that
        settle the card afterwards — the finish path, session_end, /stop,
        the safety halt, /kill — take ``animate_lock`` first, so a send
        already in flight lands and is then settled like any card; the
        /perms relaunch and /new Replace settle nothing and call it bare.

        It also forgets a card the flood gate refused (roadmap 8.17c,
        ``busy_card_owed``). Every caller above is a path that ends the
        turn, which is exactly when that debt must lapse: a turn that
        finished inside a ban is answered by its HELD answer alone, and a
        card sent for it after the lift would be a stray."""
        sess.lazy_card_at = 0.0
        sess.busy_card_owed = False
        task = sess.lazy_card_task
        sess.lazy_card_task = None
        if (task is not None and not task.done()
                and task is not asyncio.current_task()):
            task.cancel()

    async def _lazy_card_timer(self, sess: TrackedSession) -> None:
        """Send the deferred card once the self-woken turn has run
        ``SELF_WOKEN_CARD_DELAY`` without using a tool (roadmap 8.32)."""
        try:
            await _lazy_card_sleep(SELF_WOKEN_CARD_DELAY)
            await self._send_lazy_card(sess, reason="delay")
        except asyncio.CancelledError:
            return  # stood down: the turn ended, or the card went up

    async def _send_lazy_card(self, sess: TrackedSession, *, reason: str) -> None:
        """Send a self-woken turn's deferred busy card now — its first tool
        use, or the delay ran out (roadmap 8.32). A no-op unless one is
        pending.

        The card is sent through the SAME ``send_busy`` an immediate card
        uses, so it replies to ``sess.trigger_msg_id`` as read NOW and
        records ``busy_card_trigger`` from that send — the target an
        immediate card would have been re-anchored to by this point, with
        nothing left for ``_consume_and_reanchor`` to fix. None of the
        turn-start resets run again: they ran when the turn began, and the
        rows and prose recorded since belong on this card.

        Only while BUSY: a turn that ended, died or is waiting on a
        permission answer gets no card from here. INTERACTIVE keeps the
        mark, so the tool call that follows the answer still sends it.
        """
        if not sess.lazy_card_at:
            return
        async with sess.animate_lock:
            if not sess.lazy_card_at:
                return
            if sess.status is not Status.BUSY:
                if sess.status is not Status.INTERACTIVE:
                    self._cancel_lazy_card(sess)
                return
            self._cancel_lazy_card(sess)
            if sess.busy_msg_id:
                # Something else put a card up meanwhile (a compaction
                # card, or a claim in flight) — that is this turn's card.
                return
            sess.busy_msg_id = -1  # claim, as _send_busy_and_animate does
            msg_id = await self._open_busy_card(sess)
            if msg_id:
                log.info("[%s] Busy message sent late (msg_id=%d, trigger=%s, "
                         "%s)", sess.label, msg_id, sess.trigger_msg_id, reason)

    def _card_refused_now(self, sess: TrackedSession) -> bool:
        """Would the flood gate refuse this session's card right now?

        True while the chat is flood-muted, or in minimal mode — the two
        states in which ``send_busy``'s ornament is refused without a
        request (``FloodMuted`` / ``FloodSkipped``). The same two that
        ``session_monitor.cards_suppressed`` reads for the watchdog.
        Never raises: a limiter problem reads as "not refused", which only
        means a card is attempted and, if refused, not owed — the 0.7.14
        behaviour.
        """
        chat = resolve_chat_id_int(sess) or resolve_chat_id(sess)
        if not chat:
            return False
        if MUTE.is_muted(chat):
            return True
        try:
            limiter = get_rate_limiter()
            return bool(limiter is not None
                        and hasattr(limiter, "minimal_mode")
                        and limiter.minimal_mode(chat))
        except Exception:  # pragma: no cover - defensive
            log.debug("[%s] could not read minimal mode", sess.label,
                      exc_info=True)
            return False

    async def _open_busy_card(self, sess: TrackedSession) -> int | None:
        """Send this turn's busy card and start its animation — the one
        send every card-opening path shares (``_send_busy_and_animate``,
        the 8.32 late card, the 8.17c owed card). The caller holds
        ``sess.animate_lock`` and has claimed the slot (``busy_msg_id =
        -1``); on return the slot holds the card or ``None``.

        A card the flood gate REFUSED is owed, not lost (roadmap 8.17c):
        ``busy_card_owed`` is set and the session monitor's tick sends it
        through :meth:`_send_owed_card` once the chat can take it. Before
        this, a prompt sent during a ban ran its whole turn with no card
        even when the ban lifted a minute in. A send that failed for any
        other reason — the chat is healthy — is not owed, as before: there
        is no event to retry it on, and the watchdog never acts on a
        session with no card.
        """
        registry = self.registry

        def _wanted() -> bool:
            # A card that waited behind the chat's pace (a busy group:
            # tens of seconds) is not sent once its session has ended:
            # the session's end would only delete it, and its tracking
            # would make the ended session the chat's target.
            return sess.status is not Status.GONE and registry.get(sess.name) is sess

        msg_id = await self.send_busy(sess, wanted=_wanted)
        if msg_id:
            sess.busy_msg_id = msg_id
            sess.last_tool_edit_at = 0.0
            sess.last_tool_name = ""
            # Track the busy message so replies to it route back to this
            # session, even hours later or after a daemon restart.
            self.registry.track_message(
                msg_id, sess.name, resolve_chat_id_int(sess) or 0,
            )
            self._start_animation(sess)
            return msg_id
        sess.busy_msg_id = None  # release the slot
        if self._card_refused_now(sess) and sess.status is not Status.GONE:
            sess.busy_card_owed = True
            log.info("[%s] busy card held back — the chat is flood-muted or "
                     "in minimal mode; it is sent when the chat can take it, "
                     "if the turn is still running", sess.label)
        return None

    async def _send_owed_card(self, sess: TrackedSession, *, reason: str) -> None:
        """Send the busy card the flood gate refused (roadmap 8.17c) — the
        session monitor's tick once the mute has lifted and the chat can
        afford an ornament again, or a second turn-start call for the same
        turn. A no-op unless one is owed, and while the chat still cannot
        take it (the debt is kept: no request is made to find that out).

        The rules, each the same as 8.32's late card for the same reason:

        * **Only while the turn runs.** BUSY sends it; INTERACTIVE keeps
          the debt (the permission prompt is what belongs on screen, and
          the turn resumes); anything else — the turn ended — forgets it.
          The finish path forgets it too (``_cancel_lazy_card``).
        * **Anchor.** Sent through the same ``send_busy``, so it replies
          to ``sess.trigger_msg_id`` as read NOW — wherever consumption
          has moved the anchor during the ban — and records
          ``busy_card_trigger`` from that send. Re-anchoring had nothing
          to move while the card was owed, and has nothing to fix now.
        * **No reset.** The turn-start resets ran when the turn began; the
          rows, prose and clock recorded since belong on this card.
        * **Animation and typing** start with the card, through
          ``_start_animation``, as for any card.
        """
        if not sess.busy_card_owed:
            return
        async with sess.animate_lock:
            if not sess.busy_card_owed:
                return
            if sess.status is not Status.BUSY:
                if sess.status is not Status.INTERACTIVE:
                    sess.busy_card_owed = False
                return
            if sess.job_reclaim_pending:
                # A NEW turn has been entered and its own turn start is
                # about to run: this debt is the previous turn's, and the
                # new turn's reset forgets it (or owes its own card).
                return
            if sess.busy_msg_id:
                # A card is up already (a compaction card, a claim in
                # flight): that is this turn's card.
                sess.busy_card_owed = False
                return
            if self._card_refused_now(sess):
                return
            sess.busy_card_owed = False
            sess.busy_msg_id = -1  # claim, as _send_busy_and_animate does
            msg_id = await self._open_busy_card(sess)
            if msg_id:
                log.info("[%s] Busy message sent late (msg_id=%d, trigger=%s, "
                         "%s)", sess.label, msg_id, sess.trigger_msg_id, reason)

    async def _wait_finish_gate(self, sess: TrackedSession,
                                gate=None) -> None:
        """Wait, at most ``FINISH_GATE_TIMEOUT``, for the finish path that
        holds *gate* (``sess.finish_gate`` by default) to let newer turns'
        cards — or a later turn's finish — through."""
        if gate is None:
            gate = sess.finish_gate
        if not isinstance(gate, asyncio.Event) or gate.is_set():
            return
        try:
            await asyncio.wait_for(gate.wait(), timeout=FINISH_GATE_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning("[%s] a turn's finish did not release the card in "
                        "%.0fs — going ahead anyway", sess.label,
                        FINISH_GATE_TIMEOUT)

    async def _card_for_injected(self, sess: TrackedSession, *,
                                 was_busy: bool) -> None:
        """The busy card for a message just injected, run in the background
        so the handler that called this returns at once. PTB handles
        updates one at a time, so a handler that waits for the card holds
        every later update, from every chat, behind it: a tap on Allow,
        /stop, the next message. For a message queued behind a running turn
        (*was_busy* True) the card step waits for the card's lock, which a
        tick holds while its edit waits for a flood token (live test
        2026-09-29: 18 s); for a message that starts a turn the card's own
        send is a paced ornament, which in a busy group waits for a send
        slot (fake-Telegram e2e 2026-10-15: 11 to 35 s, the Allow tap held
        until the card went out).

        Nothing the handler does after this call needs the card. Everything
        that does copes with a card not there yet, as it already did for
        the card the turn's own UserPromptSubmit hook opens from the hook
        receiver's task: the step claims ``busy_msg_id = -1`` under
        ``sess.animate_lock`` before its send, a permission prompt that
        comes first is shown as its own message (8.99), the finish path
        takes the same lock and so waits for a send in flight, a Stop types
        its Escapes at once and then takes that lock too (the card in
        flight lands and is settled as stopped), and a step that only runs
        after its turn ended or was replaced sends nothing.
        The turn is read NOW, as the awaited call did, so a step that only
        runs after a later event cannot act for a turn it was not asked
        about. *was_busy* is kept for the callers' record; both kinds of
        message take the same path."""
        task = asyncio.create_task(
            self._send_busy_and_animate(sess, turn=sess.turn_seq))
        _CARD_TASKS.add(task)
        task.add_done_callback(_card_task_done)

    async def _send_busy_and_animate(
        self, sess: TrackedSession, *, lazy: bool = False,
        turn: int | None = None, _after_gate: bool = False,
    ) -> None:
        """Ensure THIS turn's busy card: the one step every turn start goes
        through (roadmap 8.57, "one card per turn").

        Every path that starts or joins a turn calls this — a Telegram
        prompt, the terminal's UserPromptSubmit, the finish path's queued
        pick-up (``_start_queued_turn``), a drained held message, a
        self-woken turn (``lazy``), a retry — and it is idempotent per turn.
        ``turn`` is the turn the request is for, ``sess.turn_seq`` when the
        caller does not say, read BEFORE any await: a request that waited
        (for the card lock, or for a previous turn's finish) while its turn
        ended or was superseded sends nothing, and a second request for the
        turn that already has a card re-uses it — re-anchored when the
        reply target moved in between (the queued pick-up case), resumed
        when its animation died. Only a request for a turn with no card of
        its own sends one. Before 8.57 the decision was made from
        "is an animation running" and a one-shot flag that every IDLE→BUSY
        flip re-armed, so two requests for one turn, seconds apart behind a
        flood-delayed send, both looked like a new turn and both sent.

        Serializes concurrent callers via ``sess.animate_lock`` so two
        coroutines (e.g. ``_handle_message`` and a ``UserPromptSubmit``
        hook arriving micro-seconds apart) cannot both observe
        ``busy_msg_id is None`` and both send. The synchronous-sentinel
        pattern below ``-1 claim then None on failure`` is kept as a
        secondary defence inside the lock.

        ``lazy`` (roadmap 8.32) is for a turn Claude woke itself for: every
        turn-start decision and reset below runs exactly as for any other
        turn — the stale-card reclaim, the per-turn stats, the transcript
        offset — but the card itself is DEFERRED. ``_send_lazy_card`` sends
        it on the turn's first tool use or after ``SELF_WOKEN_CARD_DELAY``,
        whichever comes first; a turn that ends before either sends only
        its answer.
        """
        if turn is None:
            turn = sess.turn_seq
        if (not _after_gate
                and sess.finish_gate is not None
                and sess.finishing_turn is not None
                and sess.finishing_turn < turn
                and sess.card_turn_seq != turn):
            # A newer turn's card waits for the previous turn's finish to
            # dispose of that turn's card, answer and reply target (roadmap
            # 8.57). Racing it, this card was the one the finish settled,
            # or the one it stopped animating, or its reply target was the
            # one the finish cleared. Bounded: a wedged finish never keeps
            # a turn cardless for longer than FINISH_GATE_TIMEOUT. The wait
            # runs as its own task: callers include Telegram's update
            # handlers, which PTB runs one at a time, so waiting here would
            # hold every later update (a Stop tap, /stop) behind the finish.
            gate = sess.finish_gate
            # This turn's own hooks wait for its card state, which the reset
            # below gives it only after that finish (roadmap 8.62); until
            # then the state is still the older turn's. (A late request for
            # a turn that is over holds nothing.)
            sess.hold_turn_state(turn)

            async def _after_finish() -> None:
                try:
                    await self._wait_finish_gate(sess, gate)
                    await self._send_busy_and_animate(
                        sess, lazy=lazy, turn=turn, _after_gate=True)
                finally:
                    # Released at the reset when it ran; a request dropped
                    # on the way (its turn finished or was replaced) must
                    # not leave the hooks waiting.
                    sess.release_turn_state(turn)

            task = asyncio.create_task(_after_finish())
            _GATED_CARDS.add(task)
            task.add_done_callback(_GATED_CARDS.discard)
            return
        if (not lazy and sess.lazy_card_at and sess.status is Status.BUSY
                and not sess.job_reclaim_pending
                and turn == sess.turn_seq):
            # A message sent into a self-woken turn that has not earned its
            # card yet (roadmap 8.32). Before 8.32 the live card made this
            # call a no-op; with no card on the stack it would fall into the
            # full turn-start reset below and restart the SAME turn's clock,
            # prose and cost. The turn is running and now has a reader
            # waiting on it: that earns the card, and nothing is reset.
            #
            # "The same turn" is `job_reclaim_pending` being clear.
            # `transition()` sets it on every genuinely new BUSY entry — not
            # on a BUSY→BUSY no-op (a message absorbed mid-turn), not on
            # INTERACTIVE→BUSY (a permission answer resuming the turn), not
            # on a background job's preserved re-entry — and the deferral's
            # own reset clears it. A mark that outlived its turn (ended by a
            # path that never reached the finish) therefore never lets the
            # NEXT turn skip its reset (review rev-iter2-001).
            await self._send_lazy_card(sess, reason="message mid-turn")
            return
        if (sess.busy_card_owed and sess.status is Status.BUSY
                and not sess.job_reclaim_pending
                and turn == sess.turn_seq):
            # The same turn, whose card the flood gate refused (roadmap
            # 8.17c) — typically the prompt's own UserPromptSubmit hook
            # arriving after the Telegram path already started the turn.
            # With a live card this call is the "already showing busy"
            # no-op below; with the card owed there is nothing on the
            # stack, and it would fall into the full turn-start reset and
            # restart this turn's clock, rows and transcript offset. Pay
            # the debt instead if the chat can take it now; otherwise
            # nothing. "The same turn" is `job_reclaim_pending` clear, as
            # for the 8.32 branch above.
            await self._send_owed_card(sess, reason="turn start repeated")
            return
        async with sess.animate_lock:
            if turn != sess.turn_seq:
                # The turn this request was made for is over and another
                # has begun: its own request owns that turn's card.
                log.info("[%s] card request for turn %d dropped — turn %d "
                         "is current", sess.label, turn, sess.turn_seq)
                return
            if sess.closed_turn_seq is not None and turn <= sess.closed_turn_seq:
                # This turn's finish already disposed of its card and
                # answer: a card now would outlive the turn (roadmap 8.57
                # R2, the card sent after its turn ended).
                log.info("[%s] card request for turn %d dropped — that "
                         "turn has finished", sess.label, turn)
                return
            # Stale-reset/bail decision, keyed on the stack's TOP KIND
            # (design.md Decision 8) rather than raw task liveness — this
            # is the actual fix for "one stuck compacting card suppresses
            # every later busy card on this session forever".
            top_kind = sess.stack_top_kind()
            same_turn = sess.card_turn_seq == turn
            # A new turn inside a background job whose agents are still
            # running (roadmap 8.56): the agents' rows and job state are
            # carried over to this turn's card, so the one live card, under
            # the newest message, is the one that shows them.
            carried_agents: dict = {}
            carried_shells: list[str] = []
            if same_turn and top_kind == "busy" and sess.busy_msg_id:
                # This turn already has its card (roadmap 8.57 R1): never
                # a second one. The reply target may have moved since it
                # was sent (the finish path's queued pick-up names the
                # prompt Claude really took) — then the card follows it.
                if (sess.busy_msg_id > 0 and sess.trigger_msg_id is not None
                        and sess.busy_card_trigger != sess.trigger_msg_id):
                    await self._reanchor_busy_card_locked(
                        sess, sess.trigger_msg_id, final=False)
                elif (sess.busy_card_should_animate()
                        and not sess.animation_running()):
                    log.info("[%s] busy-card animation not running — "
                             "resuming (turn start repeated)", sess.label)
                    self._start_animation(sess)
                return
            if (same_turn and top_kind is None and not lazy
                    and not sess.lazy_card_at and not sess.busy_card_owed):
                # This turn's card was lost (a failed send, a deleted
                # message): send it again WITHOUT the turn-start reset,
                # which already ran — the rows, prose and clock recorded
                # since belong on it. (A card deferred or owed is handled
                # by its own path above.) Only while the turn runs: a card
                # for a turn that has stopped would be an orphan.
                if sess.status is not Status.BUSY:
                    log.info("[%s] card request for turn %d dropped — the "
                             "turn is not running", sess.label, turn)
                    return
                sess.busy_msg_id = -1
                msg_id = await self._open_busy_card(sess)
                if msg_id:
                    log.info("[%s] Busy message sent again (msg_id=%d, "
                             "trigger=%s, turn=%d)", sess.label, msg_id,
                             sess.trigger_msg_id, turn)
                return
            if top_kind == "busy":
                if sess.job_reclaim_pending:
                    # A genuinely new prompt is starting while a PREVIOUS
                    # job's background agents are still open (design.md
                    # "model Claude Code background-agent jobs", Decision
                    # 9). Checked BEFORE the "already showing busy" race
                    # guard below on purpose: that guard's animate task is
                    # the same one still ticking the waiting card (its loop
                    # condition now also holds on job_background_open()),
                    # so without this check it would look "already showing
                    # busy" and swallow this genuinely new prompt entirely
                    # — exactly what requirement 3 forbids. Reclaim instead:
                    # settle the old card in place (final status line, Stop
                    # button off — see _close_superseded_card), clear
                    # busy_msg_id and fall into the normal fresh-send reset
                    # below, same as the stale-animation branch. The
                    # old job's active_subagents tracking is intentionally
                    # lost here (design.md Risks: its eventual SubagentStop
                    # or TTL expiry lands in the already-tolerated "no
                    # matching start" / phantom path).
                    # The flag is set only by transition()'s genuine-new-
                    # turn branch — the one place the BEFORE-state is
                    # visible (review rev-iter2). A message arriving
                    # mid-continuation is a same-state BUSY→BUSY no-op
                    # there, never sets the flag, and falls into the
                    # "already showing busy" no-op below — the same
                    # treatment any ordinary busy turn gives it. A message
                    # arriving over a live waiting card (interim idle or
                    # grace window) DID transition IDLE→BUSY, set the
                    # flag, and reclaims here.
                    sess.job_reclaim_pending = False
                    if ((sess.active_subagents or sess.job_shell_ids())
                            and sess.busy_msg_id > 0):
                        # Its agents are still running (roadmap 8.56): they
                        # move to this new turn's card below, rows and job
                        # state carried over. The old card is still settled
                        # where it stands, rows and prose kept: it is the
                        # record of the turn that launched them, and the
                        # layout setting keeps every turn's card (review
                        # rev-iter1-005).
                        carried_agents = dict(sess.active_subagents)
                        carried_shells = sess.job_shell_ids()
                        log.info(
                            "[%s] new turn inside an open job (%d agents, "
                            "%d shells) - they move to the new card",
                            sess.label, len(carried_agents),
                            len(carried_shells))
                    else:
                        log.warning(
                            "[%s] new turn starting while a previous job "
                            "is still open (%d agents, continuation=%s, "
                            "grace=%s) — reclaiming the waiting card",
                            sess.label, len(sess.active_subagents),
                            sess.job_continuation_active,
                            bool(sess.job_grace_until),
                        )
                    await self._close_superseded_card(sess)
                    if carried_agents or carried_shells:
                        # Read again after the old card's settling edit,
                        # which can wait seconds for a flood token: an
                        # agent that stopped meanwhile must not be carried
                        # back in as running (its card would then never
                        # finish), and one that started meanwhile must not
                        # be dropped by the reset below. (Only when the
                        # job's agents are carried at all: a reclaimed job
                        # drops its agents, as before.)
                        carried_agents = dict(sess.active_subagents)
                        carried_shells = sess.job_shell_ids()
                    sess.busy_msg_id = None
                elif sess.animate_task and not sess.animate_task.done():
                    return  # already showing busy — original race guard, unchanged
                else:
                    # Clear stale busy state from a previous lifecycle (e.g.
                    # GONE → BUSY). The task is dead, so the previous cycle
                    # ended abnormally — reset so we can send a fresh card.
                    log.debug("[%s] Clearing stale busy_msg_id=%s (animation dead)",
                              sess.label, sess.busy_msg_id)
                    if (sess.card_turn_seq is not None
                            and sess.card_turn_seq != turn):
                        # A card this process sent for an EARLIER turn,
                        # still showing Stop: settle it before it is
                        # forgotten, or it stays live in the chat for good
                        # (roadmap 8.57 R2).
                        await self._close_superseded_card(sess)
                    sess.busy_msg_id = None
            elif top_kind == "compacting":
                # A compacting card is reclaimed ONLY once its deadline has
                # passed. An earlier version of this branch reclaimed any
                # compacting top unconditionally, on the argument that this
                # function only runs when sess.status != Status.BUSY, so a
                # compacting top here must be desynced. That argument is
                # FALSE: _direct_send (handlers.py, the `/label <text>`
                # path) and the retry callback (callbacks.py) both call
                # registry.transition(name, Status.BUSY) — which writes
                # sess.status synchronously — on the line immediately
                # before calling this function. So a genuinely in-progress
                # compaction is reachable here, and tearing it down would
                # orphan its card and misdirect the eventual compact_done
                # edit onto the replacement card.
                #
                # The entry's own deadline is the honest test of staleness,
                # and it is the same signal the monitor's sweeper uses.
                if not sess.compacting_is_overdue(time.monotonic()):
                    return  # genuine compaction in flight — leave it alone
                entry = sess.pop_compacting()
                elapsed = (time.monotonic() - entry.created_at
                           if entry is not None else 0.0)
                log.warning(
                    "[%s] Reclaiming abandoned compacting card (msg_id=%s, "
                    "live %.0fs) to send a fresh busy card",
                    sess.label, entry.msg_id if entry is not None else None,
                    elapsed,
                )
                sess.busy_msg_id = None  # also stops the old animate task
                                          # via the normal task-replacement
                                          # path below.
            # top_kind is None (empty stack) → proceed as today.
            sess.busy_msg_id = -1  # sentinel: claim slot before async yield
            self._stop_animation(sess)
            sess.last_tool_summary = ""
            sess.tool_history.clear()
            sess.active_subagents.clear()
            sess.finished_subagents.clear()
            # Background shells outlive turns (the pin, the answer line),
            # but only the ones carried stay in the job and get a row on
            # this card, like the agents; the rest leave the job.
            for task_id, shell in sess.bg_shells.items():
                shell["history_idx"] = None
                shell["in_job"] = task_id in carried_shells
            sess.pending_permission = None
            sess.last_token_pct = 0
            sess.last_output_tokens = 0
            sess.output_baseline = None  # lazy: set on first statusLine read this cycle
            sess.lines_added_baseline = None
            sess.lines_removed_baseline = None
            sess.last_lines_added = 0
            sess.last_lines_removed = 0
            # Cost + subagent count baselines (items 4.5, 4.6) — reset so
            # busy-message numbers reflect THIS turn, not lifetime.
            sess.cost_baseline = None
            sess.subagent_count_this_turn = 0
            sess.turn_prompt_shown = False
            # A genuinely NEW job starts here (design.md "model Claude Code
            # background-agent jobs") — the dedup hash from any PREVIOUS
            # job must not suppress this one's first interim/final answer
            # just because the two happen to share text.
            sess.last_idle_summary_hash = ""
            sess.job_interim_seen = False
            sess.job_continuation_active = False
            sess.job_grace_until = 0.0
            sess.job_reclaim_pending = False
            # The card (or the deferral, or the debt) from here on is THIS
            # turn's (roadmap 8.57); the previous job is settled.
            sess.card_turn_seq = turn
            sess.last_card_truncated = False
            sess.busy_started_at = time.monotonic()
            # A new turn is a new card: tier 0, seconds, no frame stamped.
            sess.card_elapsed_unit = "s"
            sess.card_frame_state = None
            sess.card_bypass_at = 0.0
            # Seed streaming state for this turn.  stream_offset is set to
            # the current transcript size so the previous turn's text is
            # never re-streamed as this turn's (analogous to the
            # false-idle-recovery bug fixed in 0.4.26).
            #
            # Only sess.transcript_path is trusted — it is stamped per-session
            # from the hook payload. There is deliberately no fallback: an
            # unstamped session streams nothing rather than risk streaming
            # another session's transcript into this one.
            # The path is pinned on sess.stream_transcript_path for the whole
            # turn so _read_stream_text never resolves a different file mid-turn.
            sess.stream_commentary = []
            sess.stream_tool_cursor = 0
            sess.stream_msg_id = ""
            sess.stream_anchor_floor = 0
            sess.stream_batch_since = None
            sess.stream_block_index = {}
            sess.stream_exact_anchor = {}
            sess.stream_dirty = False
            sess.stream_last_rendered = ""
            sess.stream_offset = 0
            sess.stream_transcript_path = ""
            # design.md "turn anchor follows consumption": a fresh turn
            # starts with no stale re-anchor state. send_busy re-seeds
            # busy_card_trigger correctly a few lines below regardless —
            # this reset only matters for the window before that call.
            sess.busy_card_trigger = None
            sess.stream_consumed_notes = []
            tp = sess.transcript_path
            if tp:
                sess.stream_transcript_path = tp
                try:
                    sess.stream_offset = os.path.getsize(tp)
                except OSError:
                    sess.stream_offset = 0
            # The queue scan reads the same turn, from its own offset.
            sess.queue_scan_offset = sess.stream_offset
            # A new turn starts clean: any earlier turn's deferred card is
            # void, whether or not this one defers its own.
            self._cancel_lazy_card(sess)
            # Roadmap 8.56: the open job's running agents, carried to this
            # turn — as rows on its card, and as the job state that keeps
            # this turn's own Stop an interim one.
            for agent_id, info in carried_agents.items():
                info["history_idx"] = sess.record_tool(
                    f"\U0001f916 {info.get('card_label') or info.get('type', 'agent')}",
                    False)
                sess.active_subagents[agent_id] = info
            for task_id in carried_shells:
                shell = sess.bg_shells.get(task_id)
                if shell is not None:
                    shell["history_idx"] = sess.record_tool(
                        shell["summary"], False)
            # This turn's card state exists now: its hooks held since it
            # began (roadmap 8.62) are handled from here, in order, onto it.
            sess.release_turn_state(turn)
            if lazy:
                # Roadmap 8.32: the reset above is this turn's; the card
                # waits until it is earned. The -1 claim is released so
                # the tool/prose handlers read "no card yet", exactly as
                # after a failed send.
                sess.busy_msg_id = None
                sess.lazy_card_at = time.monotonic()
                sess.lazy_card_task = asyncio.create_task(
                    self._lazy_card_timer(sess))
                # The "typing…" bubble is not deferred with the card: it is
                # the chat's cheapest ornament (one budgeted loop per chat
                # since 8.30), and it is the one sign in the chat LIST that
                # the session is working (R3). `_animate_typing` keeps the
                # chat's loop lit while the deferral is armed (and
                # `_stop_typing` leaves it to this session); the card, once
                # sent, rejoins it through `_start_animation`.
                self._start_typing(sess)
                log.info("[%s] self-woken turn — busy card deferred until "
                         "the first tool use or %.0fs", sess.label,
                         SELF_WOKEN_CARD_DELAY)
                return
            msg_id = await self._open_busy_card(sess)
            if msg_id:
                log.info("[%s] Busy message sent (msg_id=%d, trigger=%s, "
                         "turn=%d)", sess.label, msg_id, sess.trigger_msg_id,
                         turn)
