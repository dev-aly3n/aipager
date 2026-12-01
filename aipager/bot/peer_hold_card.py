"""The chat side of Claude Code's held message from another session (the
rules are :mod:`aipager.peer_hold`'s and :mod:`aipager.term_dialog`'s).

When another Claude session sends this one a message and the two run in
different permission modes, Claude Code holds it and asks in its terminal
whether to deliver it ("Held message from another session": Deny,
focused, then "Deliver this message to Claude"). aipager shows it as its
own card in the session's chat, once per opening:

- who sent it, as Claude Code shows it (the name the sender claims, else
  its address), plus aipager's own name for that session only when the
  pid Claude Code verified is the claude of exactly one live session
  aipager runs; a preview of the message when the transcript has it.
  Nothing else: when Claude Code's line cannot be read, the card says so;
- **Deliver** (Down, then Enter, under one hold of the write lock, the
  record checked right before each key) and **Decline** (Escape). Never
  Claude Code's "always" rows: they write its settings. No turn rule ever
  answers it, and the session's status is never touched here;
- the card closes to what happened: delivered (only once the transcript
  confirms it; else "could not confirm"), declined, answered in the
  terminal (delivered from there when the transcript says so), covered by
  another prompt, or the session ended or restarted.

A message sent meanwhile is held (the typing gate and
:func:`on_message_held`) and goes to Claude once the dialog is answered.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from aipager import claude_jobs, i18n, peer_hold, term_dialog
from aipager.bot.transport import (
    MUTED,
    SKIPPED,
    calling_chat_id,
    edit_text_at,
    resolve_chat_id,
    resolve_chat_id_int,
    send_text,
)
from aipager.dtach import inject
from aipager.i18n import Command, Msg
from aipager.state import Status

if TYPE_CHECKING:
    from aipager.bot.core import TelegramBot

log = logging.getLogger(__name__)

#: Seam: how a card's closing (it may wait for the transcript) is started.
_spawn = asyncio.create_task
#: The closings running, kept so none is collected mid-way.
_CLOSING: set = set()

# -- text -------------------------------------------------------------------

CARD_TITLE = Msg(
    "peerhold.card_title",
    "📨 <b>{session}</b>: another Claude session sent a message, and Claude Code "
    "holds it until you deliver or decline it.",
    note="HTML. First line of a card in the session's chat: another Claude Code "
         "session on the same computer sent this session a message, and Claude "
         "Code did not give it to Claude yet because the two sessions run in "
         "different permission modes. The card's buttons are Deliver "
         "(peerhold.btn_deliver) and Decline (peerhold.btn_decline)",
    eg={"session": "x1"})
FROM_SESSION_NAMED = Msg(
    "peerhold.from_session_named",
    "It came from the session <b>{sender}</b>, which calls itself {claimed} in "
    "Claude Code.",
    note="HTML. Line of peerhold.card_title's card: {sender} is the name of "
         "aipager's own session that sent it; {claimed} is the name that session "
         "gives itself in Claude Code (often the folder's name), shown as it is",
    eg={"sender": "frontend", "claimed": "proj-fb"})
FROM_SESSION = Msg(
    "peerhold.from_session",
    "It came from the session <b>{sender}</b>.",
    note="HTML. Line of peerhold.card_title's card: {sender} is the name of "
         "aipager's own session that sent the message",
    eg={"sender": "frontend"})
FROM_CLAIMED = Msg(
    "peerhold.from_claimed",
    "The sender calls itself {claimed} in Claude Code.",
    note="HTML. Line of peerhold.card_title's card when the sender is not one of "
         "aipager's sessions: {claimed} is the name the sending session gives "
         "itself in Claude Code, shown as it is (aipager cannot check it)",
    eg={"claimed": "proj-fb"})
FROM_ADDRESS = Msg(
    "peerhold.from_address",
    "The sender's address is {address}.",
    note="HTML. Line of peerhold.card_title's card when Claude Code shows no "
         "name for the sender: {address} is its technical address, shown as it is",
    eg={"address": "uds:/tmp/cc-socks/4100.sock"})
PREVIEW = Msg(
    "peerhold.preview",
    "It says:\n<blockquote expandable>{preview}</blockquote>",
    note="HTML. Line of peerhold.card_title's card: {preview} is the start of "
         "the message itself, as Claude Code shows it (never translated)",
    eg={"preview": "Please run the tests again."})
NO_PREVIEW = Msg(
    "peerhold.no_preview",
    "aipager could not read the message itself. Claude Code shows it in the "
    "terminal.",
    note="HTML. Line of peerhold.card_title's card when the message's text "
         "could not be read; the terminal is Claude Code's own screen on the "
         "computer")
HINT = Msg(
    "peerhold.hint",
    "Deliver gives it to Claude as a message from that session. Decline drops "
    "it, and the sender is told it was declined.",
    note="HTML. Last line of peerhold.card_title's card: what its two buttons "
         "do (peerhold.btn_deliver, peerhold.btn_decline)")
BTN_DELIVER = Msg("peerhold.btn_deliver", "Deliver",
                  note="Button on peerhold.card_title's card: give the held "
                       "message to Claude")
BTN_DECLINE = Msg("peerhold.btn_decline", "Decline",
                  note="Button on peerhold.card_title's card: drop the held "
                       "message; the sending session is told it was declined")
CLOSED_DELIVERED = Msg(
    "peerhold.closed_delivered",
    "✅ <b>{session}</b>: the message from another session was delivered to Claude.",
    note="HTML. peerhold.card_title's card once Deliver gave the message to "
         "Claude (confirmed)",
    eg={"session": "x1"})
CLOSED_DECLINED = Msg(
    "peerhold.closed_declined",
    "🚫 <b>{session}</b>: the message from another session was declined, and "
    "the sender was told.",
    note="HTML. peerhold.card_title's card once Decline dropped the message",
    eg={"session": "x1"})
CLOSED_UNCONFIRMED = Msg(
    "peerhold.closed_unconfirmed",
    "<b>{session}</b>: Deliver was pressed, but aipager could not confirm that "
    "Claude received the message. Check the terminal.",
    note="HTML. peerhold.card_title's card when Deliver was tapped and the "
         "question closed, but nothing shows the message reached Claude; the "
         "terminal is Claude Code's own screen on the computer",
    eg={"session": "x1"})
CLOSED_TERMINAL_DELIVERED = Msg(
    "peerhold.closed_terminal_delivered",
    "✅ <b>{session}</b>: the message from another session was delivered from "
    "the terminal.",
    note="HTML. peerhold.card_title's card when someone delivered the message "
         "on the computer (Claude Code's own screen) instead",
    eg={"session": "x1"})
CLOSED_TERMINAL = Msg(
    "peerhold.closed_terminal",
    "<b>{session}</b>: the message from another session was answered in the "
    "terminal.",
    note="HTML. peerhold.card_title's card when someone answered the question on "
         "the computer (Claude Code's own screen) instead, and aipager cannot "
         "tell how",
    eg={"session": "x1"})
CLOSED_COVERED = Msg(
    "peerhold.closed_covered",
    "<b>{session}</b>: another prompt opened on top of the message from another "
    "session. Answer them in the terminal.",
    note="HTML. peerhold.card_title's card when another permission request or "
         "question opened over it; the terminal is Claude Code's own screen",
    eg={"session": "x1"})
CLOSED_ENDED = Msg(
    "peerhold.closed_ended",
    "<b>{session}</b>: the session ended before the message from another session "
    "was answered.",
    note="HTML. peerhold.card_title's card when the session closed first",
    eg={"session": "x1"})
CLOSED_RESTARTED = Msg(
    "peerhold.closed_restarted",
    "<b>{session}</b>: the session was restarted before the message from another "
    "session was answered.",
    note="HTML. peerhold.card_title's card when the session was restarted first",
    eg={"session": "x1"})
TOAST_CLOSED = Msg("toast.peerhold_closed",
                   "This message is no longer waiting for an answer.",
                   note="Pop-up: a button on peerhold.card_title's card tapped after "
                        "the message was answered or the question closed")
TOAST_ANSWERING = Msg("toast.peerhold_answering",
                      "This message is being answered already.",
                      note="Pop-up: a second tap while the first one's answer runs")
TOAST_FAILED = Msg("toast.peerhold_failed",
                   "Couldn't answer it. Try again, or answer it in the terminal.",
                   note="Pop-up: the keys could not be sent, or the question did not "
                        "close after them; the terminal is Claude Code's own screen")
TOAST_DELIVER_TERMINAL = Msg(
    "toast.peerhold_deliver_terminal",
    "Couldn't deliver it from here. Deliver it in the terminal, or tap Decline.",
    note="Pop-up: Deliver was half done (the selection may have moved), so it is "
         "not tried again from the chat; Decline is the card's other button")
TOAST_DELIVERED = Msg("toast.peerhold_delivered", "Delivered to {session}.",
                      note="Pop-up after Deliver: the held message went to the session",
                      eg={"session": "x1"})
TOAST_DECLINED = Msg("toast.peerhold_declined", "Declined in {session}.",
                     note="Pop-up after Decline: the held message was dropped",
                     eg={"session": "x1"})

_OUTCOMES = {
    "delivered": CLOSED_DELIVERED,
    "declined": CLOSED_DECLINED,
    "unconfirmed": CLOSED_UNCONFIRMED,
    "terminal_delivered": CLOSED_TERMINAL_DELIVERED,
    "terminal": CLOSED_TERMINAL,
    "covered": CLOSED_COVERED,
    "ended": CLOSED_ENDED,
    "restarted": CLOSED_RESTARTED,
}

# -- buttons ------------------------------------------------------------------

#: callback verb -> the answer it gives.
_VERBS = {"pdlv": "deliver", "pdcl": "decline"}


def parse_verb(action: str) -> tuple[str, int] | None:
    """``(verb, epoch)`` for a card button's action (``pdlv<N>``,
    ``pdcl<N>``), or None when *action* is not one."""
    for verb in _VERBS:
        if action.startswith(verb):
            rest = action[len(verb):]
            if rest.isascii() and rest.isdigit() and len(rest) <= 12:
                return verb, int(rest)
            return None
    return None


def keyboard(bot: "TelegramBot", chat_id: int, sess, tr=None) -> InlineKeyboardMarkup | None:
    """Deliver and Decline for the held message on record, keyed by its
    opening's epoch. Exactly these two: never an "always" row."""
    from aipager.bot.session_parity import session_cb  # local: import cycle
    cur = sess.term_dialog
    if cur is None or cur.get("kind") != term_dialog.PEER_MESSAGE:
        return None
    tr = tr or i18n.for_chat(chat_id)
    epoch = cur["epoch"]
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(tr.text(BTN_DELIVER),
                             callback_data=session_cb(bot, chat_id, sess, f"pdlv{epoch}")),
        InlineKeyboardButton(tr.text(BTN_DECLINE),
                             callback_data=session_cb(bot, chat_id, sess, f"pdcl{epoch}")),
    ]])


