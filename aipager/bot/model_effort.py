"""Model and effort in chat: the ``/model`` and ``/effort`` commands, the
session's model and effort cards (⋮ -> 🧠 Model and effort), and the
"also switch the running sessions" step after the chat's new-session
default changes (/settings -> 🆕 New sessions).

Every per-session switch goes through the cores in :mod:`session_ops`
(``_switch_model_core`` / ``_switch_effort_core``, their refusals, the
PreModelSwitch marker, the effort dialog guard, the member restore of
Claude Code's defaults). Nothing here types into a session itself.

Claude Code's words (level names, model names and ids, commands,
``callback_data``) are never translated.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from aipager import i18n, preferences
from aipager.bot import card_owner, session_parity, setting_args
from aipager.bot.transport import (
    MUTED,
    calling_chat_id,
    calling_user_id,
    edit_message,
    mixed_sender_outstanding_for,
    reply_text,
)
from aipager.i18n import Command, Msg, Plural, Safe
from aipager.state import Status

if TYPE_CHECKING:
    from aipager.bot import TelegramBot
    from aipager.state import TrackedSession

log = logging.getLogger(__name__)

# ---- words --------------------------------------------------------------

EFFORT_CARD = Msg(
    "effort.card", "⚡ <b>{session}</b> is on effort {level} ({model}).",
    note="HTML. The effort card: the session, its effort level (Claude Code's word, or "
         "Claude Code's default) and its model's name",
    eg={"session": "frontend", "level": "high", "model": "Opus 5.5"})
EFFORT_CARD_NO_MODEL = Msg(
    "effort.card_no_model", "⚡ <b>{session}</b> is on effort {level}.",
    note="HTML. As effort.card, when the model's name is not known yet",
    eg={"session": "frontend", "level": "high"})
EFFORT_CARD_UNHEARD = Msg(
    "effort.card_unheard", "⚡ <b>{session}</b> has not reported its effort yet.",
    note="HTML. The effort card before the session reported its effort level",
    eg={"session": "frontend"})
EFFORT_SCALE = Msg(
    "effort.scale", "low is the fastest, max the smartest.",
    note="Under the effort card: how the five levels compare. low and max are Claude "
         "Code's level words, kept as they are")
MODEL_CARD = Msg(
    "modelcard.title", "🧠 <b>{session}</b> is on {model}.",
    note="HTML. The model card: the session and its model's name",
    eg={"session": "frontend", "model": "Opus 5.5"})
MODEL_CARD_UNHEARD = Msg(
    "modelcard.unheard", "🧠 <b>{session}</b> has not reported its model yet.",
    note="HTML. The model card before the session reported its model",
    eg={"session": "frontend"})
MODEL_CARD_EFFORT = Msg(
    "modelcard.effort", "Effort: {level}",
    note="The model card: the session's effort level", eg={"level": "high"})
BTN_EFFORT = Msg("modelcard.btn.effort", "⚡ Effort ›",
                 note="Button: open the session's effort card")
BTN_MODEL = Msg("effort.btn.model", "‹ 🧠 Model", note="Button: back to the session's model card")
BTN_REFRESH = Msg("effort.btn.refresh", "🔄 Refresh",
                  note="Button: draw the card again with the session's state now")
BTN_CLOSE = Msg("sess.btn.close", "✖️ Close", note="Menu button: close the menu")
MENU_BTN_MODEL_EFFORT = Msg("sess.btn.model_effort", "🧠 Model and effort",
                            note="Session menu button: the session's model and effort")
EFFORT_SWITCHING = Msg(
    "effort.switching", "⚡ <b>{session}</b> → effort {level}",
    note="HTML. /effort sent: the session and the level; RTL catalogs use ←",
    eg={"session": "frontend", "level": "high"})
MODEL_SWITCHED = Msg("route.model_switched", "🔄 <b>{session}</b> → {model}",
                     note="HTML. /model sent: the session and the model; RTL catalogs use ←",
                     eg={"session": "x1", "model": "opus"})
REFUSAL_FRAME = Msg("route.refusal_frame", "⚠️ [{session}] {reason}",
                    note="A refusal for one session; {reason} is why",
                    eg={"session": "x1", "reason": "Session isn't running."})
SEND_FAILED = Msg("route.send_failed", "❌ Failed to send to [{session}]",
                  note="A message could not be typed into the session", eg={"session": "x1"})
MODEL_OTHER_SENDER = Msg(
    "route.model_other_sender",
    "another member's message is still waiting to be picked up - switch the model after it.",
    note="Why /model was refused: someone else's message to the session is not taken yet")
EFFORT_OTHER_SENDER = Msg(
    "route.effort_other_sender",
    "another member's message is still waiting to be picked up - change the effort after it.",
    note="Why /effort was refused: someone else's message to the session is not taken yet")
CANT_CHANGE = Msg("toast.new_cant_change", "You can't change this session.",
                  note="Pop-up: the person may not change this session")
WHICH = Msg("modecard.which", "Which session?", note="/mode: above the list of sessions")
EFFORT_WHICH_TO = Msg(
    "effort.which_to", "Which session to switch to effort {level}?",
    note="/effort high: above the list of sessions; {level} is Claude Code's level word "
         "or Claude Code's default", eg={"level": "high"})
MODEL_WHICH_TO = Msg(
    "modelcard.which_to", "Which session to switch to {model}?",
    note="/model opus: above the list of sessions; {model} is the model as typed",
    eg={"model": "opus"})
NONE_LIVE = Msg("modecard.none_live", "No live sessions here. Start one with /new.",
                note="/mode with no session running")
NO_LIVE_HERE = Msg("route.no_live_here", "⚠️ No live session named <b>{session}</b> here.",
                   note="HTML. A typed name matches no running session in this chat",
                   eg={"session": "x1"})
EFFORT_USAGE = Msg(
    "effort.usage",
    "⚠️ /effort takes a session name and a level (low, medium, high, xhigh, max or "
    "default), for example {example}, or {example_new} for new sessions.",
    note="/effort typed with words it does not take. The level words are typed as they "
         "are; {example} and {example_new} are commands to copy",
    eg={"example": "/effort x1 high", "example_new": "/effort new high"})
MODEL_USAGE = Msg(
    "modelcard.usage",
    "⚠️ /model takes a session name and a model, for example {example}, or {example_new} "
    "for new sessions.",
    note="/model typed with words it does not take; {example} and {example_new} are "
         "commands to copy",
    eg={"example": "/model x1 opus", "example_new": "/model new opus"})
MODEL_NOT_LISTED = Msg(
    "modelcard.not_listed",
    "⚠️ {model} is not on the model list, so it can't be the default for new sessions.",
    note="/model new with a model name the list does not have", eg={"model": "claude-x-1"})
NEEDS_ADMIN = Msg("toast.settings_admin_only",
                  "Only an admin can change settings in this group.",
                  note="Alert: a member who is not an admin tapped a group setting")

# The chat's new-session default, and the step after it changes.
NS_EFFORT_LINE = Msg("set.text.ns_effort", "Effort: {effort}",
                     note="/settings > New sessions: the effort /new uses, under the model",
                     eg={"effort": "high"})
NS_EFFORT_BUTTON = Msg("set.btn.ns_effort", "⚡ Effort: {effort} ›",
                       note="Opens the effort levels; {effort} is the current choice",
                       eg={"effort": "high"})
NS_EFFORT_TITLE = Msg("set.text.ns_effort_title", "⚡ <b>Effort for new sessions</b>",
                      note="Above the effort levels of /settings > New sessions")
NS_OFFER_MODEL = Plural(
    "set.text.ns_offer_model",
    one="Saved: new sessions start on {value}. Switch the running session too?",
    other="Saved: new sessions start on {value}. Switch the {n} running sessions too?",
    note="After the model for new sessions changed: whether to switch the chat's running "
         "sessions too; {value} is the model's name", eg={"value": "Opus"})
NS_OFFER_EFFORT = Plural(
    "set.text.ns_offer_effort",
    one="Saved: new sessions start at effort {value}. Change the running session too?",
    other="Saved: new sessions start at effort {value}. Change the {n} running sessions too?",
    note="After the effort for new sessions changed: whether to change the chat's running "
         "sessions too; {value} is Claude Code's level word or Claude Code's default",
    eg={"value": "high"})
BTN_NS_ONLY = Msg("set.btn.ns_only", "🆕 New sessions only",
                  note="Button: the new default is for new sessions only")
BTN_NS_RUN = Msg("set.btn.ns_run", "🔁 Switch running sessions too",
                 note="Button: also switch the chat's running sessions to the new default")
WARN_TITLE = Msg("set.text.ns_warn_title", "⚠️ <b>This uses a lot of tokens</b>",
                 note="HTML. The heading of the warning before switching the model of the "
                      "chat's running sessions")
WARN_BODY = Msg(
    "set.text.ns_warn_body",
    "Switching the model of a running conversation makes Claude read the whole conversation "
    "again without the prompt cache, once for each session. That costs a lot of tokens and "
    "plan usage.",
    note="The warning before switching the model of the chat's running sessions")
WARN_CHEAPER = Msg(
    "set.text.ns_warn_cheaper",
    "The cheaper way: in each session send /compact first, then switch its model from "
    "⋮ → 🧠 Model and effort.",
    note="The warning's advice. /compact is a command; ⋮ → 🧠 Model and effort is the "
         "session menu's button (sess.btn.model_effort); RTL catalogs use ←")
BTN_WARN_GO = Plural(
    "set.btn.ns_warn_go", one="⚠️ Switch {n} session", other="⚠️ Switch {n} sessions",
    note="Button under the warning: switch the running sessions anyway")
BTN_CANCEL = Msg("sess.btn.cancel", "Cancel", note="Button: do not do it")
NS_ONLY_DONE = Msg("set.text.ns_only_done", "🆕 Only new sessions get it.",
                   note="After New sessions only: the running sessions keep what they have")
NS_APPLYING = Plural(
    "set.text.ns_applying", one="🔁 Switching {n} running session…",
    other="🔁 Switching {n} running sessions…",
    note="While the chat's running sessions are being switched to the new default")
NS_REPORT_MODEL = Msg("set.text.ns_report_model", "🔁 Running sessions, switched to {value}:",
                      note="HTML. Above the per-session report of a model switch",
                      eg={"value": "Opus"})
NS_REPORT_EFFORT = Msg("set.text.ns_report_effort", "🔁 Running sessions, effort {value}:",
                       note="HTML. Above the per-session report of an effort change",
                       eg={"value": "high"})
NS_REPORT_EFFORT_NEXT = Msg(
    "set.text.ns_report_effort_next",
    "Each session uses the new effort from its next message.",
    note="Under the report of an effort change of the running sessions")
NS_LINE_SWITCHED = Msg("set.text.ns_line_switched", "✅ {session}: now {now}",
                       note="Report line: the session switched; {now} is the model or level",
                       eg={"session": "x1", "now": "Opus 5.5"})
NS_LINE_ALREADY = Msg("set.text.ns_line_already", "✅ {session}: already on it",
                      note="Report line: the session was on it already", eg={"session": "x1"})
NS_LINE_KEPT = Msg("set.text.ns_line_kept", "❔ {session}: Claude Code kept effort {now}",
                   note="Report line: the model may not offer the level",
                   eg={"session": "x1", "now": "medium"})
NS_LINE_UNCONFIRMED = Msg("set.text.ns_line_unconfirmed",
                          "❔ {session}: not confirmed - check the session",
                          note="Report line: the switch was not confirmed", eg={"session": "x1"})
NS_LINE_SKIPPED = Msg("set.text.ns_line_skipped", "⏭ {session}: {reason}",
                      note="Report line: the session was skipped; {reason} is a whole "
                           "sentence that says why",
                      eg={"session": "x1", "reason": "Session isn't running."})
NS_REASON_SEND_FAILED = Msg("set.text.ns_reason_send_failed",
                            "It could not be typed into the session.",
                            note="Report reason: typing into the session failed")
NS_REASON_CANCELLED = Msg(
    "set.text.ns_reason_cancelled",
    "Claude Code asked to re-read the whole conversation, so aipager cancelled it.",
    note="Report reason: Claude Code's own re-read question came up and was cancelled")
NS_REASON_PARKED = Msg("set.text.ns_reason_parked",
                       "It is in a Claude Code background job.",
                       note="Report reason: the session is parked on a background job")
NS_NONE_RUNNING = Msg("set.text.ns_none_running", "No running sessions to switch.",
                      note="The chat has no running session any more")
TOAST_OFFER_STALE = Msg("toast.ns_offer_stale",
                        "This choice is out of date. Nothing was switched.",
                        note="Pop-up: an old offer or warning was tapped")
TOAST_APPLY_RUNNING = Msg("toast.ns_apply_running",
                          "Running sessions are already being switched in this chat.",
                          note="Pop-up: a second switch of the running sessions at once")

#: The five levels as buttons (``auto`` has its own row).
EFFORT_BUTTON_LEVELS = ("low", "medium", "high", "xhigh", "max")
_EFF_VERB = re.compile(r"eff(low|medium|high|xhigh|max|auto)(\d+)")
_MDL_VERB = re.compile(r"mdl(\d+)k(\d+)")
CARD_VERBS = frozenset({"effcard", "mdlcard", "mecard-close"})
#: How long an "also switch the running sessions" offer stays usable.
OFFER_TTL_SECONDS = 600.0
_CONFIRM_TASKS: set[asyncio.Task] = set()
#: The clock the offers' age is read with (tests replace this, never
#: ``time`` itself).
_now = time.monotonic


def is_verb(action: str) -> bool:
    """Whether *action* is one of this module's session verbs."""
    return (action in CARD_VERBS or _EFF_VERB.fullmatch(action) is not None
            or _MDL_VERB.fullmatch(action) is not None)


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _CONFIRM_TASKS.add(task)
    task.add_done_callback(_CONFIRM_TASKS.discard)


