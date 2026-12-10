"""Pure-function helpers shared across the bot package.

These helpers don't reach into ``TelegramBot`` state — they take all
inputs as arguments and return values. Keeping them in their own
module means the larger ``bot`` mixins can be unit-tested without
constructing a full bot instance.

Sections:

- Telegram-side primitives: ``_send_with_retry``, ``_safe_truncate``,
  ``_md_safe_boundaries``.
- The plain-reply seam (flood mute, roadmap 8.17b): ``reply_text``,
  ``reply_document``, ``edit_message``, ``edit_text``, ``edit_markup``,
  ``edit_text_at``, ``send_text`` and the ``MUTED`` value they return
  for a muted chat.
- "Bot blocked by user" detection: ``_log_blocked_once``,
  ``_is_bot_blocked``.
- Write/Edit diff rendering: ``_truncate_diff``, ``_build_diff_block``.
- Claude API error pattern matching: ``_ERROR_PATTERNS``,
  ``_RETRY_AFTER_RE``, ``_extract_retry_after``, ``_detect_api_error``.
- Document uploads: ``document_upload`` (``.md`` files go out as
  ``text/markdown``).
- Constants: ``TELEGRAM_MAX_*``, ``_TRUNC_SUFFIX``, ``ACTION_VERBS``,
  ``_PERSONAL_MODE_SENTINEL``.

The ``TruncationFailed`` exception type lives here too — it's part of
the send pipeline contract.
"""

from __future__ import annotations

import difflib
import html as html_mod
import logging
import re
import time

from telegram import InputFile
from telegram.error import BadRequest, ChatMigrated, Forbidden, RetryAfter

from aipager import bidi_guard
from aipager.i18n import Msg
from aipager.bot.flood import MUTE, FloodMuted
from aipager.bot.flood_budget import FloodSkipped
from aipager.config import TELEGRAM_MAX_RETRY_AFTER
from aipager.report import counters as report_counters
from aipager.report import store as report_store
from aipager.team import Role, User as TeamUser

log = logging.getLogger("aipager.bot.transport")

MARKDOWN_MIME = "text/markdown"


def utf16_len(text: str) -> int:
    """*text*'s length as Telegram counts it: in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def document_upload(data: bytes, filename: str) -> InputFile:
    """``data`` as a ``send_document`` payload named ``filename``, with a
    ``.md`` name always sent as ``text/markdown``.

    PTB guesses the upload's MIME type from the file name with Python's
    ``mimetypes``, whose built-in table has no ``.md`` before Python 3.13;
    it only knows the type when the host has an ``/etc/mime.types`` that
    lists it, and otherwise sends ``application/octet-stream``. Telegram
    keeps the type the sender gives (``Document.mime_type``), so the long
    answer and full-log files carry it explicitly instead of depending on
    the host. Any other name keeps PTB's own guess."""
    upload = InputFile(data, filename=filename)
    if filename.lower().endswith(".md"):
        upload.mimetype = MARKDOWN_MIME
    return upload


def calling_chat_id(source) -> int | None:
    """Chat id of an inbound Update or CallbackQuery (the calling scope).

    Used to scope label→session lookups so a `/jim` in one scope can't
    resolve another scope's `jim`. Returns None when it can't be
    determined (callers then fall back to label-only matching).
    """
    chat = getattr(getattr(source, "effective_chat", None), "id", None)
    if chat is not None:
        return chat
    msg = getattr(source, "message", None)
    chat = getattr(getattr(msg, "chat", None), "id", None)
    return chat


def calling_user_id(source) -> int | None:
    """Telegram user id of whoever sent an inbound Update or tapped a
    CallbackQuery, or ``None``. Only a real int counts: a group member's
    own message target (roadmap 8.90) is keyed by it."""
    user = (getattr(source, "effective_user", None)
            or getattr(source, "from_user", None))
    uid = getattr(user, "id", None)
    if isinstance(uid, int) and not isinstance(uid, bool):
        return uid
    return None


def home_chat() -> tuple[int, str] | None:
    """``(chat_id, kind)`` of the home chat (``scope.home_scope`` over the
    bot's LIVE scopes and policy, so a SIGUSR1 reload is honoured), or
    ``None`` in personal/legacy mode. See :func:`aipager.state.home_chat`."""
    from aipager.state import home_chat as _home_chat
    return _home_chat()


def resolve_chat_id(sess):
    """Destination chat for a session's outbound notifications (Phase B).

    Returns the session's ``scope_chat_id`` (an int) when set. In scope
    mode a session not stamped (``scope_chat_id == 0``, a missed stamp:
    WARNING once, roadmap 8.72) goes to the chat it would be stamped
    with, its name's scope suffix, else :func:`home_chat` (the owner's
    DM, from the bot's live scopes, roadmap 8.82; never "prefer the
    group"), never "any chat". Personal/legacy mode: the global
    ``config.CHAT_ID`` (a str), the pre-multi-scope behavior exactly.
    Read at call time so the value tracks runtime config.
    """
    if sess.scope_chat_id:
        return sess.scope_chat_id
    home = home_chat()
    if home is not None:
        from aipager.state import chat_from_name, warn_unstamped
        warn_unstamped(sess)
        return (chat_from_name(sess.name) or home)[0]
    from aipager import config
    return config.CHAT_ID