def _sender_line(tr, bot: "TelegramBot", sess, peer: dict) -> str:
    """Who sent it, as far as Claude Code shows it (empty when it shows
    nothing): aipager's name for the session only on a verified pid
    match (:func:`aipager.peer_hold.sender_session`)."""
    from aipager.peer_auth import short_session
    other = peer_hold.sender_session(bot.registry, sess, peer.get("verified_pid"))
    claimed = peer.get("claimed_name") or ""
    if other is not None:
        sender = Command(short_session(other.name))
        if claimed:
            return tr.html(FROM_SESSION_NAMED, sender=sender, claimed=Command(claimed))
        return tr.html(FROM_SESSION, sender=sender)
    if claimed:
        return tr.html(FROM_CLAIMED, claimed=Command(claimed))
    if peer.get("address"):
        return tr.html(FROM_ADDRESS, address=Command(peer["address"]))
    return ""


def card_text(tr, bot: "TelegramBot", sess, peer: dict | None) -> str:
    """The card's text for the held message whose content is *peer*."""
    peer = peer or {}
    parts = [tr.html(CARD_TITLE, session=sess.label)]
    sender = _sender_line(tr, bot, sess, peer)
    if sender:
        parts.append(sender)
    preview = peer.get("preview")
    parts.append(tr.html(PREVIEW, preview=preview) if preview else tr.html(NO_PREVIEW))
    parts.append(tr.html(HINT))
    return "\n\n".join(parts)