def _model_choices():
    from aipager.config import MODEL_CHOICES  # local: config reads files at import
    return MODEL_CHOICES


def _alias(command) -> str:
    return str(command).split(None, 1)[-1].strip()


def _effort_word(tr, level) -> str:
    from aipager.bot.session_ops import effort_word  # local: import cycle
    return effort_word(tr, level or "")


# ---- cards ----------------------------------------------------------------

def render_effort_card(bot: TelegramBot, chat_id: int, sess: TrackedSession, tr=None,
                       note: str = "") -> tuple[str, InlineKeyboardMarkup]:
    """``frontend is on effort high (Opus 5.5).``, the scale line, ONE row
    of the five levels (the one in force marked ✅), Claude Code's
    default, back to the model card and Close. A session that cannot
    switch now shows why and no levels. *note* (HTML) goes under it."""
    from aipager.bot.session_ops import EFFORT_DEFAULT_LABEL, effort_switch_refusal

    tr = tr or i18n.for_chat(chat_id)
    cid = chat_id or 0
    level = sess.effort_level
    if level is None or level == "":
        lines = [tr.html(EFFORT_CARD_UNHEARD, session=sess.label)]
    elif sess.model_name:
        lines = [tr.html(EFFORT_CARD, session=sess.label, level=level, model=sess.model_name)]
    else:
        lines = [tr.html(EFFORT_CARD_NO_MODEL, session=sess.label, level=level)]
    refusal = effort_switch_refusal(sess, "auto")
    rows = []
    if refusal is None:
        lines.append(tr.html(EFFORT_SCALE))
        rows.append([InlineKeyboardButton(
            f"✅ {lvl}" if lvl == level else lvl,
            callback_data=session_parity.session_cb(bot, cid, sess, f"eff{lvl}{sess.turn_key}"))
            for lvl in EFFORT_BUTTON_LEVELS])
        rows.append([InlineKeyboardButton(
            tr.text(EFFORT_DEFAULT_LABEL),
            callback_data=session_parity.session_cb(bot, cid, sess, f"effauto{sess.turn_key}"))])
    else:
        lines.append(f"⚠️ {tr.html(refusal[1])}")
        rows.append([InlineKeyboardButton(
            tr.text(BTN_REFRESH), callback_data=session_parity.session_cb(bot, cid, sess, "effcard"))])
    if note:
        lines.append(note)
    rows.append([
        InlineKeyboardButton(tr.text(BTN_MODEL),
                             callback_data=session_parity.session_cb(bot, cid, sess, "mdlcard")),
        InlineKeyboardButton(tr.text(BTN_CLOSE),
                             callback_data=session_parity.session_cb(bot, cid, sess, "mecard-close")),
    ])
    return "\n".join(str(x) for x in lines), InlineKeyboardMarkup(rows)