def resolve_chat_id_int(sess) -> int | None:
    """``int``-cast :func:`resolve_chat_id`, never raising.

    A session with no stamped scope (``scope_chat_id == 0``) falls back
    to ``config.CHAT_ID``, which is a perfectly normal empty string on
    an unconfigured/pre-wizard install or a scope-only (v2) install that
    never set the legacy single-chat env var — plenty of the test suite
    exercises exactly this combination deliberately. Any caller that
    needs a definite numeric chat id for a rich-message API call must go
    through this rather than ``int(resolve_chat_id(sess))`` directly, so
    an unresolvable id degrades to "this call can't be made" (``None``,
    handled by the caller's own fallback) instead of raising a
    ``ValueError`` that aborts whatever's left of the caller — up to and
    including the rest of a turn's answer never being delivered.

    Also the ``chat_id`` every session-scoped keyboard builder passes to
    ``session_parity.session_cb`` (as ``resolve_chat_id_int(sess) or
    0``) — see that function's docstring for why deriving it from
    ``sess`` here, rather than from ``calling_chat_id(update)`` the way
    :func:`resolve_short_cb` does at tap time, is safe.
    """
    raw = resolve_chat_id(sess)
    try:
        return int(raw)
    except (TypeError, ValueError):
        log.warning("no numeric chat id resolved for %r (raw=%r)",
                    getattr(sess, "label", sess), raw)
        return None


# Roadmap 8.74 (D-G): the reply to a slash command a restricted sender may
# not send. Plain words, no em dash (UI text).
NEEDS_ADMIN_REPLY = Msg("tx.needs_admin", "That command needs an admin.",
                        note="Reply or pop-up: a command only an admin may send")
NEEDS_OWNER_REPLY = Msg("tx.needs_owner", "Only the owner can send that command.",
                        note="Reply: a Claude Code command only the owner may send from "
                             "Telegram (/artifacts, the owner's claude.ai pages)")
# Roadmap 8.83: a resume that would bring a session back in Full access
# for someone who is not an admin brings it back in Auto and says why.
RESUME_FULL_NEEDS_ADMIN = Msg("tx.full_needs_admin", "Full access mode needs an admin.",
                              note="Why a resumed session came back in Auto, not Full "
                                   "access; Auto and Full access are the mode names")
# Retry of another member's slash command, tapped by someone who could
# send it themselves: it would run with no sender, which may send none.
RETRY_OTHERS_COMMAND_REPLY = Msg("tx.retry_others", "Only its sender can retry that command.",
                                 note="Pop-up: Retry on someone else's command")


def tapper_tr(query):
    """The language of a pop-up after a tap (an alert, a toast): the
    tapper's own (their DM's stored choice, else their Telegram language
    while detection allows it, else the tapped chat's). For code that has
    the ``CallbackQuery`` but not its ``Update``."""
    from types import SimpleNamespace

    from aipager import i18n
    return i18n.for_person(SimpleNamespace(callback_query=query))


class _PromptRefused:
    """``_inject_prompt``'s result for a slash command its sender may not
    send (roadmap 8.74, D-G). Falsy, so a caller that only tests ``ok``
    still treats it as "not sent"; a caller that wants to say why compares
    it with ``is PROMPT_REFUSED``."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "PROMPT_REFUSED"


PROMPT_REFUSED = _PromptRefused()


class _PromptDialog:
    """``_inject_prompt``'s result for a message that met a dialog (a
    permission prompt, a question) while it was being typed: nothing of it
    reached Claude and its keys answered nothing (roadmap 8.143). Falsy,
    like :data:`PROMPT_REFUSED`; a caller holds the message, as one sent
    while a dialog is open, and compares it with ``is PROMPT_DIALOG``."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "PROMPT_DIALOG"


PROMPT_DIALOG = _PromptDialog()


def driver_id_from_update(update) -> int | None:
    """The raw Telegram user id of whoever sent ``update``, or ``None``.

    THE single source both the note-writer (``session_ops._inject_prompt``,
    via its ``driver_user_id`` parameter) and the mixed-sender hold-check
    below read the "who is this" identity from — never
    ``sess.last_driver_user_id``, which is only set by
    ``AuthMixin._mark_driver`` in team/scope mode and stays ``None`` for
    the whole lifetime of a personal-mode session. Using two different
    sources for the same question was a real bug found in review: one
    operator's own back-to-back messages read as two different
    "senders" because the write side and the check side disagreed.
    """
    tg_user = getattr(update, "effective_user", None)
    return tg_user.id if tg_user is not None else None


def _sender_key(sess, update) -> tuple[int, int]:
    """``(scope_chat_id, driver_user_id)`` for the human who sent
    ``update`` — design.md "queue handoff"'s ``sender_key``."""
    return _sender_key_for(sess, driver_id_from_update(update))


def _sender_key_for(sess, user_id: int | None) -> tuple[int, int]:
    """:func:`_sender_key` for a raw user id (``None``: unknown, 0)."""
    return (sess.scope_chat_id or 0, user_id or 0)


