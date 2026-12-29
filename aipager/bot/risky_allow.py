"""An Allow tapped on Claude Code's risky-removal question in Auto (roadmap 8.156).

In Auto, Claude Code (2.1.358) does not take a PermissionRequest hook's
"allow" for a dangerous ``rm`` / ``rmdir`` ("a hook can't answer this
ask"): it draws its own dialog right after the hook's answer (live: 0.04 s
later, ``1. Yes`` focused, ``2. No``) and refuses the call by itself after
2 minutes. Its "deny" is taken, and so is an allow in Full access. So in
Auto a tapped Allow goes to the hook first and, when the dialog comes all
the same, one Enter answers that dialog: its plain, one-time "Yes".

aipager cannot see the terminal. What ties the Enter to this very question
is Claude Code's own session record (``status`` waiting, ``waitingFor`` a
permission prompt, and the time it opened):

- no dialog was up when the answer went to the hook, one is up after it,
  and no other open prompt can have put it there (each of the others still
  waits on its own hook, :func:`_others_quiet`), or
- the hook's own wait was over already, and the prompt is the only one
  that keys can reach (the caller's ``keys_verdict``).

The Enter goes out only while the record still shows that same opening
(the same time), looked at again under the session's write lock right
before the write. No readable record: no Enter. "Allowed" is reported only
when the call ran, or the dialog went away after the Enter, or none came
at all (a Claude Code that takes the hook's answer).

Never raises.
"""

from __future__ import annotations

import asyncio
import logging
import time

from aipager import prompt_stack, rm_countdown, term_dialog
from aipager.dtach import inject

log = logging.getLogger(__name__)

# -- outcomes ------------------------------------------------------------------

#: The hook's answer was enough: the call ran, or no dialog came.
TAKEN = "taken"
#: The Enter answered the dialog: it went away, or the call ran.
TYPED = "typed"
#: The dialog is still up: nothing was allowed.
OPEN = "open"
#: Claude Code does not show the question (any more); nothing was typed.
GONE = "gone"
#: Another prompt's dialog may be the one on screen; nothing was sent.
ORDER = "order"
#: Claude Code's record says nothing readable: not known, nothing more typed.
UNSEEN = "unseen"

ALLOWED = frozenset({TAKEN, TYPED})

# -- times (seconds) -------------------------------------------------------------

#: How long after the hook's answer the dialog may still come. Live it came
#: within 0.05 s; the margin is for a loaded machine. Only a Claude Code
#: that took the answer, for a call that runs longer, waits this out.
APPEAR_SECONDS = 3.0
#: How long the dialog has been up before the Enter: a freshly drawn dialog
#: ignores a key for a moment.
SETTLE_SECONDS = prompt_stack.DIALOG_SETTLE
#: How long after the Enter the dialog may take to go away.
LEAVE_SECONDS = 3.0
POLL_SECONDS = 0.05
#: Another prompt's hook must have at least this long left to wait, or its
#: dialog could come up under the Enter.
OTHER_HOOK_MARGIN = 3.0

# -- seams (tests replace these, never ``time`` or ``asyncio`` themselves) -----------

_record = term_dialog.fresh_record
_now_mono = time.monotonic
_now_wall = time.time
_sleep = asyncio.sleep


def applies(perm) -> bool:
    """Whether open prompt *perm* is Claude's own risky-removal question
    in Auto. One a restart brought back does not say its mode: it counts
    too (its hook is gone, so it is answered by a key, checked here)."""
    if rm_countdown.clock_of(perm) is None:
        return False
    info = perm.get("tool_info")
    order = info.get("order") if isinstance(info, dict) else None
    mode = order.get("mode") if isinstance(order, dict) else None
    return mode == "auto" or not mode


def _opening(entry) -> float | None:
    """When the permission dialog on Claude Code's record opened, or None
    when the record shows none."""
    return term_dialog.permission_waiting_since(entry, 0.0)


def _readable(entry) -> bool:
    return isinstance(entry, dict) and bool(entry.get("status"))