def render_model_card(bot: TelegramBot, chat_id: int, sess: TrackedSession, tr=None,
                      note: str = "") -> tuple[str, InlineKeyboardMarkup]:
    """``frontend is on Opus 5.5.``, its effort, one button per model on the
    list (the one it was switched to marked ✅), ⚡ Effort › and Close. A
    session that cannot switch now shows why and no models."""
    from aipager.bot.session_ops import model_switch_refusal

    tr = tr or i18n.for_chat(chat_id)
    cid = chat_id or 0
    if sess.model_name:
        lines = [tr.html(MODEL_CARD, session=sess.label, model=sess.model_name)]
    else:
        lines = [tr.html(MODEL_CARD_UNHEARD, session=sess.label)]
    if sess.effort_level:
        lines.append(tr.html(MODEL_CARD_EFFORT, level=sess.effort_level))
    refusal = model_switch_refusal(sess)
    rows: list[list[InlineKeyboardButton]] = []
    if refusal is None:
        row: list[InlineKeyboardButton] = []
        for idx, (label, command) in enumerate(_model_choices()):
            current = bool(sess.launch_model) and sess.launch_model == _alias(command)
            row.append(InlineKeyboardButton(
                f"✅ {label}" if current else str(label),
                callback_data=session_parity.session_cb(
                    bot, cid, sess, f"mdl{idx}k{sess.turn_key}")))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    else:
        from aipager.bot.session_ops import model_refusal_text
        lines.append(f"⚠️ {_esc(model_refusal_text(tr, refusal[0], refusal[1]))}")
        rows.append([InlineKeyboardButton(
            tr.text(BTN_REFRESH), callback_data=session_parity.session_cb(bot, cid, sess, "mdlcard"))])
    if note:
        lines.append(note)
    rows.append([
        InlineKeyboardButton(tr.text(BTN_EFFORT),
                             callback_data=session_parity.session_cb(bot, cid, sess, "effcard")),
        InlineKeyboardButton(tr.text(BTN_CLOSE),
                             callback_data=session_parity.session_cb(bot, cid, sess, "mecard-close")),
    ])
    return "\n".join(str(x) for x in lines), InlineKeyboardMarkup(rows)