def _same_sender(note_key: tuple[int, int], current_key: tuple[int, int]) -> bool:
    """True when two ``sender_key`` tuples — ``(scope_chat_id,
    driver_user_id)`` — name the same human.

    The human's identity is the ``driver_user_id``; ``scope_chat_id`` is
    session context, not identity (see ``_sender_key`` above). A
    ``driver_user_id`` of 0 means "unknown human" (``driver_id_from_
    update`` returned ``None``, folded to 0 by ``_sender_key``) and
    NEVER counts as a match — not even against another unknown — so an
    unidentified sender is always treated as potentially different from
    whoever is live right now. That is the conservative direction: it
    can only make the hold fire MORE, never less.

    Scope participates in the comparison only when BOTH sides are
    stamped (non-zero); a 0 on either side means "not yet stamped when
    this key was captured" and must never be read as "a different
    scope". This is exactly the multi-scope backfill bug this function
    fixes: ``state.py`` stamps a session's ``scope_chat_id`` from 0 to a
    real chat id sometime after some notes were already written with
    scope 0, and without this carve-out every later message from that
    SAME human reads as "a different sender" forever (the queue never
    ages out fast enough — see ``MIXED_SENDER_HOLD_WINDOW_SECONDS``
    for the backstop that also bounds this). Otherwise a session's
    ``scope_chat_id`` changes only when Telegram upgrades its group to a
    supergroup (roadmap 8.87): the session is re-stamped with the new id,
    and a note written before the move names the old one, so an old id
    the daemon followed to the current one counts as the same chat. The
    "both stamped but different" branch is otherwise defense-in-depth —
    kept because scope truly could distinguish two sessions sharing a
    notes dir, and dropping it would remove a real signal.
    """
    note_scope, note_user = note_key
    cur_scope, cur_user = current_key
    if note_user == 0 or cur_user == 0:
        return False
    if note_user != cur_user:
        return False
    if note_scope == 0 or cur_scope == 0:
        return True
    if note_scope == cur_scope:
        return True
    # A group Telegram upgraded to a supergroup (roadmap 8.87): the
    # session was re-stamped with the new id, notes written before the
    # move carry the old one. Same chat, same person.
    from aipager.state import follow_migrated_chat
    moved = follow_migrated_chat((note_scope, "group"))
    return moved is not None and moved[0] == cur_scope


def mixed_sender_note_outstanding(sess, update) -> bool:
    """True when an outstanding queue-handoff note belongs to a Telegram
    user OTHER than whoever sent ``update``: see
    :func:`mixed_sender_outstanding_for`, keyed by that sender's id."""
    return mixed_sender_outstanding_for(sess, driver_id_from_update(update))


def mixed_sender_outstanding_for(sess, user_id: int | None) -> bool:
    """True when an outstanding queue-handoff note belongs to a Telegram
    user OTHER than *user_id* (``None``: an unknown sender, who matches
    nobody).

    The mixed-sender half of "who does a merged turn's permissions apply
    to": two different humans' messages must never silently combine into
    one merged turn without at least holding for a human to notice first
    (design.md "queue handoff", entrypoints.md's held-messages contract).
    Consulted by both ``_hold_for_open_dialog`` (handlers.py) and Retry
    (callbacks.py) — the same rule wherever a prompt could be injected.

    Logs at INFO whenever the hold actually fires — the current and
    outstanding sender keys are user ids and chat ids, never secrets —
    so a recurrence is diagnosable straight from the journal (the live
    incident this fixes took manual ``/tmp`` inspection to even see).
    """
    from aipager.policy_snapshot import outstanding_sender_keys

    current = _sender_key_for(sess, user_id)
    others = outstanding_sender_keys(sess.name)
    mismatched = sorted(key for key in others if not _same_sender(key, current))
    if mismatched:
        log.info(
            "[%s] Mixed-sender hold: current=%s outstanding=%s",
            sess.name, current, mismatched,
        )
    return bool(mismatched)


# Sentinel returned by ``_authorize_callback`` in personal mode so
# callers can distinguish "auth passed in personal mode" from "auth
# passed in team mode and here is the TeamUser." Not exported.
_PERSONAL_MODE_SENTINEL = TeamUser(id=0, label="me", role=Role.ADMIN)

# Telegram's documented document upload ceiling is 50 MB; stay below it.
TELEGRAM_MAX_DOC_BYTES = 40 * 1024 * 1024
# Telegram bot API can DOWNLOAD files up to 20 MB via `getFile`. Anything
# above that fails before the file reaches us — better to check `file_size`
# from the update payload and warn the user up front than to attempt and
# fail with a vague "Failed to download file".
TELEGRAM_BOT_DOWNLOAD_LIMIT_BYTES = 20 * 1024 * 1024
# Single-message text limit Telegram enforces.
TELEGRAM_MAX_TEXT_LEN = 4000
_TRUNC_SUFFIX = "\n\n…[truncated]"
_TRUNCATED = Msg("tx.truncated", "…[truncated]",
                 note="Ends a message Telegram refused as too long, after cutting it")

# Throttle for "bot was blocked" log spam — daemon would otherwise emit
# one line per send attempt while the user has the bot blocked.
_LAST_BLOCKED_LOG_TS: float = 0.0
_BLOCKED_LOG_INTERVAL = 60.0


def _log_blocked_once(e: Exception) -> None:
    """Log a friendly explanation when the user has blocked the bot.
    Suppresses subsequent identical events for one minute."""
    global _LAST_BLOCKED_LOG_TS
    now = time.monotonic()
    if now - _LAST_BLOCKED_LOG_TS < _BLOCKED_LOG_INTERVAL:
        return
    _LAST_BLOCKED_LOG_TS = now
    log.error(
        "Telegram refuses to deliver: %s\n"
        "  → The Telegram user has blocked or deleted the bot.\n"
        "  → Open the bot in Telegram and tap Start to unblock, then\n"
        "    new notifications will resume.",
        e,
    )


def _is_bot_blocked(e: Exception) -> bool:
    """Best-effort detection of 'user blocked the bot' across PTB versions."""
    if isinstance(e, Forbidden):
        return True
    msg = str(e).lower()
    return "bot was blocked" in msg or "blocked by the user" in msg