# -- content ----------------------------------------------------------------------

async def read_content(sess, cur: dict, *, carry: bool = False) -> dict | None:
    """What the transcript says of the held message of opening *cur*
    (:func:`aipager.peer_hold.find_held`), or, with *carry* (only for an
    opening Claude Code's own Notification named), what a covered held
    message of the same claude left
    (:func:`aipager.term_dialog.carried_peer`), read up to
    :data:`~aipager.peer_hold.PEER_CONTENT_TRIES` times
    :data:`~aipager.peer_hold.PEER_CONTENT_POLL` apart (it may not be on
    disk yet). None when not found or the opening closed meanwhile."""
    from aipager.bot import session_ops  # local: import cycle; its sleep seam
    for i in range(peer_hold.PEER_CONTENT_TRIES):
        if i:
            await session_ops._sleep(peer_hold.PEER_CONTENT_POLL)
        if sess.term_dialog is not cur:
            return None
        carried = (term_dialog.carried_peer(sess, cur, term_dialog._now_mono())
                   if carry else None)
        found = await claude_jobs.off_loop(
            peer_hold.held_or_carried, sess.transcript_path, cur.get("status_at"),
            carried)
        if found is not None:
            return found
    return None


def _last_exchange(sess):
    from aipager.transcript import last_exchange_at
    return last_exchange_at(sess.transcript_path)


