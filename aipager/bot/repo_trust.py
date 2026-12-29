"""Claude Code's "Trust this repository?", asked in the chat (batch s6b).

A session in a subfolder or a linked worktree of a git repository does not
come up while Claude Code does not trust the repository itself: it asks in
its terminal, where nobody answers, and the first message would say "No,
exit". aipager trusts the folder a person starts a session in, but the
repository is more than that folder: the hooks in its root's
``settings.local.json`` run in the session, and every folder in it is
trusted from then on. So the launch is refused
(``inject.repository_question``) and an admin decides here. The session is
not started by the tap: the person starts it again as before.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from aipager import i18n
from aipager.bot.transport import send_text
from aipager.dtach.inject import RepositoryQuestion
from aipager.i18n import Msg

if TYPE_CHECKING:
    from aipager.bot.core import TelegramBot

log = logging.getLogger(__name__)

ASK = Msg(
    "repotrust.ask",
    "❓ Do you trust the git repository <b>{repo}</b>? Claude Code asks this before it starts "
    "in a part of it. A yes covers the whole repository: its settings, hooks and tool servers "
    "can then run programs on this computer without asking.",
    note="HTML. A card with one button (repotrust.btn_yes). {repo}: a folder's name",
    eg={"repo": "shop"})
ASK_HOME = Msg(
    "repotrust.ask_home",
    "❓ The folder is part of the git repository <b>{repo}</b>, which holds your home folder. "
    "aipager does not trust that for you. Run claude there once in a terminal and answer its "
    "question.",
    note="HTML. claude: the command, never translated", eg={"repo": "home"})
BTN_YES = Msg("repotrust.btn_yes", "Yes, trust it", note="Button under repotrust.ask")
DONE = Msg("repotrust.done",
           "✅ Claude Code now trusts the repository <b>{repo}</b>. Start the session again.",
           note="HTML. repotrust.ask's card after the button", eg={"repo": "shop"})
TOAST_ADMIN = Msg("toast.repotrust_admin", "Only an admin can answer this.",
                  note="Pop-up: the button was tapped by a person who is no admin")
TOAST_GONE = Msg("toast.repotrust_gone", "This question is over. Start the session again.",
                 note="Pop-up: aipager restarted since, or it was answered")
TOAST_FAILED = Msg("toast.repotrust_failed",
                   "Couldn't write the answer. Run claude there once in a terminal.",
                   note="Pop-up. claude: the command, never translated")

#: ``token -> root`` of the questions asked, the newest :data:`_KEPT`.
_ASKED: dict[int, str] = {}
_KEPT = 50
_next = 0


async def offer(bot: "TelegramBot", chat_id: int | None, err) -> None:
    """The card for a launch that stopped at *err*, when it is this
    question; nothing for any other. Never raises."""
    if not isinstance(err, RepositoryQuestion) or not chat_id or bot._app is None:
        return
    global _next
    from aipager import safety
    tr, repo = i18n.for_chat(chat_id), os.path.basename(err.root) or err.root
    markup = None
    if safety.holds_home_folder(err.root):
        text = tr.html(ASK_HOME, repo=repo)
    else:
        _next += 1
        _ASKED[_next] = err.root
        while len(_ASKED) > _KEPT:
            _ASKED.pop(next(iter(_ASKED)))
        text = tr.html(ASK, repo=repo)
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(
            tr.text(BTN_YES), callback_data=f"_:trepo{_next}")]])
    try:
        await send_text(bot._app.bot, chat_id=chat_id, text=text, parse_mode="HTML",
                        reply_markup=markup)
    except Exception:
        log.warning("the repository question was not sent", exc_info=True)


async def handle_callback(bot: "TelegramBot", update, query, session_name: str,
                          action: str) -> bool:
    """True iff this is a ``_:trepo<n>`` tap (handled here)."""
    number = action.removeprefix("trepo")
    if session_name != "_" or number == action or not (number.isascii() and number.isdigit()):
        return False
    from aipager.bot.session_parity import _drop_keyboard, _edit  # local: import cycle
    from aipager.bot.transport import calling_chat_id
    person = i18n.for_person(update)
    chat_id = calling_chat_id(update)
    user_id = getattr(getattr(query, "from_user", None), "id", None)
    if not bot._is_admin_user(user_id, chat_id):
        await bot._safe_answer(query, person.text(TOAST_ADMIN), show_alert=True)
        return True
    root = _ASKED.get(int(number))
    if root is None:
        await bot._safe_answer(query, person.text(TOAST_GONE))
        await _drop_keyboard(query)
        return True
    from aipager import claude_bootstrap
    try:
        done = await asyncio.to_thread(claude_bootstrap.trust_repository, root)
    except Exception:
        log.warning("could not trust the repository %s", root, exc_info=True)
        done = False
    if not done:
        await bot._safe_answer(query, person.text(TOAST_FAILED), show_alert=True)
        return True
    _ASKED.pop(int(number), None)
    log.info("the repository %s is trusted now (tapped by %s)", root, user_id)
    await bot._safe_answer(query)
    await _edit(query, i18n.for_update(update).html(
        DONE, repo=os.path.basename(root) or root), None)
    return True