# Item 4.4 — Write/Edit diff preview.
#
# When claude calls a Write or Edit tool, we render the change as a
# unified diff and send it as a Telegram reply threaded under the busy
# message. This gives users on-the-go review without needing to ssh in.
#
# Trade-off: every Write/Edit is one message, so this is OFF by default
# and gated by the /settings "Diff previews" toggle (resolved per session
# in ``NotifyMixin._diff_preview_enabled``). The body is capped to
# `_DIFF_MAX_LINES` / `_DIFF_MAX_CHARS` to keep the chat readable.

_DIFF_MAX_LINES = 30
_DIFF_MAX_CHARS = 2000

# The real command / path shown under a permission prompt (hook_receiver's
# ``_tool_detail``): capped in raw characters AND in rendered HTML, since
# escaping can grow a shell command up to ~6× (``&`` → ``&amp;``), and the
# busy message has no other truncation between here and Telegram's edit
# limit (review rev-iter1-003).
_PERM_DETAIL_CHARS = 300
_PERM_DETAIL_HTML_MAX = 900


#: The line under a prompt whose command holds a direction control. Its
#: English equals ``bidi_guard.WARNING`` (tested); ``bidi_guard`` stays a
#: plain module.
BIDI_WARNING = Msg("perm.bidi_warning",
                   "⚠️ This contains hidden direction characters, shown as ⟨U+...⟩. It may "
                   "not run what it looks like.",
                   note="Under a permission prompt whose command hides direction-changing "
                        "characters; keep ⟨U+...⟩ as it is")


def _format_perm_detail(tool_summary: str, detail: str, *, tr=None) -> str:
    """HTML fragment (``"\n<pre>…</pre>"``) showing ``detail`` under a
    permission prompt, or ``""`` when there is nothing to add: no detail,
    or the summary already spells it out (a short command with no
    description, a bare file path). Bounded on both axes — see the
    constants above. Either way it ends with :data:`bidi_guard.WARNING`
    when the summary or the detail held a direction control."""
    detail = (detail or "").strip()
    # The summary and the detail come with any direction control already
    # shown as a marker (hook_receiver, aipager.bidi_guard): say so, under
    # whatever this prompt shows.
    if tr is None:
        from aipager import i18n
        tr = i18n.get("en")
    warning = (f"\n{tr.html(BIDI_WARNING)}"
               if bidi_guard.revealed(tool_summary, detail) else "")
    if not detail or detail in tool_summary:
        return warning
    cut = len(detail) > _PERM_DETAIL_CHARS
    raw = detail[:_PERM_DETAIL_CHARS]
    escaped = html_mod.escape(raw)
    while len(escaped) > _PERM_DETAIL_HTML_MAX and len(raw) > 1:
        # Escape-heavy text: shrink the raw slice, then re-escape (never
        # cut the escaped string — that could split an entity like
        # ``&amp;`` and corrupt the HTML). The proportional step uses the
        # slice's AVERAGE escape ratio, which under-shrinks when the
        # heavy characters are front-loaded (review rev-iter2-002), so
        # iterate — each pass drops at least one character, so it
        # terminates, and the loop exits only under the bound.
        target = int(len(raw) * _PERM_DETAIL_HTML_MAX / len(escaped))
        raw = raw[: max(1, min(len(raw) - 1, target))]
        escaped = html_mod.escape(raw)
        cut = True
    return f"\n<pre>{escaped}{'…' if cut else ''}</pre>{warning}"


def _truncate_diff(lines: list[str]) -> tuple[str, int]:
    """Truncate a list of diff lines to the per-message limits.

    Returns (body_text, dropped_line_count). The body never exceeds
    `_DIFF_MAX_CHARS` and includes a `…[N more lines]` marker when
    truncation happens.
    """
    total = len(lines)
    if total <= _DIFF_MAX_LINES:
        body = "\n".join(lines)
        if len(body) <= _DIFF_MAX_CHARS:
            return body, 0
    keep = lines[:_DIFF_MAX_LINES]
    body = "\n".join(keep)
    if len(body) > _DIFF_MAX_CHARS:
        body = body[:_DIFF_MAX_CHARS]
    dropped = max(0, total - len(keep))
    return body, dropped


def _build_diff_block(
    tool_name: str, tool_input: dict,
) -> tuple[str, str] | None:
    """Return (header, diff_body) for Write or Edit; None if input is malformed.

    For Write: treat as a brand-new file (empty original → all new lines).
    For Edit: unified diff between ``old_string`` and ``new_string``.
    The preview can sit beside the permission prompt for the same edit, so
    a direction control in the path or the text is shown as a visible
    marker and the header carries the warning (:mod:`aipager.bidi_guard`).
    """
    file_path = (tool_input.get("file_path") or "").strip()
    if not file_path:
        return None
    built = _build_diff_block_raw(tool_name, tool_input, file_path)
    if built is None:
        return None
    header, body = built
    if bidi_guard.has_controls(file_path) or bidi_guard.has_controls(body):
        header = (bidi_guard.reveal(header)
                  + f"\n{html_mod.escape(bidi_guard.WARNING)}")
    return header, bidi_guard.reveal(body)