def _esc(text) -> str:
    import html as _html
    return _html.escape(str(text), quote=False)


# ---- per-session switches from chat -------------------------------------------

async def switch_effort_in_chat(
    bot: TelegramBot, sess: TrackedSession, level: str, *, user_id, chat_id,
    message=None, reply_to=None,
) -> str:
    """``/effort <level>`` into *sess* from chat, as *user_id*: the checks
    (may prompt here, no other member's message waiting), the core, then
    the result edited into the feedback (*message*, a card to edit, or a
    reply to *reply_to*). Returns the core's reason code (or
    ``no_permission`` / ``other_sender``)."""
    tr = i18n.for_chat(chat_id or 0)

    async def say(text: str, *, final: bool = True):
        if message is not None:
            try:
                await edit_message(message, text, parse_mode="HTML")
            except Exception:
                log.debug("[%s] effort feedback edit failed", sess.label, exc_info=True)
            return message
        if reply_to is not None:
            return await reply_text(reply_to, text, parse_mode="HTML")
        return None

    if not bot._can_prompt_user(user_id, chat_id):
        await say(_esc(tr.text(CANT_CHANGE)))
        return "no_permission"
    if mixed_sender_outstanding_for(sess, user_id):
        await say(_esc(tr.text(REFUSAL_FRAME, session=sess.label,
                               reason=Safe(tr.text(EFFORT_OTHER_SENDER)))))
        return "other_sender"
    outcome = await bot._switch_effort_core(sess, level, driver_user_id=user_id)
    if outcome.reason == "already":
        from aipager.bot.session_ops import EffortResult, effort_result_text
        await say(_esc(effort_result_text(tr, sess.label,
                                          EffortResult("already", sess.effort_level or ""),
                                          level)))
        return "already"
    if not outcome.ok:
        await say(_esc(_refusal_line(tr, sess.label, outcome)))
        return outcome.reason
    header = tr.html(EFFORT_SWITCHING, session=sess.label, level=_effort_word(tr, level))
    sent = await say(str(header))
    _spawn(_finish_effort_feedback(bot, sess, level, sent, str(header),
                                   user_id=user_id, chat_id=chat_id))
    return "sent"


def _refusal_line(tr, label: str, outcome) -> str:
    """A refused effort switch, by its code, in *tr*'s language."""
    from aipager.bot.session_ops import EFFORT_REFUSAL_MSGS
    if outcome.reason == "send_failed":
        return tr.text(SEND_FAILED, session=label)
    msg = EFFORT_REFUSAL_MSGS.get(outcome.reason)
    reason = tr.text(msg) if msg is not None else str(outcome.detail or "")
    return tr.text(REFUSAL_FRAME, session=label, reason=Safe(reason))


async def _finish_effort_feedback(bot, sess, level, sent, header: str, *, user_id, chat_id):
    from aipager.bot.session_ops import EFFORT_DEFAULT_SAVED, effort_result_text
    try:
        result, saved = await bot._confirm_effort_switch(sess, user_id=user_id, chat_id=chat_id)
    except Exception:
        log.warning("[%s] effort switch confirmation failed", sess.label, exc_info=True)
        return
    if sent is None or sent is MUTED:
        return
    tr = i18n.for_chat(chat_id or 0)
    text = f"{header}\n{_esc(effort_result_text(tr, sess.label, result, level))}"
    if saved:
        text += "\n" + str(tr.html(EFFORT_DEFAULT_SAVED, level=saved,
                                   model=sess.model_name or sess.model_id))
    try:
        await edit_message(sent, text, parse_mode="HTML")
    except Exception:
        log.debug("[%s] effort feedback edit failed", sess.label, exc_info=True)


