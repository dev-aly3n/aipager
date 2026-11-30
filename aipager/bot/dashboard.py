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
import itertools
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    WebAppInfo,
)
from telegram.error import (
    BadRequest, ChatMigrated, Forbidden, RetryAfter, TelegramError,
)


from aipager import i18n
from aipager.bot import kbwords, miniapp_link
from aipager.bot.mode_labels import shown_label
from aipager.i18n import Msg, Plural, Safe, Span
from aipager.clockfmt import elapsed as clock
from aipager.config import (
    # Only the pinned bar reads CHAT_ID (`_pinned_chats`, `_pinned_chat_of`):
    # a legacy personal install's one chat, where an unstamped session
    # belongs (resolve_chat_id's fallback outside scope mode). No session
    # send, edit or delete uses it.
    CHAT_ID,
    PINNED_MIN_EDIT_GAP,
    PINNED_RECREATE_MIN_INTERVAL,
)
from aipager.bot import chat_migration, group_intake, session_parity
from aipager.bot.flood import MUTE, FloodMuted
from aipager.bot.flood_budget import (
    PRIORITY_ESSENTIAL,
    PRIORITY_ORNAMENT,
    FloodSkipped,
    is_group_chat,
    rate_limit_args as _rl_args,
)
from aipager.bot.rich_message import get_rate_limiter
from aipager.policy_snapshot import queue_depth_parts
from aipager.state import SHOWN_TASKS, Status, TrackedSession, warn_unstamped
from aipager.transcript import last_assistant_preview as _read_preview

# Pure-function helpers and constants live in aipager.bot.transport
# now. Re-export the names this module uses internally so the
# TelegramBot class body below (and any external consumers like the
# tests) keeps working without changes.
from aipager.bot.transport import (  # noqa: F401
    MUTED,
    SKIPPED,
    _message_chat_id,
    edit_text_at,
    home_chat,
    resolve_chat_id,
    send_text,
    ACTION_VERBS,
    TELEGRAM_BOT_DOWNLOAD_LIMIT_BYTES,
    TELEGRAM_MAX_DOC_BYTES,
    TELEGRAM_MAX_TEXT_LEN,
    TruncationFailed,
    _build_diff_block,
    _detect_api_error,
    _DIFF_MAX_CHARS,
    _DIFF_MAX_LINES,
    _ERROR_PATTERNS,
    _extract_retry_after,
    _is_bot_blocked,
    _log_blocked_once,
    _MAX_TRUNCATIONS,
    _md_safe_boundaries,
    _PERSONAL_MODE_SENTINEL,
    _RETRY_AFTER_RE,
    _safe_truncate,
    _send_with_retry,
    _TRUNC_SUFFIX,
    _truncate_diff,
)

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)

#: The callback verb of the pinned bar's "Answer <label>" button, sent as
#: ``_:sx:<idx>:pin_answer`` (session_parity's short form, ≤ 64 bytes).
PINNED_ANSWER_VERB = "pin_answer"

#: Outcomes of :meth:`DashboardMixin._resend_pending_prompt`.
RESEND_SENT = "sent"
RESEND_NOT_WAITING = "not_waiting"
RESEND_NOT_RESENDABLE = "not_resendable"
RESEND_BUSY = "busy"
RESEND_DROPPED = "dropped"
#: What the resend's send can raise when Telegram refuses it (network,
#: timeout, bad request). The pinned bar lets it propagate as before; the
#: Mini App route catches it here because aipager/miniapp never imports
#: telegram itself (see test_flood_budget_paths).
RESEND_SEND_ERRORS = (TelegramError,)
#: The subset of those that mean Telegram throttled the send (a flood
#: wait that escaped the outbound gate); the Mini App route answers it as
#: 503 ``chat_busy``, like the gate's own skip.
RESEND_THROTTLE_ERRORS = (RetryAfter,)
PINNED_SLOW_LINE = Msg("flood.slow", "🐢 slow mode after a Telegram warning",
                       note="Pinned bar: Telegram warned aipager, so it sends less often")
PINNED_PAUSED_LINE = Msg("flood.paused_hourly", "⏸ card updates paused (hourly limit)",
                         note="Pinned bar: busy cards stop updating until the hourly "
                              "Telegram limit resets")
PINNED_PAUSED_RATE_LINE = Msg("flood.paused_rate", "⏸ card updates paused (rate limit)",
                              note="Pinned bar: busy cards stop updating while Telegram "
                                   "limits this chat")
#: At most this many "Answer" buttons on a bar.
PINNED_MAX_ANSWER_BUTTONS = 3
#: A session's state id on the bar (its words are ``_STATE_MSGS``), and
#: the order of the first line's counts when several sessions share the
#: chat. Logic reads the ids, never the shown words.
_PINNED_WORDS = {Status.BUSY: "working", Status.INTERACTIVE: "needs_you",
                 Status.IDLE: "idle"}
_PINNED_COUNT_ORDER = ("working", "idle", "starting")
#: id -> how the state reads.
_STATE_MSGS = {
    "working": Msg("pin.state.working", "working", note="A session's state: it is working"),
    "needs_you": Msg("pin.state.needs_you", "needs you",
                     note="A session's state: it waits for your answer"),
    "idle": Msg("pin.state.idle", "idle", note="A session's state: nothing to do"),
    "starting": Msg("pin.state.starting", "starting",
                    note="A session's state: not known yet (it is starting)"),
}
#: id -> "N <state>" on the first line when several sessions share a chat.
_COUNT_MSGS = {
    "working": Plural("pin.count.working", one="{n} working", other="{n} working",
                      note="Pinned bar: how many sessions are working"),
    "idle": Plural("pin.count.idle", one="{n} idle", other="{n} idle",
                   note="Pinned bar: how many sessions are idle"),
    "starting": Plural("pin.count.starting", one="{n} starting", other="{n} starting",
                       note="Pinned bar: how many sessions are starting"),
}
PIN_STATE = Msg("pin.state", "({state})", note="A session's state in parentheses",
                eg={"state": "working"})
PIN_STATE_RUNNING = Msg("pin.state_running", "({state}, {running})",
                        note="A session's state, and its background work still running",
                        eg={"state": "idle", "running": "1 agent running"})
RUNNING_AGENTS = Plural("pin.running_agents", one="{n} agent running",
                        other="{n} agents running",
                        note="Background agents of a session still running")
RUNNING_SHELLS = Plural("pin.running_shells", one="{n} shell running",
                        other="{n} shells running",
                        note="Background shell commands of a session still running")
RUNNING_BOTH = Msg("pin.running_both", "{agents}, {shells} running",
                   note="Background agents and shells still running",
                   eg={"agents": "1 agent", "shells": "2 shells"})
FIRST_WAITING = Msg("pin.first.waiting", "⏳ {session} needs you",
                    note="Pinned bar's first line: a session waits for your answer",
                    eg={"session": "x1"})
FIRST_SINGLE = Msg("pin.first.single", "{glyph} {session} {state}",
                   note="Pinned bar's first line with one session: its state in parentheses",
                   eg={"glyph": "⚙️", "session": "x1", "state": "(working)"})
FIRST_COUNTS = Msg("pin.first.counts", "{glyph} {counts}",
                   note="Pinned bar's first line: how many sessions are in each state",
                   eg={"glyph": "⚙️", "counts": "1 working · 2 idle"})
FIRST_ALL_IDLE = Msg("pin.first.all_idle", "💤 all idle",
                     note="Pinned bar's first line: no session in this chat")
PIN_PAREN = Msg("pin.paren", "({running})", note="Background work after the waiting session",
                eg={"running": "1 agent running"})
PIN_SUMMARY = Msg("pin.summary", "- {summary}",
                  note="What the waiting session asks (a tool call or a question)",
                  eg={"summary": "Bash: rm -rf build/"})
PIN_MORE = Plural("pin.more", one="(+{n} more)", other="(+{n} more)",
                  note="How many more sessions wait for an answer")
PIN_TARGET = Msg("pin.target", "✍️ Messages go to <b>{session}</b>",
                 note="Pinned bar: where a plain message in this chat goes",
                 eg={"session": "x1"})
PIN_LINE = Msg("pin.line", "• <b>{session}</b> {state}",
               note="Pinned bar: one session and its state in parentheses",
               eg={"session": "x1", "state": "(idle)"})
PIN_ANSWER = Msg("pin.btn.answer", "Answer {session}",
                 note="Pinned bar button: show the waiting session's prompt again",
                 eg={"session": "x1"})
OPEN_CHAT = Msg("toast.open_chat", "Open the chat to answer",
                note="Pop-up: the Answer button was tapped outside its chat")
ALREADY_ANSWERED = Msg("toast.already_answered", "already answered",
                       note="Pop-up: the prompt was answered already")
CANT_RESEND = Msg("toast.cant_resend",
                  "The prompt can't be re-sent - answer it in the terminal",
                  note="Pop-up: aipager cannot show this prompt again")
BUSY_RETRY = Msg("toast.busy_retry", "Busy - try again in a moment",
                 note="Pop-up: Telegram limits this chat right now")
#: The first line's glyph when no session is waiting: that of the first
#: state in _PINNED_GLYPH_ORDER any session is in.
_PINNED_GLYPHS = {"working": "⚙️", "tasks": "🔄", "starting": "🔄", "idle": "💤"}
_PINNED_GLYPH_ORDER = ("working", "tasks", "starting", "idle")
#: Roadmap 8.121: a state id counted under another on the first line when
#: several sessions share the chat. A session waiting for its own
#: background agents counts as working.
_COUNT_BUCKET = {"tasks": "working"}
#: The waiting prompt's summary on the first line is cut to this.
PINNED_SUMMARY_MAX = 40
PIN_NEEDS_INPUT = Msg("pin.needs_input", "Needs input",
                      note="Pinned bar and /status: what a session waits on when Claude "
                           "Code asks for a choice in its terminal and gave no details")


def _stored_summary_text(tr, summary: str) -> str:
    """*summary* as shown in *tr*'s language: the English summaries aipager
    stores for a prompt with no details ("Permission needed", "Needs
    input", "AskUserQuestion (loading…)") are drawn from their keys at
    render time (display only; the stored value stays English). Anything
    else, and English, as it is."""
    if tr is None or tr.code == "en":
        return summary
    from aipager.bot.keyboards import LOADING, PERM_NEEDED
    msg = {str(m): m for m in (PERM_NEEDED, PIN_NEEDS_INPUT)}.get(summary)
    if msg is not None:
        return tr.text(msg)
    if summary == LOADING.replace("{tool}", _LOADING_TOOL):
        return tr.text(LOADING, tool=_LOADING_TOOL)
    return summary


#: The resume card's status icons (the English table draws the same).
_DASH_ICONS = {
    Status.IDLE: "🟢",
    Status.BUSY: "⚙️",
    Status.INTERACTIVE: "❓",
    Status.GONE: "🔴",
    Status.UNKNOWN: "🔴",
}

#: The one tool notify stores a "(loading…)" summary for.
_LOADING_TOOL = "AskUserQuestion"

DIFF_MORE = Plural("diff.more_lines", one="<i>…and {n} more line</i>",
                   other="<i>…and {n} more lines</i>",
                   note="Under a file diff preview: how many lines were left out")