# -- cards ----------------------------------------------------------------------

async def ensure_card(bot: "TelegramBot", sess, *, reply_to: int | None = None) -> None:
    """The held message's card in the session's chat, once per opening
    (claimed before the send), as a reply to *reply_to* when given.
    Best-effort."""
    cur = sess.term_dialog
    if (cur is None or cur.get("kind") != term_dialog.PEER_MESSAGE or cur.get("told")
            or bot._app is None):
        return
    cur["told"] = True  # claimed before the send's await
    chat = resolve_chat_id(sess)
    chat_int = resolve_chat_id_int(sess) or 0
    tr = i18n.for_sess(sess)
    kwargs = {"chat_id": chat, "text": card_text(tr, bot, sess, cur.get("peer")),
              "parse_mode": "HTML"}
    markup = keyboard(bot, chat_int, sess, tr)
    if markup is not None:
        kwargs["reply_markup"] = markup
    sent = None
    for reply in ([reply_to, None] if reply_to else [None]):
        try:
            if reply:
                sent = await send_text(bot._app.bot, reply_to_message_id=reply, **kwargs)
            else:
                sent = await send_text(bot._app.bot, **kwargs)
            break
        except Exception:
            log.debug("[%s] held message card not sent (reply to %s)",
                      sess.label, reply, exc_info=True)
    message_id = getattr(sent, "message_id", None)
    if not isinstance(message_id, int):
        return
    card = (chat_int or chat, message_id)
    log.info("[%s] held message card sent", sess.label)
    if sess.term_dialog is cur:
        cur["card"] = card
        cur["card_kind"] = "card"
        return
    # It closed while the card went out: queued for closing (the bot closes
    # the queue after every event).
    sess.term_dialog_closing.append(term_dialog.closing_record(
        {**cur, "card": card, "card_kind": "card"},
        "ended" if sess.status is Status.GONE else "terminal"))


async def _recognise(sess, cur: dict, content: dict | None) -> bool:
    """Make opening *cur* the held message (with *content*, else what the
    transcript says, or what a covered held message left: only
    :func:`on_notice` calls this, for an opening Claude Code's own
    Notification or a held line timed to it named). True when it is one
    now."""
    if cur.get("kind") == term_dialog.PEER_MESSAGE:
        return True
    if not isinstance(content, dict):
        content = await read_content(sess, cur, carry=True)
    if sess.term_dialog is not cur:
        return False
    term_dialog.mark_peer(sess, cur, content or {})
    return True