async def switch_model_in_chat(
    bot: TelegramBot, sess: TrackedSession, model: str, *, user_id, chat_id,
    message=None, reply_to=None,
) -> str:
    """``/model <model>`` (*model* validated, what the CLI takes) into *sess*
    from chat, through ``_switch_model_core``; the reply (or *message*,
    edited) then shows the model the session reports
    (``_confirm_model_feedback``, which also settles Claude Code's saved
    default)."""
    from aipager.bot.session_ops import model_refusal_text
    from aipager.config import MODEL_CHOICES
    from aipager.miniapp import launch as _launch
    from aipager.miniapp.phrase import say as _say

    tr = i18n.for_chat(chat_id or 0)

    async def say(text: str):
        if message is not None:
            try:
                await edit_message(message, text, parse_mode="HTML")
            except Exception:
                log.debug("[%s] model feedback edit failed", sess.label, exc_info=True)
            return message
        if reply_to is not None:
            return await reply_text(reply_to, text, parse_mode="HTML")
        return None

    # The core takes a model already validated: a typed `claude-...` word
    # is checked here, as the Mini App's picker checks its own.
    cli_model, err = _launch.validate_model(model, MODEL_CHOICES)
    if err or not cli_model:
        if err:
            await say(_esc(_say(tr, err)))
        return "bad_model"
    model = cli_model
    if not bot._can_prompt_user(user_id, chat_id):
        await say(_esc(tr.text(CANT_CHANGE)))
        return "no_permission"
    if mixed_sender_outstanding_for(sess, user_id):
        await say(_esc(tr.text(REFUSAL_FRAME, session=sess.label,
                               reason=Safe(tr.text(MODEL_OTHER_SENDER)))))
        return "other_sender"
    outcome = await bot._switch_model_core(sess, model, driver_user_id=user_id)
    if not outcome.ok:
        if outcome.reason == "send_failed":
            await say(_esc(tr.text(SEND_FAILED, session=sess.label)))
        else:
            await say(_esc(tr.text(REFUSAL_FRAME, session=sess.label, reason=Safe(
                model_refusal_text(tr, outcome.reason, outcome.detail)))))
        return outcome.reason
    header = str(tr.html(MODEL_SWITCHED, session=sess.label, model=model))
    sent = await say(header)
    _spawn(bot._confirm_model_feedback(sent, sess, outcome.previous_model, header,
                                       user_id=user_id, chat_id=chat_id))
    return "sent"


# ---- the commands ------------------------------------------------------------

def _live(bot: TelegramBot, chat_id) -> list:
    return [s for s in bot.registry.all_sessions(chat_id).values()
            if s.label and s.status != Status.GONE]


def _target_or_picker(bot: TelegramBot, update, label):
    """The session the command is for: the named one (None + a reply when
    there is none), or the chat's target; ``"picker"`` when the caller must
    ask which (several live sessions, or any in a shared group)."""
    chat_id = calling_chat_id(update)
    if label is not None:
        return bot.registry.find_by_label(label, chat_id)
    group = session_parity.shared_group(bot, chat_id)
    sess = (bot.registry.own_target(chat_id, calling_user_id(update)) if group
            else bot._target(update))
    if sess is not None and sess.status != Status.GONE:
        return sess
    live = _live(bot, chat_id)
    if len(live) > 1 or (group and live):
        return "picker"
    return live[0] if live else None


async def handle_effort_cmd(bot: TelegramBot, update) -> None:
    """``/effort [session] [level]`` and ``/effort new [level]``."""
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)
    words = (update.message.text or "").split()[1:]
    value, label, scope_new, ok = setting_args.parse_setting_args(
        words, setting_args.effort_value,
        lambda name: bot.registry.find_by_label(name, chat_id) is not None)
    if not ok:
        await reply_text(update.message, tr.text(
            EFFORT_USAGE, example=Command("/effort x1 high"),
            example_new=Command("/effort new high")))
        return
    level = setting_args.effort_value(value) if value is not None else None
    if scope_new:
        await _set_default_from_command(bot, update, "effort", level)
        return
    await _session_command(bot, update, "effort", level, label)


async def handle_model_cmd(bot: TelegramBot, update) -> None:
    """``/model [session] [model]`` and ``/model new [model|default]``."""
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)
    words = (update.message.text or "").split()[1:]
    is_new = bool(words) and words[0].lower() == setting_args.NEW_SCOPE_WORD

    def is_value(word: str):
        if is_new and word.lower() == "default":
            return True
        return setting_args.model_value(word) is not None

    value, label, scope_new, ok = setting_args.parse_setting_args(
        words, is_value, lambda name: bot.registry.find_by_label(name, chat_id) is not None)
    if not ok:
        await reply_text(update.message, tr.text(
            MODEL_USAGE, example=Command("/model x1 opus"),
            example_new=Command("/model new opus")))
        return
    if scope_new:
        if value is None:
            await _set_default_from_command(bot, update, "model", None)
            return
        if value.lower() == "default":
            await _set_default_from_command(bot, update, "model", "")
            return
        picked = setting_args.model_label_for_word(value)
        if picked is None:
            await reply_text(update.message, tr.text(MODEL_NOT_LISTED, model=value))
            return
        await _set_default_from_command(bot, update, "model", picked)
        return
    model = setting_args.model_value(value) if value is not None else None
    await _session_command(bot, update, "model", model, label, typed=value)


async def _session_command(bot: TelegramBot, update, field: str, value, label,
                           typed=None) -> None:
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)
    user_id = calling_user_id(update)
    sess = _target_or_picker(bot, update, label)
    if sess is None and label is not None:
        await reply_text(update.message, tr.html(NO_LIVE_HERE, session=label), parse_mode="HTML")
        return
    if sess == "picker":
        live = _live(bot, chat_id)
        group = session_parity.shared_group(bot, chat_id)
        picker_for = user_id if group else None
        if value is None:
            question = tr.text(WHICH)
            if field == "effort":
                kb = session_parity.session_picker(bot, chat_id, live, "effcard",
                                                   user_id=picker_for)
            else:
                kb = session_parity.session_picker(bot, chat_id, live, "mdlcard",
                                                   user_id=picker_for)
        elif field == "effort":
            question = tr.text(EFFORT_WHICH_TO, level=_effort_word(tr, value))
            kb = _effort_picker(bot, chat_id, live, value, picker_for)
        else:
            # A model's button would carry its index, which the picker's
            # verb may not (only short literals): the picker leads to each
            # session's model card, where the model is one tap.
            question = tr.text(MODEL_WHICH_TO, model=typed or value)
            kb = session_parity.session_picker(bot, chat_id, live, "mdlcard",
                                               user_id=picker_for)
        sent = await reply_text(update.message, question, reply_markup=kb)
        card_owner.claim_sent(bot, chat_id, sent, user_id, kind=field,
                              command=f"/{field}", picker=True, who=update.effective_user)
        return
    if sess is None or sess.status == Status.GONE:
        if label is not None:
            await reply_text(update.message, tr.html(NO_LIVE_HERE, session=label),
                             parse_mode="HTML")
            return
        await reply_text(update.message, tr.text(NONE_LIVE))
        return
    if value is None:
        render = render_effort_card if field == "effort" else render_model_card
        text, kb = render(bot, chat_id, sess, tr)
        await reply_text(update.message, text, parse_mode="HTML", reply_markup=kb)
        return
    if field == "effort":
        await switch_effort_in_chat(bot, sess, value, user_id=user_id, chat_id=chat_id,
                                    reply_to=update.message)
    else:
        await switch_model_in_chat(bot, sess, value, user_id=user_id, chat_id=chat_id,
                                   reply_to=update.message)


