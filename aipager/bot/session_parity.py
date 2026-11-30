"""Chat-side session parity: restart/rename/delete/diff commands, the
per-session "⋮" menu, and per-session preferences.

Stream B of design.md ("Sync Telegram commands with the Mini App"). Owns
this one module in full — see ``research/ship/sync-commands-with-mini-app/
entrypoints.md`` for the binding function-name / callback-data contract a
black-box Tester exercises. Everything not named in that document (every
``_``-prefixed helper below) is an internal implementation detail.

Design constraints this module is written to (see design.md Alternatives
+ Non-negotiable orchestrator rules):

- No module-level mutable state. The per-chat rename capture lives on a
  lazily-initialised ``TelegramBot`` instance attribute
  (``bot._rename_pending``), created via a ``getattr``/``setattr`` guard
  rather than a ``core.py`` edit — a module dict would leak across pytest
  tests that build a fresh ``TelegramBot`` per test; an instance
  attribute dies with the instance. The per-chat session index
  (``bot._session_pref_index``) is set the same way, but to the bot's
  registry's own ``button_index``: persisted with the sessions since
  roadmap 8.103, so it outlives a restart on purpose.
- Every session-scoped write (restart, rename, delete, and a per-session
  preference set/clear) is gated by ``bot._can_prompt_user`` at the exact
  moment of the mutating tap/text — not only when the surface offering it
  was drawn. Destructive actions (restart, delete) re-check the gate at
  BOTH the "show confirm" step and the "confirm" step independently,
  since the two taps can be arbitrarily far apart in time.
- A stale ``_:spref:<idx>`` index (a session killed/deleted/renamed away
  between the index being registered and the tap arriving) fails closed
  ("no longer available") rather than silently touching whatever now
  sits at that index.
- Reachable only through the exported functions below — this module is
  never imported by any shared file in this worktree (that wiring is the
  integrator's job, applied after all three streams land; see
  ``implementation-parity.md``).
"""

from __future__ import annotations

import asyncio
import html as html_mod
import io
import logging
import re
import secrets
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from aipager.bot import mode_labels
from aipager import i18n, perm_modes
from aipager.bot import (
    card_owner, group_intake, held_message, language_menu, peer_hold_card, resume_dialog,
    settings_menu,
)
from aipager import bg_text as _ops
from aipager.bot.sibling_text import shown
from aipager.i18n import Command, Msg, Plural, Safe
from aipager.bot.transport import (
    MUTED,
    SKIPPED,
    calling_chat_id,
    calling_user_id,
    edit_text,
    reply_document,
    reply_text,
)
from aipager.preferences import get_preferences, is_valid_value, resolve_preferences
from aipager.state import (
    PREFERENCE_OVERRIDE_FIELDS, Status, TrackedSession, session_foreign_to,
)

log = logging.getLogger(__name__)

# Both delete taps refuse with this while a resume is mid-launch:
# the session is still GONE, so the status guard alone would let
# the removal through (roadmap 8.16).
_RESUMING_REFUSAL = Msg(
    "toast.sess_resuming", "This session is being resumed right now. Try again in a moment.",
    note="Pop-up: delete refused while the session is being resumed")

if TYPE_CHECKING:
    from aipager.bot.core import TelegramBot

# Schema computed once at import time — settings_menu.settings_schema()
# is a pure function of module-level constants, so there is no reason to
# recompute it on every render. Keyed by section for O(1) lookup.
_SCHEMA = {entry["section"]: entry for entry in settings_menu.settings_schema()}

_SESSION_ACTIONS = frozenset({
    "menu", "menu-close",
    # /status's "✍️ label" (make it this chat's target), and "end": the
    # End confirm that ⋮ and the /kill picker open (confirmed by
    # endok<turn_key>, cancelled by kill-cancel).
    "talk", "end",
    # /mode's picker → the session's mode card (4.4).
    "mode_show",
    # restart-confirm: an old button, answered "out of date".
    "restart", "restart-confirm", "restart-cancel",
    # ⋮ Clear conversation: draws its confirm (clearok<turn_key>), and
    # that confirm's Cancel.
    "clear", "clear-cancel",
    "rename", "rename-cancel",
    "delete", "delete-confirm", "delete-cancel",
    "diff",
    # Gone-session counterpart to "restart" — the ⋮ menu offers exactly
    # one of the two, never both, since each fails where the other works.
    "resume", "resume-ask", "resume-auto", "resume-full", "resume-cancel",
    # A session in a Claude Code background job: the park notice's "Bring
    # it back now", and the busy question's "Stop and bring back" and
    # "Leave it".
    "bgback", "bgforce", "bgleave",
})

_DIFF_INLINE_THRESHOLD = 3500  # chars — entrypoints.md's "~3500" cutoff

# Why /diff and a restart did not happen, by the core's reason code (HTML).
_DIFF_REASON_TEXT = {
    "cwd_missing": Msg("sess.diff_reason.cwd_missing",
                       "[{label}]'s working directory is no longer there.",
                       note="/diff: the session's folder is gone", eg={"label": "x1"}),
    "git_not_installed": Msg("sess.diff_reason.git_not_installed",
                             "git isn't available on this machine.",
                             note="/diff: git is not installed"),
    "not_a_git_repo": Msg("sess.diff_reason.not_a_git_repo",
                          "[{label}]'s directory isn't a git repo.",
                          note="/diff: the session's folder is not in git", eg={"label": "x1"}),
    "no_commits_yet": Msg("sess.diff_reason.no_commits_yet",
                          "[{label}]'s repo has no commits yet.",
                          note="/diff: nothing committed yet", eg={"label": "x1"}),
    "git_error": Msg("sess.diff_reason.git_error",
                     "Couldn't read the diff right now - try again.",
                     note="/diff: git failed"),
}

_RESTART_REASON_TEXT = {
    "not_live": Msg("sess.restart_reason.not_live", "[{label}] isn't running.",
                    note="A restart refused: the session is not running", eg={"label": "x1"}),
    "already_restarting": Msg("sess.restart_reason.already_restarting",
                              "[{label}] is already restarting.",
                              note="A restart refused: one is running", eg={"label": "x1"}),
    "still_stopping": Msg("sess.restart_reason.still_stopping",
                          "[{label}] didn't stop in time - try again shortly.",
                          note="A restart that could not stop the session",
                          eg={"label": "x1"}),
    "launch_failed": Msg("sess.restart_reason.launch_failed", "Restart failed for [{label}]: {err}",
                         note="A restart that could not start it again; {err} is why "
                              "(English)", eg={"label": "x1", "err": "dtach not installed"}),
    # A session in, or a conversation held by, a Claude Code background
    # job (session_ops._bring_back_core). These take {session} and
    # {error}, not {label}.
    "bg_busy": _ops.BG_BUSY_QUESTION,
    "bg_stop_failed": _ops.BG_FAILED,
    "bg_no_conversation": _ops.BG_NO_CONVERSATION,
    "not_parked": _ops.BG_TOAST_NOT_PARKED,
    "parked": _ops.BG_REFUSED_PARKED,
}
RESTART_FAILED = Msg("sess.restart_failed", "Restart failed for [{label}].",
                     note="A restart that failed for another reason", eg={"label": "x1"})

# The session commands' cards and replies (HTML unless said; a card is the
# chat's, a pop-up the tapper's).
NO_SESSION_HERE = Msg("route.no_session_here", "⚠️ No session named <b>{session}</b> here.",
                      note="HTML. A typed name matches no session in this chat",
                      eg={"session": "x1"})
NO_LIVE_HERE = Msg("route.no_live_here", "⚠️ No live session named <b>{session}</b> here.",
                   note="HTML. A typed name matches no running session in this chat",
                   eg={"session": "x1"})
WARNING_LINE = Msg("route.warning", "⚠️ {text}",
                   note="A warning line; {text} is the warning",
                   eg={"text": "not confirmed - check the session."})
BTN_CANCEL = Msg("sess.btn.cancel", "Cancel", note="Button: do not do it")
RENAME_PROMPT_REPLY = Msg("sess.rename_prompt_reply",
                          "✏️ New name for [<b>{session}</b>]? Reply to this message with the new "
                          "name.", note="/rename in a group: the question", eg={"session": "x1"})
RENAME_PROMPT_TYPE = Msg("sess.rename_prompt_type",
                         "✏️ New name for [<b>{session}</b>]? Send it as a message.",
                         note="/rename in a private chat: the question", eg={"session": "x1"})
END_CONFIRM = Msg("sess.end_confirm",
                  "⏹ End <b>{session}</b>? Claude stops and the session closes.",
                  note="The confirm before ending a session", eg={"session": "x1"})
BTN_END = Msg("sess.btn.end", "⏹ End", note="Button: end the session")
BTN_RESTART = Msg("sess.btn.restart", "🔄 Restart", note="Button: restart the session")
BTN_END_SESSION = Msg("sess.btn.end_session", "⏹ End session",
                      note="Menu button: end the session")
BTN_RESUME = Msg("sess.btn.resume", "▶️ Resume", note="Menu button: resume the session")
BTN_RENAME = Msg("sess.btn.rename", "✏️ Rename", note="Menu button: rename the session")
BTN_PREFS = Msg("sess.btn.prefs", "👤 Preferences",
                note="Menu button: the session's own preferences")
BTN_DIFF = Msg("sess.btn.diff", "📝 Diff", note="Menu button: show what changed in its folder")
BTN_DELETE = Msg("sess.btn.delete", "🗑️ Delete", note="Button: remove the ended session")
BTN_CLOSE = Msg("sess.btn.close", "✖️ Close", note="Menu button: close the menu")
BTN_MODEL_EFFORT = Msg("sess.btn.model_effort", "🧠 Model and effort",
                       note="Session menu button: the session's model and effort")
MENU_TITLE = Msg("sess.menu_title", "⋮ <b>{session}</b> - choose an action:",
                 note="Above a session's menu", eg={"session": "x1"})
MENU_NO_TRANSCRIPT = Msg("sess.menu_no_transcript", "<i>No saved transcript to resume from.</i>",
                         note="Under the menu of an ended session that cannot be resumed")
RESTART_CONFIRM = Msg("sess.restart_confirm",
                      "🔄 Restart session [<b>{session}</b>]? Claude stops and starts again, "
                      "keeping its conversation.", note="The confirm before a restart",
                      eg={"session": "x1"})
RESTART_NONE = Msg("sess.restart_none", "No live sessions to restart.",
                   note="/restart with no session running")
RESTART_WHICH = Msg("sess.restart_which", "Which session to restart?",
                    note="/restart: above the list")
RESTARTED = Msg("sess.restarted", "🔄 [<b>{session}</b>] restarted.",
                note="The restart worked", eg={"session": "x1"})
RESTARTED_BY = Msg("sess.restarted_by", "🔄 [<b>{session}</b>] restarted by {person}.",
                   note="The restart worked; in a group, who did it",
                   eg={"session": "x1", "person": "@bob"})
RENAME_EXISTS = Msg("sess.rename_exists", "⚠️ A session named {session} already exists in this "
                    "chat.", note="/rename to a name in use", eg={"session": "x2"})
RENAMED = Msg("sess.renamed", "✏️ [<b>{old}</b>] renamed to [<b>{new}</b>].",
              note="The rename worked", eg={"old": "x1", "new": "api"})
RENAME_UNCHANGED = Msg("sess.rename_unchanged", "[<b>{session}</b>] name unchanged.",
                       note="/rename to the same name", eg={"session": "x1"})
RENAME_NONE = Msg("sess.rename_none", "No sessions to rename.", note="/rename with no session")
RENAME_WHICH = Msg("sess.rename_which", "Which session to rename?",
                   note="/rename: above the list")
DELETE_CONFIRM = Msg("sess.delete_confirm",
                     "🗑️ Remove [<b>{session}</b>] from the session list? This cannot be "
                     "undone.", note="The confirm before removing an ended session",
                     eg={"session": "x1"})
DELETE_NONE = Msg("sess.delete_none", "No ended sessions to delete.",
                  note="/delete with no ended session")
DELETE_WHICH = Msg("sess.delete_which", "Which ended session to remove?",
                   note="/delete: above the list")
DELETE_STILL_RUNNING = Msg("sess.delete_still_running",
                           "⚠️ [<b>{session}</b>] is still running. End it first with /kill.",
                           note="/delete of a running session", eg={"session": "x1"})
DIFF_NONE = Msg("sess.diff_none", "No changes in [<b>{session}</b>]'s working directory.",
                note="/diff: nothing changed", eg={"session": "x1"})
DIFF_FILES = Plural("sess.diff_files",
                    one="📝 [<b>{session}</b>] {n} files changed, +{added}/-{removed}",
                    other="📝 [<b>{session}</b>] {n} files changed, +{added}/-{removed}",
                    note="/diff: {n} files, {added} lines added and {removed} removed",
                    eg={"session": "x1", "added": 12, "removed": 3})
DIFF_NONE_LIVE = Msg("sess.diff_none_live", "No live sessions to diff.",
                     note="/diff with no session running")