async def on_notice(bot: "TelegramBot", sess, context: dict) -> None:
    """Claude Code's Notification for a held message (or the monitor's late
    look found its transcript line, ``context["content"]``): the opening
    on record becomes the held message and its card goes out. When no
    permission dialog no hook tells of is on record (one a hook told of
    is open above it), nothing is sent."""
    cur = sess.term_dialog
    if cur is None:
        entry = await term_dialog.fresh_record(sess)
        term_dialog.observe(sess, entry, complete=False,
                            now_mono=term_dialog._now_mono(),
                            now_wall=term_dialog._now_wall(),
                            last_exchange_wall=lambda: _last_exchange(sess))
        cur = sess.term_dialog
    if cur is None or cur.get("kind") not in term_dialog.MID_TURN_KINDS:
        log.info("[%s] held message notice: no such dialog on record, no card",
                 sess.label)
        return
    if await _recognise(sess, cur, (context or {}).get("content")):
        await ensure_card(bot, sess)


async def on_message_held(bot: "TelegramBot", update, sess) -> bool:
    """A message was held for an opening of a permission dialog no hook
    tells of: when the transcript shows it is the held message (a held
    line timed to it; never what a covered one left, which is no evidence
    that this dialog is one), its card goes out now (as a reply to that message when it came from the
    session's chat). True: the per-person "answer it first" notice goes
    out (under the card when there is one)."""
    cur = sess.term_dialog
    if cur is None:
        return False
    if cur.get("kind") == term_dialog.PERMISSION_UNKNOWN:
        content = await read_content(sess, cur)
        if content is None or sess.term_dialog is not cur:
            return True
        term_dialog.mark_peer(sess, cur, content)
    reply_to = None
    message = getattr(update, "message", None)
    if calling_chat_id(update) == resolve_chat_id_int(sess) and message is not None:
        reply_to = getattr(message, "message_id", None)
    await ensure_card(bot, sess, reply_to=reply_to if isinstance(reply_to, int) else None)
    return True


async def resend(bot: "TelegramBot", chat: int, sess) -> str:
    """The Mini App's "Answer in chat" (and the pinned bar's Answer) for a
    held message: a fresh copy of its card, with the same opening's
    buttons, in *chat*; closed with the card. Returns a ``RESEND_*`` code
    of :mod:`aipager.bot.dashboard`."""
    from aipager.bot.dashboard import (  # local: import cycle
        RESEND_BUSY, RESEND_DROPPED, RESEND_NOT_WAITING, RESEND_SENT,
    )
    cur = sess.term_dialog
    if not term_dialog.peer_waiting(sess) or bot._app is None:
        return RESEND_NOT_WAITING
    tr = i18n.for_chat(chat)
    msg = await send_text(bot._app.bot, chat, card_text(tr, bot, sess, cur.get("peer")),
                          parse_mode="HTML", reply_markup=keyboard(bot, chat, sess, tr))
    if msg is SKIPPED:
        return RESEND_BUSY
    if msg is MUTED or msg is None:
        return RESEND_DROPPED
    msg_id = getattr(msg, "message_id", None)
    if not isinstance(msg_id, int):
        return RESEND_DROPPED
    bot.registry.track_message(msg_id, sess.name, chat)
    if sess.term_dialog is cur:
        cur.setdefault("copies", []).append((chat, msg_id))
    else:
        sess.term_dialog_closing.append(term_dialog.closing_record(
            {**cur, "card": (chat, msg_id), "card_kind": "card", "copies": []},
            "terminal"))
    return RESEND_SENT


# -- closing --------------------------------------------------------------------------