def _effort_picker(bot: TelegramBot, chat_id, live, level: str, user_id):
    """The sessions to switch to *level* in one tap: each row carries the
    turn it was shown for. One literal verb per level (a picker's verb is
    a short literal, so its callback data stays under Telegram's cap)."""
    pick = session_parity.session_picker
    if level == "low":
        return pick(bot, chat_id, live, "efflow", keyed=True, user_id=user_id)
    if level == "medium":
        return pick(bot, chat_id, live, "effmedium", keyed=True, user_id=user_id)
    if level == "high":
        return pick(bot, chat_id, live, "effhigh", keyed=True, user_id=user_id)
    if level == "xhigh":
        return pick(bot, chat_id, live, "effxhigh", keyed=True, user_id=user_id)
    if level == "max":
        return pick(bot, chat_id, live, "effmax", keyed=True, user_id=user_id)
    return pick(bot, chat_id, live, "effauto", keyed=True, user_id=user_id)


async def effort_for_label(bot: TelegramBot, update, label: str, level: str) -> None:
    """``/<session> /effort <level>``: the same as ``/effort <session> <level>``."""
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)
    sess = bot.registry.find_by_label(label, chat_id)
    if sess is None:
        await reply_text(update.message, tr.html(NO_LIVE_HERE, session=label), parse_mode="HTML")
        return
    await switch_effort_in_chat(bot, sess, level, user_id=calling_user_id(update),
                                chat_id=chat_id, reply_to=update.message)


#: ``/<session> /effort <level>`` with one of the levels, nothing after.
LABEL_EFFORT_RE = setting_args.EFFORT_SWITCH_RE


# ---- the cards' taps ------------------------------------------------------------

async def handle_callback(bot: TelegramBot, update, query, session_name: str,
                          action: str) -> bool:
    """True iff the tap is this module's: a model/effort card verb on a
    session. (The ``_:set:ns:only|run|runok`` offer buttons come through
    ``new_flow.handle_defaults_callback`` to :func:`handle_offer_tap`.)"""
    if session_name == "_" or not is_verb(action):
        return False
    from aipager.bot.session_parity import (
        TOAST_ENDED_SESSION,
        TOAST_NOT_FOUND,
        TOAST_NOT_HERE,
        _drop_keyboard,
        _edit,
        _tapped_id,
    )
    from aipager.state import session_foreign_to

    chat_id = calling_chat_id(update)
    person = i18n.for_person(update)
    sess = bot.registry.get(session_name)
    if sess is None:
        await bot._safe_answer(query, person.text(TOAST_NOT_FOUND))
        return True
    if action == "mecard-close":
        await _drop_keyboard(query)
        return True
    if session_foreign_to(sess, chat_id):
        await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
        return True
    if sess.status == Status.GONE:
        await bot._safe_answer(query, person.text(TOAST_ENDED_SESSION))
        return True
    user_id = query.from_user.id if getattr(query, "from_user", None) else None
    if action in ("effcard", "mdlcard"):
        render = render_effort_card if action == "effcard" else render_model_card
        text, kb = render(bot, chat_id, sess)
        await _edit(query, text, kb)
        # A picker's row: the card is everyone's (a switch re-checks the tapper).
        card_owner.release(bot, chat_id, _tapped_id(query))
        return True
    m = _EFF_VERB.fullmatch(action)
    if m is not None:
        level, shown = m.group(1), int(m.group(2))
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(CANT_CHANGE))
            return True
        if shown != sess.turn_key:
            # Drawn for another turn: show the card as it is now.
            text, kb = render_effort_card(bot, chat_id, sess)
            await _edit(query, text, kb)
            return True
        card_owner.release(bot, chat_id, _tapped_id(query))
        await bot._safe_answer(query)
        await switch_effort_in_chat(bot, sess, level, user_id=user_id, chat_id=chat_id,
                                    message=getattr(query, "message", None))
        return True
    m = _MDL_VERB.fullmatch(action)
    if m is not None:
        idx, shown = int(m.group(1)), int(m.group(2))
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(CANT_CHANGE))
            return True
        choices = _model_choices()
        if shown != sess.turn_key or idx >= len(choices):
            text, kb = render_model_card(bot, chat_id, sess)
            await _edit(query, text, kb)
            return True
        card_owner.release(bot, chat_id, _tapped_id(query))
        await bot._safe_answer(query)
        await switch_model_in_chat(bot, sess, _alias(choices[idx][1]), user_id=user_id,
                                   chat_id=chat_id, message=getattr(query, "message", None))
        return True
    return False


# ---- the chat's new-session default, and "also the running sessions" ---------

def _offers(bot) -> dict:
    return bot.__dict__.setdefault("_ns_apply_offers", {})


def _applying(bot) -> set:
    return bot.__dict__.setdefault("_ns_apply_running", set())


def _shown_value(tr, field: str, value: str) -> str:
    if field == "effort":
        return _effort_word(tr, value)
    return value