def _others_quiet(sess, perm) -> bool:
    """Whether no other open prompt can have a dialog on screen now or
    soon: each still waits on its own hook, for :data:`OTHER_HOOK_MARGIN`
    more at least."""
    now = _now_mono()
    for other in sess.open_prompts():
        if other is perm:
            continue
        info = other.get("tool_info")
        order = info.get("order") if isinstance(info, dict) else None
        if not isinstance(other.get("hook_reply"), dict) or not isinstance(order, dict):
            return False
        arrived = order.get("arrived")
        if isinstance(arrived, bool) or not isinstance(arrived, (int, float)):
            return False
        if order.get("timed_out_at"):
            return False
        if now > arrived + prompt_stack.REPLY_DEADLINE - OTHER_HOOK_MARGIN:
            return False
    return True


def still_listed(sess, perm) -> bool:
    """Whether *perm* is still one of the session's open prompts."""
    return sess.prompt_record_of(perm) != (None, None)


async def answer_hook(sess, perm, send) -> str | None:
    """Give the hook that waits on *perm* its allow (*send*, awaited, True
    when it went out) and see it through (an outcome above). None: the hook took
    nothing, so the caller goes on as for one whose wait is over."""
    before = await _record(sess)
    if not _others_quiet(sess, perm):
        return ORDER
    if _opening(before) is not None and len(sess.open_prompts()) > 1:
        return ORDER  # whose dialog that is, is not known
    reply = perm.get("hook_reply")
    perm["hook_reply"] = None  # one decision per parked hook, taken before any wait
    if not await send(reply):
        return None
    answered = _now_mono()
    while True:
        if perm.get("ran"):
            return TAKEN
        if not still_listed(sess, perm):
            return GONE
        entry = await _record(sess)
        opened = _opening(entry)
        if opened is not None:
            # Drawn beside the hook (an older Claude Code), it may be
            # closing right now: never typed into before the same settle
            # time has passed since the answer.
            return await _press(sess, perm, opened, not_before=answered + SETTLE_SECONDS,
                                vanished=TAKEN)
        if _now_mono() - answered >= APPEAR_SECONDS:
            return TAKEN if _readable(entry) else UNSEEN
        await _sleep(POLL_SECONDS)


async def answer_dialog(sess, perm) -> str:
    """Answer *perm*'s dialog, whose hook waits no more. The caller made
    sure keys can only reach this prompt (``keys_verdict``)."""
    entry = await _record(sess)
    opened = _opening(entry)
    if opened is None:
        return GONE if _readable(entry) else UNSEEN
    return await _press(sess, perm, opened, not_before=0.0, vanished=GONE)


async def _press(sess, perm, opened: float, *, not_before: float, vanished: str) -> str:
    """One Enter into the dialog that opened at *opened* (wall clock), once
    it has settled. *vanished*: the outcome when it goes away before any
    key."""
    async def same() -> bool:
        return _opening(await _record(sess)) == opened

    async def may_press() -> bool:
        return (still_listed(sess, perm) and not perm.get("ran")
                and _others_quiet(sess, perm) and await same())

    settled = _now_mono() + min(SETTLE_SECONDS,
                                max(0.0, opened + SETTLE_SECONDS - _now_wall()))
    settled = max(settled, not_before)
    while _now_mono() < settled:
        if perm.get("ran"):
            return TAKEN
        if not still_listed(sess, perm):
            return GONE
        entry = await _record(sess)
        if _readable(entry) and _opening(entry) != opened:
            return vanished
        await _sleep(POLL_SECONDS)
    if not await inject.press_key_in_dialog(sess.name, "Enter", may_press):
        if perm.get("ran"):
            return TAKEN
        entry = await _record(sess)
        if not _readable(entry):
            return UNSEEN
        if _opening(entry) != opened:
            return vanished if still_listed(sess, perm) else GONE
        return OPEN
    pressed = _now_mono()
    while True:
        if perm.get("ran"):
            return TYPED
        entry = await _record(sess)
        if _readable(entry) and _opening(entry) != opened:
            return TYPED
        if _now_mono() - pressed >= LEAVE_SECONDS:
            return OPEN if _readable(entry) else UNSEEN
        await _sleep(POLL_SECONDS)