DIFF_WHICH = Msg("sess.diff_which", "Which session's diff?", note="/diff: above the list")
RENAME_GONE = Msg("sess.rename_gone",
                  "⚠️ That session is no longer available - run /rename again.",
                  note="The name for a rename arrived after the session went")
RENAME_NOT_ALLOWED = Msg("sess.rename_not_allowed", "🚫 You can't rename this session.",
                         note="The name for a rename from someone who may not")
TOAST_NOT_FOUND = Msg("toast.session_not_found", "Session not found",
                      note="Pop-up: the button's session no longer exists")
TOAST_CANT_SEND = Msg("toast.sess_cant_send", "You can't send to this session.",
                      note="Pop-up: the person may not send to this session")
TOAST_NOT_HERE = Msg("toast.session_not_here", "That session isn't running here.",
                     note="Pop-up: the session belongs to another chat")
TOAST_TARGET = Msg("toast.sess_target", "✍️ Messages go to {session}",
                   note="Pop-up: the tapped session is where messages go now",
                   eg={"session": "x1"})
SENT_TO = Msg("sess.sent_to", "Sent to {session}.",
              note="A \"Which session?\" card: the message went there", eg={"session": "x1"})
NOT_SENT_TO = Msg("sess.not_sent_to", "Not sent to {session}.",
                  note="A \"Which session?\" card: the message could not go there",
                  eg={"session": "x1"})
TOAST_CANT_END = Msg("toast.sess_cant_end", "You can't end this session.",
                     note="Pop-up: the person may not end this session")
TOAST_ALREADY_ENDED = Msg("toast.sess_already_ended", "That session has already ended.",
                          note="Pop-up")
TOAST_RESUMING_KILL = Msg("toast.sess_resuming_kill",
                          "{session} is being resumed - send /kill again in a moment",
                          note="Pop-up: End tapped while the session is being resumed",
                          eg={"session": "x1"})
TOAST_MOVED_ON_END = Msg("toast.sess_moved_on_end",
                         "{session} moved on to new work - tap ⏹ End session again to end it",
                         note="Pop-up: the End confirm was for an earlier turn",
                         eg={"session": "x1"})
TOAST_ENDED = Msg("toast.sess_ended", "⏹ Ended {session}", note="Pop-up: the session ended",
                  eg={"session": "x1"})
TOAST_ENDED_BY = Msg("toast.sess_ended_by", "⏹ Ended {session} by {person}",
                     note="Pop-up: the session ended; in a group, who did it",
                     eg={"session": "x1", "person": "@bob"})
TOAST_RESUMING_RETRY = Msg("toast.sess_resuming_retry",
                           "{session} is being resumed - try again in a moment",
                           note="Pop-up", eg={"session": "x1"})
TOAST_DID_NOT_STOP = Msg("toast.sess_did_not_stop", "{session} did not stop - try again",
                         note="Pop-up: ending the session failed", eg={"session": "x1"})
TOAST_NOT_FOUND_NAMED = Msg("toast.sess_not_found_named", "{session} was not found",
                            note="Pop-up", eg={"session": "x1"})
ENDED = Msg("sess.ended", "⏹ Ended <b>{session}</b>", note="Above the session list",
            eg={"session": "x1"})
ENDED_BY = Msg("sess.ended_by", "⏹ Ended <b>{session}</b> by {person}",
               note="Above the session list in a group: who ended it",
               eg={"session": "x1", "person": "@bob"})
TOAST_ENDED_SESSION = Msg("toast.session_ended", "That session has ended.", note="Pop-up")
TOAST_CANT_CHANGE = Msg("toast.new_cant_change", "You can't change this session.",
                        note="Pop-up: the person may not change this session")
TOAST_ALREADY_IN = Msg("toast.sess_already_in", "{session} is already in {mode}.",
                       note="Pop-up: the mode tapped is the session's mode",
                       eg={"session": "x1", "mode": "Auto mode"})
TOAST_MOVED_ON_SWITCH = Msg("toast.sess_moved_on_switch",
                            "{session} moved on to new work - tap the switch again if you "
                            "still want it", note="Pop-up: the mode card was for an earlier "
                                                  "turn", eg={"session": "x1"})
MENU_CLOSED = Msg("sess.menu_closed", "Closed menu for [<b>{session}</b>].",
                  note="A session's menu, closed", eg={"session": "x1"})
TOAST_CANT_RESUME = Msg("toast.sess_cant_resume", "You can't resume this session.",
                        note="Pop-up: the person may not resume this session")
TOAST_CANT_RESUME_NOW = Msg("toast.sess_cant_resume_now", "That session can't be resumed now.",
                            note="Pop-up: the session came back or has nothing to resume")
RESUME_AS = Msg("sess.resume_as", "Resume <b>{session}</b> as:",
                note="Above the mode buttons for a resume", eg={"session": "x1"})
CANCELLED = Msg("sess.cancelled", "↩️ Cancelled.", note="A card cancelled")
TOAST_CANT_RESTART = Msg("toast.sess_cant_restart", "You can't restart this session.",
                         note="Pop-up: the person may not restart this session")
TOAST_MOVED_ON_RESTART = Msg("toast.sess_moved_on_restart",
                             "{session} moved on to new work - tap 🔄 Restart again to restart "
                             "it", note="Pop-up: the restart confirm was for an earlier turn",
                             eg={"session": "x1"})
TOAST_RESTARTING = Msg("toast.sess_restarting", "Restarting {session}...",
                       note="Pop-up: the restart began", eg={"session": "x1"})
TOAST_RESTART_STALE = Msg("toast.sess_restart_stale",
                          "This button is out of date - send /restart again",
                          note="Pop-up: an old restart button")
RESTART_CANCELLED = Msg("sess.restart_cancelled", "Restart cancelled for [<b>{session}</b>].",
                        note="The restart confirm, cancelled", eg={"session": "x1"})
TOAST_CANT_RENAME = Msg("toast.sess_cant_rename", "You can't rename this session.",
                        note="Pop-up: the person may not rename this session")
TOAST_NOT_YOUR_RENAME = Msg("toast.sess_not_your_rename", "This isn't your rename.",
                            note="Pop-up: someone else's rename question")
RENAME_CANCELLED = Msg("sess.rename_cancelled", "Rename cancelled.",
                       note="The rename question, cancelled")
TOAST_CANT_DELETE = Msg("toast.sess_cant_delete", "You can't delete this session.",
                        note="Pop-up: the person may not delete this session")
TOAST_STILL_RUNNING = Msg("toast.sess_still_running",
                          "That session is still running. End it first.",
                          note="Pop-up: delete refused for a running session")
DELETED = Msg("sess.deleted", "🗑️ Deleted [<b>{session}</b>].",
              note="The ended session was removed", eg={"session": "x1"})
DELETED_BY = Msg("sess.deleted_by", "🗑️ Deleted [<b>{session}</b>] by {person}.",
                 note="The ended session was removed; in a group, who did it",
                 eg={"session": "x1", "person": "@bob"})
DELETE_CANCELLED = Msg("sess.delete_cancelled", "Delete cancelled for [<b>{session}</b>].",
                       note="The delete confirm, cancelled", eg={"session": "x1"})
# Clear conversation (Claude Code's /clear), from the ⋮ menu behind a
# confirm. Deliberately never in the / menu: one tap must not wipe a
# conversation.
BTN_CLEAR = Msg("sess.btn.clear", "🧹 Clear conversation",
                note="Menu button: start a new conversation in the session, like Claude "
                     "Code's /clear, after a confirm")
BTN_CLEAR_OK = Msg("sess.btn.clear_ok", "🧹 Clear",
                   note="Button on the clear confirm: clear the conversation")
CLEAR_CONFIRM = Msg("sess.clear_confirm", "🧹 Clear the conversation in <b>{session}</b>?",
                    note="HTML. The question before /clear is typed into the session",
                    eg={"session": "x1"})
CLEAR_CONFIRM_BODY = Msg("sess.clear_confirm_body",
                         "Claude starts a new conversation and forgets this one.",
                         note="Under the clear confirm's question")
CLEAR_CONFIRM_SAVED = Msg("sess.clear_confirm_saved",
                          "The old conversation stays saved on the computer, but it can't be "
                          "resumed from here.",
                          note="Under the clear confirm: aipager's Resume brings back only the "
                               "new conversation")
CLEAR_CANCELLED = Msg("sess.clear_cancelled", "Clear cancelled for [<b>{session}</b>].",
                      note="The clear confirm, cancelled", eg={"session": "x1"})
CLEAR_SENT_BY = Msg("sess.clear_sent_by", "🧹 {command} sent to {session} by {person}",
                    note="HTML. The clear confirm in a group after it worked: who cleared it; "
                         "{command} is /clear",
                    eg={"command": "/clear", "session": "x1", "person": "@alice"})
TOAST_CANT_CLEAR = Msg("toast.sess_cant_clear", "You can't clear this session's conversation.",
                       note="Pop-up: the person may not clear this session")
TOAST_MOVED_ON_CLEAR = Msg("toast.sess_moved_on_clear",
                           "{session} changed since this was shown - tap 🧹 Clear conversation "
                           "again to clear it.",
                           note="Pop-up: the clear confirm was for an earlier turn or "
                                "conversation", eg={"session": "x1"})
TOAST_CLEAR_FAILED = Msg("toast.sess_clear_failed", "Couldn't clear {session} - try again.",
                         note="Pop-up: /clear could not be typed", eg={"session": "x1"})


# ---- lazily-initialised TelegramBot instance state -----------------------

def _pref_index_map(bot: "TelegramBot") -> dict[int, list[str | None]]:
    """``bot._session_pref_index`` — created on first use, never at
    ``TelegramBot.__init__`` (that would need a core.py edit, which this
    stream does not own). See entrypoints.md's per-session-preferences
    section for the exact attribute name — it is part of the contract.
    """
    index = getattr(bot, "_session_pref_index", None)
    if index is None:
        # The registry's own table (roadmap 8.103): persisted with the
        # sessions, so an index means the same session across a restart.
        index = getattr(getattr(bot, "registry", None), "button_index", None)
        if not isinstance(index, dict):
            index = {}
        bot._session_pref_index = index
    return index


#: Where a table created with its predecessor lost starts counting (see
#: ``SessionRegistry.button_tables_lost``): above any index a process
#: could have handed out, and random, so a second loss lands elsewhere.
_LOST_TABLE_BASE_MIN = 100_000
_LOST_TABLE_BASE_SPAN = 900_000


def _pref_base(bot: "TelegramBot", chat_id: int) -> int:
    """The index this chat's first slot stands for (0 unless its table was
    created after a lost one)."""
    bases = getattr(getattr(bot, "registry", None), "button_base", None)
    return bases.get(chat_id, 0) if isinstance(bases, dict) else 0


def _pref_idx(bot: "TelegramBot", chat_id: int, table: list[str | None],
              name: str) -> int:
    """The index a button names *name* by in this chat's *table*."""
    return _pref_base(bot, chat_id) + table.index(name)


def _register_pref_index(bot: "TelegramBot", chat_id: int,
                         names) -> list[str | None]:
    """Give every name a STABLE index in this chat's table, appending any
    it has not seen before. Returns the whole table.

    This used to overwrite the table with just the names being rendered,
    which was wrong in the one case that matters: the ⋮ menu registers a
    single session, so opening session A's menu and then session B's left
    the table holding only B — and A's still-visible "Preferences" button
    (encoded `_:spref:0`) then resolved to B. A silent write to a session
    the user was not looking at.

    The table is never pruned, and deliberately so: indices are
    POSITIONAL, so evicting an old entry would shift every still-visible
    button onto a different session — exactly the bug the stable table
    exists to prevent. Growth is bounded by the number of DISTINCT
    sessions a chat has rendered, at roughly 80 bytes each; since roadmap
    8.103 the table is persisted, so that is over the life of the install
    (a removed session's name becomes a None tombstone in its slot). Both
    halves of that claim
    are pinned by tests rather than asserted here — see
    ``tests/test_parity_integration.py``: re-rendering the same sessions
    does not grow the table, an early index survives arbitrary churn, and
    a deleted session resolves to ``None`` rather than to its neighbour
    because :func:`_resolve_pref_index` re-checks the registry.
    """
    index = _pref_index_map(bot)
    table = index.get(chat_id)
    registry = getattr(bot, "registry", None)
    if table is None:
        table = index[chat_id] = []
        if getattr(registry, "button_tables_lost", False) is True:
            # Buttons from before this start may name any small index of
            # a table that is gone: count from where none of them can.
            registry.button_base[chat_id] = (
                _LOST_TABLE_BASE_MIN + secrets.randbelow(_LOST_TABLE_BASE_SPAN))
    grew = False
    for name in names:
        if name not in table:
            table.append(name)
            grew = True
    if grew and registry is not None and hasattr(registry, "save"):
        # Written at once, not at the next 2 s save: a crash in between
        # would lose the slot while a button naming it is in the chat, and
        # the next new session would take its index. New slots are rare
        # (one per new session per chat). A failed save must not stop the
        # card or prompt being built: the slot is right in memory, and any
        # later save writes the whole table. (A disk error is already
        # logged inside save(); this catches anything else it raises.)
        try:
            registry.save()
        except Exception:
            log.warning("saving a new button slot failed; the next save "
                        "retries it", exc_info=True)
            if hasattr(registry, "mark_dirty"):
                registry.mark_dirty()
    return table