def _build_diff_block_raw(tool_name: str, tool_input: dict,
                          file_path: str) -> tuple[str, str] | None:
    """:func:`_build_diff_block`'s header and diff, as the input has them."""
    if tool_name == "Write":
        new = tool_input.get("content") or ""
        if not new:
            return None
        diff_lines = list(difflib.unified_diff(
            [], new.splitlines(),
            fromfile="/dev/null", tofile=file_path, lineterm="",
        ))
        header = f"📝 <b>Write</b> · <code>{html_mod.escape(file_path)}</code>"
        return header, "\n".join(diff_lines)
    if tool_name == "Edit":
        old = tool_input.get("old_string") or ""
        new = tool_input.get("new_string") or ""
        if not old and not new:
            return None
        diff_lines = list(difflib.unified_diff(
            old.splitlines(), new.splitlines(),
            fromfile=file_path, tofile=file_path, lineterm="",
        ))
        header = f"📝 <b>Edit</b> · <code>{html_mod.escape(file_path)}</code>"
        return header, "\n".join(diff_lines)
    return None


class TruncationFailed(Exception):
    """Raised by ``_send_with_retry`` when text remains "too long" after the
    truncation cap. Caller in the IDLE path can catch this and fall back
    to sending the response as a document attachment.
    """


# Maximum number of times ``_send_with_retry`` will truncate-and-resend
# before giving up. HTML escaping can occasionally expand text on
# truncation, so without a cap a pathological input could loop forever.
# Public so callers (notify pipeline) can reference the same limit in
# their fallback messaging.
_MAX_TRUNCATIONS = 2


