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
permission prompt, and the time that dialog opened):

- in Auto the dialog draws once the hook is done, so none was up when the
  answer went to the hook, and one that opens after it is this one's;
- a dialog that was up already is taken for this one's only when it opened
  as the prompt arrived (Claude Code draws some asks beside their hook, an
  ask rule's for one) or as its hook gave up (:func:`_belongs`): a message
  from another session that Claude Code holds writes the same record, and
  its focused row declines it;
- no other open prompt can have put it there: each of the others still
  waits on its own hook and did not arrive just then (:func:`_others_quiet`).

The Enter goes out only while the record still shows that same opening
(the same time), looked at again under the session's write lock right
before the write. No readable record: no Enter.

"Allowed" needs evidence: the call ran (its PostToolUse), or the dialog
went away after the Enter, or a dialog drawn beside the hook went away on
the hook's answer. Anything else is said as what it is.

What this cannot see: a dialog that Claude Code draws on top of this one in
the 2 seconds before the Enter without a new time in its record, and told
of by no hook (another session's held message in that very moment). The
Enter would decline that message.

It takes about 2 seconds with Claude Code 2.1.358. Every wait here is
bounded (:data:`APPEAR_SECONDS`, :data:`SETTLE_SECONDS`,
:data:`LEAVE_SECONDS`); with the terminal's write lock and its write the
worst case is about 15 seconds, in which other Telegram updates queue.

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

#: The hook's answer was enough: the call ran, or the dialog drawn beside
#: the hook went away.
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
#: within 0.05 s; the margin is for a loaded machine.
APPEAR_SECONDS = 5.0
#: How long the call's own end may take to be told once the dialog went
#: away with no key from here.
RAN_SECONDS = 1.5
#: A dialog opened as a prompt arrived (or its hook gave up) when the two
#: are this close: the record and the hook each lag the draw a little.
SAME_MOMENT_SECONDS = 1.5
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
    mode = _order(perm).get("mode")
    return mode == "auto" or not mode


def _opening(entry) -> float | None:
    """When the permission dialog on Claude Code's record opened, or None
    when the record shows none."""
    return term_dialog.permission_waiting_since(entry, 0.0)


def _readable(entry) -> bool:
    return isinstance(entry, dict) and bool(entry.get("status"))


def _wall(mono: object) -> float | None:
    """A monotonic stamp as wall-clock seconds, None for no stamp."""
    if isinstance(mono, bool) or not isinstance(mono, (int, float)) or mono <= 0:
        return None
    return _now_wall() - (_now_mono() - mono)


def _order(perm) -> dict:
    info = perm.get("tool_info")
    order = info.get("order") if isinstance(info, dict) else None
    return order if isinstance(order, dict) else {}


def _near(opened: float, at: float | None) -> bool:
    return at is not None and abs(opened - at) <= SAME_MOMENT_SECONDS


def _asked_at(perm) -> float | None:
    """When *perm*'s question arrived (wall clock): its order's stamp, or
    for one a restart brought back the time it was shown."""
    order = _order(perm)
    if order:
        return _wall(order.get("arrived"))
    shown = perm.get("shown_wall")
    if isinstance(shown, bool) or not isinstance(shown, (int, float)):
        return None
    return float(shown)


def _beside(perm, opened: float) -> bool:
    """Whether the dialog that opened at *opened* came as *perm* arrived."""
    return _near(opened, _asked_at(perm))


def _belongs(sess, perm, opened: float) -> bool:
    """Whether a dialog that was up before this tap is *perm*'s: it opened
    as the prompt arrived, as its hook gave up, or it is the one an earlier
    Allow here already met. A prompt a restart brought back has no such
    stamps, only when it was shown: its dialog came at most one hook's
    wait later."""
    if term_dialog.peer_waiting(sess) or sess.term_dialog_covered:
        return False  # a held message is, or was, up beside it
    if perm.get("risky_opened") == opened:
        return True
    order = _order(perm)
    if order:
        return _beside(perm, opened) or _near(opened, _wall(order.get("timed_out_at")))
    asked = _asked_at(perm)
    return asked is not None and (-SAME_MOMENT_SECONDS <= opened - asked
                                  <= prompt_stack.REPLY_DEADLINE + SAME_MOMENT_SECONDS)


def _others_quiet(sess, perm, opened: float | None = None) -> bool:
    """Whether no other open prompt can have a dialog on screen now or
    soon: each still waits on its own hook, for :data:`OTHER_HOOK_MARGIN`
    more at least, and none arrived as the dialog at *opened* did (it could
    be its own, drawn beside its hook)."""
    now = _now_mono()
    for other in sess.open_prompts():
        if other is perm:
            continue
        order = _order(other)
        arrived = order.get("arrived")
        if (not isinstance(other.get("hook_reply"), dict) or order.get("timed_out_at")
                or _wall(arrived) is None):
            return False
        if now > arrived + prompt_stack.REPLY_DEADLINE - OTHER_HOOK_MARGIN:
            return False
        if opened is not None and _beside(other, opened):
            return False
    return True


def still_listed(sess, perm) -> bool:
    """Whether *perm* is still one of the session's open prompts."""
    return sess.prompt_record_of(perm) != (None, None)


async def answer_hook(sess, perm, send) -> str | None:
    """Give the hook that waits on *perm* its allow (*send*, awaited, True
    when it went out) and see it through (an outcome above). None: the hook
    took nothing, so the caller goes on as for one whose wait is over."""
    before = _opening(await _record(sess))
    beside = before is not None and _belongs(sess, perm, before) and _beside(perm, before)
    if before is not None and not beside:
        asked = _asked_at(perm)
        if asked is not None and _now_wall() > asked + prompt_stack.REPLY_DEADLINE:
            # The hook's wait is over and aipager was not told (a lost
            # datagram, a restart): its dialog came when the wait ended.
            perm["hook_reply"] = None
            order = _order(perm)
            if order:
                order["timed_out_at"] = order["arrived"] + prompt_stack.REPLY_DEADLINE
            return None
        return ORDER  # another dialog is up, this one's would not be told apart
    if not beside and not _others_quiet(sess, perm):
        return ORDER
    reply = perm.get("hook_reply")
    perm["hook_reply"] = None  # one decision per parked hook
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
        if beside and _readable(entry) and opened != before:
            return TAKEN  # up beside the hook, gone on its answer
        if opened is not None:
            # One drawn beside the hook may be closing right now: never
            # typed into before the settle time has passed since the answer.
            return await _press(sess, perm, opened, not_before=answered + SETTLE_SECONDS,
                                beside=beside)
        if _now_mono() - answered >= APPEAR_SECONDS:
            return UNSEEN
        await _sleep(POLL_SECONDS)


async def answer_dialog(sess, perm, started) -> str:
    """Answer *perm*'s dialog, whose hook waits no more. The caller made
    sure keys can only reach this prompt (``keys_verdict``). *started* is
    awaited once it is known that there is something to answer."""
    entry = await _record(sess)
    opened = _opening(entry)
    if opened is None:
        return GONE if _readable(entry) else UNSEEN
    if not _belongs(sess, perm, opened):
        return ORDER
    await started()
    return await _press(sess, perm, opened, not_before=0.0, beside=False)


async def _ran_or(sess, perm, otherwise: str) -> str:
    """The dialog went away with no key from here: TAKEN when the call's
    own end says it ran, *otherwise* when nothing does (it may have been
    answered with No in the terminal)."""
    until = _now_mono() + RAN_SECONDS
    while not perm.get("ran"):
        if _now_mono() >= until or not still_listed(sess, perm):
            return TAKEN if perm.get("ran") else otherwise
        await _sleep(POLL_SECONDS)
    return TAKEN


async def _press(sess, perm, opened: float, *, not_before: float, beside: bool) -> str:
    """One Enter into the dialog that opened at *opened* (wall clock), once
    it has settled. *beside*: it was up beside the hook when the hook was
    answered, so going away without a key means the answer was taken."""
    perm["risky_opened"] = opened

    async def same() -> bool:
        return _opening(await _record(sess)) == opened

    async def may_press() -> bool:
        return (still_listed(sess, perm) and not perm.get("ran")
                and _others_quiet(sess, perm, opened) and await same())

    async def vanished() -> str:
        return TAKEN if beside and still_listed(sess, perm) else await _ran_or(sess, perm, GONE)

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
            return await vanished()
        await _sleep(POLL_SECONDS)
    if not await inject.press_key_in_dialog(sess.name, "Enter", may_press):
        if perm.get("ran"):
            return TAKEN
        entry = await _record(sess)
        if not _readable(entry):
            return UNSEEN
        return OPEN if _opening(entry) == opened else await vanished()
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