# entrypoints.md's grammar: "<idx> — non-negative decimal integer, no
# leading zeros". Matched strictly BEFORE parsing — int()'s own leniency
# (it happily accepts leading/trailing whitespace, a leading "+", etc.,
# e.g. int(" 0") == 0) would otherwise let a hand-crafted, non-canonical
# token resolve as if it were a real rendered index.
_STRICT_IDX_RE = re.compile(r"(?:0|[1-9][0-9]*)")


def _resolve_pref_index(
    bot: "TelegramBot", chat_id: int, idx_token: str,
) -> TrackedSession | None:
    """``None`` for a malformed token, an out-of-range index, or a
    session that no longer exists in the registry — the caller treats
    all three identically ("no longer available"), never distinguishing
    them to the user and never writing to a different session than the
    one that was actually shown."""
    if not isinstance(idx_token, str) or not _STRICT_IDX_RE.fullmatch(idx_token):
        return None
    pos = int(idx_token) - _pref_base(bot, chat_id)
    names = _pref_index_map(bot).get(chat_id) or []
    if pos < 0 or pos >= len(names):
        return None
    # A None tombstone (roadmap 8.103) resolves to no session here too.
    return bot.registry.get(names[pos])


def _rename_pending_map(bot: "TelegramBot") -> dict[tuple, dict]:
    """``bot._rename_pending``: the renames waiting for their new name,
    keyed ``(chat_id, user_id)`` so each person's question is their own
    (roadmap 8.86): in a group, another member's message is never taken
    as it, and their own rename never replaces it. Lazily created here
    rather than in ``core.py.__init__`` for the same leak-across-tests
    reason as ``_pref_index_map``."""
    pending = getattr(bot, "_rename_pending", None)
    if pending is None:
        pending = {}
        bot._rename_pending = pending
    return pending


_RENAME_EXPIRED_TEXT = Msg("sess.rename_expired", "⏱ This rename expired. Send /rename again.",
                           note="HTML. A rename question left unanswered too long")
_RENAME_CLOSED_TEXT = Msg("sess.rename_closed",
                          "✖️ Rename closed, you moved on. Send /rename to try again.",
                          note="HTML. A rename question closed because its person did "
                               "something else")


def _start_rename(bot: "TelegramBot", chat_id, sess: TrackedSession,
                  user_id, msg_id: int | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """Wait for the new name, and say so (in the chat's language)."""
    _start_rename_capture(bot, chat_id, sess, user_id, msg_id)
    tr = i18n.for_chat(chat_id)
    text = tr.html(RENAME_PROMPT_REPLY if group_intake.is_group_chat(chat_id)
                   else RENAME_PROMPT_TYPE, session=sess.label)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(
        tr.text(BTN_CANCEL), callback_data=session_cb(bot, chat_id, sess, "rename-cancel"))]])
    return text, kb


def _start_rename_capture(
    bot: "TelegramBot", chat_id: int, sess: TrackedSession,
    user_id: int | None = None, msg_id: int | None = None,
) -> None:
    """Take *user_id*'s next message in *chat_id* as *sess*'s new name.
    *msg_id* is the question's own message: a reply to any other one is
    not the answer. Their own open Name card closes (their newest
    question wins); nobody else's rename or card is touched."""
    from aipager.bot import new_flow  # local: import cycle
    new_flow.close_open_card(bot, chat_id, user_id)
    _rename_pending_map(bot)[(chat_id, user_id)] = {
        "session_name": sess.name, "label": sess.label, "user_id": user_id,
        "msg_id": msg_id, "last_active": new_flow._now(),
    }


def drop_rename(bot: "TelegramBot", chat_id, user_id) -> dict | None:
    """Forget *user_id*'s rename in *chat_id*, silently. Returns it."""
    return _rename_pending_map(bot).pop((chat_id, user_id), None)


def close_rename(bot: "TelegramBot", chat_id, user_id, text: str = _RENAME_CLOSED_TEXT) -> None:
    """The person moved on (the same rule as their Name card,
    ``new_flow.close_if_moved_on``): their rename stops waiting, and its
    question says so. Someone else's rename is theirs, and stays."""
    if chat_id is None:
        return
    pending = drop_rename(bot, chat_id, user_id)
    if pending is None or pending.get("msg_id") is None:
        return
    if isinstance(text, Msg):
        text = i18n.for_chat(chat_id).html(text)
    from aipager.bot import new_flow  # local: import cycle
    from aipager.bot.notify import _BACKGROUND_TASKS  # local: import cycle
    task = asyncio.create_task(new_flow._edit_at(bot, chat_id, pending["msg_id"], text))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


# ---- small pure helpers ---------------------------------------------------

def _token_for_value(value) -> str:
    """Mirrors settings_menu.render_settings_section's inline
    ``bool → "on"/"off"`` mapping — every other field's values already
    double as their own callback-data token."""
    if value is True:
        return "on"
    if value is False:
        return "off"
    return str(value)


def _value_for_token(section: str, token: str):
    """Inverse of :func:`_token_for_value`, scoped to one section's
    option list. ``None`` for a token that doesn't match any option —
    the caller treats that as "invalid value", same contract as
    ``is_valid_value`` returning ``False``."""
    entry = _SCHEMA.get(section)
    if entry is None:
        return None
    for option in entry["options"]:
        if _token_for_value(option["value"]) == token:
            return option["value"]
    return None


def _tapped_id(query) -> int | None:
    """The id of the message a tap was on, when it is a real one."""
    msg_id = getattr(getattr(query, "message", None), "message_id", None)
    return msg_id if isinstance(msg_id, int) and not isinstance(msg_id, bool) else None


async def _edit(query, text: str, kb: InlineKeyboardMarkup | None) -> None:
    """Edit the tapped message in place. Swallows "message not modified"
    / "message to edit not found" the same way every other callback
    branch in this codebase already does — a toast already told the user
    what happened; a failed edit must never surface as a crash."""
    try:
        await edit_text(query, text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass


# ---- the one picker every session command shows (4.4) -------------------

#: The Cancel under every session picker (and "Which session?").
PICK_CANCEL = Msg("sess.btn.cancel_x", "✖️ Cancel",
                  note="Closes a list of sessions to pick from")


def session_picker(
    bot: "TelegramBot", chat_id, sessions, verb: str, *, glyph: str = "",
    keyed: bool = False, user_id: int | None = None, tr=None,
) -> InlineKeyboardMarkup:
    """Only the sessions the command makes sense for, this chat's target
    first and marked ✍️, then by label, and a Cancel. A tap leads to the
    same card the typed name does (``verb``).

    ``keyed``: the tap acts at once (no card of its own to re-check on),
    so each button carries the turn it was shown for, `<verb><turn_key>`.

    ``user_id``: who the picker is for. In a group each member has their
    own target (roadmap 8.90), so without one nothing is marked; and in
    a shared group only the one they chose, never the chat's only live
    session, which may be another member's (roadmap 8.93)."""
    if shared_group(bot, chat_id):
        target = bot.registry.own_target(chat_id, user_id)
    else:
        target = (bot.registry.target_for(chat_id, user_id)
                  if user_id is not None or not group_intake.is_group_chat(chat_id)
                  else None)
    ordered = sorted(sessions, key=lambda s: (s is not target, s.label.lower(), s.name))
    rows = [[InlineKeyboardButton(
        f"{'✍️ ' if s is target else glyph}{s.label}",
        callback_data=session_cb(bot, chat_id or 0, s,
                                 f"{verb}{s.turn_key}" if keyed else verb))]
            for s in ordered]
    tr = tr or i18n.for_chat(chat_id)
    rows.append([InlineKeyboardButton(tr.text(PICK_CANCEL), callback_data="_:pick:cancel")])
    return InlineKeyboardMarkup(rows)


def shared_group(bot: "TelegramBot", chat_id) -> bool:
    """A group whose sessions may be different people's: a group chat in
    scope or team mode. In personal mode everyone the chat admits is the
    operator, so a group there keeps the private chat's rules (as
    ``card_owner`` does)."""
    return group_intake.is_group_chat(chat_id) and (
        getattr(bot, "scopes", None) is not None or getattr(bot, "team", None) is not None)


def bare_pick(bot: "TelegramBot", chat_id, user_id, candidates) -> TrackedSession | None:
    """The session a bare session command acts on without asking, or
    ``None`` for the picker (4.4).

    A private chat: the one session the command makes sense for, when
    there is exactly one. A shared group (roadmap 8.93): the person's own
    target when it is one the command makes sense for, and otherwise
    always the picker, even with one candidate: that one may be another
    member's session, and a bare command must never act on it unasked."""
    if not shared_group(bot, chat_id):
        return candidates[0] if len(candidates) == 1 else None
    own = bot.registry.own_target(chat_id, user_id)
    return own if own is not None and any(s is own for s in candidates) else None


def render_end_confirm(
    bot: "TelegramBot", chat_id, sess: TrackedSession, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    """`⏹ End x1?` from /kill, its picker and ⋮. The confirm carries the
    turn it was shown for (`endok<turn_key>`): it is often a message
    edited in place, whose id says nothing about when."""
    tr = tr or i18n.for_chat(chat_id)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(tr.text(BTN_END), callback_data=session_cb(
            bot, chat_id or 0, sess, f"endok{sess.turn_key}")),
        InlineKeyboardButton(tr.text(BTN_CANCEL), callback_data=session_cb(
            bot, chat_id or 0, sess, "kill-cancel")),
    ]])
    return tr.html(END_CONFIRM, session=sess.label), kb


# ---- ⋮ session menu --------------------------------------------------

def _render_session_menu(
    bot: "TelegramBot", chat_id: int, sess: TrackedSession, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    """Restart, End session, Clear conversation, Model and effort (live
    only), Rename,
    Preferences, Diff, and — only when GONE — Delete, in that order
    (entrypoints.md's "⋮ session menu" section). Every row reuses the
    exact same callback the standalone command's own picker/confirm flow
    uses, so there is one code path per action regardless of which
    surface reached it. Clear has no standalone command (it is kept out
    of the / menu on purpose): its confirm types ``/clear`` through the
    same core the Commands keyboard's Clear uses."""
    tr = tr or i18n.for_chat(chat_id)
    names = _register_pref_index(bot, chat_id, [sess.name])
    pref_cb = f"_:spref:{_pref_idx(bot, chat_id, names, sess.name)}"
    gone = sess.status == Status.GONE
    # Restart kills and relaunches a RUNNING process; on a gone session
    # `_kill_and_relaunch_core` can only answer `not_live`, so the button
    # cost two taps to be told nothing happened. Resume is the gone-session
    # equivalent — and it needs a transcript id to resume FROM, without
    # which `_do_resume_core` refuses with `no_transcript`. Offering
    # either one where it cannot work is the defect being fixed here, so
    # neither is offered speculatively.
    rows = []
    if not gone:
        rows.append([InlineKeyboardButton(
            tr.text(BTN_RESTART), callback_data=session_cb(bot, chat_id, sess, "restart"))])
        # Off the main keyboard since 2026-09-30 (it sat beside Stop).
        rows.append([InlineKeyboardButton(
            tr.text(BTN_END_SESSION), callback_data=session_cb(bot, chat_id, sess, "end"))])
        # Behind a confirm: Claude starts a new conversation (/clear).
        rows.append([InlineKeyboardButton(
            tr.text(BTN_CLEAR), callback_data=session_cb(bot, chat_id, sess, "clear"))])
        # The session's model and effort (bot/model_effort.py).
        rows.append([InlineKeyboardButton(
            tr.text(BTN_MODEL_EFFORT), callback_data=session_cb(bot, chat_id, sess, "mdlcard"))])
    elif sess.claude_session_id:
        rows.append([InlineKeyboardButton(
            tr.text(BTN_RESUME), callback_data=session_cb(bot, chat_id, sess, "resume"))])
    rows += [
        [InlineKeyboardButton(tr.text(BTN_RENAME),
                              callback_data=session_cb(bot, chat_id, sess, "rename"))],
        [InlineKeyboardButton(tr.text(BTN_PREFS), callback_data=pref_cb)],
        [InlineKeyboardButton(tr.text(BTN_DIFF),
                              callback_data=session_cb(bot, chat_id, sess, "diff"))],
    ]
    if gone:
        rows.append([InlineKeyboardButton(
            tr.text(BTN_DELETE), callback_data=session_cb(bot, chat_id, sess, "delete"))])
    rows.append([InlineKeyboardButton(
        tr.text(BTN_CLOSE), callback_data=session_cb(bot, chat_id, sess, "menu-close"))])
    text = tr.html(MENU_TITLE, session=sess.label)
    if gone and not sess.claude_session_id:
        # Say why, rather than quietly showing a shorter menu — "where did
        # Resume go" is a worse question than a one-line answer.
        #
        # Worded as a statement about NOW, not about how the session ended.
        # `_do_resume_core` clears `claude_session_id` before launching (so a
        # resume that dies right after the socket appears cannot loop
        # forever), which means a session being resumed at this instant also
        # reads as GONE-with-no-id. That window is typically under a second
        # and at worst ~8s — a 5s spawn timeout plus ten 0.3s socket polls —
        # and it closes by itself either way: a failed launch restores the
        # id, a successful one flips the status to IDLE. Threading a
        # transitional status through the state machine and its persistence
        # costs far more than it buys; saying something that stays TRUE in
        # both states costs nothing.
        text += "\n\n" + tr.html(MENU_NO_TRANSCRIPT)
    return text, InlineKeyboardMarkup(rows)


# ---- restart ---------------------------------------------------------

def _render_restart_confirm(
    bot: "TelegramBot", chat_id: int, sess: TrackedSession, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    # Carries the turn it was shown for (like ⋮ End): it is often the ⋮
    # menu edited in place, and a busy card may have moved since.
    tr = tr or i18n.for_chat(chat_id)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(tr.text(BTN_RESTART), callback_data=session_cb(
            bot, chat_id, sess, f"restartok{sess.turn_key}")),
        InlineKeyboardButton(tr.text(BTN_CANCEL),
                             callback_data=session_cb(bot, chat_id, sess, "restart-cancel")),
    ]])
    return tr.html(RESTART_CONFIRM, session=sess.label), kb