def offer_running(bot: TelegramBot, chat_id: int, user_id, field: str, value: str,
                  tr=None) -> tuple[str, InlineKeyboardMarkup] | None:
    """After the chat's default *field* was set to *value*: the "New sessions
    only" / "Switch running sessions too" offer, or None when there is
    nothing to offer (no running session, or the model went back to Claude
    Code's default). The offer is recorded for *user_id* under a token."""
    if field == "model" and not value:
        return None
    running = _live(bot, chat_id)
    if not running:
        return None
    tr = tr or i18n.for_chat(chat_id)
    store = _offers(bot).setdefault(chat_id, {})
    now = _now()
    for tok in [t for t, o in store.items() if now - o["created"] > OFFER_TTL_SECONDS]:
        store.pop(tok, None)
    token = secrets.token_hex(4)
    # The sessions the offer names: one that ends before the switch is
    # still reported (ended), not left out of the count it promised.
    store[token] = {"field": field, "value": value, "user_id": user_id,
                    "created": now, "warned": False,
                    "labels": [s.label for s in running]}
    plural = NS_OFFER_MODEL if field == "model" else NS_OFFER_EFFORT
    text = tr.n(plural, len(running), kind="html", value=_shown_value(tr, field, value))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(tr.text(BTN_NS_ONLY), callback_data=f"_:set:ns:only:{token}")],
        [InlineKeyboardButton(tr.text(BTN_NS_RUN), callback_data=f"_:set:ns:run:{token}")],
    ])
    return str(text), kb


def render_warning(tr, count: int, token: str) -> tuple[str, InlineKeyboardMarkup]:
    """The warning before switching the model of the chat's running
    sessions: a ⚠️ heading, the cache re-read sentence, the cheaper way,
    and a red confirm button beside Cancel."""
    text = "\n\n".join(str(x) for x in (
        tr.html(WARN_TITLE), tr.html(WARN_BODY), tr.html(WARN_CHEAPER)))
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(tr.n(BTN_WARN_GO, count, kind="text"),
                             callback_data=f"_:set:ns:runok:{token}", style="danger"),
        InlineKeyboardButton(tr.text(BTN_CANCEL), callback_data=f"_:set:ns:only:{token}"),
    ]])
    return text, kb


def may_change_defaults(bot: TelegramBot, update, chat_id) -> bool:
    """The New sessions screen's rule: in a group (or an unknown chat) only an
    admin; in a private chat its person."""
    return not ((chat_id is None or chat_id < 0) and not bot._is_admin(update))


def offer_valid(bot: TelegramBot, chat_id, token: str, user_id, *, need_warned: bool,
                allowed: bool) -> dict | None:
    """The offer *token* when *user_id* may act on it now: it exists, is
    under :data:`OFFER_TTL_SECONDS` old, is theirs, they still may change
    the chat's settings (*allowed*), the warning was shown when
    *need_warned*, and the chat's default still equals its value."""
    offer = _offers(bot).get(chat_id, {}).get(token)
    if offer is None or _now() - offer["created"] > OFFER_TTL_SECONDS:
        return None
    if offer["user_id"] != user_id or not allowed:
        return None
    if need_warned and not offer["warned"]:
        return None
    stored = preferences.get_new_session_defaults(chat_id)
    if getattr(stored, offer["field"]) != offer["value"]:
        return None
    return offer


async def handle_offer_tap(bot: TelegramBot, update, query, parts: list[str]) -> None:
    from aipager.bot.new_flow import _edit_at, render_new_session_defaults

    chat_id = calling_chat_id(update)
    scope = chat_id or 0
    person = i18n.for_person(update)
    tr = i18n.for_chat(scope)
    user_id = calling_user_id(query) or calling_user_id(update)
    msg_id = getattr(getattr(query, "message", None), "message_id", None)
    if len(parts) != 2:
        await bot._safe_answer(query, person.text(TOAST_OFFER_STALE))
        return
    kind, token = parts
    allowed = may_change_defaults(bot, update, chat_id)
    if kind == "only":
        # "New sessions only" and the warning's Cancel end the offer: only
        # for the person it was made to, while they may still change the
        # chat's settings (as for its confirm).
        if not allowed:
            await bot._safe_answer(query, person.text(NEEDS_ADMIN), show_alert=True)
            return
        offer = _offers(bot).get(scope, {}).get(token)
        if offer is not None and offer["user_id"] != user_id:
            await bot._safe_answer(query, person.text(
                card_owner.OWNER_CARD,
                owner=Command(bot._actor_label(offer["user_id"], chat_id, None))))
            return
        offer = _offers(bot).get(scope, {}).pop(token, None)
        text, kb = render_new_session_defaults(bot, scope, viewer=user_id, tr=tr)
        if offer is not None:
            text += "\n\n" + str(tr.html(NS_ONLY_DONE))
        await _edit_at(bot, scope, msg_id, text, kb)
        return
    offer = offer_valid(bot, scope, token, user_id, need_warned=kind == "runok",
                        allowed=allowed)
    if offer is None:
        await bot._safe_answer(query, person.text(TOAST_OFFER_STALE), show_alert=True)
        return
    count = len(_live(bot, scope))
    if count == 0:
        _offers(bot).get(scope, {}).pop(token, None)
        await _edit_at(bot, scope, msg_id, str(tr.html(NS_NONE_RUNNING)), None)
        return
    if kind == "run" and offer["field"] == "model":
        offer["warned"] = True
        text, kb = render_warning(tr, count, token)
        await _edit_at(bot, scope, msg_id, text, kb)
        return
    # Effort "run", or the model's confirmed warning: switch now. The chat
    # is marked as switching before the first await, so a second offer
    # confirmed at the same moment is refused here, with its card and
    # offer untouched.
    applying = _applying(bot)
    if scope in applying:
        await bot._safe_answer(query, person.text(TOAST_APPLY_RUNNING), show_alert=True)
        return
    applying.add(scope)
    try:
        _offers(bot).get(scope, {}).pop(token, None)
        await bot._safe_answer(query)
        await _edit_at(bot, scope, msg_id, str(tr.n(NS_APPLYING, count, kind="html")), None)
        results = await bot._apply_default_to_running(
            scope, user_id, offer["field"], offer["value"], offer.get("labels"))
    finally:
        applying.discard(scope)
    await _edit_at(bot, scope, msg_id, render_report(tr, offer["field"], offer["value"],
                                                     results), None)