# ---- /resume: the picker and the session dashboard it opens ----------------

AGO_EARLIER = Msg("ago.earlier", "earlier", note="/resume: when a session ended, if unknown")
AGO_SECONDS = Plural("ago.seconds", one="{n}s ago", other="{n}s ago",
                     note="How long ago, short; s is seconds")
AGO_MINUTES = Plural("ago.minutes", one="{n}m ago", other="{n}m ago",
                     note="How long ago, short; m is minutes")
AGO_HOURS = Plural("ago.hours", one="{n}h ago", other="{n}h ago",
                   note="How long ago, short; h is hours")
AGO_DAYS = Plural("ago.days", one="{n}d ago", other="{n}d ago",
                  note="How long ago, short; d is days")
AGO_HOURS_MINUTES = Msg("ago.hours_minutes", "{h}h{m}m ago",
                        note="How long ago in hours and minutes, short", eg={"h": 1, "m": 5})
RESUME_NONE = Msg("resume.none", "📭 No previous sessions to resume.",
                  note="/resume with nothing to bring back")
RESUME_NO_TRANSCRIPT = Plural("resume.no_transcript",
                              one="<i>{n} with no saved transcript to resume from.</i>",
                              other="<i>{n} with no saved transcript to resume from.</i>",
                              note="/resume: ended sessions that cannot come back")
RESUME_MORE_NO_TRANSCRIPT = Plural(
    "resume.more_no_transcript",
    one="<i>{n} more with no saved transcript to resume from.</i>",
    other="<i>{n} more with no saved transcript to resume from.</i>",
    note="/resume: more ended sessions, not listed, that cannot come back")
RESUME_BUTTON = Msg("btn.resume.session", "{session} ({ago})",
                    note="/resume button: a session and when it ended",
                    eg={"session": "x1", "ago": "2h ago"})
RESUME_PREV = Msg("btn.resume.prev", "« Prev", note="/resume: previous page")
RESUME_PAGE = Msg("btn.resume.page", "Page {pages}", note="/resume: page 2 of 3",
                  eg={"pages": "2/3"})
RESUME_NEXT = Msg("btn.resume.next", "Next »", note="/resume: next page")
RESUME_TITLE = Plural("resume.title", one="📚 <b>Previous sessions</b> ({n} total)",
                      other="📚 <b>Previous sessions</b> ({n} total)",
                      note="/resume: the list's title")
RESUME_ROW = Msg("resume.row", "🔘 <b>{session}</b> (<i>{when}</i>)",
                 note="/resume: one ended session and when", eg={"session": "x1",
                                                                  "when": "2h ago"})
RESUME_NO_PREVIEW = Msg("resume.no_preview", "<i>(no preview)</i>",
                        note="/resume: nothing to show from the session's last answer")
RESUME_TAP = Msg("resume.tap", "Tap a button below to resume.", note="/resume")
DASH_STATES = {
    "idle": Msg("resume.state.idle", "idle", note="Session state on the resume card"),
    "busy": Msg("resume.state.busy", "busy", note="Session state on the resume card"),
    "interactive": Msg("resume.state.interactive", "interactive",
                       note="Session state on the resume card: it waits for your answer"),
    "gone": Msg("resume.state.gone", "gone",
                note="Session state on the resume card: the session has ended"),
    "unknown": Msg("resume.state.unknown", "unknown", note="Session state on the resume card"),
}
DASH_HEADER = Msg("resume.header", "{icon} <b>[{session}]</b> · {state}",
                  note="The resumed session's card: its name and state",
                  eg={"icon": "⚙️", "session": "x1", "state": "busy"})
DASH_HEADER_CLOCK = Msg("resume.header_clock", "{icon} <b>[{session}]</b> · {state} {clock}",
                        note="As resume.header, with how long the turn runs",
                        eg={"icon": "⚙️", "session": "x1", "state": "busy", "clock": "4:10"})
DASH_MODEL = Msg("resume.row.model", "Model: {model}", note="Resume card row",
                 eg={"model": "Opus 4.7"})
DASH_CTX = Msg("resume.row.ctx", "Context: {percent} {bar}",
               note="Resume card row: how full the context window is",
               eg={"percent": "45%", "bar": "████░░░░░░"})
DASH_COST = Msg("resume.row.cost", "Cost: {cost}", note="Resume card row", eg={"cost": "$1.50"})
DASH_OUTPUT = Msg("resume.row.output", "Output tokens: {tokens}",
                  note="Resume card row: tokens Claude wrote", eg={"tokens": "12.3k"})
DASH_LINES = Msg("resume.row.lines", "Lines: {changes}",
                 note="Resume card row: lines added and removed", eg={"changes": "+10 -5"})
DASH_AGENTS = Plural("resume.row.agents", one="Agents: {n} ({types})",
                     other="Agents: {n} ({types})",
                     note="Resume card row: background agents running and their types",
                     eg={"types": "Explore ×2, Plan"})
DASH_AGENTS_COUNT = Plural("resume.row.agents_count", one="Agents: {n}", other="Agents: {n}",
                           note="Resume card row: background agents running")
DASH_QUEUE = Msg("resume.row.queue", "Queue: {pending} pending ({queued} queued, {notes} notes)",
                 note="Resume card row: messages waiting, split into held messages and "
                      "notes", eg={"pending": 3, "queued": 2, "notes": 1})
DASH_ACTIVE = Msg("resume.row.active", "Active: {ago}", note="Resume card row: last activity",
                  eg={"ago": "30s ago"})
DASH_ACTIVE_NOW = Msg("resume.row.active_now", "Active: just now", note="Resume card row")
DASH_ACTIVE_UNKNOWN = Msg("resume.row.active_unknown", "Active: unknown",
                          note="Resume card row: no activity seen")
DASH_RECENT = Msg("resume.recent", "Recent:",
                  note="Resume card: the last tool calls follow, as they are")