# ---- clear conversation ----------------------------------------------

def _render_clear_confirm(
    bot: "TelegramBot", chat_id: int, sess: TrackedSession, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    """``🧹 Clear the conversation in x1?``, drawn over the ⋮ menu. Carries
    the turn it was shown for (like Restart): a /clear and a new turn
    both move it on, so a confirm left from before either does nothing."""
    tr = tr or i18n.for_chat(chat_id)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(tr.text(BTN_CLEAR_OK), callback_data=session_cb(
            bot, chat_id, sess, f"clearok{sess.turn_key}")),
        InlineKeyboardButton(tr.text(BTN_CANCEL),
                             callback_data=session_cb(bot, chat_id, sess, "clear-cancel")),
    ]])
    text = (tr.html(CLEAR_CONFIRM, session=sess.label) + "\n"
            + tr.html(CLEAR_CONFIRM_BODY) + "\n\n" + tr.html(CLEAR_CONFIRM_SAVED))
    return text, kb


async def _redraw_menu(bot: "TelegramBot", query, chat_id, sess) -> None:
    """The card is the ⋮ menu again, everyone's."""
    text, kb = _render_session_menu(bot, chat_id, sess)
    await _edit(query, text, kb)
    card_owner.release(bot, chat_id, _tapped_id(query))


async def _handle_clear_tap(bot: "TelegramBot", query, sess, chat_id, user_id,
                            person) -> None:
    """⋮ → 🧹 Clear conversation: the confirm in place of the menu, for
    someone who may clear it now; otherwise a pop-up and nothing drawn."""
    from aipager.bot.handlers import CANT_CLEAR_BUSY  # local: import cycle
    from aipager.bot.session_ops import CLEAR_COMMAND
    from aipager.bot.transport import NEEDS_ADMIN_REPLY
    if not bot._can_prompt_user(user_id, chat_id):
        await bot._safe_answer(query, person.text(TOAST_CANT_CLEAR))
        return
    if session_foreign_to(sess, chat_id):
        await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
        return
    if sess.status == Status.GONE:
        await _redraw_menu(bot, query, chat_id, sess)
        await bot._safe_answer(query, person.text(TOAST_ENDED_SESSION))
        return
    if sess.status == Status.BUSY:
        # Refused now rather than at the confirm: a dead confirm otherwise.
        await bot._safe_answer(query, person.text(CANT_CLEAR_BUSY))
        return
    if bot._command_needs_admin(CLEAR_COMMAND, user_id,
                                chat_id=bot._attribution_chat(sess, chat_id)):
        # Clear off the Commands keyboard: /clear needs an admin's role.
        await bot._safe_answer(query, shown(person, NEEDS_ADMIN_REPLY), show_alert=True)
        return
    text, kb = _render_clear_confirm(bot, chat_id, sess)
    await _edit(query, text, kb)
    card_owner.claim(bot, chat_id, _tapped_id(query), user_id, kind="clear",
                     command="", who=getattr(query, "from_user", None))


async def _handle_clear_confirm(bot: "TelegramBot", query, sess, turn: int, chat_id,
                                user_id, shared, person) -> None:
    """The confirm's 🧹 Clear: ``/clear`` typed into exactly this session,
    through the one clear path (``_clear_session_core``), only for the turn
    and conversation the confirm was shown for."""
    from aipager.bot.handlers import CANT_CLEAR_BUSY, SENT_TO  # local: import cycle
    from aipager.bot.session_ops import CLEAR_COMMAND
    from aipager.bot.transport import NEEDS_ADMIN_REPLY
    from aipager.miniapp.phrase import say
    from aipager.miniapp.sessions import CLEAR_PROMPT_OPEN_REASON, CLEAR_WAITING_REASON
    if not bot._can_prompt_user(user_id, chat_id):
        await bot._safe_answer(query, person.text(TOAST_CANT_CLEAR))
        return
    if session_foreign_to(sess, chat_id):
        await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
        return
    if sess.is_resuming():
        await bot._safe_answer(query, person.text(TOAST_RESUMING_RETRY, session=sess.label))
        return
    if sess.status == Status.GONE:
        await bot._safe_answer(query, person.text(TOAST_ENDED_SESSION))
        await _redraw_menu(bot, query, chat_id, sess)
        return
    if not sess.tap_is_for_this_turn(None, turn=turn):
        # A new turn, or a clear already made (its SessionEnd moves the
        # turn on): the confirm is for a conversation the person no
        # longer sees.
        await bot._safe_answer(query, person.text(TOAST_MOVED_ON_CLEAR, session=sess.label))
        await _redraw_menu(bot, query, chat_id, sess)
        return
    outcome = await bot._clear_session_core(sess, driver_user_id=user_id, chat_id=chat_id)
    reason = outcome.reason
    label = sess.label
    if reason == "sent":
        await bot._safe_answer(query)
        # In a group, who cleared it (roadmap 8.91c); "" in a DM.
        by = bot._actor_label(user_id, chat_id, getattr(query, "from_user", None))
        line = (shared.html(CLEAR_SENT_BY, command=Command(CLEAR_COMMAND), session=label,
                            person=Command(by)) if by
                else shared.html(SENT_TO, glyph=Safe("🧹"), what=Command(CLEAR_COMMAND),
                                 session=label))
        card_owner.release(bot, chat_id, _tapped_id(query))
        await _edit(query, line, None)
    elif reason == "busy":
        await bot._safe_answer(query, person.text(CANT_CLEAR_BUSY))
        await _redraw_menu(bot, query, chat_id, sess)
    elif reason in ("not_live", "missing"):
        await bot._safe_answer(query, person.text(TOAST_ENDED_SESSION) if reason == "not_live"
                               else person.text(TOAST_NOT_FOUND_NAMED, session=label))
        await _redraw_menu(bot, query, chat_id, sess)
    elif reason == "already_cleared":
        await bot._safe_answer(query, person.text(TOAST_MOVED_ON_CLEAR, session=label))
        await _redraw_menu(bot, query, chat_id, sess)
    elif reason == "prompt_open":
        await bot._safe_answer(query, say(person, CLEAR_PROMPT_OPEN_REASON))
    elif reason == "waiting":
        await bot._safe_answer(query, say(person, CLEAR_WAITING_REASON))
    elif reason == "parked":
        await bot._safe_answer(query, person.text(_ops.BG_TOAST_REFUSED_PARKED, session=label))
    elif reason == "needs_admin":
        await bot._safe_answer(query, shown(person, NEEDS_ADMIN_REPLY), show_alert=True)
    else:
        await bot._safe_answer(query, person.text(TOAST_CLEAR_FAILED, session=label))


async def handle_restart_cmd(
    bot: "TelegramBot", update: Update, ctx: ContextTypes.DEFAULT_TYPE,
) -> None:
    """``/restart [label]``. With a label, or with one live session in
    this chat, the confirm; else a picker of the live sessions whose rows
    open that same confirm. Only its ``restartok<turn_key>`` restarts."""
    if not await bot._authorize(update):
        return
    text = update.message.text.strip()
    parts = text.split(maxsplit=1)
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)

    if len(parts) < 2:
        sessions = [
            sess for sess in bot.registry.all_sessions(chat_id).values()
            if sess.status != Status.GONE and sess.label
        ]
        if not sessions:
            await reply_text(update.message, tr.text(RESTART_NONE))
            return
        pick = bare_pick(bot, chat_id, calling_user_id(update), sessions)
        if pick is not None:
            # The one it can mean: straight to its confirm (4.4); in a
            # group only the person's own target (8.93).
            body, kb = _render_restart_confirm(bot, chat_id, pick)
            sent = await reply_text(update.message, body, reply_markup=kb, parse_mode="HTML")
            card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                                  kind="restart", command=f"/restart {pick.label}",
                                  who=update.effective_user)
            return
        sent = await reply_text(update.message, tr.text(RESTART_WHICH),
                                reply_markup=session_picker(bot, chat_id, sessions, "restart",
                                                            glyph="🔄 ",
                                                            user_id=calling_user_id(update)))
        card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                              kind="restart", command="/restart", picker=True,
                              who=update.effective_user)
        return

    label = parts[1].strip().lstrip("/")
    sess = bot.registry.find_by_label(label, chat_id)
    if sess is None:
        await reply_text(update.message, tr.html(NO_LIVE_HERE, session=label),
                         parse_mode="HTML")
        return
    body, kb = _render_restart_confirm(bot, chat_id, sess)
    sent = await reply_text(update.message, body, reply_markup=kb, parse_mode="HTML")
    card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                          kind="restart", command=f"/restart {sess.label}",
                          who=update.effective_user)


def _restart_outcome_text(outcome, by: str = "", tr=None) -> str:
    """The Restart confirm's result (HTML, in *tr*'s language; English when
    None). ``by``: who restarted it, in a group (roadmap 8.91c):
    `🔄 [x1] restarted by @bob.`"""
    tr = tr or i18n.get("en")
    if outcome.ok:
        if by:
            return tr.html(RESTARTED_BY, session=outcome.label, person=Command(by))
        return tr.html(RESTARTED, session=outcome.label)
    msg = _RESTART_REASON_TEXT.get(outcome.reason, RESTART_FAILED)
    if "{session}" in msg:
        params = {"session": outcome.label}
        if "{error}" in msg:
            params["error"] = _ops.bg_error(tr, outcome)
        return tr.html(msg, **params)
    params = {"label": outcome.label}
    if "{err}" in msg:
        params["err"] = outcome.err
    return tr.html(msg, **params)


# ---- Claude Code background jobs -----------------------------------------

#: How much of the job id a bring-back button carries: enough to tell a
#: button from an earlier park (job ids are 8 characters today).
BG_JOB_KEY_LEN = 8
_BG_JOB_KEY = re.compile(r"^[A-Za-z0-9_-]{1,8}$")


def _bg_key(sess: TrackedSession) -> str:
    """What ``bgback``/``bgforce`` carry after the verb: the first
    :data:`BG_JOB_KEY_LEN` characters of the job *sess* is parked on
    (``bgforce<job>``), so a button left from an earlier park, or a
    question days old, never acts on the park of now. Empty for a session
    not parked (an ended one, whose conversation a job holds)."""
    return sess.parked_job[:BG_JOB_KEY_LEN] if sess.parked_job else ""


#: The busy question after a restart-type mode switch: its "Stop and bring
#: back" carries the mode asked for (``bgmode<mode><job>``), so the session
#: comes back in it, as the Mini App's ``{mode, force}`` does.
BG_MODE_VERBS = {f"bgmode{m}": m for m in (perm_modes.ASK, perm_modes.AUTO,
                                           perm_modes.FULL)}


def parse_bg_verb(action: str) -> tuple[str, str | None] | None:
    """``(verb, job)`` for a bring-back button's action (``job`` None for
    a bare one), or None when *action* is not one. The verbs are
    ``bgforce``, ``bgback`` and those of :data:`BG_MODE_VERBS`."""
    for verb in ("bgforce", "bgback", *BG_MODE_VERBS):
        if action.startswith(verb):
            rest = action[len(verb):]
            if not rest:
                return verb, None
            return (verb, rest) if _BG_JOB_KEY.match(rest) else None
    return None


def bg_park_keyboard(bot: "TelegramBot", chat_id: int, sess: TrackedSession,
                     tr=None) -> InlineKeyboardMarkup:
    """The park notice's one button: "Bring it back now" (``bgback<job>``)."""
    tr = tr or i18n.for_chat(chat_id)
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        tr.text(_ops.BG_BTN_BRING_BACK),
        callback_data=session_cb(bot, chat_id, sess, f"bgback{_bg_key(sess)}"))]])


