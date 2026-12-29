"""A project whose settings switch aipager's safety check off (batch s6b).

One variable in a project's ``env`` can keep aipager's hook from answering
(:func:`aipager.hook_guard.env_traps`), and Claude Code gives hooks a changed
``env`` within seconds, in the middle of a turn too (measured with 2.1.358). The hook cannot say so any more, so the daemon looks
at the two files itself and closes the session. No restart button: a start
in that folder is refused until the variable is gone.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from aipager.i18n import Msg

if TYPE_CHECKING:  # pragma: no cover
    from aipager.state import TrackedSession

log = logging.getLogger(__name__)

CLOSED = Msg(
    "envtrap.closed",
    "The project's Claude Code settings now set {names} in {session}. That switches aipager's "
    "safety check off, so I closed the session. Take it out of env in .claude/settings.json or "
    ".claude/settings.local.json before you start the session again.",
    note="{names}: names of environment variables. env and the file names are never translated",
    eg={"names": "LD_SHOW_AUXV", "session": "api"})


async def close_for_env(owner, sess: "TrackedSession", names: list[str]) -> bool:
    """Close *sess* because its project now sets the variables *names*, and
    tell its chat once it is closed. The session is left GONE, not removed,
    so it can be resumed later. False when it still runs: the monitor's
    next look tries again."""
    from aipager import i18n
    from aipager.bot.transport import resolve_chat_id, send_text
    from aipager.dtach import inject
    log.error("[%s] the project's settings set %s in env, which switches aipager's safety "
              "check off: closing the session", sess.label, ", ".join(names))
    if sess.parked_job:
        from aipager import claude_jobs
        try:
            await claude_jobs.run_claude(["stop", sess.parked_job], claude_jobs.STOP_TIMEOUT)
        except Exception:  # noqa: BLE001 - the session itself must still go
            log.warning("[%s] could not stop its background job", sess.label, exc_info=True)
    try:
        async with sess.animate_lock:
            owner._cancel_lazy_card(sess)
            sess.close_turn()
        owner._stop_animation(sess)
    except Exception:  # noqa: BLE001 - the end itself must happen
        log.debug("[%s] could not settle the card", sess.label, exc_info=True)
    if sess.claude_session_id:       # its own notice below, not "session ended"
        owner.registry.killed_sessions[sess.claude_session_id] = time.monotonic()
    if not await inject.kill_session(sess.name):
        log.warning("[%s] the session did not end; trying again", sess.label)
        return False
    text = i18n.for_sess(sess).html(CLOSED, session=sess.label, names=", ".join(names))
    try:
        await send_text(owner._app.bot, chat_id=resolve_chat_id(sess), text=text,
                        parse_mode="HTML")
    except Exception:  # noqa: BLE001 - it is closed either way
        log.warning("[%s] could not tell the chat", sess.label, exc_info=True)
    return True