async def apply_and_report(bot: TelegramBot, chat_id: int, user_id, field: str,
                           value: str, tr=None, expected=None) -> str | None:
    """Run :meth:`_apply_default_to_running` (one at a time per chat; None
    when one already runs) and render its report (HTML)."""
    applying = _applying(bot)
    if chat_id in applying:
        return None
    applying.add(chat_id)
    try:
        results = await bot._apply_default_to_running(chat_id, user_id, field, value,
                                                      expected)
    finally:
        applying.discard(chat_id)
    return render_report(tr or i18n.for_chat(chat_id), field, value, results)


def reason_text(tr, field: str, reason: str, label: str) -> str:
    """Why one session was skipped, by code (plain text)."""
    from aipager.bot.session_ops import EFFORT_REFUSAL_MSGS, MODEL_REFUSAL_MSGS
    if reason == "no_permission":
        return tr.text(CANT_CHANGE)
    if reason == "other_sender":
        return tr.text(EFFORT_OTHER_SENDER if field == "effort" else MODEL_OTHER_SENDER)
    if reason == "parked":
        return tr.text(NS_REASON_PARKED)
    if reason == "cancelled_dialog":
        return tr.text(NS_REASON_CANCELLED)
    table = EFFORT_REFUSAL_MSGS if field == "effort" else MODEL_REFUSAL_MSGS
    msg = table.get(reason)
    return tr.text(msg) if msg is not None else tr.text(NS_REASON_SEND_FAILED)


def saved_default_lines(tr, field: str, results, *, kind: str = "html") -> list[str]:
    """The 📌 lines under a report: what Claude Code saved as its own
    default for new sessions while the running sessions were switched (an
    owner's or admin's switch; a held member's is put back), one per
    model for the effort, one for the model. Empty when nothing was."""
    from aipager.bot.session_ops import EFFORT_DEFAULT_SAVED, MODEL_DEFAULT_SAVED

    say = tr.html if kind == "html" else tr.text
    if field == "model":
        return [str(say(MODEL_DEFAULT_SAVED))] if any(r.saved for r in results) else []
    seen: list[tuple[str, str]] = []
    for r in results:
        pair = (r.saved, r.saved_model)
        if r.saved and pair not in seen:
            seen.append(pair)
    return [str(say(EFFORT_DEFAULT_SAVED, level=level, model=model or "-"))
            for level, model in seen]


def render_report(tr, field: str, value: str, results) -> str:
    """The per-session report (HTML): one line per session."""
    title = NS_REPORT_MODEL if field == "model" else NS_REPORT_EFFORT
    lines = [str(tr.html(title, value=_shown_value(tr, field, value)))]
    if not results:
        lines.append(str(tr.html(NS_NONE_RUNNING)))
    for r in results:
        if r.result in ("switched", "downgraded"):
            now = r.now if field == "model" else _effort_word(tr, r.now)
            lines.append(str(tr.html(NS_LINE_SWITCHED, session=r.label, now=now or value)))
        elif r.result == "already":
            lines.append(str(tr.html(NS_LINE_ALREADY, session=r.label)))
        elif r.result == "kept":
            lines.append(str(tr.html(NS_LINE_KEPT, session=r.label,
                                     now=_effort_word(tr, r.now))))
        elif r.result == "cancelled_dialog":
            lines.append(str(tr.html(NS_LINE_SKIPPED, session=r.label,
                                     reason=reason_text(tr, field, "cancelled_dialog", r.label))))
        elif r.result == "skipped":
            lines.append(str(tr.html(NS_LINE_SKIPPED, session=r.label,
                                     reason=reason_text(tr, field, r.reason, r.label))))
        else:
            lines.append(str(tr.html(NS_LINE_UNCONFIRMED, session=r.label)))
    if field == "effort" and any(r.result in ("switched", "downgraded") for r in results):
        lines.append("")
        lines.append(str(tr.html(NS_REPORT_EFFORT_NEXT)))
    saved = saved_default_lines(tr, field, results)
    if saved:
        lines.append("")
        lines.extend(saved)
    return "\n".join(lines)


async def _set_default_from_command(bot: TelegramBot, update, field: str, value) -> None:
    """``/model new [...]`` / ``/effort new [...]``: without a value, the New
    sessions screen's list for *field*; with one, store it (group: admins
    only), then the offer for the running sessions."""
    from aipager.bot.new_flow import render_new_session_defaults

    chat_id = calling_chat_id(update)
    scope = chat_id or 0
    tr = i18n.for_chat(scope)
    user_id = calling_user_id(update)
    if value is None:
        text, kb = render_new_session_defaults(bot, scope, view=field, viewer=user_id, tr=tr)
        await reply_text(update.message, text, parse_mode="HTML", reply_markup=kb)
        return
    if not may_change_defaults(bot, update, chat_id):
        await reply_text(update.message, i18n.for_person(update).text(NEEDS_ADMIN))
        return
    stored_value = "" if (field == "effort" and value == "auto") else value
    before = getattr(preferences.get_new_session_defaults(scope), field)
    try:
        preferences.set_new_session_default(scope, field, stored_value)
    except ValueError:
        await reply_text(update.message, tr.text(
            EFFORT_USAGE if field == "effort" else MODEL_USAGE,
            example=Command(f"/{field} x1 {'high' if field == 'effort' else 'opus'}"),
            example_new=Command(f"/{field} new {'high' if field == 'effort' else 'opus'}")))
        return
    text, kb = render_new_session_defaults(bot, scope, viewer=user_id, tr=tr)
    # Only a change is offered to the running sessions (as on the screen
    # and in the Mini App).
    offer = (offer_running(bot, scope, user_id, field, stored_value, tr)
             if stored_value != before else None)
    if offer is not None:
        text, kb = offer
    await reply_text(update.message, text, parse_mode="HTML", reply_markup=kb)