def bg_busy_keyboard(bot: "TelegramBot", chat_id: int, sess: TrackedSession,
                     tr=None, *, mode: str | None = None) -> InlineKeyboardMarkup:
    """The busy question's buttons: "Stop and bring back"
    (``bgforce<job>``) and "Leave it" (``bgleave``). For the question a
    restart-type mode switch met, *mode* is the mode asked for: "Stop and
    bring back" is then ``bgmode<mode><job>`` and the session comes back
    in that mode."""
    tr = tr or i18n.for_chat(chat_id)
    if perm_modes.is_mode(mode):
        stop = InlineKeyboardButton(
            tr.text(_ops.BG_BTN_STOP_AND_BRING),
            callback_data=session_cb(bot, chat_id, sess, f"bgmode{mode}{_bg_key(sess)}"))
    else:
        stop = InlineKeyboardButton(
            tr.text(_ops.BG_BTN_STOP_AND_BRING),
            callback_data=session_cb(bot, chat_id, sess, f"bgforce{_bg_key(sess)}"))
    return InlineKeyboardMarkup([[
        stop,
        InlineKeyboardButton(tr.text(_ops.BG_BTN_LEAVE),
                             callback_data=session_cb(bot, chat_id, sess, "bgleave")),
    ]])


async def _drop_keyboard(query) -> None:
    """The tapped card keeps its text and loses its buttons. Best-effort."""
    from aipager.bot.transport import edit_markup
    try:
        await edit_markup(query, reply_markup=None)
    except Exception:
        log.debug("dropping a background-job card's buttons failed", exc_info=True)


async def _bg_tap_refused(bot: "TelegramBot", query, sess: TrackedSession, chat_id,
                          user_id, person) -> bool:
    """Restart's check for a background-job button, at tap time: True
    (and the tapper told why) when *user_id* may not use it here."""
    refusal = bot._bring_back_refusal(sess, user_id, chat_id)
    if refusal == "prompt":
        await bot._safe_answer(query, person.text(TOAST_CANT_RESTART))
        return True
    if refusal == "foreign":
        await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
        return True
    if refusal:
        from aipager.bot.sibling_text import shown as shown_text
        await bot._safe_answer(query, shown_text(person, refusal), show_alert=True)
        return True
    return False


async def _handle_bg_tap(bot: "TelegramBot", update: Update, query, sess: TrackedSession,
                         action: str, chat_id, user_id, shared, person,
                         job: str | None = None) -> None:
    """``bgback`` (bring it back; asks when the job is busy) and
    ``bgforce`` (stop the job and bring it back); ``bgleave`` (leave it
    running) is the dispatcher's. Each is re-checked like Restart at tap time
    (``_bring_back_refusal``). For an ended session whose conversation a
    background job holds, the first two resume it (R2); a keyed
    ``bgforce`` there stops only the job it was shown for (another holder
    is asked about). On a live session they act only on the park they were
    shown for (*job*, the first characters of its id): any other is out of
    date ("not in the background"). The mode verbs (:data:`BG_MODE_VERBS`)
    are ``bgforce`` that also brings the session back in their mode."""
    if await _bg_tap_refused(bot, query, sess, chat_id, user_id, person):
        return
    mode = BG_MODE_VERBS.get(action)
    force = action == "bgforce" or mode is not None
    is_gone = sess.status == Status.GONE
    if (not is_gone and (not sess.parked_job or job is None
                         or sess.parked_job[:BG_JOB_KEY_LEN] != job)):
        # Not parked, or parked on another job than the button's: a
        # "Stop and bring back" days old must not stop today's job.
        await bot._safe_answer(query, person.text(_ops.BG_TOAST_NOT_PARKED,
                                                  session=sess.label))
        await _drop_keyboard(query)
        return
    if mode == perm_modes.FULL and not bot._may_use_full_access(user_id, chat_id):
        # Full access needs an admin, like every other way into it, also
        # for a session that ended meanwhile.
        from aipager.bot.mode_switch import TOAST_NEEDS_ADMIN_FULL
        await bot._safe_answer(query, person.text(TOAST_NEEDS_ADMIN_FULL), show_alert=True)
        return
    if is_gone:
        async def _reply(text, **kw):
            await _edit(query, text, kw.pop("reply_markup", None))

        await bot._safe_answer(query, person.text(_ops.BG_TOAST_BRINGING_BACK,
                                                  session=sess.label))
        # A mode verb resumes in its mode, as it would have brought the
        # live session back in it.
        extra = {"mode_override": mode} if mode is not None else {}
        if force and job:
            # A keyed button was shown for one job: it forces only that one
            # (an ended session's resume follows its conversation, and a
            # later job may hold it now).
            await bot._do_resume(label=sess.label, reply_fn=_reply, update=update,
                                 query=query, sess=sess, force=True, force_job=job,
                                 **extra)
        else:
            await bot._do_resume(label=sess.label, reply_fn=_reply, update=update,
                                 query=query, sess=sess, force=force, **extra)
        return
    await bot._safe_answer(query, person.text(_ops.BG_TOAST_BRINGING_BACK,
                                              session=sess.label))
    if mode is not None:
        # The mode switch that met the busy job: the session comes back in
        # the mode asked for (what the switch's restart would have done).
        outcome = await bot._bring_back_core(sess, force=True, target_mode=mode)
    else:
        outcome = await bot._bring_back_core(sess, force=force)
    if outcome.ok:
        await _drop_keyboard(query)     # the core said "is back" in the chat
        return
    if outcome.reason == "bg_busy":
        await _edit(query, shared.html(_ops.BG_BUSY_QUESTION, session=sess.label),
                    bg_busy_keyboard(bot, chat_id or 0, sess, shared))
        return
    await _edit(query, _restart_outcome_text(outcome, tr=shared), None)


# ---- rename ------------------------------------------------------------

async def _apply_rename(
    bot: "TelegramBot", sess: TrackedSession, new_label: str, chat_id: int, *,
    reply_target,
) -> None:
    """Validate + collision-check + apply — the direct-rename path both
    ``/rename old new`` and the free-text capture step converge on.
    Mirrors ``server.py:_handle_session_rename``'s own validation
    exactly (same import, same collision rule) so a name chat accepts
    is always one the Mini App would accept too."""
    from aipager.miniapp.launch import validate_session_name

    tr = i18n.for_chat(chat_id)
    clean, err = validate_session_name(new_label)
    if err:
        # The Mini App's own rule, in the chat's language.
        await reply_text(reply_target, tr.html(WARNING_LINE, text=shown(tr, err)),
                         parse_mode="HTML")
        return

    if clean != sess.label:
        existing = bot.registry.find_by_label(clean, chat_id, include_gone=True)
        if existing is not None and (
            existing.status != Status.GONE or existing.claude_session_id
        ):
            await reply_text(reply_target, tr.html(RENAME_EXISTS, session=clean),
                             parse_mode="HTML")
            return

    outcome = await bot._rename_session_core(sess, clean)
    if outcome.changed:
        await reply_text(reply_target, tr.html(RENAMED, old=outcome.previous_label,
                                               new=outcome.new_label), parse_mode="HTML")
    else:
        await reply_text(reply_target, tr.html(RENAME_UNCHANGED, session=sess.label),
                         parse_mode="HTML")


async def handle_rename_cmd(
    bot: "TelegramBot", update: Update, ctx: ContextTypes.DEFAULT_TYPE,
) -> None:
    """``/rename [old] [new]``. Two args → direct rename, no confirm
    (matches the Mini App, which has none either). Fewer args → picker
    of every labelled session, then a free-text prompt for the new
    name (entrypoints.md)."""
    if not await bot._authorize(update):
        return
    text = update.message.text.strip()
    parts = text.split(maxsplit=2)
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)

    if len(parts) >= 3:
        old_label, new_label = parts[1].strip().lstrip("/"), parts[2].strip()
        sess = bot.registry.find_by_label(old_label, chat_id, include_gone=True)
        if sess is None:
            await reply_text(update.message, tr.html(NO_SESSION_HERE, session=old_label),
                             parse_mode="HTML")
            return
        await _apply_rename(bot, sess, new_label, chat_id, reply_target=update.message)
        return

    sessions = [s for s in bot.registry.all_sessions(chat_id).values() if s.label]
    if not sessions:
        await reply_text(update.message, tr.text(RENAME_NONE))
        return
    pick = bare_pick(bot, chat_id, calling_user_id(update), sessions)
    if pick is not None:
        # The one it can mean: straight to its name prompt (4.4); in a
        # group only the person's own target (8.93).
        user_id = update.effective_user.id if update.effective_user else None
        text, kb = _start_rename(bot, chat_id, pick, user_id)
        sent = await reply_text(update.message, text, reply_markup=kb, parse_mode="HTML")
        pending = _rename_pending_map(bot).get((chat_id, user_id))
        sent_id = getattr(sent, "message_id", None)
        if pending is not None:
            if sent is MUTED or sent is SKIPPED or sent is None:
                # The question never went out: nothing may take the next
                # message as its answer (the Name card's rule).
                drop_rename(bot, chat_id, user_id)
            elif isinstance(sent_id, int):
                pending["msg_id"] = sent_id
        return
    sent = await reply_text(update.message, tr.text(RENAME_WHICH),
                            reply_markup=session_picker(bot, chat_id, sessions, "rename",
                                                        glyph="✏️ ",
                                                        user_id=calling_user_id(update)))
    # In a group, the asker's alone (8.94j), like /kill's.
    card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                          kind="rename", command="/rename", picker=True,
                          who=update.effective_user)


# ---- delete --------------------------------------------------------------

def _render_delete_confirm(
    bot: "TelegramBot", chat_id: int, sess: TrackedSession, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    tr = tr or i18n.for_chat(chat_id)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(tr.text(BTN_DELETE),
                             callback_data=session_cb(bot, chat_id, sess, "delete-confirm")),
        InlineKeyboardButton(tr.text(BTN_CANCEL),
                             callback_data=session_cb(bot, chat_id, sess, "delete-cancel")),
    ]])
    return tr.html(DELETE_CONFIRM, session=sess.label), kb


async def handle_delete_cmd(
    bot: "TelegramBot", update: Update, ctx: ContextTypes.DEFAULT_TYPE,
) -> None:
    """``/delete [label]``. No label → picker of GONE sessions. With a
    label → must resolve to a GONE session, else the same 409-style
    refusal the Mini App gives. Either way ends at confirm/cancel."""
    if not await bot._authorize(update):
        return
    text = update.message.text.strip()
    parts = text.split(maxsplit=1)
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)

    if len(parts) < 2:
        sessions = [
            sess for sess in bot.registry.all_sessions(chat_id).values()
            if sess.status == Status.GONE and sess.label
        ]
        if not sessions:
            await reply_text(update.message, tr.text(DELETE_NONE))
            return
        pick = bare_pick(bot, chat_id, calling_user_id(update), sessions)
        if pick is not None:
            # The one it can mean: straight to its confirm (4.4); in a
            # group only the person's own target (8.93).
            body, kb = _render_delete_confirm(bot, chat_id, pick)
            sent = await reply_text(update.message, body, reply_markup=kb, parse_mode="HTML")
            card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                                  kind="delete", command=f"/delete {pick.label}",
                                  who=update.effective_user)
            return
        sent = await reply_text(update.message, tr.text(DELETE_WHICH),
                                reply_markup=session_picker(
                                    bot, chat_id, sessions, "delete", glyph="🗑️ ",
                                    # A shared group marks the sender's own (8.93).
                                    user_id=(calling_user_id(update)
                                             if shared_group(bot, chat_id) else None)))
        card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                              kind="delete", command="/delete", picker=True,
                              who=update.effective_user)
        return

    label = parts[1].strip().lstrip("/")
    sess = bot.registry.find_by_label(label, chat_id, include_gone=True)
    if sess is None:
        await reply_text(update.message, tr.html(NO_SESSION_HERE, session=label),
                         parse_mode="HTML")
        return
    if sess.status != Status.GONE:
        await reply_text(update.message, tr.html(DELETE_STILL_RUNNING, session=sess.label),
                         parse_mode="HTML")
        return
    body, kb = _render_delete_confirm(bot, chat_id, sess)
    sent = await reply_text(update.message, body, reply_markup=kb, parse_mode="HTML")
    card_owner.claim_sent(bot, chat_id, sent, calling_user_id(update),
                          kind="delete", command=f"/delete {sess.label}",
                          who=update.effective_user)


# ---- diff ------------------------------------------------------------

def _diff_stats(files: list[dict]) -> tuple[int, int, int]:
    """``(files_changed, lines_added, lines_removed)`` — added/removed
    counted from lines starting with ``+``/``-`` in each file's patch,
    excluding the ``+++``/``---`` header lines (entrypoints.md's exact
    counting rule)."""
    added = removed = 0
    for f in files:
        patch = f.get("patch")
        if not patch:
            continue
        for line in patch.split("\n"):
            if line.startswith("+++") or line.startswith("---"):
                continue
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1
    return len(files), added, removed


def _concat_patch(files: list[dict]) -> str:
    return "\n".join(f["patch"] for f in files if f.get("patch"))