async def _confirmed(sess, status_at) -> bool:
    """Whether the transcript shows the held message went to Claude
    (:func:`aipager.peer_hold.find_released`), looked for up to
    :data:`~aipager.peer_hold.PEER_CONFIRM_TRIES` times."""
    from aipager.bot import session_ops  # local: import cycle; its sleep seam
    for i in range(peer_hold.PEER_CONFIRM_TRIES):
        if i:
            await session_ops._sleep(peer_hold.PEER_CONFIRM_POLL)
        if await claude_jobs.off_loop(peer_hold.find_released, sess.transcript_path,
                                      status_at):
            return True
    return False


async def outcome_of(sess, rec: dict) -> str:
    """What a closed held message's card says: Deliver is "delivered" only
    once the transcript confirms it, and a close aipager did not cause is
    "delivered from the terminal" only then."""
    outcome = rec.get("outcome") or "terminal"
    if outcome == "delivered":
        return "delivered" if await _confirmed(sess, rec.get("status_at")) else "unconfirmed"
    if outcome == "terminal":
        return ("terminal_delivered" if await _confirmed(sess, rec.get("status_at"))
                else "terminal")
    return outcome if outcome in _OUTCOMES else "terminal"


async def close_record(bot: "TelegramBot", sess, rec: dict) -> None:
    """Show a closed held message's card (and its resent copies) closed:
    its outcome, no buttons. Best-effort."""
    if bot._app is None:
        return
    outcome = await outcome_of(sess, rec)
    log.info("[%s] held message card closed: %s", sess.label, outcome)
    text = i18n.for_sess(sess).html(_OUTCOMES[outcome], session=sess.label)
    targets = [rec.get("card")] + list(rec.get("copies") or [])
    for target in targets:
        if not target:
            continue
        chat_id, message_id = target
        try:
            await edit_text_at(bot._app.bot, chat_id=chat_id, message_id=message_id,
                               text=text, parse_mode="HTML", reply_markup=None)
        except Exception:
            log.debug("[%s] could not close a held message card", sess.label,
                      exc_info=True)


def spawn_close(bot: "TelegramBot", sess, rec: dict) -> None:
    """:func:`close_record` as its own task: it may wait for the
    transcript, and the monitor's scan must not."""
    task = _spawn(close_record(bot, sess, rec))
    _CLOSING.add(task)
    task.add_done_callback(_CLOSING.discard)


# -- taps -------------------------------------------------------------------------

def _live(sess, cur: dict) -> bool:
    return (sess.term_dialog is cur and cur.get("kind") == term_dialog.PEER_MESSAGE
            and sess.status in (Status.IDLE, Status.BUSY)
            and not sess.relaunch_in_flight)


async def _on_record(sess, cur: dict) -> bool:
    """Whether *cur* is still the held message on record and Claude Code's
    record, read now, still shows that opening (whatever it waits for)."""
    if not _live(sess, cur):
        return False
    entry = await term_dialog.fresh_record(sess)
    return _live(sess, cur) and term_dialog.same_opening(sess, entry)


async def _still_open(sess, cur: dict) -> bool:
    """Whether *cur* is still the held message on record and Claude Code's
    record, read now, still shows that permission dialog, with the session
    idle or in a turn (not waiting on a hook-told prompt, not ended):
    asked under the write lock right before each key."""
    if not _live(sess, cur):
        return False
    entry = await term_dialog.fresh_record(sess)
    return (_live(sess, cur) and term_dialog.same_opening(sess, entry)
            and entry.get("waitingFor") == term_dialog.PERMISSION_PROMPT)


def _audit(bot: "TelegramBot", sess, cur: dict, answer: str, user_id, chat_id) -> None:
    """The audit record of an answer from the card. Best-effort."""
    try:
        from aipager import audit as audit_mod
        member = bot._driver_user_by_id(user_id, chat_id=bot._attribution_chat(sess, chat_id))
        actor = member if member is not None and member.id != 0 else None
        audit_mod.append(
            session=sess.name, label=sess.label,
            action="deliver_peer_message" if answer == "deliver" else "decline_peer_message",
            tool="", summary=(cur.get("peer") or {}).get("claimed_name") or "",
            user_id=actor.id if actor else None,
            username=actor.label if actor else "",
            scope_label=bot._scope_label(sess.scope_chat_id),
            scope_chat_id=sess.scope_chat_id or None,
            denied=(answer == "decline"),
            via="peer_hold_card",
        )
    except Exception:
        log.debug("[%s] held message answer not audited", sess.label, exc_info=True)