async def _send_with_retry(bot, *, chat_id, text: str, parse_mode: str | None = None,
                           reply_to_message_id: int | None = None,
                           reply_markup=None, max_retries: int = 2):
    """Send a Telegram message, handling "message is too long" gracefully.

    Raises :class:`~aipager.bot.flood.FloodMuted` without touching the bot
    while the chat is flood-muted (R3): the next attempt into a ban
    extends it, and callers already treat a failed send as non-fatal.
    This pre-check is KEPT even though the limiter's gate now covers the
    same ground — this seam is one of the three files that gate's static
    sweep exempts, and it must hold for a bot that is not limiter-bound
    (every ``_Bot`` double in the suite is exactly that).

    A ``RetryAfter`` is no longer retried here (roadmap 8.21): a small one
    has already been deferred and retried by the limiter, and a large one
    is a ban. Both propagate, the large one after arming the mute — and
    after arming it this function makes NO further call of any kind
    (8.26 D-1; the 🚨 that used to follow is gone).
    ``max_retries`` therefore governs ONLY the truncate-and-resend loop
    below.
    """
    if MUTE.is_muted(chat_id):
        raise FloodMuted(MUTE.remaining(chat_id), chat_id)
    last_err: Exception | None = None
    truncations = 0
    for _attempt in range(max_retries + 1):
        try:
            return await bot.send_message(
                chat_id, text, parse_mode=parse_mode,
                reply_to_message_id=reply_to_message_id,
                reply_markup=reply_markup,
            )
        except RetryAfter as e:
            wait = getattr(e, "retry_after", None) or 1
            if wait > TELEGRAM_MAX_RETRY_AFTER:
                # Telegram wants us to back off longer than we're willing
                # to block the daemon for. Log, arm the mute, re-raise so
                # the caller can update state — and MAKE NO FURTHER CALL
                # OF ANY KIND.
                log.warning(
                    "Telegram flood control — retry_after=%ss exceeds "
                    "cap=%ss, giving up on this message",
                    wait, TELEGRAM_MAX_RETRY_AFTER,
                )
                # A retry_after this long is a ban: remember it so no
                # later send tries this chat again until it lifts (R3).
                MUTE.mute(chat_id, wait, source="sendMessage")
                # THE 🚨 IS GONE (8.26 D-1). Until 0.7.12 this fired a
                # `set_message_reaction` into the chat it had just muted,
                # on the theory that reactions are a separate bucket and
                # "a dropped answer still gets its 🚨". Measured on
                # 2026-09-15: a request into an ACTIVE ban is what
                # escalated retry_after 1283 → 312 → 34212 (9.5 h), and
                # the endpoint it targets is irrelevant to that
                # escalation — the separate bucket is about PACING, not
                # about bans. The promise it kept is obsolete too: since
                # 8.29 the answer is HELD and delivered late, so there is
                # no drop left to signal. Re-add a call here — any call —
                # and this branch is a violation again.
                raise
            # Since 8.21 the limiter (bot/flood_budget.py) defers the whole
            # chat for exactly the retry_after Telegram asked for and makes
            # the one retry itself — so anything that still reaches here
            # has ALREADY been retried once. Sleeping again would double
            # the wait and put a third attempt into the same window, which
            # is how a handled 429 becomes a ban.
            raise
        except BadRequest as e:
            # Problem reports (8.112): the refusal's class, never its text.
            report_store.record_counter(report_counters.tg_400_key(str(e)))
            if "too long" in str(e).lower():
                truncations += 1
                if truncations > _MAX_TRUNCATIONS:
                    log.warning(
                        "Telegram still rejects message as too long after %d "
                        "truncation attempts; caller should fall back to a "
                        "document send", _MAX_TRUNCATIONS,
                    )
                    raise TruncationFailed() from e
                # On each retry truncate more aggressively in case Telegram's
                # "too long" was about something other than raw char count
                # (e.g. HTML entity expansion). Halve the budget each time
                # but never below a sensible floor.
                new_limit = max(TELEGRAM_MAX_TEXT_LEN // (2 ** (truncations - 1)), 500)
                suffix = _trunc_suffix(chat_id)
                text = text[: new_limit - len(suffix)] + suffix
                last_err = e
                continue
            raise
        except Forbidden as e:
            _log_blocked_once(e)
            raise
        except ChatMigrated as e:
            # The group was upgraded to a supergroup (roadmap 8.87): follow
            # it, and let the caller see this send failed.
            _note_migrated(chat_id, e)
            raise
    if last_err:
        raise last_err


def _trunc_suffix(chat_id) -> str:
    """:data:`_TRUNC_SUFFIX` in *chat_id*'s language (English when the id
    is not a number)."""
    from aipager import i18n
    try:
        chat = int(chat_id) if not isinstance(chat_id, bool) else None
    except (TypeError, ValueError):
        chat = None
    return "\n\n" + (i18n.for_chat(chat) if chat is not None
                      else i18n.get("en")).text(_TRUNCATED)


def _note_migrated(chat_id, exc: ChatMigrated) -> None:
    """Tell :mod:`chat_migration` a call into *chat_id* found the group
    upgraded to a supergroup. The rate limiter reports it too (every
    call passes it); this covers a bot that is not limiter-bound, and the
    second report of one upgrade is a no-op."""
    from aipager.bot import chat_migration
    chat_migration.note_chat_migrated(chat_id, exc.new_chat_id)


# ── Plain replies — the flood-mute seam (roadmap 8.17b) ──
#
# Every command reply, callback edit and bot-originated notice that is not
# already on a gated path (``_send_with_retry`` above, the rich-message
# path, the animator, ``notify.py``) goes through one of the helpers
# below. Each resolves the target chat, returns :data:`MUTED` without
# touching Telegram while that chat is flood-muted (``flood.MUTE``), and
# otherwise performs exactly the call the caller would have made, with
# the arguments passed through untouched. Nothing is logged per skipped
# send (the mute logs once when it starts and once when it lifts) and
# nothing is raised: a caller that never looked at ``reply_text``'s
# return keeps working; one that stores the sent message's id checks
# ``is MUTED`` first. Why it matters: during a ban every attempt into the
# chat is a fresh violation that extends it, and a human who doesn't know
# about the ban keeps tapping /status.
#
# Since 8.21 each helper also translates the budget's skip class: a
# caller that passes ``rate_limit_args={"kind": "skip"}`` is telling the
# limiter "only make this call if the chat can afford it now", and gets
# :data:`SKIPPED` back when it cannot. The helpers TRANSLATE that
# decision, they never take it — the tokens are accounted in one place
# (bot/flood_budget.py) or they are accounted twice, with two clocks,
# which is the exact failure 8.17 was written to prevent.
#
# Deliberately NOT routed here: ``query.answer`` toasts and
# ``set_message_reaction``. Both remain exempt from the 8.21 per-chat
# BUDGET (design §11 U4) — Telegram meters them in a separate bucket, so
# charging them to the chat's would take a token from a card edit for a
# call Telegram never counted. Since 8.26 they are NOT exempt from the
# MUTE: the limiter's gate refuses them like anything else, because a
# request into an active ban extends it whatever endpoint it names
# (D-1). The paragraph that used to stand here — "during a ban the one
# signal that still reaches the user" — was false, and acting on it cost
# 9.5 hours. Callback toasts carry no ``chat_id`` for the gate to see, so
# ``callbacks._safe_answer`` checks the mute itself.


class _MutedSend:
    """The value every seam helper returns instead of a Telegram result
    when the target chat is flood-muted. Falsy, so ``if sent:`` reads as
    "was it delivered"; it carries no ``message_id``, so a caller that
    needs one tests ``sent is MUTED`` first."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "MUTED"


MUTED = _MutedSend()


class _SkippedSend:
    """The value every seam helper returns instead of a Telegram result
    when a skippable call was refused by the per-chat budget (8.21).

    Same shape as :data:`MUTED` — falsy, no ``message_id`` — and read the
    same way, but it means something different and better: nothing went
    out AND THE CHAT IS HEALTHY. There is no ban to wait out; the budget
    was momentarily short, so the next refresh simply tries again. A
    caller that records what it showed the user must not record this one
    (``dashboard._refresh_pinned_once``)."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "SKIPPED"


SKIPPED = _SkippedSend()


def _message_chat_id(message):
    """Chat id of a Message (``message.chat.id``, else ``message.chat_id``),
    or ``None`` when it can't be determined — which the registry reads as
    "not muted", so an odd target is sent to, never silently blocked."""
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    if chat_id is None:
        chat_id = getattr(message, "chat_id", None)
    return chat_id


def _chat_id_from_call(args, kwargs, position):
    """The ``chat_id`` of a bot-level call, given as a keyword or at
    positional index *position* — PTB's ``send_message(chat_id, text)``
    puts it first, ``edit_message_text(text, chat_id, message_id)``
    second."""
    if "chat_id" in kwargs:
        return kwargs["chat_id"]
    return args[position] if len(args) > position else None


async def reply_text(message, *args, **kwargs):
    """``message.reply_text(*args, **kwargs)`` unless the message's chat
    is flood-muted, in which case :data:`MUTED` and no Telegram call.

    Returns :data:`SKIPPED` when the call was made skippable
    (``rate_limit_args={"kind": "skip"}``) and the chat's budget was
    short — nothing went out, and the chat is fine."""
    if MUTE.is_muted(_message_chat_id(message)):
        return MUTED
    try:
        return await message.reply_text(*args, **kwargs)
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


async def reply_document(message, *args, **kwargs):
    """``message.reply_document(...)`` — same contract as :func:`reply_text`."""
    if MUTE.is_muted(_message_chat_id(message)):
        return MUTED
    try:
        return await message.reply_document(*args, **kwargs)
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


async def edit_message(message, *args, **kwargs):
    """``message.edit_text(...)`` on a Message a seam helper returned
    earlier: skipped while its chat is muted, and skipped — never
    crashed — when ``message`` is :data:`MUTED` because the reply it
    would edit was itself never sent."""
    if message is MUTED or MUTE.is_muted(_message_chat_id(message)):
        return MUTED
    try:
        return await message.edit_text(*args, **kwargs)
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


async def edit_text(query, *args, **kwargs):
    """``query.edit_message_text(...)`` for a CallbackQuery unless the
    tapped message's chat is muted. The ``query.answer`` toast is not
    this helper's business — see the section comment above."""
    if MUTE.is_muted(_message_chat_id(getattr(query, "message", None))):
        return MUTED
    try:
        return await query.edit_message_text(*args, **kwargs)
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


async def edit_markup(query, *args, **kwargs):
    """``query.edit_message_reply_markup(...)`` — the settings menu's
    "Close" tap strips its keyboard this way. It is a real
    editMessageReplyMarkup call into the chat, so it counts against a
    ban exactly like a text edit; same contract as :func:`edit_text`."""
    if MUTE.is_muted(_message_chat_id(getattr(query, "message", None))):
        return MUTED
    try:
        return await query.edit_message_reply_markup(*args, **kwargs)
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


async def edit_text_at(bot, *args, **kwargs):
    """``bot.edit_message_text(...)`` unless the target chat is muted —
    ``chat_id=`` or the second positional, PTB's order being
    ``text, chat_id, message_id``."""
    if MUTE.is_muted(_chat_id_from_call(args, kwargs, 1)):
        return MUTED
    try:
        return await bot.edit_message_text(*args, **kwargs)
    except ChatMigrated as e:
        _note_migrated(_chat_id_from_call(args, kwargs, 1), e)
        raise
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


async def send_text(bot, *args, **kwargs):
    """``bot.send_message(...)`` unless the target chat is muted —
    ``chat_id=`` or the first positional."""
    if MUTE.is_muted(_chat_id_from_call(args, kwargs, 0)):
        return MUTED
    try:
        return await bot.send_message(*args, **kwargs)
    except ChatMigrated as e:
        _note_migrated(_chat_id_from_call(args, kwargs, 0), e)
        raise
    except FloodSkipped:
        return SKIPPED
    except FloodMuted:
        # The gate under this call refused it (8.26 R1). The pre-check
        # above catches the common case; THIS arm is what production
        # takes when the mute is armed between the check and the await,
        # or when the call reaches a bot the pre-check could not resolve
        # a chat for. Both are needed: the pre-check is what the 27
        # MagicMock-based tests in test_command_replies_respect_mute.py
        # exercise (a MagicMock bot enforces nothing), the translation is
        # what a limiter-routed bot takes. Same sentinel either way, so
        # every `is MUTED` reader is unchanged.
        return MUTED


def _md_safe_boundaries(md: str) -> list[int]:
    """Find character positions in markdown that are safe to cut at.

    Returns positions of paragraph breaks (\\n\\n) that are NOT inside
    fenced code blocks. Cutting at these positions guarantees both halves
    are valid markdown that can be independently converted to HTML.
    """
    boundaries = []
    in_fence = False
    pos = 0
    for line in md.split("\n"):
        if line.strip().startswith("```"):
            in_fence = not in_fence
        pos += len(line) + 1  # +1 for the \n
        # Check if next char starts a paragraph break and we're outside a fence
        if not in_fence and pos < len(md) and md[pos - 1:pos + 1] == "\n\n":
            boundaries.append(pos)
    return boundaries


def _safe_truncate(text: str, limit: int, is_html: bool) -> str:
    """Truncate text to limit, ensuring HTML tags aren't split mid-tag.

    Text that already fits is returned unchanged: the "…" marks a cut, so
    it is added only when something was cut (8.31 — it used to be appended
    to every short text too)."""
    if len(text) <= limit:
        return text
    if not is_html:
        return text[:limit] + "…"
    # Cut at limit, then back up to avoid splitting an HTML tag
    cut = text[:limit]
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    # Use a stack to track nesting order, then close in reverse
    stack: list[str] = []
    for m in re.finditer(r"<(/?)(b|i|code|pre|a)\b[^>]*>", cut):
        is_close, tag = m.group(1), m.group(2)
        if is_close:
            if stack and stack[-1] == tag:
                stack.pop()
        else:
            stack.append(tag)
    # Close remaining open tags in reverse (innermost first)
    for tag in reversed(stack):
        cut += f"</{tag}>"
    return cut + "…"


ACTION_VERBS = {
    "allow": "Allowed",
    "deny": "Denied",
    "continue": "Continued",
    "allow_always": "Allowed always",
}

# ── API error detection ──

# Each entry: (matcher regex, friendly message, kind).
# ``kind`` is used by ``_detect_api_error`` to know whether to also try
# extracting a retry-after hint — currently only rate-limit errors carry
# one in practice.
_ERROR_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(
        r"API Error:\s*402|payment.?required|credit.?balance.?too.?low"
        r"|insufficient.?credit|monthly.?limit|usage.?limit.?reached"
        r"|subscription.?(expired|inactive|required)",
        re.I,
     ),
     Msg("tx.api.billing", "Anthropic subscription / credit balance issue. "
         "Check your dashboard at {url}",
         note="Claude Code reported a billing problem; {url} is Anthropic's console",
         eg={"url": "https://console.anthropic.com"}),
     "subscription"),
    (re.compile(r"API Error:\s*500|api_error|internal server error", re.I),
     Msg("tx.api.internal",
         "Anthropic's servers hit an internal error. Usually resolves in seconds.",
         note="Claude Code reported an API error 500"),
     "server"),
    (re.compile(r"API Error:\s*529|overloaded_error|overloaded", re.I),
     Msg("tx.api.overloaded", "Anthropic's servers are overloaded. Try again in a moment.",
         note="Claude Code reported an API error 529"),
     "overload"),
    # NOTE: do NOT add a bare ``rate.?limit`` alternation — claude often
    # discusses third-party APIs hitting rate limits in its prose (e.g.
    # "Waiting on the NearBlocks rate-limit"), which would trigger this
    # warning falsely. Anchor on tokens that only appear in real
    # Anthropic errors: the structured ``rate_limit_error`` token, a
    # ``429`` / ``HTTP 429`` status, or the verbatim canonical body.
    (re.compile(
        r"API Error:\s*429"
        r"|HTTP 429"
        r"|rate_limit_error"
        r"|This request would exceed your account's rate limit",
        re.I,
     ),
     Msg("tx.api.rate_limit", "Rate limit hit. Wait a moment before retrying.",
         note="Claude Code reported an API rate limit"),
     "rate_limit"),
    (re.compile(r"connection.?(error|reset|refused|timeout)|ECONNR|network.?error", re.I),
     Msg("tx.api.connection", "Lost connection to Anthropic. Check network and retry.",
         note="Claude Code lost its connection"),
     "network"),
    (re.compile(r"API Error:\s*\d{3}", re.I),
     Msg("tx.api.generic", "API error occurred.", note="Claude Code reported an API error"),
     "api"),
]
_CONSOLE_URL = "https://console.anthropic.com"
_RATE_LIMIT_WAIT = Msg("tx.api.rate_limit_wait", "Rate limit hit. Wait {seconds}s before retrying.",
                       note="As tx.api.rate_limit, with the wait Anthropic asked for",
                       eg={"seconds": 30})