async def _run_diff(bot: "TelegramBot", sess: TrackedSession, *, target_message) -> None:
    """Shared by ``/diff`` and ``{name}:diff`` — ``target_message`` is
    either ``Update.message`` or ``CallbackQuery.message``; both expose
    ``reply_text``/``reply_document``, so one implementation serves both
    entry points."""
    from aipager.miniapp.diff import collect_diff

    # The chat it is asked in (resolved here: stand-ins take this exact call).
    chat = getattr(target_message, "chat_id", None)
    if not isinstance(chat, int):
        chat = getattr(getattr(target_message, "chat", None), "id", None)
    tr = i18n.for_chat(chat)
    try:
        result = await collect_diff(sess.cwd)
    except Exception:
        # collect_diff documents "never raises", but a promise is not a
        # guarantee — and a stack trace rendered into a chat message is
        # the worst possible way to find out it was broken.
        log.warning("collect_diff raised for %s", sess.label, exc_info=True)
        result = {"available": False, "reason": "git_error"}

    if not result.get("available"):
        reason = result.get("reason", "git_error")
        msg = _DIFF_REASON_TEXT.get(reason, _DIFF_REASON_TEXT["git_error"])
        await reply_text(target_message,
            tr.html(msg, label=sess.label) if "{label}" in msg else tr.html(msg),
            parse_mode="HTML",
        )
        return

    files = result.get("files") or []
    if not files:
        await reply_text(target_message, tr.html(DIFF_NONE, session=sess.label),
                         parse_mode="HTML")
        return

    n_files, added, removed = _diff_stats(files)
    stat_line = tr.n(DIFF_FILES, n_files, session=sess.label, added=added, removed=removed)
    any_unusable = any(f.get("truncated") or f.get("binary") for f in files)
    patch_text = _concat_patch(files)

    if not any_unusable and len(patch_text) < _DIFF_INLINE_THRESHOLD:
        await reply_text(target_message,
            f"{stat_line}\n<pre>{html_mod.escape(patch_text)}</pre>",
            parse_mode="HTML",
        )
        return

    await reply_text(target_message, stat_line, parse_mode="HTML")
    filename = f"{sess.label}.diff"
    doc = io.BytesIO(patch_text.encode("utf-8"))
    doc.name = filename  # never written to disk — built and sent in memory
    await reply_document(target_message, document=doc, filename=filename)


async def handle_diff_cmd(
    bot: "TelegramBot", update: Update, ctx: ContextTypes.DEFAULT_TYPE,
) -> None:
    """``/diff [label]``. No label → this chat's target session.
    With a label → resolves via ``find_by_label``. Read-only, no
    confirm — gated with ``allow_read_only=True``."""
    if not await bot._authorize(update, allow_read_only=True):
        return
    text = update.message.text.strip()
    parts = text.split(maxsplit=1)
    chat_id = calling_chat_id(update)
    tr = i18n.for_update(update)

    if len(parts) < 2:
        user_id = calling_user_id(update)
        if shared_group(bot, chat_id):
            # 8.93: the person's own target (an ended one too, as a DM's
            # ended target is diffed: its folder is still there), else the
            # picker even for one live session, which may be another's.
            sess = bot.registry.own_target(chat_id, user_id)
        else:
            sess = bot.registry.target_for(chat_id, user_id)
        if sess is None:
            live = [s for s in bot.registry.all_sessions(chat_id).values()
                    if s.label and s.status != Status.GONE]
            if not live:
                await reply_text(update.message, tr.text(DIFF_NONE_LIVE))
                return
            sess = bare_pick(bot, chat_id, user_id, live)
            if sess is None:
                sent = await reply_text(update.message, tr.text(DIFF_WHICH),
                                        reply_markup=session_picker(
                                            bot, chat_id, live, "diff", glyph="📝 ",
                                            user_id=user_id if shared_group(bot, chat_id)
                                            else None))
                # In a group, the asker's alone (8.94j); it stays theirs
                # after a tap (the diff is replied under it).
                card_owner.claim_sent(bot, chat_id, sent, user_id,
                                      kind="diff", command="/diff", picker=True,
                                      who=update.effective_user)
                return
    else:
        label = parts[1].strip().lstrip("/")
        sess = bot.registry.find_by_label(label, chat_id, include_gone=True)
        if sess is None:
            await reply_text(update.message, tr.html(NO_SESSION_HERE, session=label),
                             parse_mode="HTML")
            return

    await _run_diff(bot, sess, target_message=update.message)


# ---- per-session preferences ----------------------------------------

SPREF_PICK = Msg("set.text.spref_pick",
                 "👤 <b>Per-session preferences</b>\n\nPick a session to override its "
                 "reply style.",
                 note="/settings > Per-session preferences, above the session list")
SPREF_NONE = Msg("set.text.spref_none", "👤 <b>Per-session preferences</b>\n\nNo sessions yet.",
                 note="/settings > Per-session preferences with no session")
SPREF_ROOT = Msg("set.text.spref_root",
                 "👤 <b>Per-session preferences - [{session}]</b>\n\nOverrides this "
                 "session's reply style. Unset fields fall back to this chat's /settings. "
                 "⭐ marks a field this session has overridden.",
                 note="One session's own reply style; {session} is its name",
                 eg={"session": "x1"})
SPREF_FIELD = Msg("set.text.spref_field",
                  "{title} - for [<b>{session}</b>]\n\n{title} this session uses, "
                  "overriding this chat's own /settings just for it.",
                  note="One setting for one session; {title} is the setting's name "
                       "(with its emoji), {session} the session's name",
                  eg={"title": "📏 Answer length", "session": "x1"})
CHAT_DEFAULT = Msg("set.opt.chat_default", "{option} (chat default)",
                   note="A setting's option that is also the chat's own choice",
                   eg={"option": "Short"})
USE_CHAT_DEFAULT = Msg("set.btn.use_chat_default", "↩️ Use chat default",
                       note="Drops this session's own value: the chat's /settings apply")
CLOSED = Msg("set.text.closed", "Closed.", note="The Per-session preferences menu, closed")
SESSION_GONE = Msg("toast.session_gone_settings",
                   "This session is no longer available - reopen /settings.",
                   note="Pop-up: the tapped session has ended or was renamed")
SPREF_NOT_ALLOWED = Msg("toast.spref_not_allowed",
                        "You can't change this session's preferences.",
                        note="Pop-up: the person may not change this session")


def _tapper(query):
    """What only the tapper sees: their language."""
    from types import SimpleNamespace
    return i18n.for_person(SimpleNamespace(
        callback_query=query, effective_user=getattr(query, "from_user", None),
        effective_chat=None, message=None))


def _render_session_pref_picker(
    bot: "TelegramBot", chat_id: int, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    """``_:spref`` — every session in scope, freshly indexed on each
    render (entrypoints.md: "populated fresh every time the picker ...
    is rendered")."""
    tr = tr or i18n.for_chat(chat_id)
    sessions = sorted(
        (s for s in bot.registry.all_sessions(chat_id).values() if s.label),
        key=lambda s: s.label.lower(),
    )
    table = _register_pref_index(bot, chat_id, [s.name for s in sessions])
    # Index comes from the shared table, never from this list's own
    # position — the table is append-only and stable, so the two orders
    # are not the same once a ⋮ menu has registered a session first.
    rows = [
        [InlineKeyboardButton(
            sess.label,
            callback_data=f"_:spref:{_pref_idx(bot, chat_id, table, sess.name)}")]
        for sess in sessions
    ]
    rows.append([InlineKeyboardButton(tr.text(settings_menu.CLOSE),
                                      callback_data="_:spref:close")])
    text = tr.html(SPREF_PICK if sessions else SPREF_NONE)
    return text, InlineKeyboardMarkup(rows)


def render_session_preferences_root(
    sess: TrackedSession, chat_id: int, *, cb_prefix: str, tr=None,
) -> tuple[str, InlineKeyboardMarkup]:
    """Root view: one row per settable field with its current EFFECTIVE
    value and an override marker, mirroring
    ``settings_menu.render_settings_root``'s shape but scoped to one
    session. Called from exactly two sites — ``/settings → Per-session``
    and a session's ⋮ menu "Preferences" row — with a different
    ``cb_prefix`` per call (design.md decision #3): the two paths can
    never show different fields, labels, or current-value markers
    because they're the same function. In *tr*'s language (the chat's
    when None)."""
    tr = tr or i18n.for_chat(chat_id)
    overrides = sess.preference_overrides()
    effective = resolve_preferences(sess.scope_chat_id or 0, overrides)
    rows = []
    for entry in settings_menu.settings_schema(tr):
        section, field = entry["section"], entry["field"]
        value = getattr(effective, field)
        label = next(
            (o["label"] for o in entry["options"] if o["value"] == value), str(value),
        )
        # A plain star, not the pencil emoji settings_menu's own
        # "formatting" section title already carries (_SECTION_TITLES's
        # "✏️ Simple formatting") — reusing that glyph as an override
        # marker would make every row under that one section look
        # overridden even when it isn't.
        marker = " ⭐" if field in overrides else ""
        rows.append([InlineKeyboardButton(
            f"{tr.text(settings_menu.ROW, title=Safe(entry['title']), value=Safe(label))}"
            f"{marker}",
            callback_data=f"{cb_prefix}:{section}",
        )])
    rows.append([InlineKeyboardButton(tr.text(language_menu.BACK), callback_data="_:spref")])
    text = tr.html(SPREF_ROOT, session=sess.label)
    return text, InlineKeyboardMarkup(rows)


def render_session_preferences_field(
    sess: TrackedSession, chat_id: int, section: str, *, cb_prefix: str, tr=None,
) -> tuple[str, InlineKeyboardMarkup] | None:
    """A field's value list + "Use chat default" + Back, or ``None`` for
    an unrecognised ``section`` — same contract as
    ``settings_menu.render_settings_section``."""
    if section not in _SCHEMA:
        return None
    tr = tr or i18n.for_chat(chat_id)
    entry = {e["section"]: e for e in settings_menu.settings_schema(tr)}[section]
    field = entry["field"]
    overrides = sess.preference_overrides()
    overridden = field in overrides
    override_value = overrides.get(field)
    scope_value = getattr(get_preferences(sess.scope_chat_id or 0), field)
    # The chat's 🎨 Appearance highlight, for the ✅ button only.
    from aipager.bot import appearance
    on = appearance.choice_style(chat_id)

    rows = []
    for option in entry["options"]:
        value = option["value"]
        token = _token_for_value(value)
        current = overridden and value == override_value
        marker = " ✅" if current else ""
        label = (tr.text(CHAT_DEFAULT, option=Safe(option["label"]))
                 if value == scope_value else option["label"])
        rows.append([InlineKeyboardButton(
            f"{label}{marker}",
            callback_data=f"{cb_prefix}:{section}:{token}",
            style=on if current else None,
        )])
    rows.append([InlineKeyboardButton(
        tr.text(USE_CHAT_DEFAULT) + ("" if overridden else " ✅"),
        callback_data=f"{cb_prefix}:{section}:default",
        style=None if overridden else on,
    )])
    rows.append([InlineKeyboardButton(tr.text(language_menu.BACK), callback_data=cb_prefix)])

    text = tr.html(SPREF_FIELD, title=Safe(html_mod.escape(entry["title"])),
                   session=sess.label)
    return text, InlineKeyboardMarkup(rows)


async def _handle_spref_callback(
    bot: "TelegramBot", query, chat_id: int, action: str,
) -> bool:
    """Dispatch for every ``_:spref...`` callback. ``action`` is the raw
    string after the leading ``_:`` sentinel — see the parts breakdown
    in the docstring of :func:`handle_callback`."""
    rest = action[len("spref"):]  # "" | ":<idx>" | ":<idx>:<section>" | ":<idx>:<section>:<token>"
    parts = [p for p in rest.split(":") if p != ""]
    person = _tapper(query)

    if not parts:
        text, kb = _render_session_pref_picker(bot, chat_id)
        await _edit(query, text, kb)
        return True

    if len(parts) == 1:
        if parts[0] == "close":
            await _edit(query, i18n.for_chat(chat_id).html(CLOSED), None)
            return True
        sess = _resolve_pref_index(bot, chat_id, parts[0])
        if sess is None:
            await bot._safe_answer(query, person.text(SESSION_GONE))
            return True
        text, kb = render_session_preferences_root(
            sess, chat_id, cb_prefix=f"_:spref:{parts[0]}",
        )
        await _edit(query, text, kb)
        return True

    if len(parts) == 2:
        idx_token, section = parts
        sess = _resolve_pref_index(bot, chat_id, idx_token)
        if sess is None:
            await bot._safe_answer(query, person.text(SESSION_GONE))
            return True
        rendered = render_session_preferences_field(
            sess, chat_id, section, cb_prefix=f"_:spref:{idx_token}",
        )
        if rendered is None:
            await bot._safe_answer(query, person.text(language_menu.INVALID_CALLBACK))
            return True
        text, kb = rendered
        await _edit(query, text, kb)
        return True

    if len(parts) == 3:
        idx_token, section, token = parts
        sess = _resolve_pref_index(bot, chat_id, idx_token)
        if sess is None:
            await bot._safe_answer(query, person.text(SESSION_GONE))
            return True
        user_id = query.from_user.id if getattr(query, "from_user", None) else None
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(SPREF_NOT_ALLOWED))
            return True
        entry = _SCHEMA.get(section)
        if entry is None:
            await bot._safe_answer(query, person.text(language_menu.INVALID_CALLBACK))
            return True
        field = entry["field"]
        attr = PREFERENCE_OVERRIDE_FIELDS[field]
        if token == "default":
            setattr(sess, attr, None)
            bot.registry.mark_dirty()
        else:
            value = _value_for_token(section, token)
            if value is None or not is_valid_value(field, value):
                await bot._safe_answer(query, person.text(language_menu.INVALID_VALUE))
                return True
            setattr(sess, attr, value)
            bot.registry.mark_dirty()
        rendered = render_session_preferences_field(
            sess, chat_id, section, cb_prefix=f"_:spref:{idx_token}",
        )
        if rendered is not None:
            text, kb = rendered
            await _edit(query, text, kb)
        return True

    await bot._safe_answer(query, person.text(language_menu.INVALID_CALLBACK))
    return True