async def handle_tap(bot: "TelegramBot", update, query, sess, verb: str, epoch: int,
                     chat_id, user_id, shared, person) -> None:
    """A tap on the held message card's Deliver or Decline (the tap gate
    has passed it: APPROVE, as for Allow and Deny). Acts only on the
    opening the card was shown for, only once at a time; a Deliver whose
    keys went in only partly is not tried again (the selection may have
    moved)."""
    from aipager.bot.session_parity import _drop_keyboard  # local: import cycle
    cur = sess.term_dialog
    if (cur is None or cur.get("epoch") != epoch
            or cur.get("kind") != term_dialog.PEER_MESSAGE or verb not in _VERBS):
        await bot._safe_answer(query, person.text(TOAST_CLOSED))
        await _drop_keyboard(query)
        return
    if cur.get("answering"):
        await bot._safe_answer(query, person.text(TOAST_ANSWERING))
        return
    if verb == "pdlv" and cur.get("deliver_partial"):
        await bot._safe_answer(query, person.text(TOAST_DELIVER_TERMINAL))
        return
    cur["answering"] = True  # claimed with no await since the checks
    try:
        await _answer(bot, query, sess, cur, verb, user_id, chat_id, person)
    finally:
        cur["answering"] = False


async def _answer(bot: "TelegramBot", query, sess, cur: dict, verb: str, user_id,
                  chat_id, person) -> None:
    from aipager.bot import resume_dialog  # local: import cycle
    from aipager.bot.session_parity import _drop_keyboard  # local: import cycle
    answer = _VERBS[verb]
    cur["answer"] = answer      # what its close says (term_dialog.close)

    async def still_open() -> bool:
        return await _still_open(sess, cur)

    if answer == "decline":
        # Escape declines whichever row has focus (live, 2.1.328).
        sent = 1 if await inject.press_key_in_dialog(sess.name, "Escape", still_open) else 0
        want = 1
    else:
        # Deny is focused when the dialog draws: Down, then Enter.
        sent = await inject.press_keys_in_dialog(sess.name, ("Down", "Enter"), still_open)
        want = 2
    if sent < want:
        cur["answer"] = ""
        partial = answer == "deliver" and sent > 0
        if partial:
            cur["deliver_partial"] = True
        if sess.term_dialog is cur and await _on_record(sess, cur):
            await bot._safe_answer(query, person.text(
                TOAST_DELIVER_TERMINAL if partial else TOAST_FAILED))
            return
        if sess.term_dialog is cur:
            # Gone from the record: taken in, so the next typing goes through.
            entry = await term_dialog.fresh_record(sess)
            if entry is not None:
                term_dialog.observe(sess, entry, complete=True,
                                    now_mono=term_dialog._now_mono(),
                                    now_wall=term_dialog._now_wall(),
                                    last_exchange_wall=lambda: _last_exchange(sess))
        await bot._safe_answer(query, person.text(TOAST_CLOSED))
        await _drop_keyboard(query)
        await resume_dialog.close_cards(bot, sess)
        return
    log.info("[%s] held message answered: %s", sess.label, answer)
    if not await resume_dialog._wait_closed(sess, cur):
        # The keys went in and the dialog is still up: not claimed as this
        # answer (its close then says what the transcript shows), and a
        # Deliver is not pressed again.
        cur["answer"] = ""
        if answer == "deliver":
            cur["deliver_partial"] = True
        await bot._safe_answer(query, person.text(TOAST_FAILED))
        return
    _audit(bot, sess, cur, answer, user_id, chat_id)
    await bot._safe_answer(query, person.text(
        TOAST_DELIVERED if answer == "deliver" else TOAST_DECLINED, session=sess.label))
    await resume_dialog.close_cards(bot, sess)