# Capture an explicit retry-after hint from the error body in any of the
# common shapes Anthropic / proxies use. Returns the integer seconds in
# group(1) regardless of which alternation matched.
_RETRY_AFTER_RE = re.compile(
    r"retry[\s-]*after[^\d]{0,20}(\d{1,5})"
    r"|wait[^\d]{0,20}(\d{1,5})\s*sec"
    r"|(\d{1,5})\s*second\s+(?:cool|wait)",
    re.I,
)


def _extract_retry_after(text: str) -> int | None:
    m = _RETRY_AFTER_RE.search(text or "")
    if not m:
        return None
    for grp in m.groups():
        if grp is not None:
            try:
                return int(grp)
            except ValueError:
                continue
    return None


def _turn_api_error(context: dict, *, sess=None, tr=None) -> tuple[str, int | None] | None:
    """The error notice for a turn that ended in an API error, as Claude Code
    itself said (roadmap 8.145), else None.

    Its signals: ``context["api_error"]``, set by the hook receiver and the
    session monitor from StopFailure, a transcript record with
    ``isApiErrorMessage`` or "API Error: NNN" at the start of the final
    message; and, for an answer that looks like an error with none of
    those (a Stop that carries Claude Code's error in other words), the
    transcript's last record asked once (*sess*'s, flagged in *context*
    for the next call). The text then only chooses the notice's words
    (:func:`_detect_api_error`): a flagged turn whose text matches no known
    error is delivered as it is. An answer that only mentions an error
    word is never an error."""
    text = context.get("raw_md") or context.get("summary") or ""
    found = _detect_api_error(text, tr=tr)
    if context.get("api_error"):
        return found
    if found is None or sess is None or context.get("api_error_checked"):
        return None
    context["api_error_checked"] = True
    path = getattr(sess, "transcript_path", "") or ""
    if not path:
        return None
    try:
        from aipager.transcript import extract_last_response_flagged
        _text, flagged = extract_last_response_flagged(
            path, since=getattr(sess, "turn_entered_wall", None) or None)
    except Exception:  # noqa: BLE001 - no evidence: not an error
        log.debug("API error check of the transcript failed", exc_info=True)
        return None
    if not flagged or (_text or "").strip() != text.strip():
        # Its error record must be this very text: an older turn's record
        # (within the timestamp slack) says nothing about this answer.
        return None
    context["api_error"] = "transcript"
    return found


def _detect_api_error(text: str, *, tr=None) -> tuple[str, int | None] | None:
    """Check if text contains a known API error pattern.

    Returns ``(friendly_message, retry_after_seconds_or_None)`` if a
    pattern matches; for rate-limit errors we additionally try to pull
    a "retry-after" hint out of the error body and substitute it into
    the message ("Wait 60s before retrying" instead of "Wait a
    moment"). Otherwise returns ``None``. The message is in *tr*'s
    language (English when None); the patterns read Claude Code's
    English output.
    """
    if not text:
        return None
    from aipager import i18n
    tr = tr or i18n.get("en")
    for pattern, friendly_msg, kind in _ERROR_PATTERNS:
        if pattern.search(text):
            retry_after = (
                _extract_retry_after(text) if kind == "rate_limit" else None
            )
            if retry_after is not None:
                return tr.text(_RATE_LIMIT_WAIT, seconds=retry_after), retry_after
            if friendly_msg.key == "tx.api.billing":
                return tr.text(friendly_msg, url=_CONSOLE_URL), retry_after
            return tr.text(friendly_msg), retry_after
    return None