# ---- text capture (rename) --------------------------------------------

async def maybe_handle_text(
    bot: "TelegramBot", update: Update, ctx: ContextTypes.DEFAULT_TYPE, text: str,
) -> bool:
    """``True`` iff this text was consumed as the sender's own pending
    rename's new name. Called from ``_handle_message`` before every other
    branch. Only the person who asked answers (roadmap 8.86): anyone
    else's message routes as if no rename were pending. A message of
    theirs that is not the answer (a reply to another message, ``stop``,
    a template) closes the rename and routes as usual, the same rule as
    the Name card's; an expired one is dropped and the message routes."""
    chat_id = calling_chat_id(update)
    if chat_id is None:
        return False
    user_id = update.effective_user.id if update.effective_user else None
    renames = _rename_pending_map(bot)
    pending = renames.get((chat_id, user_id))
    if pending is None:
        return False

    from aipager.bot import new_flow  # local: import cycle
    if new_flow._is_expired(pending):
        close_rename(bot, chat_id, user_id, _RENAME_EXPIRED_TEXT)
        return False
    verdict = new_flow._not_for_the_card(
        bot, update, {"step": "rename", "msg_id": pending.get("msg_id")}, text)
    if verdict == "close":
        close_rename(bot, chat_id, user_id)
    if verdict:
        return False
    renames.pop((chat_id, user_id), None)

    sess = bot.registry.get(pending["session_name"])
    if sess is None:
        await reply_text(update.message, i18n.for_update(update).text(RENAME_GONE))
        return True

    if not bot._can_prompt_user(user_id, chat_id):
        await reply_text(update.message, i18n.for_update(update).text(RENAME_NOT_ALLOWED))
        return True

    await _apply_rename(bot, sess, text.strip(), chat_id, reply_target=update.message)
    return True


# ---- callback dispatch -------------------------------------------------

def session_cb(bot: "TelegramBot", chat_id: int, sess: TrackedSession,
               verb: str) -> str:
    """Build a session-scoped callback that always fits Telegram's cap.

    ``callback_data`` is limited to **64 bytes**. Embedding the internal
    session name blows that: names are themselves capped at 64 bytes by
    ``inject.launch_session``, so ``{name}:restart-confirm`` reached 68
    bytes for a realistic label plus its scope suffix — Telegram rejects
    the whole keyboard, so one long-named session would break every
    button in the message, not just its own.

    Indices come from the same stable per-chat table the preferences
    picker uses, so a button keeps working for as long as its session
    exists and fails closed afterwards.

    ``chat_id`` derivation asymmetry (review-1.md rev-iter1-003): every
    caller of this function computes ``chat_id`` as
    ``transport.resolve_chat_id_int(sess) or 0`` (the session's OWN
    stamped ``scope_chat_id``, since a keyboard builder is only ever
    handed ``sess`` — design.md rejected threading a new ``Update``
    parameter through nine signatures). Resolution
    (:func:`resolve_short_cb`, called from ``callbacks.py`` with the
    REAL inbound Update) instead uses ``transport.calling_chat_id(update)
    or 0`` — the chat the tap physically arrived from. These are two
    different functions computing what must be the same per-chat table
    key, and they are safe to differ only because they can never
    disagree in the one case that would matter: a genuine tap always
    arrives in the same chat the message (and therefore the button) was
    sent to, so ``calling_chat_id(update)`` at tap time equals whatever
    chat_id was live when this function registered the index at render
    time. The only way the two derivations could diverge is
    ``resolve_chat_id_int(sess)`` returning ``None`` -> ``0`` for an
    unstamped session — but that is also the case where
    ``bot.send_message(resolve_chat_id(sess), ...)`` would already fail
    to deliver the message the button lives in, so the mismatched-bucket
    case fails closed ("no longer available"), not open into another
    chat's table. Keep it this way (don't quietly make them the same
    function) unless you also thread a real ``Update``/chat id into
    every builder call site — see design.md's own reasoning for why that
    was rejected.
    """
    table = _register_pref_index(bot, chat_id, [sess.name])
    return f"_:sx:{_pref_idx(bot, chat_id, table, sess.name)}:{verb}"


def resolve_short_cb(
    bot: "TelegramBot", chat_id: int, session_name: str, action: str,
) -> tuple[str, str] | None:
    """Resolve the indexed short form back to a real session, ONCE,
    centrally — ``callbacks.py._handle_callback`` calls this
    immediately after splitting ``cb_data``, before ``new_flow`` or
    :func:`handle_callback` see the pair, so every downstream branch
    (this module's own, and every ``callbacks.py`` branch below it)
    keeps working on an already-resolved ``(session_name, verb)`` pair
    exactly as it did before the short form existed.

    - not the short form (anything except ``session_name == "_"`` with
      ``action`` starting ``"sx:"``) → returns the pair UNCHANGED, so
      every other namespace (the long form, ``_:spref``, ``_:nw:...``,
      ``_:set...``, the ⋮-menu's own long-form verbs) passes through
      untouched.
    - short form, resolves → ``(resolved.name, verb)``.
    - short form, stale/malformed (out-of-range index, session gone,
      a truncated ``sx:`` token) → ``None``. The caller answers "That
      session is no longer available" and stops — it must never fall
      through to a stale or wrong session.
    """
    if session_name != "_" or not action.startswith("sx:"):
        return session_name, action
    parts = action.split(":", 2)
    if len(parts) != 3:
        return None
    resolved = _resolve_pref_index(bot, chat_id, parts[1])
    if resolved is None:
        return None
    return resolved.name, parts[2]