def _ago_text(tr, seconds: int) -> str:
    """"30s ago", "5m ago", "2h ago", "3d ago" in *tr*'s language."""
    if seconds < 60:
        return tr.n(AGO_SECONDS, seconds, kind="text")
    if seconds < 3600:
        return tr.n(AGO_MINUTES, seconds // 60, kind="text")
    if seconds < 86400:
        return tr.n(AGO_HOURS, seconds // 3600, kind="text")
    return tr.n(AGO_DAYS, seconds // 86400, kind="text")


def _close_isolates(text: str) -> str:
    """*text* with every direction isolate it opens closed: a cut can
    leave an FSI (U+2068) without its PDI (U+2069)."""
    return text + "\u2069" * max(0, text.count("\u2068") - text.count("\u2069"))


#: A trailing refresh wakes this long after its deadline, so a timer that
#: fires a hair early (asyncio allows up to the clock's resolution) never
#: lands inside the gap it waited out.
_TRAILING_MARGIN = 0.05
#: How soon an edit the budget skipped is tried again. A skip made no
#: call, so it does not open a PINNED_MIN_EDIT_GAP.
_SKIP_RETRY = 5.0
#: How long a transient failure (network, timeout, 5xx) of the bar's
#: first send waits before the trailing refresh tries again.
_TRANSIENT_RETRY = 60.0
#: Outcomes of `DashboardMixin._pinned_edit`.
_EDIT_DONE = "done"
_EDIT_REFUSED = "refused"
_EDIT_STOP = "stop"

_prompt_tokens = itertools.count(1)

#: /status (4.2): a session's state glyph (the pinned bar's words), the
#: current step cut to this, and how many ended sessions its Ended view
#: lists (the rest are in /resume).
_STATUS_GLYPHS = {"working": "⚙️", "needs_you": "⏳", "tasks": "🔄", "idle": "💤"}
_STATUS_STEP_MAX = 40
_ENDED_SHOWN_MAX = 10

STATUS_HEAD = Msg("status.head", "{mark}<b>{session}</b> · {glyph} {state}",
                  note="/status: one session, its state in words (a clock or what it does "
                       "may follow)", eg={"mark": "✍️ ", "session": "x1", "glyph": "⚙️",
                                          "state": "working"})
STATUS_CTX = Msg("status.ctx", "ctx {percent}",
                 note="/status: how full Claude's context is; keep ctx as it is",
                 eg={"percent": "45%"})
STATUS_QUEUE = Msg("status.queue", "queue {total} ({queued}, {notes})",
                   note="/status: messages waiting for the session: the real ones and the "
                        "notes", eg={"total": 3, "queued": "2 queued", "notes": "1 notes"})
STATUS_QUEUED = Plural("status.queued", one="{n} queued", other="{n} queued",
                       note="/status: messages waiting for the session")
STATUS_NOTES = Plural("status.notes", one="{n} notes", other="{n} notes",
                      note="/status: notes left for the session (the English says notes "
                           "even for 1)")
STATUS_SESSIONS = Plural("status.sessions", one="📊 <b>Sessions ({n})</b>",
                         other="📊 <b>Sessions ({n})</b>",
                         note="/status: the title, with how many live sessions")
STATUS_NO_LIVE = Msg("status.no_live", "No live sessions.",
                     note="/status when every session has ended")
STATUS_NONE = Msg("status.none", "No sessions yet.", note="/status with no session at all")
STATUS_ANSWER = Msg("status.btn.answer", "Answer",
                    note="/status button: show the prompt the session waits on")
STATUS_NEW = Msg("status.btn.new", "🆕 New", note="/status button: start a session")
STATUS_NEW_SESSION = Msg("status.btn.new_session", "🆕 New session",
                         note="/status button with no live session: start one")
STATUS_ENDED_BTN = Plural("status.btn.ended", one="⚫ Ended ({n})", other="⚫ Ended ({n})",
                          note="/status button: the ended sessions, and how many")
STATUS_CLEAR_ALL = Msg("status.btn.clear_all", "🧹 Clear all",
                       note="/status > Ended: take every ended session off /status")
STATUS_MORE = Msg("status.btn.more", "⋮ More", note="A session's own menu")
STATUS_ENDED = Plural(
    "status.ended",
    one="⚫ <b>Ended sessions ({n})</b>\n\nResume one, delete one, or clear them all from "
        "/status (they stay in /resume).",
    other="⚫ <b>Ended sessions ({n})</b>\n\nResume one, delete one, or clear them all from "
          "/status (they stay in /resume).",
    note="/status > Ended: the title, how many, and what the buttons do")
STATUS_ENDED_SHOWN = Msg("status.ended_shown", "The {max} newest are here; /resume lists all.",
                         note="/status > Ended when there are more than it lists",
                         eg={"max": 10})
STATUS_NO_ENDED = Msg("status.no_ended", "No ended sessions.",
                      note="/status > Ended with none")
STATUS_SWITCH = Msg("status.switch", "✍️ Now talking to <b>{session}</b> · {glyph} {state} · {mode}",
                    note="After /x1: messages now go to that session; its state and mode",
                    eg={"session": "x1", "glyph": "💤", "state": "idle", "mode": "Auto mode"})
STATUS_WAITING = Msg("status.waiting_answer", "{session} is waiting for your answer.",
                     note="After /x1 when the session waits on a prompt",
                     eg={"session": "x1"})
STATUS_TALK_DM = Msg("status.talk_dm", "Send a message and it goes to {session}.",
                     note="After /x1 in a private chat", eg={"session": "x1"})


def _pinned_word(sess: TrackedSession) -> str:
    """The state id: ``working``, ``needs_you``, ``tasks`` (idle, but its
    job's background agents still run: roadmap 8.121), ``idle`` or
    ``starting``."""
    if sess.shown_state().state == SHOWN_TASKS:
        return "tasks"
    return _PINNED_WORDS.get(sess.status, "starting")


def _state_text(tr, state_id: str, kind: str = "html") -> str:
    return getattr(tr, kind)(_STATE_MSGS[state_id])


def _shown_state_text(tr, sess: TrackedSession, kind: str = "html") -> str:
    """*sess*'s state in words: ``waiting for 2 agents`` while it waits
    for its job's background agents, from the same count every surface
    names (``job_wait.phrase``), else the state's own word."""
    from aipager.bot import job_wait
    shown = sess.shown_state()
    if shown.state == SHOWN_TASKS:
        return job_wait.phrase(tr, shown.agents, kind=kind)
    return _state_text(tr, _PINNED_WORDS.get(sess.status, "starting"), kind)


def _pinned_running(sess: TrackedSession, tr, kind: str = "html") -> str:
    """``N agents running``, ``M shells running`` or ``N agents, M shells
    running`` while *sess* has background work running (roadmap 8.41),
    else ``""``: a count, never their names, so the bar moves only when
    the count does. Whole, from keys: nothing is sliced."""
    from aipager.bot.agents_line import COUNT_AGENTS, COUNT_SHELLS
    n = len(sess.bg_agents)
    m = len(sess.bg_shells)
    if n and m:
        return getattr(tr, kind)(RUNNING_BOTH,
                                 agents=Safe(tr.n(COUNT_AGENTS, n, kind=kind)),
                                 shells=Safe(tr.n(COUNT_SHELLS, m, kind=kind)))
    if n:
        return tr.n(RUNNING_AGENTS, n, kind=kind)
    if m:
        return tr.n(RUNNING_SHELLS, m, kind=kind)
    return ""


def _pinned_state(sess: TrackedSession, tr=None) -> str:
    """``(working)`` / ``(idle, 1 agent running)`` / ``(waiting for 2
    agents)``: a session's state as the bar shows it (HTML). Parentheses,
    never a dash (operator, 2026-09-25). While it waits for its job's
    background agents the state names their count and nothing else
    (roadmap 8.121); otherwise the background work running follows the
    state (roadmap 8.41)."""
    tr = tr or i18n.for_sess(sess)
    state = Safe(_shown_state_text(tr, sess))
    if _pinned_word(sess) == "tasks":
        return tr.html(PIN_STATE, state=state)
    running = _pinned_running(sess, tr)
    if running:
        return tr.html(PIN_STATE_RUNNING, state=state, running=Safe(running))
    return tr.html(PIN_STATE, state=state)


def _pinned_glyph(words) -> str:
    return next((_PINNED_GLYPHS[w] for w in _PINNED_GLYPH_ORDER if w in words),
                "💤")


def current_prompt_token(sess: TrackedSession, *, create: bool = False):
    """The identity of the prompt *sess* is waiting on right now, or
    ``None``. Stamped lazily on the prompt's own dict (``pending_permission``
    for an inline prompt, ``pending_prompt_msg`` for a separate message):
    every new prompt, and every next question of a multi-question form, is
    a NEW dict, so it can never carry an older prompt's token. Only while
    the session is INTERACTIVE."""
    if sess.status != Status.INTERACTIVE:
        return None
    holder = sess.pending_permission or sess.pending_prompt_msg
    if not holder:
        return None
    token = holder.get("prompt_token")
    if token is None and create:
        token = holder["prompt_token"] = new_prompt_token()
    return token


def open_prompt_tokens(sess: TrackedSession) -> set:
    """The identities of every prompt *sess* is waiting on right now
    (roadmap 8.120): the primary's (:func:`current_prompt_token`) and each
    prompt that opened while it was open. Empty unless INTERACTIVE. A
    message bound to a token outside this set shows a closed prompt.

    A primary whose dialog is gone while its record stays (its call ran and
    was interrupted, ``perm["dialog_gone"]``, roadmap 8.151; only ever a
    lone prompt) is left out: its own message and every copy the bar
    re-sent refuse a tap."""
    if sess.status != Status.INTERACTIVE:
        return set()
    tokens = set()
    primary = current_prompt_token(sess)
    if primary is not None and not _dialog_gone(
            sess.pending_permission or sess.pending_prompt_msg):
        tokens.add(primary)
    for rec in sess.extra_prompts:
        token = rec.get("prompt_token") if isinstance(rec, dict) else None
        if token is not None:
            tokens.add(token)
    return tokens


def _dialog_gone(holder) -> bool:
    """Whether the prompt held by *holder* (an inline prompt's own dict,
    or a prompt message's record with its ``perm``) is marked as one
    whose dialog is gone (see :func:`open_prompt_tokens`)."""
    if not isinstance(holder, dict):
        return False
    perm = holder.get("perm") if isinstance(holder.get("perm"), dict) else holder
    return perm.get("dialog_gone") is True


def new_prompt_token() -> int:
    """A fresh prompt identity. notify stamps one on a separate-message
    prompt the moment it RECORDS it — before the send, which may wait in
    the limiter while the prompt is answered and another one shown."""
    return next(_prompt_tokens)


@dataclass
class PinnedChat:
    """One chat's pinned-bar bookkeeping (8.31), on the event loop's clock.

    ``shown``: ``(text, keyboard signature)`` the bar last showed, and
    ``shown_flood`` the flood lines on it.
    ``attempt_at``: the last edit or send attempt (the gap runs from it).
    ``created_at``: when this daemon last sent and pinned a new bar here.
    ``trailing``: the pending trailing refresh, if any.
    ``disabled``: a group where the pin was refused — no bar until restart.
    ``pin_pending``: the pin was held back by a ban or the budget.
    ``hold_until``: a transient send failure's back-off, on the same clock.
    ``shown_app``: the Mini App URL the bar's App button last carried
    (``""`` none), ``None`` while unknown (no edit since this daemon
    started: the button may still hold last run's address).
    ``app_tried``: the address of an App-change edit Telegram refused,
    so it is not sent as ESSENTIAL again.
    ``verify_pin``: ask Telegram whether the bar is still the chat's
    pinned message (private chats only). Set for each chat's first
    refresh after a start and after every Mini App URL change.
    ``verify_after``: a transient failure of that check waits until then
    (the bar's own edits do not).
    """

    shown: tuple | None = None
    shown_flood: tuple = ()
    attempt_at: float | None = None
    created_at: float | None = None
    trailing: asyncio.Task | None = None
    in_flight: bool = False
    again: bool = False
    hold_until: float = 0.0
    disabled: bool = False
    pin_pending: bool = False
    shown_app: str | None = None
    app_tried: str | None = None
    verify_pin: bool = True
    verify_after: float = 0.0

    def show(self, sig: tuple, flood: tuple, app: str) -> None:
        """The bar now shows *sig*, with *flood* lines and App URL *app*.
        A refusal of an earlier address no longer applies."""
        self.shown, self.shown_flood, self.shown_app = sig, flood, app
        self.app_tried = None


def _keyboard_app_url(keyboard) -> str:
    """The Mini App URL on *keyboard*'s App button, ``""`` without one."""
    if keyboard is None:
        return ""
    for row in keyboard.inline_keyboard:
        for button in row:
            if button.web_app is not None:
                return button.web_app.url
    return ""


#: Telegram's answers for a message id that no longer exists (the user
#: deleted the bar): "Message to edit not found", "Message to pin not
#: found", "Message not found". Never "Chat not found".
_GONE_MESSAGE = re.compile(r"message (?:to (?:edit|pin) )?not found", re.I)


def _is_gone_message_error(exc: BaseException) -> bool:
    """True when *exc* says the bar's message is gone (not the chat)."""
    return _GONE_MESSAGE.search(str(exc)) is not None


def _keyboard_sig(keyboard) -> str:
    """A comparable form of an inline keyboard (buttons are objects)."""
    if keyboard is None:
        return ""
    return json.dumps(keyboard.to_dict(), sort_keys=True)





class DashboardMixin:
    """Mixin for TelegramBot — see :mod:`aipager.bot` overview."""

    async def _send_diff_preview(
        self, sess: TrackedSession, tool_name: str, tool_input: dict,
    ) -> None:
        """Render a Write/Edit diff and post it as a chat reply.

        Best-effort: any failure (Telegram error, malformed input, etc.)
        is swallowed. The user always still has the busy-message
        tool_history entry as a fallback summary.
        """
        try:
            built = _build_diff_block(tool_name, tool_input)
            if not built:
                return
            header, diff = built
            if not diff.strip():
                # No textual change (e.g., Edit where old == new). Skip the
                # send to avoid an empty preview message.
                return
            body, dropped = _truncate_diff(diff.splitlines())
            footer = ("\n" + i18n.for_sess(sess).n(DIFF_MORE, dropped)) if dropped else ""
            # ``<code class="language-diff">`` triggers Telegram's
            # syntax highlighting: `+` lines render green, `-` lines red,
            # `@@` hunks in cyan. Supported on desktop and recent mobile
            # clients; older clients fall back to plain monospace.
            text = (
                f"{header}\n"
                f"<pre><code class=\"language-diff\">"
                f"{html_mod.escape(body)}"
                f"</code></pre>"
                f"{footer}"
            )
            await send_text(self._app.bot,
                resolve_chat_id(sess), text, parse_mode="HTML",
                reply_to_message_id=(sess.busy_msg_id
                                     if sess.busy_msg_id and sess.busy_msg_id > 0
                                     else None),
            )
        except Exception:
            log.debug("[%s] diff preview send failed", sess.label, exc_info=True)

    # ---- the pinned "needs you" bar (roadmap 8.31) -----------------------
    #
    # One pinned message per scope chat. Telegram's bar at the top of the
    # chat shows the message from its first line on, lines run together, so
    # that line says what most needs the user; below it come any flood
    # lines and, with several sessions, one line per session not already
    # named above (see `_render_pinned`). It is rendered in
    # full from state every time and edited only when the rendering
    # changed, at most once per PINNED_MIN_EDIT_GAP per chat. Nothing on it
    # moves without a state change: no clock, cost, context % or model,
    # which is what made 8.30's hook-driven dashboard 75 % of all calls.
    #
    # What drives it: `refresh_pinned`, called at state transitions
    # (`_maybe_update_bot_name`'s call sites: a prompt shown or answered, a
    # turn's end, a session launched, stopped or killed) and on the session
    # monitor's 2 s tick, which is what notices every other transition —
    # a status changed by a hook, a session gone, a flood regime entered or
    # left — without a call site of its own. Either way a refresh that
    # renders what is already shown costs nothing.

    def _pinned_chats(self) -> list[int]:
        """Every chat that may carry a bar: each scope's chat on a v2
        install, the one CHAT_ID on a legacy personal install. Legacy team
        mode keeps its opt-out (a group dashboard nobody asked for)."""
        if not self._app:
            return []
        if self.scopes is not None:
            return [s.chat_id for s in self.scopes]
        if self.team is not None:
            return []
        # Legacy personal install only (no scopes, no team): its one chat.
        try:
            return [int(CHAT_ID)]
        except (TypeError, ValueError):
            return []

    @staticmethod
    def _pinned_chat_of(sess: TrackedSession) -> int | None:
        """The chat whose bar shows *sess*: its own. A session with no chat
        stamped is in no chat's bar in scope mode (roadmap 8.72: it
        belongs to no chat until stamped, a WARNING once), and in the one
        chat's (CHAT_ID, `resolve_chat_id`'s fallback) in personal/legacy
        mode. Without resolve_chat_id's warning for an unresolvable id
        (asked every tick)."""
        if sess.scope_chat_id:
            return sess.scope_chat_id
        if home_chat() is not None:
            warn_unstamped(sess)
            return None
        try:
            return int(CHAT_ID)
        except (TypeError, ValueError):
            return None

    def _pinned_sessions(self, chat: int) -> list[TrackedSession]:
        """The live sessions whose scope resolves to *chat*, by label."""
        return sorted(
            (s for s in self.registry.all_sessions().values()
             if s.status != Status.GONE and s.label
             and self._pinned_chat_of(s) == chat),
            key=lambda s: (s.label, s.name),
        )

    @staticmethod
    def _pinned_summary(sess: TrackedSession, tr=None) -> str:
        """A one-line, short summary of what *sess* is waiting on, the
        stored no-details summaries in *tr*'s language."""
        _kind, summary = sess.waiting_on_human()
        if not summary and sess.pending_prompt_msg:
            summary = sess.pending_prompt_msg.get("summary") or ""
        summary = " ".join(str(summary or "").split())
        if len(summary) > PINNED_SUMMARY_MAX:
            summary = summary[:PINNED_SUMMARY_MAX - 1].rstrip() + "…"
        return _stored_summary_text(tr, summary)

    @staticmethod
    def _pinned_flood_lines(chat: int, tr=None) -> list[str]:
        """The bar's flood lines for *chat*, only while they apply: the
        8.30 warning regime, and hourly-minimal mode. In *tr*'s language
        (the chat's when None)."""
        limiter = get_rate_limiter()
        if limiter is None:
            return []
        tr = tr or i18n.for_chat(chat)
        lines = []
        if limiter.warning_remaining(chat) > 0:
            lines.append(tr.html(PINNED_SLOW_LINE))
        if limiter.hourly_usage(chat).get("minimal"):
            lines.append(tr.html(PINNED_PAUSED_LINE))
        elif limiter.minimal_mode(chat):
            # Minimal mode's other way in: the earned rate under the floor
            # (after a ban, or a run of 429s). Same effect on the chat, so
            # the bar says so too — and its regime-edge edit is what gets
            # through while every ornament is refused.
            lines.append(tr.html(PINNED_PAUSED_RATE_LINE))
        return lines

    def _render_pinned(
        self, chat: int, sessions: list[TrackedSession] | None = None,
    ) -> tuple[str, InlineKeyboardMarkup | None]:
        """The bar for *chat*: ``(html text, keyboard or None)``. Pure: a
        function of session state, the chat's message target, the chat's
        flood regime and the Mini App URL, and nothing that moves by
        itself."""
        if sessions is None:
            sessions = self._pinned_sessions(chat)
        tr = i18n.for_chat(chat)
        waiting = [s for s in sessions if s.status == Status.INTERACTIVE]
        # Each fact once. Telegram's pinned preview runs the lines together,
        # so a first line that names sessions above a list that names them
        # again read "⚙️ 1 working — x • x — working" (2026-09-24). The
        # first line therefore never lists names a session line repeats: it
        # says the one thing that most needs the user (a waiting session,
        # named, whose own line is then left out), else the counts; a lone
        # session is the whole bar, flood lines aside.
        named = None
        if waiting:
            named = waiting[0]
            # Each part a key of its own, used whole.
            first = tr.html(FIRST_WAITING, session=named.label)
            running = _pinned_running(named, tr)
            if running:
                first += " " + tr.html(PIN_PAREN, running=Safe(running))
            summary = self._pinned_summary(named, tr)
            if summary:
                first += " " + tr.html(PIN_SUMMARY, summary=summary)
            if len(waiting) > 1:
                first += " " + tr.n(PIN_MORE, len(waiting) - 1)
        elif len(sessions) == 1:
            only = sessions[0]
            state_id = _pinned_word(only)
            first = tr.html(FIRST_SINGLE, glyph=Safe(_pinned_glyph((state_id,))),
                            session=only.label, state=Safe(_pinned_state(only, tr)))
            named = only
        elif sessions:
            counts: dict[str, int] = {}
            for s in sessions:
                state_id = _pinned_word(s)
                state_id = _COUNT_BUCKET.get(state_id, state_id)
                counts[state_id] = counts.get(state_id, 0) + 1
            shown = " · ".join(tr.n(_COUNT_MSGS[w], counts[w])
                               for w in _PINNED_COUNT_ORDER if w in counts)
            first = tr.html(FIRST_COUNTS, glyph=Safe(_pinned_glyph(counts)),
                            counts=Safe(shown))
        else:
            first = tr.html(FIRST_ALL_IDLE)
        lines = [first] + self._pinned_flood_lines(chat, tr)
        # Where a plain message goes (4.9, 2026-09-30), once there is a
        # choice: with one session it can only go there. The target moves
        # with the conversation, so the bar says which one it is now.
        # Not in a group: there each member has their own target (8.90),
        # and one bar cannot say all of them.
        target = (self.registry.target_for(chat)
                  if len(sessions) > 1 and not group_intake.is_group_chat(chat)
                  else None)
        if target is not None and any(target is s for s in sessions):
            lines.append(tr.html(PIN_TARGET, session=target.label))
        for s in sessions:
            if s is not named:
                lines.append(tr.html(PIN_LINE, session=s.label,
                                     state=Safe(_pinned_state(s, tr))))

        rows: list[list[InlineKeyboardButton]] = []
        for s in waiting[:PINNED_MAX_ANSWER_BUTTONS]:
            rows.append([InlineKeyboardButton(
                tr.text(PIN_ANSWER, session=s.label),
                # A literal verb (== PINNED_ANSWER_VERB): the 64-byte
                # guard in test_callback_data_budget.py proves literals.
                callback_data=session_parity.session_cb(
                    self, chat, s, "pin_answer"),
            )])
        # The Mini App URL goes only where the menu button may go: an
        # explicit list of private chats (a web_app button in a group gets
        # the WHOLE keyboard rejected, and the URL is a credential).
        url = getattr(self, "_miniapp_url", "")
        if url and chat in self._miniapp_button_chats():
            from aipager.bot import appearance
            rows.append([InlineKeyboardButton(
                kbwords.KB_APP,
                web_app=WebAppInfo(url=miniapp_link.for_chat(url, chat)),
                style=appearance.app_style(chat))])
        return "\n".join(lines), (InlineKeyboardMarkup(rows) if rows else None)

    async def pinned_app_changed(self) -> None:
        """The Mini App URL changed (a new tunnel address, or the Mini App
        came or went): refresh the bars now, and ask once more whether
        each private chat's bar is still its pinned message (see
        `_pinned_verify`). Returns at once, like :meth:`pinned_tick`, and
        never raises: it runs inside `publish_miniapp_button`."""
        try:
            # Every chat is marked; `_refresh_pinned_once` asks only in
            # private chats.
            for chat in self._pinned_chats():
                self._pinned.setdefault(chat, PinnedChat()).verify_pin = True
            await self.pinned_tick()
        except Exception:
            log.debug("pinned bar refresh after a Mini App URL change "
                      "failed", exc_info=True)

    async def _maybe_update_bot_name(self, session_name: str) -> None:
        """A state transition happened: refresh the pinned bars.

        The name is historical (and kept for its many call sites and test
        doubles). *session_name* is no longer used: the bar has no header
        session, and every chat is re-rendered from state. Returns at once:
        the refresh runs as its own task (see :meth:`pinned_tick`), so a
        turn's answer path never waits behind an ornament.
        """
        await self.pinned_tick()

    async def pinned_tick(self) -> None:
        """Start a refresh of every bar as a task, unless one is running
        (it renders at each chat's turn, so it sees this change too, or
        leaves it to its trailing refresh). The session monitor calls this
        every scan; a blocking first send + pin must never hold up the
        scan's own work (held answers, GONE detection)."""
        task = self._pinned_task
        if task is not None and not task.done():
            return
        self._pinned_task = asyncio.get_running_loop().create_task(
            self.refresh_pinned())

    async def refresh_pinned(self) -> None:
        """Bring every chat's bar up to date with the current state — or
        schedule it, when the chat's gap has not passed. Never raises."""
        if not self._app:
            return
        chats = self._pinned_chats()
        # A chat removed from the scopes keeps no bar id: nothing edits
        # that message any more, and forgetting it costs no call. (It stays
        # pinned there, frozen, until someone unpins it; unpinning would be
        # a call into a chat the operator just dropped.)
        stale = [c for c in self.registry.pinned_msg_ids if c not in chats]
        for chat in stale:
            self.registry.pinned_msg_ids.pop(chat, None)
            st = self._pinned.pop(chat, None)
            if st is not None and st.trailing is not None:
                st.trailing.cancel()
            log.info("Forgot the pinned status bar of chat %s — no longer "
                     "a scope", chat)
        if stale:
            self.registry.mark_dirty()
        for chat in chats:
            try:
                await self._refresh_pinned_chat(chat)
            except Exception:
                log.debug("pinned bar refresh failed for %s", chat,
                          exc_info=True)

    async def _refresh_pinned_chat(self, chat: int) -> None:
        if chat not in self._pinned_chats():
            return  # e.g. a trailing refresh for a chat no longer a scope
        st = self._pinned.setdefault(chat, PinnedChat())
        if st.disabled:
            return
        if st.in_flight:
            # One refresh per chat at a time. The one in flight rendered
            # before this change; run once more when it is done (it will
            # usually land in the gap and become the trailing edit).
            st.again = True
            return
        st.in_flight = True
        try:
            await self._refresh_pinned_once(chat, st)
        finally:
            st.in_flight = False
        if st.again:
            st.again = False
            await self._refresh_pinned_chat(chat)

    async def _refresh_pinned_once(self, chat: int, st: "PinnedChat") -> None:
        msg_id = self.registry.pinned_msg_ids.get(chat)
        sessions = self._pinned_sessions(chat)
        if not msg_id and not sessions and st.shown is None:
            return  # nothing to show, and never shown: no bar yet
        text, keyboard = self._render_pinned(chat, sessions)
        sig = (text, _keyboard_sig(keyboard))
        # Is the bar still the chat's pinned message? Asked once after a
        # start and after each Mini App URL change, in a private chat only
        # (see `_pinned_verify`).
        now = asyncio.get_running_loop().time()
        verify = (st.verify_pin and not is_group_chat(chat)
                  and now >= st.verify_after)
        if msg_id and sig == st.shown and not verify:
            if st.verify_pin and now < st.verify_after:
                # A check that failed for a moment: ask again on time.
                self._schedule_pinned_trailing(chat, st.verify_after - now)
            return  # what the bar already shows: no call
        # MUTE: never a call into a ban. Wake up exactly when it lifts and
        # catch up then, with the state as it is at that moment.
        if MUTE.is_muted(chat):
            self._schedule_pinned_trailing(chat, MUTE.remaining(chat))
            return
        # A transient failure's back-off (see `_pinned_create`).
        if now < st.hold_until:
            self._schedule_pinned_trailing(chat, st.hold_until - now)
            return
        # THE GAP: at most one attempt per PINNED_MIN_EDIT_GAP per chat.
        # A change inside it is coalesced into one trailing refresh at its
        # end, which re-renders from state, so it is never lost.
        if (st.attempt_at is not None
                and now - st.attempt_at < PINNED_MIN_EDIT_GAP):
            self._schedule_pinned_trailing(
                chat, st.attempt_at + PINNED_MIN_EDIT_GAP - now)
            return
        if not msg_id:
            await self._pinned_create(chat, st, text, keyboard, sig, now)
            return
        if st.pin_pending:
            await self._pinned_pin(chat, st, msg_id)
            if st.disabled:
                return
        # Up to four calls in one refresh (a pending pin, the edit, the
        # check and its re-pin), each through the gate: the gap paces
        # refreshes, not each call.
        if sig != st.shown:
            edited = await self._pinned_edit(chat, st, msg_id, text,
                                             keyboard, sig, now)
            # A refused edit still leaves the bar there: check its pin
            # anyway, or a bar Telegram keeps refusing would never be
            # checked. (A skipped ornament stops here; the check waits for
            # the retry, a few seconds on.)
            if edited is _EDIT_STOP:
                return
        if verify and st.verify_pin:
            st.attempt_at = now
            await self._pinned_verify(chat, st, msg_id)

    async def _pinned_edit(self, chat: int, st: "PinnedChat", msg_id: int,
                           text: str, keyboard, sig: tuple,
                           now: float) -> str:
        """Edit the bar to *text*/*keyboard*. ``_EDIT_DONE`` when the bar
        now shows it; ``_EDIT_REFUSED`` when Telegram refused this edit
        (the bar is still there); ``_EDIT_STOP`` when nothing more should
        be asked this time (skipped, muted, the chat refused, or the
        message was gone and a new bar took its place)."""
        # ORNAMENT, skip class (8.26 R3, 8.30): the bar is a summary that
        # is always re-derivable, so it counts in the hourly budget as an
        # ornament and is dropped when the budget is tight. A drop is
        # rescheduled below, never lost.
        #
        # EXCEPT the edit that puts a flood line on the bar or takes one
        # off (a chat entering or leaving slow or minimal mode): that one
        # is ESSENTIAL, like the busy card's single "updates paused" line
        # and its single resume edit (8.29 T3). As an ornament it would be
        # refused by the very minimal mode it announces, and the "⏸" line
        # could never be shown, or never taken down. Still gapped and
        # never into a mute; at most one per regime edge.
        #
        # And the edit that changes the App button's Mini App URL (added,
        # removed, or a new address: a managed quick tunnel gets a new
        # hostname on every start) is ESSENTIAL too. The button on the
        # bar is how the operator opens the Mini App from the chat's top,
        # and an old address opens nothing (2026-10-15). Until this
        # daemon has edited the bar it does not know which address the
        # button holds, so its first edit that carries an App button
        # counts as a change. At most one per change: `shown_app` moves
        # when it lands. (A group's bar never has the button.)
        flood = tuple(self._pinned_flood_lines(chat))
        regime_edge = st.shown is not None and flood != st.shown_flood
        app = _keyboard_app_url(keyboard)
        app_edge = ((app != st.shown_app if st.shown_app is not None
                     else bool(app))
                    and app != st.app_tried)
        rl = (_rl_args(priority=PRIORITY_ESSENTIAL)
              if regime_edge or app_edge
              else _rl_args(kind="skip", priority=PRIORITY_ORNAMENT))
        previous_attempt, st.attempt_at = st.attempt_at, now
        try:
            edited = await edit_text_at(self._app.bot,
                text, chat, msg_id,
                parse_mode="HTML",
                reply_markup=keyboard,
                rate_limit_args=rl,
            )
        except Forbidden as e:
            # Kicked from the group, or blocked in the DM: every later call
            # would be refused the same way. No bar here until restart.
            self._pinned_forbidden(chat, st, e)
            return _EDIT_STOP
        except ChatMigrated as e:
            self._pinned_migrated(chat, st, e)
            return _EDIT_STOP
        except BadRequest as e:
            low = str(e).lower()
            if "not modified" in low:
                st.show(sig, flood, app)
                return _EDIT_DONE
            if "chat not found" in low:
                self._pinned_disable(chat, st, f"the chat is gone ({e})")
                return _EDIT_STOP
            if _is_gone_message_error(e):
                # The user deleted the pinned message. Forget it and pin a
                # new one: at most once per PINNED_RECREATE_MIN_INTERVAL.
                log.info("Pinned status bar in chat %s is gone (%s) — "
                         "will pin a new one", chat, e)
                self.registry.pinned_msg_ids.pop(chat, None)
                self.registry.mark_dirty()
                st.attempt_at = None
                await self._refresh_pinned_once(chat, st)
                return _EDIT_STOP
            log.debug("Pinned status bar edit refused in %s: %s", chat, e)
            if app_edge:
                # Telegram refused it: retried as an ornament from now on,
                # never an ESSENTIAL call every gap.
                st.app_tried = app
            return _EDIT_REFUSED
        if edited is SKIPPED:
            # The budget was short for a skip-class call: nothing went out,
            # so it does not open a gap. The trailing refresh retries soon
            # (and the tick may get there first); never dropped.
            st.attempt_at = previous_attempt
            self._schedule_pinned_trailing(chat, _SKIP_RETRY)
            return _EDIT_STOP
        if edited is MUTED:
            # A ban armed under the call: the next refresh sees the mute
            # and waits for the lift.
            self._schedule_pinned_trailing(chat, PINNED_MIN_EDIT_GAP)
            return _EDIT_STOP
        st.show(sig, flood, app)
        return _EDIT_DONE

    async def _pinned_verify(self, chat: int, st: "PinnedChat",
                             msg_id: int) -> None:
        """Make sure the bar *msg_id* is the chat's pinned message, and
        pin it again (silently) when it is not.

        Nothing else would notice: the registry keeps the bar's id across
        restarts while a pin can be lost without a word (unpinned by
        hand, or held back by the budget before a restart, since
        `pin_pending` lives in memory). A phone then keeps showing a stale
        pinned copy whose App button holds a dead address (2026-10-15:
        getChat had no pinned message at all). Asked once per start and
        per Mini App URL change, and re-pinned only when Telegram says the
        bar is not the pinned message, so no needless pin (and no pin
        service message) goes out.

        Private chats only. In a group the members pin their own messages
        too, and getChat names only the most recent pin: re-pinning the
        bar there would push theirs down on every restart. In a DM, a
        newer pinned message is left alone too (see below). (A private
        chat is never upgraded, so there is no ChatMigrated arm here.)

        ESSENTIAL, blocking: one getChat (and at most one pin) per event,
        and the App button is the way into the Mini App. Through the gate
        like every call, so never into a mute."""
        rl = _rl_args(priority=PRIORITY_ESSENTIAL)
        now = asyncio.get_running_loop().time()
        try:
            info = await self._app.bot.get_chat(chat_id=chat,
                                                rate_limit_args=rl)
        except (FloodMuted, FloodSkipped):
            self._schedule_pinned_trailing(
                chat, max(MUTE.remaining(chat), PINNED_MIN_EDIT_GAP))
            return
        except Forbidden as e:
            self._pinned_forbidden(chat, st, e)
            return
        except BadRequest as e:
            st.verify_pin = False
            log.info("Couldn't look up the pinned message of chat %s: %s",
                     chat, e)
            return
        except Exception as e:
            # Transient: ask again in a minute. Only the check waits; the
            # bar's edits go on meanwhile.
            st.verify_after = now + _TRANSIENT_RETRY
            self._schedule_pinned_trailing(chat, _TRANSIENT_RETRY)
            log.info("Couldn't look up the pinned message of chat %s (%s) "
                     "- retrying in %.0fs", chat, e, _TRANSIENT_RETRY)
            return
        pinned = getattr(info, "pinned_message", None)
        if pinned is not None and getattr(pinned, "message_id", None) == msg_id:
            st.verify_pin = False
            return
        if pinned is not None and getattr(pinned, "message_id", 0) > msg_id:
            # getChat names the most recent pin by SENDING date: a newer
            # message pinned (the operator's note, or one of Claude's
            # answers they pinned) hides whether the older bar is pinned
            # under it, and pinning the bar again could not change what
            # getChat names, so it would repeat on every start. Leave it.
            st.verify_pin = False
            return
        log.info("The status bar in chat %s is not its pinned message - "
                 "pinning it again", chat)
        try:
            await self._app.bot.pin_chat_message(
                chat, msg_id, disable_notification=True, rate_limit_args=rl)
        except (FloodMuted, FloodSkipped):
            self._schedule_pinned_trailing(
                chat, max(MUTE.remaining(chat), PINNED_MIN_EDIT_GAP))
            return
        except Forbidden as e:
            self._pinned_forbidden(chat, st, e)
            return
        except BadRequest as e:
            if _is_gone_message_error(e):
                # The bar is gone: forget it and send a new one, which is
                # pinned as it is created.
                log.info("Pinned status bar in chat %s is gone (%s) - "
                         "will pin a new one", chat, e)
                self.registry.pinned_msg_ids.pop(chat, None)
                self.registry.mark_dirty()
                st.attempt_at = None
                await self._refresh_pinned_once(chat, st)
                return
            st.verify_pin = False
            log.info("Couldn't pin the status bar in chat %s again: %s",
                     chat, e)
            return
        except Exception as e:
            st.verify_after = now + _TRANSIENT_RETRY
            self._schedule_pinned_trailing(chat, _TRANSIENT_RETRY)
            log.info("Couldn't pin the status bar in chat %s again (%s) - "
                     "retrying in %.0fs", chat, e, _TRANSIENT_RETRY)
            return
        st.verify_pin = False
        st.pin_pending = False

    async def _pinned_create(self, chat: int, st: "PinnedChat", text: str,
                             keyboard, sig: tuple, now: float) -> None:
        """Send and pin a new bar in *chat* (R5): once per chat, and again
        only when the user deleted it — then at most once an hour."""
        if (st.created_at is not None
                and now - st.created_at < PINNED_RECREATE_MIN_INTERVAL):
            self._schedule_pinned_trailing(
                chat, st.created_at + PINNED_RECREATE_MIN_INTERVAL - now)
            return
        st.attempt_at = now
        try:
            msg = await send_text(self._app.bot,
                chat, text, parse_mode="HTML",
                reply_markup=keyboard,
                # Silent: a status message is not news. (The pin is silent
                # too; this covers the send itself, and a group's message
                # that is deleted again when the pin is refused.)
                disable_notification=True,
                # ORNAMENT, blocking (8.26 R3): a summary, but the FIRST
                # send is what creates the message every later refresh
                # edits.
                rate_limit_args=_rl_args(priority=PRIORITY_ORNAMENT),
            )
        except Forbidden as e:
            self._pinned_forbidden(chat, st, e)
            return
        except ChatMigrated as e:
            # Permanent for this id, NOT the transient arm below: retried
            # every 60 s it would fail the same way for the daemon's life.
            self._pinned_migrated(chat, st, e)
            return
        except BadRequest as e:
            if "chat not found" in str(e).lower():
                self._pinned_disable(chat, st, f"the chat is gone ({e})")
                return
            # Telegram refused THIS message (not the network): sending the
            # same thing again in a minute would be refused the same way.
            # Back off for the recreate interval.
            st.created_at = now
            log.info("Couldn't send the status bar to chat %s: %s", chat, e)
            return
        except Exception as e:
            # Transient — a network error, a timeout, a 5xx: the next try
            # may well work. A short back-off on the trailing refresh, not
            # the hour (which would leave the chat with no bar for an hour
            # after one blip).
            st.hold_until = now + _TRANSIENT_RETRY
            self._schedule_pinned_trailing(chat, _TRANSIENT_RETRY)
            log.info("Couldn't send the status bar to chat %s (%s) — "
                     "retrying in %.0fs", chat, e, _TRANSIENT_RETRY)
            return
        if msg is MUTED or msg is SKIPPED:
            self._schedule_pinned_trailing(chat, PINNED_MIN_EDIT_GAP)
            return
        # Stamped when the send came BACK: a blocking ornament may have
        # waited in the limiter, and both clocks run from what went out.
        st.created_at = st.attempt_at = asyncio.get_running_loop().time()
        st.show(sig, tuple(self._pinned_flood_lines(chat)),
                _keyboard_app_url(keyboard))
        self.registry.pinned_msg_ids[chat] = msg.message_id
        self.registry.mark_dirty()
        await self._pinned_pin(chat, st, msg.message_id)

    async def _pinned_pin(self, chat: int, st: "PinnedChat",
                          msg_id: int) -> None:
        """Pin *msg_id* silently. In a GROUP a refused pin (the bot is not
        an admin) deletes the message and turns the bar off for this chat
        for the daemon's lifetime: an unpinned status message would sit in
        the group's scroll-back and be edited there forever. In a DM the
        message stays and is edited in place."""
        st.pin_pending = False
        try:
            await self._app.bot.pin_chat_message(
                chat, msg_id,
                disable_notification=True,
                rate_limit_args=_rl_args(priority=PRIORITY_ORNAMENT),
            )
        except (FloodMuted, FloodSkipped):
            # Not a refusal: the budget or a ban. Pin it on the next
            # refresh that gets through.
            st.pin_pending = True
        except ChatMigrated as e:
            self._pinned_migrated(chat, st, e)
        except Exception as e:
            if not is_group_chat(chat):
                # Tried just now: nothing more to ask Telegram about.
                st.verify_pin = False
                log.info("Couldn't pin the status bar in chat %s: %s — "
                         "will edit it in place.", chat, e)
                return
            self._pinned_disable(
                chat, st, f"the bot needs admin rights to pin ({e}); "
                "the unpinned message is deleted")
            try:
                await self._app.bot.delete_message(
                    chat_id=chat, message_id=msg_id,
                    rate_limit_args=_rl_args(priority=PRIORITY_ORNAMENT),
                )
            except Exception:
                log.warning("Couldn't delete the unpinned status bar in "
                            "group %s", chat, exc_info=True)
        else:
            # Pinned just now: nothing to ask Telegram about.
            st.verify_pin = False

    def _pinned_migrated(self, chat: int, st: "PinnedChat",
                         exc: ChatMigrated) -> None:
        """Telegram upgraded the group to a supergroup (roadmap 8.87): no
        bar under the old id again, and the daemon follows the group to
        the new one, whose bar starts fresh."""
        self._pinned_disable(
            chat, st, f"Telegram upgraded the group to {exc.new_chat_id}")
        chat_migration.note_chat_migrated(chat, exc.new_chat_id)

    def _pinned_forbidden(self, chat: int, st: "PinnedChat",
                          exc: Exception) -> None:
        """Kicked from the group, or blocked in the DM: every later call
        would be refused the same way. No bar here until restart."""
        self._pinned_disable(chat, st, f"the bot can't post there ({exc})")

    def _pinned_disable(self, chat: int, st: "PinnedChat", why: str) -> None:
        """No bar in *chat* for the rest of this daemon's life: every call
        to it would be refused the same way. Forgets its message id."""
        log.info("No pinned status bar in chat %s until the daemon "
                 "restarts: %s", chat, why)
        st.disabled = True
        if st.trailing is not None and not st.trailing.done():
            st.trailing.cancel()
        if self.registry.pinned_msg_ids.pop(chat, None) is not None:
            self.registry.mark_dirty()

    def _schedule_pinned_trailing(self, chat: int, delay: float) -> None:
        """One trailing refresh per chat, *delay* seconds from now. One
        already pending stays: when it fires it re-renders and, if it is
        still too early, schedules the next."""
        st = self._pinned.setdefault(chat, PinnedChat())
        if st.trailing is not None and not st.trailing.done():
            return
        st.trailing = asyncio.get_running_loop().create_task(
            self._pinned_trailing(chat, max(delay, 0.0) + _TRAILING_MARGIN))

    async def _pinned_trailing(self, chat: int, delay: float) -> None:
        await asyncio.sleep(delay)
        st = self._pinned.get(chat)
        if st is not None:
            st.trailing = None
        await self._refresh_pinned_chat(chat)

    async def _pinned_answer(self, query, sess: TrackedSession) -> None:
        """The bar's "Answer <label>" button: re-send *sess*'s pending
        prompt, with its answer keyboard, as a fresh message at the bottom
        of the chat the tap came from. "already answered" when it is not
        waiting any more. The work is :meth:`_resend_pending_prompt`; this
        maps its outcome to the tap's toast."""
        from types import SimpleNamespace
        message = getattr(query, "message", None)
        chat = _message_chat_id(message)
        # A pop-up: the tapper's language.
        person = i18n.for_person(SimpleNamespace(
            callback_query=query, effective_user=getattr(query, "from_user", None),
            effective_chat=None, message=None))
        if message is None or chat is None:
            await self._safe_answer(query, person.text(OPEN_CHAT))
            return
        outcome = await self._resend_pending_prompt(chat, sess)
        if outcome == RESEND_NOT_WAITING:
            await self._safe_answer(query, person.text(ALREADY_ANSWERED))
        elif outcome == RESEND_NOT_RESENDABLE:
            await self._safe_answer(query, person.text(CANT_RESEND))
        elif outcome == RESEND_BUSY:
            await self._safe_answer(query, person.text(BUSY_RETRY))

    async def _resend_pending_prompt(self, chat: int,
                                     sess: TrackedSession) -> str:
        """Re-send *sess*'s pending prompt, with its answer keyboard, as a
        fresh message in *chat*. Shared by the pinned bar's Answer button
        and the Mini App's "Answer in chat".

        Returns one of the ``RESEND_*`` codes: ``sent``, ``not_waiting``
        (the session is not on a prompt), ``not_resendable`` (nothing
        stored to re-render), ``busy`` (the outbound gate skipped the
        send) or ``dropped`` (muted, failed, or no message id came back).

        The copy is registered as a prompt surface bound to THIS prompt
        (:meth:`register_prompt_surface`), so a tap on it after the prompt
        was answered — even with the session already waiting on the next
        one — is refused instead of answering a prompt it never showed.

        Claude Code's held message from another session is re-sent as its
        own card (:func:`aipager.bot.peer_hold_card.resend`)."""
        from aipager import term_dialog  # daemon side: a held message's card
        if sess.status != Status.INTERACTIVE and term_dialog.peer_waiting(sess):
            from aipager.bot import peer_hold_card  # local: import cycle
            return await peer_hold_card.resend(self, chat, sess)
        if sess.status != Status.INTERACTIVE or _dialog_gone(
                sess.pending_permission or sess.pending_prompt_msg):
            # Its dialog is gone (8.151): only the turn's end is left.
            return RESEND_NOT_WAITING
        markup = self._pending_prompt_markup(sess)
        if markup is None:
            return RESEND_NOT_RESENDABLE
        token = current_prompt_token(sess, create=True)
        text, keyboard = markup
        msg = await send_text(self._app.bot,
            chat, text, parse_mode="HTML", reply_markup=keyboard,
        )
        if msg is SKIPPED:
            return RESEND_BUSY
        if msg is MUTED or msg is None:
            return RESEND_DROPPED
        msg_id = getattr(msg, "message_id", None)
        if not isinstance(msg_id, int):
            return RESEND_DROPPED
        self.registry.track_message(msg_id, sess.name, chat)
        self.register_prompt_surface(chat, msg_id, sess, token)
        return RESEND_SENT

    def register_prompt_surface(self, chat, msg_id: int,
                                sess: TrackedSession, token: int) -> None:
        """Remember that message *msg_id* in *chat* carries answer buttons
        for *sess*'s prompt *token*: a separate-message prompt, or a copy
        the bar re-sent. `_handle_callback` refuses an answer tapped on it
        once that prompt is no longer the one pending.

        Unbounded on purpose — an entry is added per prompt that could not
        go inline and per "Answer" tap, both human-paced, about 100 bytes
        each, and a restart clears it. Evicting an entry would take the
        guard off a message that still has live-looking buttons."""
        self._resent_prompts[(chat or 0, msg_id)] = (sess.name, token)

    def _status_block(self, sess: TrackedSession, target, tr=None) -> str:
        """One session in /status (4.2): its state in words, the step it is
        on or what it asks, and one line of details. In *tr*'s language
        (the session's chat's when None); the step is drawn from the stored
        row (``card_rows``), names and tool summaries as they are."""
        from aipager.bot import card_rows
        from aipager.bot.agents_line import COUNT_AGENTS, COUNT_SHELLS
        tr = tr or i18n.for_sess(sess)
        esc = html_mod.escape
        state_id = _pinned_word(sess)
        glyph = _STATUS_GLYPHS.get(state_id, "🔄")
        head = tr.html(STATUS_HEAD, mark=Safe("✍️ " if sess is target else ""),
                       session=sess.label, glyph=Safe(glyph),
                       state=Safe(_shown_state_text(tr, sess)))
        if sess.status == Status.BUSY:
            if sess.busy_started_at:
                head += f" {tr.clock(time.monotonic() - sess.busy_started_at)}"
            if sess.tool_history:
                step = " ".join(card_rows.render_text(tr, sess.tool_history[-1][0]).split())
                if len(step) > _STATUS_STEP_MAX:
                    step = _close_isolates(step[:_STATUS_STEP_MAX - 1].rstrip() + "…")
                if step:
                    head += f" · {esc(step)}"
        elif sess.status == Status.INTERACTIVE:
            summary = self._pinned_summary(sess, tr)
            if summary:
                head += f" · {esc(summary)}"
        # One line built from pieces: right to left at both ends, whatever
        # its last piece (a clock, a tool summary).
        head = tr.line(head, kind="html")
        sl = self._read_status_file(sess.name)
        details = []
        model = (sl.get("model") if sl else None) or sess.model_name
        if model:
            details.append(esc(model))
        ctx_pct = sl["ctx_pct"] if sl else (sess.last_token_pct or 0)
        if ctx_pct:
            details.append(tr.html(STATUS_CTX, percent=tr.num(f"{ctx_pct}%")))
        cost = sl["cost"] if sl else 0
        if cost and cost >= 0.01:
            details.append(tr.num(f"${cost:,.2f}"))
        queued, notes = queue_depth_parts(sess)
        if queued + notes:
            # Split, so a pile of stale notes never reads as real messages
            # waiting (the incident the old Queue row's breakdown fixed).
            details.append(tr.html(STATUS_QUEUE, total=queued + notes,
                                   queued=Safe(tr.n(STATUS_QUEUED, queued)),
                                   notes=Safe(tr.n(STATUS_NOTES, notes))))
        # Every subagent running now (as the old Agents row counted), and
        # the shells Claude runs in the background. The agents not while
        # the session waits for them: the head names that count already
        # (roadmap 8.121).
        agents = 0 if state_id == "tasks" else len(sess.active_subagents)
        for count, plural in ((agents, COUNT_AGENTS),
                              (len(sess.bg_shells), COUNT_SHELLS)):
            if count:
                details.append(tr.n(plural, count))
        return head + ("\n   " + tr.line(" · ".join(details), kind="html") if details else "")

    def _status_sessions(self, chat_id) -> tuple[list[TrackedSession], list[TrackedSession]]:
        """(live, ended) sessions of *chat_id*: live by label, ended (GONE,
        not cleared from /status) newest first."""
        live, ended = [], []
        for sess in self.registry.all_sessions(chat_id).values():
            if not sess.label:
                continue
            if sess.status != Status.GONE:
                live.append(sess)
            elif not sess.hidden_from_status:
                ended.append(sess)
        live.sort(key=lambda s: (s.label.lower(), s.name))
        ended.sort(key=lambda s: -(s.gone_at or 0.0))
        return live, ended

    def _render_status_list(
        self, chat_id, update=None, *, with_buttons: bool = True, tr=None,
    ) -> tuple[str, InlineKeyboardMarkup | None]:
        """/status (4.2): a list you can act on. Each live session's
        state in words, ✍️ on the one a plain message here goes to, and a
        row of buttons: talk to it, Stop while it works, Answer while it
        waits, ⋮ for the rest. Ended sessions wait behind one button.
        ``with_buttons=False``: the list alone (/start's home screen)."""
        from aipager.bot.keyboards import STOP
        tr = tr or i18n.for_chat(chat_id)
        live, ended = self._status_sessions(chat_id)
        # No ✍️ in a group: each member has their own target (8.90), and
        # the list is everyone's (a tap re-renders it for the whole chat).
        target = (None if group_intake.is_group_chat(chat_id)
                  else self.registry.target_for(chat_id))
        cb_chat = chat_id or 0
        if live:
            text = tr.n(STATUS_SESSIONS, len(live)) + "\n\n" + "\n\n".join(
                self._status_block(s, target, tr) for s in live)
        elif ended:
            text = tr.html(STATUS_NO_LIVE)
        else:
            text = tr.html(STATUS_NONE)
        if not with_buttons:
            return text, None
        rows: list[list[InlineKeyboardButton]] = []
        for sess in live:
            row = [InlineKeyboardButton(
                f"✍️ {sess.label}",
                callback_data=session_parity.session_cb(self, cb_chat, sess, "talk"))]
            if sess.status != Status.INTERACTIVE and sess.can_be_stopped():
                # Working, or idle with its job's background agent or shell
                # still going. Carries the turn it was shown for: the list
                # is edited in place, so its message id says nothing about
                # that.
                row.append(InlineKeyboardButton(
                    tr.text(STOP), callback_data=session_parity.session_cb(
                        self, cb_chat, sess, f"ststop{sess.turn_key}")))
            elif sess.status == Status.INTERACTIVE:
                row.append(InlineKeyboardButton(
                    tr.text(STATUS_ANSWER), callback_data=session_parity.session_cb(
                        self, cb_chat, sess, "pin_answer")))
            row.append(InlineKeyboardButton(
                "⋮", callback_data=session_parity.session_cb(self, cb_chat, sess, "menu")))
            rows.append(row)
        footer = [InlineKeyboardButton(
            tr.text(STATUS_NEW if live else STATUS_NEW_SESSION), callback_data="_:nw:open")]
        if ended:
            footer.append(InlineKeyboardButton(
                tr.n(STATUS_ENDED_BTN, len(ended), kind="text"), callback_data="_:st:ended"))
        rows.append(footer)
        if update is not None:
            rows += self._app_button_row(update)
        return text, InlineKeyboardMarkup(rows)

    def _render_ended_view(self, chat_id, tr=None) -> tuple[str, InlineKeyboardMarkup]:
        """/status → ⚫ Ended: resume one, delete one, or clear them all
        from /status (they stay in /resume)."""
        from aipager.bot import language_menu
        tr = tr or i18n.for_chat(chat_id)
        _live, ended = self._status_sessions(chat_id)
        cb_chat = chat_id or 0
        rows: list[list[InlineKeyboardButton]] = []
        for sess in ended[:_ENDED_SHOWN_MAX]:
            if sess.claude_session_id:
                rows.append([
                    InlineKeyboardButton(f"▶️ {sess.label}", callback_data=session_parity.session_cb(
                        self, cb_chat, sess, "resume")),
                    InlineKeyboardButton("🗑", callback_data=session_parity.session_cb(
                        self, cb_chat, sess, "delete"))])
            else:
                rows.append([InlineKeyboardButton(
                    f"🗑 {sess.label}", callback_data=session_parity.session_cb(
                        self, cb_chat, sess, "delete"))])
        rows.append([InlineKeyboardButton(tr.text(STATUS_CLEAR_ALL), callback_data="_:clear_gone"),
                     InlineKeyboardButton(tr.text(language_menu.BACK),
                                          callback_data="_:st:list")])
        if ended:
            text = tr.n(STATUS_ENDED, len(ended))
            if len(ended) > _ENDED_SHOWN_MAX:
                text += "\n\n" + tr.html(STATUS_ENDED_SHOWN, max=_ENDED_SHOWN_MAX)
        else:
            text = tr.html(STATUS_NO_ENDED)
        return text, InlineKeyboardMarkup(rows)

    def _render_switch_reply(
        self, chat_id: int, sess: TrackedSession, update=None, tr=None,
    ) -> tuple[str, InlineKeyboardMarkup]:
        """The reply to a bare ``/<label>`` (4.5, 2026-09-30): the switch
        confirmed, the session's state and mode in words, and what happens
        next. It replaced a stats table with no call to action; the full
        stats are in /status. A session waiting on its person offers the
        pinned bar's Answer; ⋮ is the session's own menu."""
        tr = tr or i18n.for_chat(chat_id)
        state_id = _pinned_word(sess)
        glyph = _STATUS_GLYPHS.get(state_id, "🔄")
        lines = [tr.html(STATUS_SWITCH, session=sess.label, glyph=Safe(glyph),
                         state=Safe(_shown_state_text(tr, sess)),
                         mode=Safe(shown_label(tr, sess)))]
        rows: list[list[InlineKeyboardButton]] = []
        if sess.status == Status.INTERACTIVE:
            lines.append(tr.html(STATUS_WAITING, session=sess.label))
            rows.append([InlineKeyboardButton(
                tr.text(PIN_ANSWER, session=sess.label),
                callback_data=session_parity.session_cb(self, chat_id, sess, "pin_answer"))])
        else:
            lines.append(group_intake.talk_hint(
                self, chat_id, html_mod.escape(sess.label),
                dm=tr.html(STATUS_TALK_DM, session=sess.label), tr=tr, raw_label=sess.label))
        rows.append([InlineKeyboardButton(
            tr.text(STATUS_MORE),
            callback_data=session_parity.session_cb(self, chat_id, sess, "menu"))])
        if update is not None:
            rows += self._app_button_row(update)
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _build_session_dashboard(self, sess: TrackedSession, tr=None) -> str:
        """Build a rich HTML dashboard for a session (shown on resume), in
        *tr*'s language (the session chat's when None). English keeps its
        aligned table in one code block; another language draws labelled
        rows outside it, names and code inside (ruling 5)."""
        tr = tr or i18n.for_sess(sess)
        if tr.code != "en":
            return self._session_dashboard_rows(sess, tr)
        # Status icon
        status_icons = {
            Status.IDLE: "\U0001f7e2",       # green circle
            Status.BUSY: "\u2699\ufe0f",     # gear
            Status.INTERACTIVE: "\u2753",     # question mark
            Status.GONE: "\U0001f534",        # red circle
            Status.UNKNOWN: "\U0001f534",     # red circle
        }
        icon = status_icons.get(sess.status, "\U0001f534")
        status_str = sess.status.name.lower()

        # Elapsed time for BUSY sessions
        elapsed = ""
        if sess.status == Status.BUSY and sess.busy_started_at:
            secs = int(time.monotonic() - sess.busy_started_at)
            if secs >= 2:
                elapsed = f" {clock(secs)}"

        header = f"{icon} <b>[{html_mod.escape(sess.label)}]</b> \u00b7 {status_str}{elapsed}"

        # Read fresh data from statusLine file
        sl = self._read_status_file(sess.name)

        # Build table rows — omit rows with no meaningful data
        rows: list[str] = []

        model = (sl.get("model") if sl else None) or sess.model_name
        if model:
            rows.append(f"  Model   {html_mod.escape(model)}")

        ctx_pct = sl["ctx_pct"] if sl else (sess.last_token_pct or 0)
        if ctx_pct:
            filled = round(ctx_pct / 10)
            bar = "\u2588" * filled + "\u2591" * (10 - filled)
            rows.append(f"  Ctx     {ctx_pct}% {bar}")

        cost = sl["cost"] if sl else 0
        if cost and cost >= 0.01:
            rows.append(f"  Cost    ${cost:.2f}")

        # Output tokens — prefer fresh total from statusLine, fall back to cached delta
        output_tokens = (sl.get("total_output") if sl else 0) or sess.last_output_tokens
        if output_tokens:
            rows.append(f"  Output  {self._fmt_tokens(output_tokens)} tokens")

        # Lines changed — only show if non-zero
        if sess.last_lines_added or sess.last_lines_removed:
            parts = []
            if sess.last_lines_added:
                parts.append(f"+{sess.last_lines_added}")
            if sess.last_lines_removed:
                parts.append(f"-{sess.last_lines_removed}")
            rows.append(f"  Lines   {' '.join(parts)}")

        # Live subagents — only if any are running right now. This is the
        # current population (capped), not the busy message's per-turn
        # cumulative count; a dashboard answers "what is happening now".
        if sess.active_subagents:
            # `type` arrives from the hook payload unvalidated: coerce to
            # str so an odd payload (None, int) cannot break the sort or
            # the dict key — one bad session must not fail the whole
            # render — and escape it like every other hook-derived string
            # in this function (label, model, tool summaries), because the
            # dashboard is sent with parse_mode="HTML".
            types: dict[str, int] = {}
            for info in sess.active_subagents.values():
                t = str(info.get("type") or "unknown")
                types[t] = types.get(t, 0) + 1
            if len(types) <= 3:
                breakdown = ", ".join(
                    f"{html_mod.escape(t)} ×{n}" if n > 1
                    else html_mod.escape(t)
                    for t, n in sorted(types.items()))
                rows.append(
                    f"  Agents  {len(sess.active_subagents)} ({breakdown})")
            else:
                rows.append(f"  Agents  {len(sess.active_subagents)}")

        # Queue depth — only if non-empty. Combined: held messages plus
        # ones already sent to Claude and awaiting pick-up. Same seam the
        # Mini App and /clearqueue use, so the surfaces cannot disagree.
        queued, notes = queue_depth_parts(sess)
        depth = queued + notes
        if depth:
            # Broken out so a pile of stale/orphaned notes never reads
            # as "N real pending messages" — see handlers.py's /status
            # overview for the same breakdown.
            rows.append(
                f"  Queue   {depth} pending ({queued} queued, {notes} notes)")

        # Last activity — from last_hook_at (monotonic)
        if sess.last_hook_at > 0:
            ago_s = int(time.monotonic() - sess.last_hook_at)
            if ago_s < 5:
                ago_str = "just now"
            elif ago_s < 60:
                ago_str = f"{ago_s}s ago"
            elif ago_s < 3600:
                ago_str = f"{ago_s // 60}m ago"
            else:
                ago_str = f"{ago_s // 3600}h{(ago_s % 3600) // 60}m ago"
            rows.append(f"  Active  {ago_str}")
        elif sess.status != Status.UNKNOWN:
            rows.append("  Active  unknown")

        # Assemble header + table
        parts_out = [header]
        if rows:
            parts_out.append("<code>" + "\n".join(rows) + "</code>")

        # Recent tool history — last 5 items
        tool_hist = sess.tool_history[-5:] if sess.tool_history else []
        if tool_hist:
            tool_lines = []
            for summary, done in tool_hist:
                if done == "failed":
                    t_icon = "\u274c"
                elif done:
                    t_icon = "\u2705"
                else:
                    t_icon = "\u23f3"
                tool_lines.append(f"  {t_icon} {html_mod.escape(summary[:60])}")
            parts_out.append("Recent:\n<code>" + "\n".join(tool_lines) + "</code>")

        return "\n\n".join(parts_out)

    def _session_dashboard_rows(self, sess: TrackedSession, tr) -> str:
        """:meth:`_build_session_dashboard` in a language other than
        English: the same facts, one translated row each, with nothing
        invisible inside a code element."""
        icon = _DASH_ICONS.get(sess.status, "\U0001f534")
        state = Safe(tr.html(DASH_STATES.get(sess.status.name.lower(),
                                             DASH_STATES["unknown"])))
        names = {"icon": Safe(icon), "session": sess.label, "state": state}
        secs = 0
        if sess.status == Status.BUSY and sess.busy_started_at:
            secs = int(time.monotonic() - sess.busy_started_at)
        header = (tr.html(DASH_HEADER_CLOCK, **names, clock=Safe(tr.clock(secs)))
                  if secs >= 2 else tr.html(DASH_HEADER, **names))
        sl = self._read_status_file(sess.name)
        rows: list[str] = []
        model = (sl.get("model") if sl else None) or sess.model_name
        if model:
            rows.append(tr.html(DASH_MODEL, model=Span(
                f"<code>{html_mod.escape(model)}</code>")))
        ctx_pct = sl["ctx_pct"] if sl else (sess.last_token_pct or 0)
        if ctx_pct:
            filled = round(ctx_pct / 10)
            bar = "\u2588" * filled + "\u2591" * (10 - filled)
            rows.append(tr.html(DASH_CTX, percent=Safe(tr.num(f"{ctx_pct}%")), bar=Span(bar)))
        cost = sl["cost"] if sl else 0
        if cost and cost >= 0.01:
            rows.append(tr.html(DASH_COST, cost=Safe(tr.num(f"${cost:.2f}"))))
        output_tokens = (sl.get("total_output") if sl else 0) or sess.last_output_tokens
        if output_tokens:
            rows.append(tr.html(DASH_OUTPUT, tokens=Safe(tr.num(
                self._fmt_tokens(output_tokens)))))
        if sess.last_lines_added or sess.last_lines_removed:
            parts = []
            if sess.last_lines_added:
                parts.append(tr.num(f"+{sess.last_lines_added}"))
            if sess.last_lines_removed:
                parts.append(tr.num(f"-{sess.last_lines_removed}"))
            # One isolated run, so the signs stay with their numbers in RTL.
            rows.append(tr.html(DASH_LINES, changes=Span(" ".join(parts))))
        if sess.active_subagents:
            types: dict[str, int] = {}
            for info in sess.active_subagents.values():
                t = str(info.get("type") or "unknown")
                types[t] = types.get(t, 0) + 1
            count = len(sess.active_subagents)
            if len(types) <= 3:
                breakdown = ", ".join(
                    f"{html_mod.escape(t)} ×{n}" if n > 1 else html_mod.escape(t)
                    for t, n in sorted(types.items()))
                rows.append(tr.n(DASH_AGENTS, count, types=Span(
                    f"<code>{breakdown}</code>")))
            else:
                rows.append(tr.n(DASH_AGENTS_COUNT, count))
        queued, notes = queue_depth_parts(sess)
        depth = queued + notes
        if depth:
            rows.append(tr.html(DASH_QUEUE, pending=depth, queued=queued, notes=notes))
        if sess.last_hook_at > 0:
            ago_s = int(time.monotonic() - sess.last_hook_at)
            if ago_s < 5:
                rows.append(tr.html(DASH_ACTIVE_NOW))
            else:
                ago = (_ago_text(tr, ago_s) if ago_s < 3600 else tr.text(
                    AGO_HOURS_MINUTES, h=ago_s // 3600, m=(ago_s % 3600) // 60))
                rows.append(tr.html(DASH_ACTIVE, ago=Safe(html_mod.escape(ago))))
        elif sess.status != Status.UNKNOWN:
            rows.append(tr.html(DASH_ACTIVE_UNKNOWN))
        parts_out = [header]
        if rows:
            parts_out.append("\n".join(rows))
        tool_hist = sess.tool_history[-5:] if sess.tool_history else []
        if tool_hist:
            tool_lines = []
            for summary, done in tool_hist:
                t_icon = ("\u274c" if done == "failed" else "\u2705" if done
                          else "\u23f3")
                tool_lines.append(f"  {t_icon} {html_mod.escape(summary[:60])}")
            parts_out.append(tr.html(DASH_RECENT) + "\n<code>"
                             + "\n".join(tool_lines) + "</code>")
        return "\n\n".join(parts_out)

    # ---- /resume — bring back a previously-gone session by name ----------

    _RESUME_PAGE_SIZE = 10

    def _gone_sessions_sorted(
        self, scope_chat_id: int | None = None,
    ) -> list[TrackedSession]:
        """GONE sessions, newest-first by gone_at, for /resume listings.

        ``scope_chat_id`` restricts the list to the calling chat's scope
        so a DM/group only ever sees its own previous sessions.
        """
        gone = [
            s for s in self.registry.all_sessions(scope_chat_id).values()
            if s.status == Status.GONE
        ]
        gone.sort(key=lambda s: s.gone_at or 0.0, reverse=True)
        return gone

    @staticmethod
    def _fmt_gone_ago(gone_at: float | None, tr=None) -> str:
        """Short relative timestamp for picker rows ('2h ago', 'earlier'),
        in *tr*'s language (English when None)."""
        tr = tr or i18n.get("en")
        if not gone_at:
            return tr.text(AGO_EARLIER)
        return _ago_text(tr, max(0, int(time.time() - gone_at)))

    def _render_resume_picker(
        self, page: int = 0, scope_chat_id: int | None = None, *, tr=None,
    ) -> tuple[str, InlineKeyboardMarkup | None]:
        """Render the paginated /resume picker. Returns (text, keyboard or None).

        ``scope_chat_id`` scopes the listing to the calling chat. In *tr*'s
        language; when None, that chat's, or with no scope the one chat
        `_pinned_chats` names when it names exactly one, else the default
        language. Never reads CHAT_ID itself (the chat-routing guard).
        """
        if tr is None:
            chat = scope_chat_id
            if chat is None:
                pinned = self._pinned_chats()
                chat = pinned[0] if len(pinned) == 1 else None
            tr = i18n.for_chat(chat)
        all_gone = self._gone_sessions_sorted(scope_chat_id)
        # A session with no `claude_session_id` has nothing to resume FROM —
        # `_do_resume_core` refuses it with `no_transcript` — so listing it
        # promises something that cannot happen. Hidden rather than shown
        # greyed out, because Telegram has no disabled button; the count
        # below keeps the omission honest.
        gone = [s for s in all_gone if s.claude_session_id]
        hidden = len(all_gone) - len(gone)
        if not gone:
            text = tr.html(RESUME_NONE)
            if hidden:
                text += "\n\n" + tr.n(RESUME_NO_TRANSCRIPT, hidden)
            return text, None

        page_size = self._RESUME_PAGE_SIZE
        total_pages = (len(gone) + page_size - 1) // page_size
        page = max(0, min(page, total_pages - 1))
        start = page * page_size
        chunk = gone[start:start + page_size]

        rows: list[list[InlineKeyboardButton]] = []
        for s in chunk:
            label = tr.text(RESUME_BUTTON, session=s.label,
                            ago=Safe(self._fmt_gone_ago(s.gone_at, tr)))
            rows.append([InlineKeyboardButton(
                label, callback_data=session_parity.session_cb(
                    self, scope_chat_id or 0, s, "resume"),
            )])

        # Pagination row only when there's more than one page
        if total_pages > 1:
            nav: list[InlineKeyboardButton] = []
            if page > 0:
                nav.append(InlineKeyboardButton(
                    tr.text(RESUME_PREV), callback_data=f"_:resume_page:{page - 1}",
                ))
            nav.append(InlineKeyboardButton(
                tr.text(RESUME_PAGE, pages=Safe(tr.num(f"{page + 1}/{total_pages}"))),
                callback_data="_:resume_noop",
            ))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(
                    tr.text(RESUME_NEXT), callback_data=f"_:resume_page:{page + 1}",
                ))
            rows.append(nav)

        # Build the message body with per-row previews so the user
        # can pick by content (not just name/timestamp). Cached
        # preview wins when present; fall back to re-reading the
        # transcript on disk for sessions whose SessionEnd hook
        # was dropped. Per-row snippet capped at ~140 chars so the
        # 10-entry page stays well under Telegram's 4096-char limit.
        lines = [tr.n(RESUME_TITLE, len(gone))]
        for s in chunk:
            when = self._fmt_gone_ago(s.gone_at, tr)
            snippet = (s.last_assistant_preview or _read_preview(
                s.transcript_path, max_chars=140,
            )).strip()
            row = tr.html(RESUME_ROW, session=s.label, when=Safe(html_mod.escape(when)))
            if snippet:
                # Claude's own words, as they are.
                lines.append(f"{row}\n<blockquote>{html_mod.escape(snippet)}</blockquote>")
            else:
                lines.append(f"{row}\n{tr.html(RESUME_NO_PREVIEW)}")
        lines.append(tr.html(RESUME_TAP))
        if hidden:
            # The empty-list branch above says this too. It has to be said
            # HERE as well — the common case is a mix of resumable and
            # not, and dropping a session from the list without a word is
            # its own small mystery.
            lines.append(tr.n(RESUME_MORE_NO_TRANSCRIPT, hidden))
        text = "\n\n".join(lines)
        return text, InlineKeyboardMarkup(rows)