async def handle_callback(
    bot: "TelegramBot", update: Update, query, session_name: str, action: str,
) -> bool:
    """``True`` iff this callback was handled here — the caller
    (``callbacks.py``'s ``_handle_callback``) returns immediately in
    that case; ``False`` lets it fall through to its own existing
    branches (kill/stop/settings/etc.) or new_flow's wizard.

    PRECONDITION: ``session_name``/``action`` have already been through
    :func:`resolve_short_cb` by the time they reach here —
    ``callbacks.py._handle_callback`` does that ONCE, centrally, right
    after splitting ``cb_data`` and before either this function or
    ``new_flow.handle_callback`` is consulted. This function no longer
    decodes ``_:sx:<idx>:<verb>`` itself; a caller that skips the
    central resolution and hands this function a raw short-form pair
    will fall through to "Session not found" like any other unknown
    name, not silently misbehave.

    Two disjoint families:
    - ``_:spref...`` (session_name == "_") — per-session preferences,
      dispatched to :func:`_handle_spref_callback`.
    - ``{name}:<action>`` for every action in :data:`_SESSION_ACTIONS`.
    """
    chat_id = calling_chat_id(update)

    if session_name == "_" and action.startswith("spref"):
        return await _handle_spref_callback(bot, query, chat_id, action)

    # Sentinel namespaces are not sessions. `__voice__:restart` collides
    # with our own "restart" action verb, and claiming it broke the
    # "Restart daemon now" button that appears after installing the voice
    # extra — it answered "Session not found" instead. Decline anything
    # dunder-wrapped so a future sentinel cannot be swallowed either.
    if session_name.startswith("__") and session_name.endswith("__"):
        return False

    if action not in _SESSION_ACTIONS and not (
            (action.startswith("endok") and action[5:].isdigit())
            or (action.startswith("restartok") and action[9:].isdigit())
            or (action.startswith("clearok") and action[7:].isdigit())
            or (action.startswith("modeask") and action[7:].isdigit())
            or (action.startswith("modeauto") and action[8:].isdigit())
            or (action.startswith("modefull") and action[8:].isdigit())
            or parse_bg_verb(action) is not None
            or resume_dialog.parse_verb(action) is not None
            or peer_hold_card.parse_verb(action) is not None):
        return False

    # The card is the chat's; a pop-up is the tapper's.
    shared = i18n.for_update(update)
    person = i18n.for_person(update)
    sess = bot.registry.get(session_name)
    if sess is None:
        await bot._safe_answer(query, person.text(TOAST_NOT_FOUND))
        return True

    user_id = query.from_user.id if getattr(query, "from_user", None) else None

    if action == "menu":
        text, kb = _render_session_menu(bot, chat_id, sess)
        await _edit(query, text, kb)
        return True

    if action == "talk":
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_SEND))
            return True
        if sess.status == Status.GONE or (
                session_foreign_to(sess, chat_id)):
            await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
            return True
        bot.registry.set_target(sess.name, chat_id, user_id)
        bot.registry.mark_dirty()
        # The pinned bar's target line (it returns at once: its own task).
        await bot._maybe_update_bot_name(sess.name)
        await bot._safe_answer(query, person.text(TOAST_TARGET, session=sess.label))
        # A "Which session?" card: the message it asked about goes there
        # too, as if it had been sent there (roadmap 8.94i).
        held = held_message.take(bot, chat_id, _tapped_id(query), user_id)
        if held is not None and held.used:
            return True         # a second tap: the first one sent it
        # Whatever the card becomes, it is no longer the asker's alone (a
        # "Which session?" card that held nothing turns into the shared
        # status list below).
        card_owner.release(bot, chat_id, _tapped_id(query))
        if held is not None:
            if not held_message.is_fresh(held):
                await _edit(query, shared.html(held_message.TOO_OLD), None)
                return True
            try:
                went = await held.resend(sess)
            except Exception:
                # Used up all the same: the card must not look usable.
                log.exception("[%s] sending a held message failed", sess.label)
                went = False
            # A refusal said why under the message itself.
            await _edit(query, shared.html(SENT_TO if went else NOT_SENT_TO,
                                           session=sess.label), None)
            return True
        text, kb = bot._render_status_list(chat_id, update)
        await _edit(query, text, kb)
        return True

    if action == "end":
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_END))
            return True
        if sess.status == Status.GONE:
            text, kb = _render_session_menu(bot, chat_id, sess)
            await _edit(query, text, kb)
            # A /kill picker it may have been is now the menu, everyone's.
            card_owner.release(bot, chat_id, _tapped_id(query))
            await bot._safe_answer(query, person.text(TOAST_ALREADY_ENDED))
            return True
        text, kb = render_end_confirm(bot, chat_id, sess)
        await _edit(query, text, kb)
        card_owner.claim(bot, chat_id, _tapped_id(query), user_id,
                         kind="end", command=f"/kill {sess.label}",
                         who=getattr(query, "from_user", None))
        return True

    if action.startswith("endok") and action[5:].isdigit():
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_END))
            return True
        if session_foreign_to(sess, chat_id):
            await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
            return True
        if sess.is_resuming():
            # GONE until the resume's launch lands, and the End it would
            # need then carries a new turn: this button cannot be the one.
            await bot._safe_answer(query, person.text(TOAST_RESUMING_KILL, session=sess.label))
        elif sess.status == Status.GONE:
            await bot._safe_answer(query, person.text(TOAST_ALREADY_ENDED))
        elif not sess.tap_is_for_this_turn(None, turn=int(action[5:])):
            # A new turn started since End was tapped: the confirm is for
            # work the person never saw.
            await bot._safe_answer(query, person.text(TOAST_MOVED_ON_END, session=sess.label))
            text, kb = _render_session_menu(bot, chat_id, sess)
            await _edit(query, text, kb)
            return True
        else:
            outcome = await bot._kill_session_core(sess.name, sess.label)
            # In a group, who ended it (roadmap 8.91c); "" in a DM.
            by = bot._actor_label(user_id, chat_id, getattr(query, "from_user", None))
            if outcome.result == "killed":
                toast = (person.text(TOAST_ENDED_BY, session=sess.label, person=Command(by))
                         if by else person.text(TOAST_ENDED, session=sess.label))
            else:
                toast = person.text({
                    "resuming": TOAST_RESUMING_RETRY,
                    "still_running": TOAST_DID_NOT_STOP,
                }.get(outcome.result, TOAST_NOT_FOUND_NAMED), session=sess.label)
            await bot._safe_answer(query, toast)
            if outcome.result == "killed":
                card_owner.release(bot, chat_id, _tapped_id(query))
                # What remains, under what happened: the ended session has
                # left the list, so the list alone would not say.
                text, kb = bot._render_status_list(chat_id, update)
                ended = (shared.html(ENDED_BY, session=sess.label, person=Command(by)) if by
                         else shared.html(ENDED, session=sess.label))
                await _edit(query, f"{ended}\n\n{text}", kb)
                return True
        text, kb = bot._render_status_list(chat_id, update)
        await _edit(query, text, kb)
        return True

    if action == "mode_show":
        if session_foreign_to(sess, chat_id):
            await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
            return True
        if sess.status == Status.GONE:
            await bot._safe_answer(query, person.text(TOAST_ENDED_SESSION))
            return True
        text, kb = bot._render_mode_card(chat_id, sess)
        await _edit(query, text, kb)
        # A /mode picker's row: the mode card is everyone's (a switch from
        # it draws a confirm that is the tapper's).
        card_owner.release(bot, chat_id, _tapped_id(query))
        return True

    if (action.startswith("modeask") or action.startswith("modeauto")
            or action.startswith("modefull")):
        # /mode's switch, only for someone who may prompt here. One that
        # relaunches the session (into or out of Full access) acts only on
        # the turn the card showed; Ask <-> Auto kills nothing, so any turn.
        target = next(m for m in perm_modes.MODES if action.startswith(f"mode{m}"))
        shown = int(action[len(f"mode{target}"):])
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_CHANGE))
            return True
        if session_foreign_to(sess, chat_id):
            await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
            return True
        if sess.status == Status.GONE:
            await bot._safe_answer(query, person.text(TOAST_ENDED_SESSION))
            return True
        if bot._already_in_mode(sess, target):
            # Before the turn check: a switch made elsewhere relaunched the
            # session (a new turn), and "already in" is what happened. It
            # changes nothing, so it is right on any turn.
            await bot._safe_answer(query, person.text(
                TOAST_ALREADY_IN, session=sess.label,
                mode=Safe(mode_labels.shown_label(person, sess, html=False))))
            text, kb = bot._render_mode_card(chat_id, sess)
            await _edit(query, text, kb)
            return True
        if (sess.mode_switch_restarts(target)
                and not sess.tap_is_for_this_turn(None, turn=shown)):
            await bot._safe_answer(query, person.text(TOAST_MOVED_ON_SWITCH, session=sess.label))
            text, kb = bot._render_mode_card(chat_id, sess)
            await _edit(query, text, kb)
            return True
        # The card itself becomes the confirm, the switch and the result
        # (operator, 2026-10-01): no second message to leave it stale.
        await bot._mode_flow(sess, target, query.message,
                             may_full=bot._may_use_full_access(user_id, chat_id),
                             chat_id=chat_id, query=query, requester=user_id)
        return True

    if action == "menu-close":
        await _edit(query, shared.html(MENU_CLOSED, session=sess.label), None)
        return True

    if action == "resume":
        # Authorization re-checked at TAP time, like every other verb here:
        # a gone session's menu can sit on screen for days.
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_RESUME))
            return True
        if sess.status != Status.GONE or not sess.claude_session_id:
            # State moved under the button — it was resumed elsewhere, or
            # came back to life. Re-render rather than fail into
            # `_do_resume_core`'s `not_gone`/`no_transcript`.
            text, kb = _render_session_menu(bot, chat_id, sess)
            await _edit(query, text, kb)
            await bot._safe_answer(query, person.text(TOAST_CANT_RESUME_NOW))
            return True
        # Same mode step `/resume` uses, and the same keyboard builder
        # — one resume flow, reached from two places.
        bot._resume_mode_pending[sess.name] = sess.label
        await _edit(
            query, shared.html(RESUME_AS, session=sess.label),
            # "(default)" marks what a plain resume gives this person: a
            # session saved in Full access comes back in Auto for a
            # non-admin (roadmap 8.83), who is not offered Full access.
            bot._build_resume_mode_keyboard(
                sess, sess.perm_mode, chat_id=chat_id,
                may_full=bot._may_use_full_access(user_id, chat_id)),
        )
        # In a group, its mode buttons are the resumer's alone (8.94j).
        card_owner.claim(bot, chat_id, _tapped_id(query), user_id,
                         kind="resume", command="",
                         who=getattr(query, "from_user", None))
        return True

    if action in ("resume-ask", "resume-auto", "resume-full", "resume-cancel"):
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_RESUME))
            return True
        bot._resume_mode_pending.pop(sess.name, None)
        if action == "resume-cancel":
            card_owner.release(bot, chat_id, _tapped_id(query))
            await _edit(query, shared.html(CANCELLED), None)
            return True

        async def _reply(text, **kw):
            await _edit(query, text, kw.pop("reply_markup", None))

        # `_do_resume` is the wrapper `/resume`'s own mode buttons call —
        # not a second resume implementation. Exactly the session this
        # button names (roadmap 8.78): by label, another chat's session of
        # the same name could be resumed and its last response shown here.
        # Full access needs an admin: the tap gate (tap_gate.py) requires
        # MANAGE for `resume-full` before this handler runs, and
        # `_do_resume` re-checks it.
        await bot._do_resume(
            label=sess.label, reply_fn=_reply,
            update=update, query=query, sess=sess,
            mode_override=action.removeprefix("resume-"),
        )
        # Only now: until the card shows the result, its buttons stay the
        # resumer's (as the restart confirm's do, 8.91c).
        card_owner.release(bot, chat_id, _tapped_id(query))
        return True

    if action == "restart":
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_RESTART))
            return True
        text, kb = _render_restart_confirm(bot, chat_id, sess)
        await _edit(query, text, kb)
        card_owner.claim(bot, chat_id, _tapped_id(query), user_id,
                         kind="restart", command=f"/restart {sess.label}",
                         who=getattr(query, "from_user", None))
        return True

    if action.startswith("restartok") and action[9:].isdigit():
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_RESTART))
            return True
        if session_foreign_to(sess, chat_id):
            await bot._safe_answer(query, person.text(TOAST_NOT_HERE))
            return True
        if not sess.tap_is_for_this_turn(None, turn=int(action[9:])):
            # A new turn started since the confirm was shown: restarting
            # would destroy work the person never saw.
            await bot._safe_answer(query, person.text(TOAST_MOVED_ON_RESTART,
                                                      session=sess.label))
            text, kb = _render_session_menu(bot, chat_id, sess)
            await _edit(query, text, kb)
            return True
        # A restart relaunches the session: a role without can_manage only
        # for one inside its members' root folder.
        from aipager import member_root
        from aipager.bot.sibling_text import shown as shown_text
        refusal = member_root.relaunch_refusal(bot, user_id, chat_id, sess.cwd)
        if refusal:
            await bot._safe_answer(query, shown_text(person, refusal), show_alert=True)
            return True
        await bot._safe_answer(query, person.text(TOAST_RESTARTING, session=sess.label))
        outcome = await bot._restart_session_core(sess)
        # A busy Claude Code background job in the way: the question,
        # with its buttons, in place of the confirm.
        kb = (bg_busy_keyboard(bot, chat_id or 0, sess, shared)
              if outcome.reason == "bg_busy" else None)
        await _edit(query, _restart_outcome_text(
            outcome, bot._actor_label(user_id, chat_id, getattr(query, "from_user", None)),
            tr=shared), kb)
        # Only now: the card keeps its buttons for the whole restart, and
        # until it shows the result they stay the requester's (8.91c).
        card_owner.release(bot, chat_id, _tapped_id(query))
        return True

    if action == "bgleave":
        if not await _bg_tap_refused(bot, query, sess, chat_id, user_id, person):
            await _edit(query, shared.html(_ops.BG_LEFT, session=sess.label), None)
        return True
    bg = parse_bg_verb(action)
    if bg is not None:
        await _handle_bg_tap(bot, update, query, sess, bg[0], chat_id, user_id,
                             shared, person, job=bg[1])
        return True
    # A question Claude Code asks in the terminal (roadmap 8.127): its
    # card's buttons, keyed by the opening they were shown for.
    rd = resume_dialog.parse_verb(action)
    if rd is not None:
        await resume_dialog.handle_tap(bot, update, query, sess, rd[0], rd[1],
                                       chat_id, user_id, shared, person)
        return True
    # Claude Code's held message from another session: Deliver / Decline,
    # keyed by the opening they were shown for.
    ph = peer_hold_card.parse_verb(action)
    if ph is not None:
        await peer_hold_card.handle_tap(bot, update, query, sess, ph[0], ph[1],
                                        chat_id, user_id, shared, person)
        return True

    if action == "restart-confirm":
        # The confirm before restartok<turn_key> (P4). One still sitting in
        # a chat does nothing: nothing can tell which turn it was for.
        await bot._safe_answer(query, person.text(TOAST_RESTART_STALE))
        return True

    if action == "restart-cancel":
        card_owner.release(bot, chat_id, _tapped_id(query))
        await _edit(query, shared.html(RESTART_CANCELLED, session=sess.label), None)
        return True

    if action == "clear":
        await _handle_clear_tap(bot, query, sess, chat_id, user_id, person)
        return True

    if action.startswith("clearok") and action[7:].isdigit():
        await _handle_clear_confirm(bot, query, sess, int(action[7:]), chat_id, user_id,
                                    shared, person)
        return True

    if action == "clear-cancel":
        card_owner.release(bot, chat_id, _tapped_id(query))
        await _edit(query, shared.html(CLEAR_CANCELLED, session=sess.label), None)
        return True

    if action == "rename":
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_RENAME))
            return True
        msg_id = getattr(getattr(query, "message", None), "message_id", None)
        text, kb = _start_rename(bot, chat_id, sess, user_id,
                                 msg_id if isinstance(msg_id, int) else None)
        await _edit(query, text, kb)
        # A /rename picker is now the name question, which answers only
        # its asker by its own record (rename-cancel, 8.86).
        card_owner.release(bot, chat_id, _tapped_id(query))
        return True

    if action == "rename-cancel":
        renames = _rename_pending_map(bot)
        tapped = getattr(getattr(query, "message", None), "message_id", None)
        tapped = tapped if isinstance(tapped, int) else None

        def _is_this_question(p: dict) -> bool:
            # The tapped message when both are known, else its session.
            if tapped is not None and p.get("msg_id") is not None:
                return p["msg_id"] == tapped
            return p.get("session_name") == sess.name

        own = renames.get((chat_id, user_id))
        own_here = own is not None and _is_this_question(own)
        if not own_here and any(
                key[0] == chat_id and key[1] != user_id and _is_this_question(p)
                for key, p in renames.items()):
            # Someone else's question (roadmap 8.86): theirs to cancel.
            await bot._safe_answer(query, person.text(TOAST_NOT_YOUR_RENAME), show_alert=True)
            return True
        if own_here:
            renames.pop((chat_id, user_id), None)
        await _edit(query, shared.html(RENAME_CANCELLED), None)
        return True

    if action == "delete":
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_DELETE))
            return True
        if sess.status != Status.GONE:
            await bot._safe_answer(query, person.text(TOAST_STILL_RUNNING))
            return True
        if sess.is_resuming():
            # Don't even draw the confirm: the tap after it would be
            # refused anyway (roadmap 8.16).
            await bot._safe_answer(query, person.text(_RESUMING_REFUSAL))
            return True
        text, kb = _render_delete_confirm(bot, chat_id, sess)
        await _edit(query, text, kb)
        card_owner.claim(bot, chat_id, _tapped_id(query), user_id,
                         kind="delete", command=f"/delete {sess.label}",
                         who=getattr(query, "from_user", None))
        return True

    if action == "delete-confirm":
        if not bot._can_prompt_user(user_id, chat_id):
            await bot._safe_answer(query, person.text(TOAST_CANT_DELETE))
            return True
        if sess.status != Status.GONE:
            await bot._safe_answer(query, person.text(TOAST_STILL_RUNNING))
            return True
        # A session stays GONE for the whole of a resume's launch, so the
        # check above passes while it is coming back; removing it here
        # would strand that resume on an orphan (roadmap 8.16).
        if sess.is_resuming():
            await bot._safe_answer(query, person.text(_RESUMING_REFUSAL))
            return True
        label = sess.label
        card_owner.release(bot, chat_id, _tapped_id(query))
        # registry.remove() does NOT call mark_dirty() itself — must be
        # called explicitly, same footgun server.py:1233-1238 flags.
        bot.registry.remove(sess.name)
        bot.registry.mark_dirty()
        by = bot._actor_label(user_id, chat_id, getattr(query, "from_user", None))
        await _edit(query, shared.html(DELETED_BY, session=label, person=Command(by)) if by
                    else shared.html(DELETED, session=label), None)
        return True

    if action == "delete-cancel":
        card_owner.release(bot, chat_id, _tapped_id(query))
        await _edit(query, shared.html(DELETE_CANCELLED, session=sess.label), None)
        return True

    if action == "diff":
        await _run_diff(bot, sess, target_message=query.message)
        return True

    return False


__all__ = [
    "handle_callback",
    "handle_delete_cmd",
    "handle_diff_cmd",
    "handle_rename_cmd",
    "handle_restart_cmd",
    "maybe_handle_text",
    "render_session_preferences_field",
    "render_session_preferences_root",
]
