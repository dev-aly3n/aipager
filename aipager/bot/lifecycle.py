"""Telegram bot — python-telegram-bot v22 async Application.

Single owner of all Telegram communication. Handles:
- CallbackQuery (button taps) → dtach_inject.send_keys()
- Message replies → dtach_inject.send_text_and_enter()
- /status command → show all sessions
- /<label> <prompt> → direct send to session
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import time
from typing import TYPE_CHECKING

from telegram import (
    BotCommand,
    BotCommandScopeChat,
    LinkPreviewOptions,
    Update,
)
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    Defaults,
    MessageHandler,
    TypeHandler,
    filters,
)
from telegram.error import BadRequest, ChatMigrated, Forbidden, RetryAfter

from aipager import bidi_guard, telegram_endpoint, usage_store
from aipager.dtach import inject
from aipager.i18n import Msg

from aipager.bot import (
    card_owner, chat_migration, group_intake, new_flow, session_parity, update_flow,
)
from aipager.bot.flood import MUTE, FloodMuted, _key as _chat_key
from aipager.bot import flood_state, language_launch, usage_cmd
from aipager.bot.flood_budget import BudgetRateLimiter, clear_backoff_signal
from aipager.bot.rich_message import set_rate_limiter
from aipager.config import (
    BOT_TOKEN, CHAT_ID,
    FLOOD_MIN_RATE, FLOOD_MINIMAL_MODE_RATE_FLOOR,
    FLOOD_RATE_INCREASE, FLOOD_RATE_RECOVERY_HOURS,
    FLOOD_START_RATE, FLOOD_SUCCESS_WINDOW_SECONDS,
    FLOOD_SUSTAINED_MAX, FLOOD_SUSTAINED_WINDOW,
    TELEGRAM_CHAT_BURST,
    TELEGRAM_GROUP_MAX_CALLS, TELEGRAM_GROUP_WINDOW,
    TELEGRAM_OVERALL_MAX_RATE, TELEGRAM_OVERALL_TIME_PERIOD,
    TELEGRAM_PRIVATE_MAX_RATE,
)
from aipager.state import Status, TrackedSession
from aipager.bot.dashboard import new_prompt_token
from aipager.bot.transport import resolve_chat_id, resolve_chat_id_int
from aipager.transcript import saved_prompt_evidence, turn_appears_complete

# Pure-function helpers and constants live in aipager.bot.transport
# now. Re-export the names this module uses internally so the
# TelegramBot class body below (and any external consumers like the
# tests) keeps working without changes.
from aipager.bot.transport import (  # noqa: F401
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

# How long the orphan sweep leaves a busy card restored mid-turn alone
# (roadmap 8.55). Since 8.101 the adopted session is BUSY, which the sweep
# never touches; this still covers one that leaves BUSY without its card
# being finished.
CARD_ADOPT_SECONDS = 180.0

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)

# The edit an orphaned busy card gets when the daemon starts again.
_DAEMON_RESTARTED = Msg("life.daemon_restarted", "🔄 <b>{session}</b> · Daemon restarted",
                        note="A busy card left by the old daemon; the session still runs",
                        eg={"session": "x1"})
_SESSION_ENDED = Msg("life.session_ended", "🔴 <b>{session}</b> · Session ended",
                     note="A busy card left by the old daemon; the session is gone",
                     eg={"session": "x1"})


def _warn_held_answers_lost() -> None:
    """One WARNING if the daemon is stopping with answers still held.

    Held answers (8.29) live in memory only: the text can be large and the
    durable file is a status artefact, not a queue. That is an accepted
    limitation, and this is the line that keeps it from being a SILENT
    one — an operator who restarts mid-ban gets told what it cost.
    """
    try:
        from aipager.bot.held import HELD

        pending = HELD.count()
        if pending:
            log.warning(
                "%d answer(s) were held for a flood-muted chat and are lost "
                "on shutdown — they are kept in memory only", pending,
            )
    except Exception:  # pragma: no cover - defensive
        log.debug("could not report held answers at shutdown", exc_info=True)






# Telegram's rule for ``BotCommand.command``: lowercase latin letters,
# digits and underscores, 1-32 characters.
_TELEGRAM_COMMAND = re.compile(r"^[a-z0-9_]{1,32}$")


def _label_command(label: str) -> str | None:
    """The ``/label`` shortcut for a session, or ``None`` if Telegram
    would refuse it.

    Session labels are validated by a LOOSER rule than Telegram's:
    ``inject._VALID_NAME`` (``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``, up to 64
    characters) permits uppercase, hyphens and over-long names, none of
    which are legal in a bot command. That mismatch is not cosmetic:
    ``setMyCommands`` rejects the **entire payload** on one bad entry
    rather than dropping it, so a single session named ``Helle`` used to
    leave its chat with no command menu at all — no ``/status``, no
    ``/new``, nothing — and the call site's ``except Exception`` made the
    only symptom an empty ``/`` list. Same shape as the 64-byte
    ``callback_data`` cap in ``session_parity``: one oversized item
    poisons the whole batch.

    Skipped rather than lowercased on purpose. ``_switch_session``
    resolves through ``registry.find_by_label``, which compares
    ``sess.label`` exactly, so a ``/helle`` entry would autocomplete and
    then resolve to nothing. The session stays reachable by its keyboard
    button (plain text) and by typing ``/Helle`` in full; only the
    autocomplete entry is missing, which is the cheapest thing to lose.
    """
    return label if _TELEGRAM_COMMAND.match(label) else None


#: The /language command's description in the `/` menu.
_CMD_LANGUAGE = Msg("cmd.language", "Language of aipager's messages",
                    note="/ menu description of /language")
#: The other descriptions of the `/` menu (the command words stay English).
_CMD_TALK = Msg("cmd.talk", "Talk to {session}",
                note="/ menu description of a session's own command; {session} is its name",
                eg={"session": "x1"})
_CMD_DESCRIPTIONS = (
    ("new", Msg("cmd.new", "Start a session", note="/ menu description of /new")),
    ("status", Msg("cmd.status", "Your sessions", note="/ menu description of /status")),
    ("stop", Msg("cmd.stop", "Stop what Claude is doing",
                 note="/ menu description of /stop")),
    ("now", Msg("cmd.now", "Send queued messages to Claude now",
                note="/ menu description of /now: messages waiting for the turn go in now")),
    ("resume", Msg("cmd.resume", "Resume an ended session",
                   note="/ menu description of /resume")),
    ("mode", Msg("cmd.mode", "Ask, Auto or Full access mode",
                 note="/ menu description of /mode: the three permission modes, named as "
                      "the mode.ask, mode.auto and mode.full keys name them")),
    ("model", Msg("cmd.model", "Model of a session or new sessions",
                  note="/ menu description of /model")),
    ("effort", Msg("cmd.effort", "Effort of a session or new sessions",
                   note="/ menu description of /effort: how much Claude thinks (Claude Code's "
                        "effort levels)")),
    ("settings", Msg("cmd.settings", "Message layout, formatting, new sessions",
                     note="/ menu description of /settings")),
    ("language", _CMD_LANGUAGE),
    ("usage", Msg("cmd.usage", "Plan limits and tokens",
                  note="/ menu description of /usage: the plan's usage limits and the tokens "
                       "sessions used")),
    ("help", Msg("cmd.help", "What you can do", note="/ menu description of /help")),
)
_CMD_APP = Msg("cmd.app", "Open the Mini App dashboard", note="/ menu description of /app")


def _english():
    from aipager import i18n
    return i18n.get("en")


class LifecycleMixin:
    """Mixin for TelegramBot — see :mod:`aipager.bot` overview."""

    async def reload_team(self) -> None:
        """Re-read ``aipager.yaml`` / ``policy.yaml`` (and legacy
        ``team.yaml``) and swap them in live.

        Triggered by the daemon's SIGUSR1 handler: ``aipager config`` sends
        it after every scope or member edit, and an operator may send it by
        hand. On a parse error, keep the previous config in memory (a typo
        cannot lock anyone out, or let anyone in).

        A daemon in scope mode NEVER falls back to personal mode on reload
        (roadmap 8.80): with ``aipager.yaml`` missing, personal mode would
        authorize everyone as an admin. The previous scopes and policy are
        kept and a WARNING says why; restoring the file and signalling
        again applies it. Personal mode is left only by a restart.

        After a successful scope reload, everything built from the scopes
        at start follows (the message chat gate, the per-chat command
        menus, the Mini App buttons) and so does the work in flight
        (:mod:`aipager.bot.live_reload`: a removed or demoted member's held
        messages are dropped, and their running turn is narrowed).

        Legacy ``team.yaml``: returning to personal mode (file absent /
        archived) is still a valid result there, as before.
        """
        old_scopes, old_policy = self.scopes, self.policy
        reloaded = False
        try:
            from aipager.policy import PolicyError, load_policy
            from aipager.scope import ScopeConfigError, load_scopes
            _v2 = load_scopes()
            new_policy = load_policy()
            if _v2 is None and old_scopes is not None:
                log.warning(
                    "Scope reload: aipager.yaml is missing - keeping the "
                    "previous %d scope(s) and policy (a reload never "
                    "switches a scope-mode daemon to personal mode). "
                    "Restore the file and signal again.", len(old_scopes))
            else:
                # Both or neither: a policy that fails to load must not
                # leave new scopes running under the old policy.
                self.scopes = _v2[0] if _v2 else None
                self.policy = new_policy
                # The new safety section holds from the next message on
                # (roadmap 8.96), for the daemon and the hook alike.
                from aipager.hook_guard import has_members
                from aipager.policy_snapshot import set_live_policy
                set_live_policy(new_policy, members=has_members())
                reloaded = self.scopes is not None
                log.info("Scope reload: %s scope(s)",
                         len(self.scopes) if self.scopes else 0)
        except (ScopeConfigError, PolicyError) as e:
            log.warning("Scope/policy reload failed - keeping previous: %s", e)

        if reloaded:
            await self._follow_scope_reload(old_scopes, old_policy)
            # A removed group's cards are nobody's any more (8.94h).
            card_owner.prune(self)

        from aipager.team import (
            TEAM_CONFIG_PATH, TeamConfigError, load_team,
        )
        try:
            new_team = load_team(TEAM_CONFIG_PATH)
        except TeamConfigError as e:
            log.warning(
                "Team config reload failed — keeping previous in-memory "
                "team. Fix and re-signal: %s", e,
            )
            return

        old = self.team
        self.team = new_team
        card_owner.prune(self)
        if old is not None or new_team is not None:
            # A legacy team with more than one user has members too.
            try:
                from aipager.hook_guard import has_members
                from aipager.policy_snapshot import set_live_policy
                set_live_policy(self.policy, members=has_members())
            except Exception:  # noqa: BLE001 - the hook then takes it as yes
                log.warning("could not tell the hook whether the install has members",
                            exc_info=True)

        if old is None and new_team is None:
            log.info("Team reload: no change (still personal mode)")
        elif old is None and new_team is not None:
            log.info(
                "Team reload: personal → team (%d users, %d admin, "
                "deny=%s)",
                len(new_team.users), new_team.admin_count(),
                list(new_team.rules.deny_tools),
            )
        elif new_team is None:
            log.info("Team reload: team → personal (allow-list disabled)")
        else:
            log.info(
                "Team reload: %d → %d users · %d → %d admin · "
                "deny %s → %s",
                len(old.users), len(new_team.users),
                old.admin_count(), new_team.admin_count(),
                list(old.rules.deny_tools),
                list(new_team.rules.deny_tools),
            )

    async def _follow_scope_reload(self, old_scopes, old_policy) -> None:
        """What a successful scope reload must reach (roadmap 8.80). Each
        step is best-effort: one failing never stops the next."""
        from aipager.bot import live_reload

        # A daemon that started in personal mode left its sessions with no
        # chat stamped; in scope mode such a session is no chat's (roadmap
        # 8.72), so they are stamped now, by the rule discovery and load
        # apply (the name's suffix, else the home chat).
        try:
            stamped = self.registry.stamp_unstamped()
            if stamped:
                log.info("Scope reload: stamped %d session(s) with their "
                         "chat", len(stamped))
        except Exception:
            log.warning("Could not stamp the unstamped sessions",
                        exc_info=True)
        added: set[int] = set()
        removed: set[int] = set()
        gate = getattr(self, "_message_chat_gate", None)
        if gate is not None:
            try:
                added, removed = live_reload.refresh_chat_gate(
                    gate, self.scopes)
                if added or removed:
                    log.info("Message chat gate: added %s, removed %s",
                             sorted(added) or "none",
                             sorted(removed) or "none")
            except Exception:
                log.warning("Could not update the message chat gate",
                            exc_info=True)
        try:
            await self._refresh_scope_menus(old_scopes)
        except Exception:
            log.warning("Could not refresh the command menus", exc_info=True)
        if old_scopes is not None:
            # From personal mode there is nothing to compare with: every
            # held message and turn was the operator's.
            await live_reload.reach_work_in_flight(self, old_scopes,
                                                   old_policy)

    async def _migrate_chat(self, old: int, new: int) -> bool:
        """Follow the group *old* that Telegram upgraded to the supergroup
        *new* (roadmap 8.87): see :func:`chat_migration.migrate_chat`."""
        return await chat_migration.migrate_chat(self, old, new)

    async def _refresh_scope_menus(self, old_scopes) -> None:
        """The per-chat command menus and Mini App buttons after a scope
        reload: a new scope gets its menu (and, for a DM, the Mini App
        button), a removed one loses both."""
        if not self._app:
            return
        from telegram import MenuButtonCommands

        new_ids = {s.chat_id for s in self.scopes}
        gone = [s for s in (old_scopes or ()) if s.chat_id not in new_ids]
        old_ids = {s.chat_id for s in (old_scopes or ())}
        fresh_dms = [s.chat_id for s in self.scopes
                     if s.chat_id not in old_ids and s.kind == "dm"
                     and s.chat_id > 0]
        for scope in gone:
            self._registered_scope_labels.pop(scope.chat_id, None)
            self._registered_scope_lang.pop(scope.chat_id, None)
            try:
                await self._app.bot.delete_my_commands(
                    scope=BotCommandScopeChat(chat_id=scope.chat_id))
            except ChatMigrated as e:
                chat_migration.note_chat_migrated(scope.chat_id, e.new_chat_id)
            except Exception:
                log.info("Could not clear the command menu of removed chat "
                         "%s", scope.chat_id, exc_info=True)
            if scope.kind == "dm" and scope.chat_id > 0 and self._miniapp_url:
                try:
                    await self._app.bot.set_chat_menu_button(
                        chat_id=scope.chat_id,
                        menu_button=MenuButtonCommands())
                except Exception:
                    log.info("Could not clear the Mini App button of "
                             "removed chat %s", scope.chat_id, exc_info=True)
        # A new scope has no registered labels yet, so this sets its menu.
        await self._update_bot_commands()
        if self._miniapp_url:
            for chat_id in fresh_dms:
                try:
                    await self._app.bot.set_chat_menu_button(
                        chat_id=chat_id,
                        menu_button=self._menu_button_webapp(chat_id, self._miniapp_url))
                except Exception:
                    log.info("Could not set the Mini App button for new "
                             "chat %s", chat_id, exc_info=True)

    async def _on_telegram_error(self, update: object, context) -> None:
        """Log Telegram-side failures at one line, never as a traceback.

        Two failure modes have actually cost this daemon uptime:

        * ``RetryAfter`` — flood control. With the rate limiter above this
          should now be absorbed before it ever reaches here; if one still
          arrives, say so in one line rather than dumping a stack per
          blocked send (that noise is itself a load on the single event
          loop shared with polling and the session monitor).
        * ``NetworkError`` — transient Telegram-side 5xx. A ``Bad Gateway``
          took the daemon down overnight with nothing to restart it. These
          are expected weather, not bugs.

        Anything else keeps its traceback: an unexpected error should stay
        loud.
        """
        from telegram.error import NetworkError, RetryAfter

        err = context.error
        if isinstance(err, RetryAfter):
            log.warning("Telegram flood control — retry in %ss", err.retry_after)
        elif isinstance(err, NetworkError):
            log.warning("Telegram network error (transient): %s", err)
        else:
            log.error("Unhandled Telegram error", exc_info=err)

    def _make_builder(self):
        """Build and configure the PTB ApplicationBuilder.

        Split out of :meth:`start` purely so the configuration is
        assertable: a test that constructs its own ApplicationBuilder
        proves the library works, not that THIS daemon is configured —
        exactly the shape that let a missing rate limiter pass a test
        named after it.
        """
        # The Bot API base: PTB's own defaults unless
        # AIPAGER_TELEGRAM_API_BASE names a (loopback) test server.
        builder = (
            ApplicationBuilder()
            .token(BOT_TOKEN)
            .base_url(telegram_endpoint.ptb_base_url())
            .base_file_url(telegram_endpoint.ptb_base_file_url())
        )

        # No link previews, on every message this bot sends or edits. A
        # preview makes Telegram's servers fetch the first URL in the text,
        # and Claude's answers, prose, agent descriptions and tool
        # arguments reach send_message / edit_message_text (the plain-text
        # fallbacks, the HTML cards) as written: a prompt injection could
        # make Claude write a URL that carries a secret out. Off for all
        # of them, aipager's own messages included, because nothing
        # aipager sends needs a preview (its Mini App links are buttons).
        builder = builder.defaults(
            Defaults(link_preview_options=LinkPreviewOptions(is_disabled=True)))

        # Long-poll config: timeout=30 means Telegram holds the connection
        # for up to 30s waiting for updates → instant response to taps.
        # Connect timeouts are 30s rather than 10s so the daemon stays
        # robust on networks where the initial TLS handshake is slow.
        builder = (
            builder
            .get_updates_read_timeout(30)
            .get_updates_write_timeout(15)
            .get_updates_connect_timeout(30)
            .read_timeout(20)
            .write_timeout(15)
            .connect_timeout(30)
        )

        # Throttle every outbound call and honour Telegram's own
        # RetryAfter, in the request layer rather than at ~64 individual
        # send/edit sites.
        #
        # Not theoretical: a runaway animation edited one message once a
        # second for hours, Telegram imposed flood control with
        # retry_after=34712 (9.6 HOURS), and because nothing honoured it,
        # every subsequent send raised telegram.error.RetryAfter as an
        # unhandled traceback. The bot went mute for most of a day —
        # prompts still reached Claude, but no reply could ever be sent
        # back.
        #
        # ONE instance, built from the named limits in config and handed
        # to rich_message too (roadmap 8.17): sendRichMessage /
        # editMessageText go out through their own httpx client, which
        # PTB's limiter never sees. With a budget of their own they let
        # three chatty sessions put 40/min into one chat — Telegram
        # answered retry_after=28911 and the bot went mute for 8 hours.
        #
        # `BudgetRateLimiter` replaces PTB's `AIORateLimiter` outright
        # (roadmap 8.21). AIORateLimiter buckets per chat only for groups
        # and channels, so a private DM met the 30/s overall bucket and
        # NOTHING else, and `max_retries=0` made it re-raise every 429
        # with a traceback before its own halt could arm. Two sessions
        # streaming their cards into one DM earned 2,021 small 429s in 14
        # hours and then a 5.4-hour ban. Every chat now has a real 1/s
        # budget with a small burst, card edits are a skippable class of
        # caller, and a small 429 defers that chat instead of being
        # retried on the next tick. `max_retries` goes with PTB's loop.
        limiter = BudgetRateLimiter(
            overall_max_rate=TELEGRAM_OVERALL_MAX_RATE,
            overall_time_period=TELEGRAM_OVERALL_TIME_PERIOD,
            # The CEILING the earned rate climbs toward (8.27), not the
            # allowance it was until 0.7.12.
            chat_max_rate=TELEGRAM_PRIVATE_MAX_RATE,
            chat_burst=TELEGRAM_CHAT_BURST,
            group_max_calls=TELEGRAM_GROUP_MAX_CALLS,
            group_window=TELEGRAM_GROUP_WINDOW,
            start_rate=FLOOD_START_RATE,
            rate_increase=FLOOD_RATE_INCREASE,
            min_rate=FLOOD_MIN_RATE,
            success_window=FLOOD_SUCCESS_WINDOW_SECONDS,
            recovery_hours=FLOOD_RATE_RECOVERY_HOURS,
            sustained_max=FLOOD_SUSTAINED_MAX,
            sustained_window=FLOOD_SUSTAINED_WINDOW,
            minimal_floor=FLOOD_MINIMAL_MODE_RATE_FLOOR,
        )
        set_rate_limiter(limiter)
        return builder.rate_limiter(limiter)

    async def start(self) -> None:
        # STALE-SIGNAL HYGIENE, and only that (8.28 D-6). Both files live
        # on tmpfs beside the socket and may be a previous daemon's, so
        # they are dropped here — BEFORE `flood_state.load()` below puts
        # back the part that is not stale.
        #
        # Until 0.7.12 this was the whole story and the comment said "a
        # restart forgets any flood mute ... a fresh limiter starts every
        # chat at x1". Forgetting the SIGNAL is hygiene; forgetting the
        # PENALTY is how a restart during a 9.5-hour ban sends its startup
        # notice straight into it.
        MUTE.clear()
        clear_backoff_signal()
        # The download folder, 0700 before anything is sent: an older
        # aipager left it, and the files every chat shared there, open to
        # every local user (aipager/uploads.py). Never stops the start.
        try:
            from aipager import config as _config
            from aipager import uploads
            uploads.secure_base(_config.FILE_DOWNLOAD_DIR)
        except Exception:
            log.warning("Could not make the download folder private", exc_info=True)
        builder = self._make_builder()

        self._app = builder.build()
        self._app.add_error_handler(self._on_telegram_error)

        # R5: HONOUR what the last daemon learned. After `builder.build()`
        # (the limiter now exists and `set_rate_limiter` has published it)
        # and before `initialize()`/polling, so a restored mute is already
        # in force for everything startup does — including
        # `_recover_busy_message`'s `edit_message_text` below, which
        # otherwise edits a card in a banned chat as the daemon's first
        # act. Never raises: a corrupt state file must leave the daemon
        # running.
        flood_state.load()
        # Plan usage and the token tally (8.131): what the last daemon
        # counted, so a restart neither forgets nor counts it again.
        usage_store.load()
        # Multilingual launch (phase 5): who existed before languages were
        # switched on, recorded once, before any update is handled.
        language_launch.ensure_marker(self)

        # Register handlers
        # First of all (group -3, never stops the update): a group Telegram
        # upgraded to a supergroup (roadmap 8.87). Its service message
        # arrives in the old chat (still a scope) and in the new one (not
        # one yet, so the message chat gate below would drop it); it has
        # no sender to authorize, and only a configured group scope moves.
        self._app.add_handler(MessageHandler(
            filters.StatusUpdate.MIGRATE,
            functools.partial(chat_migration.handle_migrate_message, self)),
            group=-3)
        # And every Bot API call into the old id fails with ChatMigrated,
        # which the rate limiter and the transport helpers report here.
        chat_migration.set_handler(self._migrate_chat)
        # Before anything else (group -2): in a group, only messages
        # addressed to this bot go on (a command for it, a reply to it, a
        # mention, a keyboard tap); everything else stops here. Telegram
        # sends an admin bot every group message (roadmap 8.84). Edited
        # messages stop here everywhere.
        self._app.add_handler(
            TypeHandler(Update, functools.partial(group_intake.intake_gate, self)),
            group=-2)
        # Then, for every update (group -1 runs before the rest and never
        # stops them): an open /new Name card closes the moment its person
        # does anything but answer it or look around.
        self._app.add_handler(
            TypeHandler(Update, functools.partial(new_flow.close_if_moved_on, self)),
            group=-1)
        self._app.add_handler(CallbackQueryHandler(self._handle_callback))
        self._app.add_handler(CommandHandler("start", self._handle_start_cmd))
        self._app.add_handler(CommandHandler("help", self._handle_help_cmd))
        self._app.add_handler(CommandHandler("status", self._handle_status))
        self._app.add_handler(CommandHandler("stop", self._handle_stop_cmd))
        self._app.add_handler(CommandHandler("now", self._handle_now_cmd))
        self._app.add_handler(CommandHandler("kill", self._handle_kill_cmd))
        self._app.add_handler(CommandHandler("new", self._handle_new_cmd))
        self._app.add_handler(CommandHandler("resume", self._handle_resume_cmd))
        self._app.add_handler(CommandHandler("clearqueue", self._handle_clearqueue_cmd))
        self._app.add_handler(CommandHandler("whoami", self._handle_whoami))
        # /mode (4.4) and its old name /perms: the same command.
        self._app.add_handler(CommandHandler("mode", self._handle_mode_cmd))
        self._app.add_handler(CommandHandler("perms", self._handle_mode_cmd))
        # A session's model and effort, or the chat's for new sessions.
        self._app.add_handler(CommandHandler("model", self._handle_model_cmd))
        self._app.add_handler(CommandHandler("effort", self._handle_effort_cmd))
        self._app.add_handler(CommandHandler("settings", self._handle_settings_cmd))
        self._app.add_handler(CommandHandler("language", self._handle_language_cmd))
        self._app.add_handler(CommandHandler("app", self._handle_app_cmd))
        # Admin-only self-update (roadmap 8.36); the handler gates itself.
        self._app.add_handler(CommandHandler(
            "update", functools.partial(update_flow.handle_update_cmd, self)))
        # Plan limits and tokens (roadmap 8.131); the handler gates itself
        # (owner and admins).
        self._app.add_handler(CommandHandler(
            "usage", functools.partial(usage_cmd.handle_usage_cmd, self)))
        # Chat parity with the Mini App — each of these mirrors a route
        # the Mini App already exposes. Handlers live in session_parity
        # so this file stays a registration table.
        for _name, _fn in (
            ("restart", session_parity.handle_restart_cmd),
            ("rename", session_parity.handle_rename_cmd),
            ("delete", session_parity.handle_delete_cmd),
            ("diff", session_parity.handle_diff_cmd),
        ):
            self._app.add_handler(
                CommandHandler(_name, functools.partial(_fn, self)))
        # Chat gate for message handlers. Multi-scope: accept every
        # configured scope's chat. Legacy: the single CHAT_ID. (Command
        # handlers above are not chat-filtered; _authorize gates them.)
        if self.scopes:
            chat_gate = filters.Chat({s.chat_id for s in self.scopes})
        else:
            chat_gate = filters.Chat(int(CHAT_ID))
        # Kept so a live reload can follow the scopes (roadmap 8.80): the
        # handlers below hold this very object.
        self._message_chat_gate = chat_gate
        # Media handler: photos and documents → save file, inject prompt
        self._app.add_handler(MessageHandler(
            (filters.PHOTO | filters.Document.ALL) & chat_gate,
            self._handle_file,
        ))
        # Voice messages → faster-whisper transcribe → inject as prompt.
        # Item 5.3. Only fires when the `voice` extra is installed; the
        # handler itself surfaces a friendly error otherwise.
        self._app.add_handler(MessageHandler(
            filters.VOICE & chat_gate,
            self._handle_voice,
        ))
        # Catch-all for text messages (replies and /<label> commands)
        self._app.add_handler(MessageHandler(
            filters.TEXT & chat_gate,
            self._handle_message,
        ))
        # After the reply (group 1, never for an update the intake gate
        # stopped): note the person's Telegram language and, in a private
        # chat this install serves, send the one-time language offer or
        # first-contact line in the background (multilingual phase 5).
        self._app.add_handler(
            TypeHandler(Update, functools.partial(language_launch.after_update, self)),
            group=1)
        # Last: a message for this bot in a group it does not serve (the
        # handlers above drop it at the chat gate). Its sender is noted
        # for `aipager config`, never answered (roadmap 8.88). `~chat_gate`
        # follows a live reload, like the gate itself.
        # Messages only (text, media), never a service message.
        if self.scopes:
            self._app.add_handler(MessageHandler(
                (filters.TEXT | filters.PHOTO | filters.Document.ALL
                 | filters.VOICE) & filters.ChatType.GROUPS & ~chat_gate,
                self._note_unknown_group_message,
            ))

        await self._app.initialize()
        await self._app.start()
        # Start polling with 30s long-poll timeout
        await self._app.updater.start_polling(
            poll_interval=0,          # no sleep between polls
            timeout=30,               # Telegram server holds connection 30s
            drop_pending_updates=True, # ignore old updates on restart
        )
        log.info("Telegram bot polling started")
        language_launch.note_started(self)
        await self._update_bot_commands()
        # The bot's description in each language (5.8): in the background,
        # never awaited here, lowest priority.
        from aipager.bot import bot_descriptions
        self._descriptions_task = asyncio.get_running_loop().create_task(
            bot_descriptions.run_at_start(self._app.bot))
        # In the background: start() must never wait on a group's budget
        # (the hook receiver, recovery and the monitor start after it).
        if self.scopes and any(s.kind == "group" for s in self.scopes):
            self._group_probe_task = asyncio.get_running_loop().create_task(
                self._probe_group_chats())
        # The language offer to existing private chats whose person's
        # Telegram language is known from an earlier run (phase 5).
        self._language_offer_task = asyncio.get_running_loop().create_task(
            language_launch.offer_sweep(self))

    async def _probe_group_chats(self) -> None:
        """Ask Telegram about each group scope once at start (roadmap
        8.87). Polling drops the updates that arrived while the daemon was
        down, so a group upgraded to a supergroup meanwhile sent its
        service message to no one; a group with no session and no pinned
        bar would then never be posted to, and never followed. A call
        into the old id answers ``ChatMigrated`` with the new one. Private
        chats are never asked (they are never upgraded)."""
        if not self._app or not self.scopes:
            return
        for scope in list(self.scopes):
            if scope.kind != "group":
                continue
            try:
                await self._app.bot.get_chat(scope.chat_id)
            except ChatMigrated as e:
                chat_migration.note_chat_migrated(scope.chat_id, e.new_chat_id)
            except Exception as e:
                if chat_migration.is_unreachable_chat_error(e):
                    # Deleted, the bot removed, or an upgrade Telegram did
                    # not report (8.94g): one WARNING, never a retry or a
                    # message.
                    chat_migration.warn_unreachable_group(self, scope, e)
                else:
                    log.info("Could not look up group %s at start",
                             scope.chat_id, exc_info=True)

    async def stop(self) -> None:
        chat_migration.set_handler(None)
        probe = getattr(self, "_group_probe_task", None)
        if probe is not None and not probe.done():
            probe.cancel()
        for name in ("_language_offer_task", "_descriptions_task"):
            task = getattr(self, name, None)
            if task is not None and not task.done():
                task.cancel()
        language_launch.cancel_tasks(self)
        # Cancel every running per-session animation task FIRST and wait
        # for them to settle. Otherwise asyncio.run() at the outer layer
        # force-kills them mid-edit, which can leave orphan tasks logging
        # spurious "task was destroyed but is pending" warnings.
        to_cancel = [s.animate_task for s in self.registry.all_sessions().values()
                     if s.animate_task and not s.animate_task.done()]
        for t in to_cancel:
            t.cancel()
        for t in to_cancel:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        # Close the rich-message httpx client before PTB shuts down so we
        # don't leave open connections dangling after the event loop ends.
        from aipager.bot.rich_message import close_client
        await close_client()
        # PERSIST FIRST, then take the runtime signals down (8.28 D-6).
        # Order matters: `MUTE.clear()` empties the registry
        # `flood_state.save_if_dirty` reads, so clearing first would write
        # an empty document over a live ban. `force=True` because there is
        # no next monitor tick to debounce onto.
        flood_state.save_if_dirty(force=True)
        # The token tally's offsets and counts (8.131): no next tick either.
        usage_store.save_if_dirty(force=True)
        # Held answers are NOT persisted (accepted for this ship — the
        # text can be large and the state file is a status artefact, not a
        # queue). Say so once rather than losing them silently.
        _warn_held_answers_lost()
        # The signal files are this process's; the durable state is now on
        # disk, so `aipager status` should stop reporting a dead daemon's
        # numbers from tmpfs.
        MUTE.clear()
        clear_backoff_signal()
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()

    async def _recover_busy_message(
        self, bot, name: str, sess: TrackedSession, live_names: set[str]
    ) -> str:
        """Edit one session's orphaned busy message to a final state.

        Returns one of: ``"edited"`` / ``"vanished"`` (user deleted the
        message) / ``"too_old"`` (>48 h, Telegram refuses edits) /
        ``"blocked"`` (bot blocked by user) / ``"flooded"`` (RetryAfter)
        / ``"error:<short>"`` (unexpected). Always clears
        ``sess.busy_msg_id`` synchronously before any await so a hook
        firing mid-recovery can't race on it.
        """
        orphaned_id = sess.busy_msg_id
        sess.busy_msg_id = None  # clear before any await
        is_alive = name in live_names
        from aipager import i18n
        tr = i18n.for_sess(sess)
        text = tr.html(_DAEMON_RESTARTED if is_alive else _SESSION_ENDED, session=sess.label)
        try:
            await bot.edit_message_text(
                # The session's own chat: a group-scoped session's card
                # id means nothing in the owner's DM.
                text, chat_id=resolve_chat_id(sess), message_id=orphaned_id,
                parse_mode="HTML",
            )
        except BadRequest as e:
            msg = str(e).lower()
            if "message to edit not found" in msg or "message not found" in msg:
                log.info("[%s] orphan msg %d already gone (user deleted)",
                         sess.label, orphaned_id)
                return "vanished"
            if "can't be edited" in msg or "message can't be edited" in msg:
                log.warning(
                    "[%s] orphan msg %d is too old to edit (>48h); user will "
                    "still see the stuck 'Working…' until they delete it",
                    sess.label, orphaned_id,
                )
                return "too_old"
            log.warning("[%s] orphan msg %d edit failed: %s",
                        sess.label, orphaned_id, e)
            return f"error:{str(e)[:80]}"
        except Forbidden as e:
            _log_blocked_once(e)
            return "blocked"
        except RetryAfter as e:
            wait = getattr(e, "retry_after", None) or "?"
            log.info("[%s] orphan msg %d skipped — Telegram flood control "
                     "(retry_after=%s)", sess.label, orphaned_id, wait)
            return "flooded"
        except Exception as e:  # noqa: BLE001 - true last-resort log
            log.warning("[%s] orphan msg %d recovery failed: %r",
                        sess.label, orphaned_id, e, exc_info=True)
            return f"error:{type(e).__name__}"
        return "edited"

    async def _delete_pending_cards(self, bot, sess: TrackedSession) -> None:
        """Delete the cards a previous run owed a delete and never sent it
        for (roadmap 8.55: a restart killed the deferred delete). Best
        effort, once: a card that cannot be deleted now is left as sent."""
        pending = [m for m in sess.pending_card_deletes if m]
        sess.pending_card_deletes = []
        for msg_id in pending:
            try:
                await bot.delete_message(chat_id=resolve_chat_id(sess),
                                         message_id=msg_id)
                log.info("[%s] card %d a restart left behind deleted",
                         sess.label, msg_id)
            except Exception as e:  # noqa: BLE001 - best effort
                log.info("[%s] card %d a restart left behind could not be "
                         "deleted: %s", sess.label, msg_id, e)

    @staticmethod
    def _turn_still_running(sess: TrackedSession) -> bool:
        """Whether *sess*'s transcript shows a turn still in progress (the
        prompt without its answer yet, or a tool call in flight). Only a
        transcript that clearly ends a turn says no — the same
        conservative reading the idle recovery uses."""
        tp = sess.transcript_path
        try:
            has_turn = bool(tp) and os.path.getsize(tp) > 0
        except OSError:
            has_turn = False
        # Adopt only on evidence: a missing or empty transcript says
        # nothing about a turn, and the card is closed instead.
        if not has_turn:
            return False
        try:
            return not turn_appears_complete(tp)
        except Exception as exc:  # noqa: BLE001 - never block the start
            # A transcript that cannot be read is no evidence of a running
            # turn either: the card is closed as before 8.101 (adopting on
            # no evidence could leave a BUSY session no Stop ever ends).
            log.warning("[%s] transcript not readable at startup - %s: %s",
                        sess.label, type(exc).__name__, exc)
            return False

    def _adopt_running_card(self, name: str, sess: TrackedSession) -> None:
        """Take over a restored card whose turn is still running (roadmap
        8.55, 8.101): the session is BUSY again and the card ticks at once,
        its elapsed counter going on from the turn's real start (the anchor
        the previous run saved, ``card_started_wall``; with none, from the
        adoption).

        Waiting for the turn's next hook instead (8.55) left the card
        frozen and the session IDLE for the rest of a text-only answer,
        which fires no hook before its Stop: a message sent meanwhile was
        handled as for an idle session, and an answer longer than
        CARD_ADOPT_SECONDS lost its card to the orphan sweep.

        A misjudged adoption (the transcript ends mid-turn while Claude
        waits on something only the terminal can answer, such as its own
        permission dialog once the hook gave up) is a BUSY session whose
        Stop does not come, and is released like any other: idle-recovery
        as soon as the transcript shows the turn finished (written after
        this restart: its ``written_this_turn`` guard), else the stale-BUSY
        note after STALE_BUSY_TIMEOUT of silence counted from here
        (``last_hook_at``), whose Stop button ends the turn. Not the
        CARD_ADOPT_SECONDS window: the orphan sweep never takes a BUSY
        session's card (``card_orphaned``), so the window only still covers
        a session that leaves BUSY without its card being finished.
        """
        now_mono = time.monotonic()
        sess.card_adopt_until = now_mono + CARD_ADOPT_SECONDS
        # Its socket is live: not a GONE entry for /resume any more.
        sess.gone_at = None
        if sess.status in (Status.GONE, Status.UNKNOWN, Status.IDLE):
            # The entry a turn's first PreToolUse after a restart makes
            # (hook_receiver), the path an adopted card resumed on before.
            # (No job state survives a restart, so preserve_job_state is
            # False here; kept identical to that path on purpose.)
            self.registry.transition(name, Status.BUSY,
                                     preserve_job_state=sess.job_work_running())
        # The job's agents the previous run saved go back on the card AFTER
        # that transition, which therefore still sees no job and starts a
        # turn of its own exactly as before (its turn_seq advances).
        self._restore_job_agents(sess, now_mono)
        if sess.status is Status.BUSY:
            # The running turn's own card (roadmap 8.57 R1): a message sent
            # meanwhile asks for "the running turn's card" and must find
            # this one, not reclaim it as an earlier job's waiting card.
            sess.card_turn_seq = sess.turn_seq
            # And no turn start is coming to clear the transition's "a new
            # turn is about to start" mark: left set, it would keep a card
            # the flood gate refuses later in this turn owed for good.
            sess.job_reclaim_pending = False
        # A sign of life, so the stale-BUSY note measures silence from the
        # adoption and not from before the restart.
        sess.last_hook_at = now_mono
        clock = self._restore_card_clock(sess, now_mono)
        self._seed_adopted_stream(sess)
        log.info("[%s] busy card %d adopted — the turn looks still running; "
                 "working again, %s", sess.label, sess.busy_msg_id, clock)
        self._resume_animation_if_dead(sess, reason="card adopted at startup")

    @staticmethod
    def _seed_adopted_stream(sess: TrackedSession) -> None:
        """Read the adopted turn's transcript from here on, as a turn
        started under this run is read (roadmap 8.177): comments Claude
        Code files as thinking "updates" reach the card only from there,
        the MessageDisplay hook never carrying them. From the file's
        current end, for the card reads and the queue scan alike: what
        came before the restart belongs to the old run's card, and an old
        queue line must not be acted on again. Unset (nothing read) when
        the file cannot be measured."""
        tp = sess.transcript_path
        if not tp or sess.stream_transcript_path:
            return
        try:
            size = os.path.getsize(tp)
        except (OSError, ValueError, TypeError):
            return
        sess.stream_transcript_path = tp
        sess.stream_offset = size
        sess.queue_scan_offset = size

    def _restore_job_agents(self, sess: TrackedSession,
                            now_mono: float) -> None:
        """Put the job's agents the previous run saved back into the job's
        table of an adopted BUSY card: each a running 🤖 row on it, its
        clock going on from its real start, and counted in its agents
        rollup. Their later SubagentStop settles those rows with their
        real elapsed time; a waiting agent's resume adds no second row."""
        restored = sess.take_restored_job_agents()
        if not restored or sess.status is not Status.BUSY:
            return
        added = 0
        for entry in restored:
            agent_id = entry["id"]
            if agent_id in sess.active_subagents:
                continue
            # Only an agent still running: the hook receiver starts before
            # the recovery, so a SubagentStop landing in between has already
            # closed this agent (it left the running set). Put back, it
            # would be a running row nothing closes until the silence sweep.
            if agent_id not in sess.bg_agents:
                continue
            info = {
                "type": entry["type"], "started_at": entry["started"],
                "last_seen": now_mono, "history_idx": None,
                "activity": entry["activity"],
                "tool_count": entry["tool_count"], "last_tool_at": 0.0,
                "tools": [],
            }
            sess.add_subagent(agent_id, info)
            if agent_id not in sess.active_subagents:
                continue  # evicted at the cap
            # Its links came back with the running set (restore_agents),
            # so a helper names the agent at the top of its chain again.
            info["card_label"] = sess.agent_card_label(agent_id, entry["type"])
            info["history_idx"] = sess.record_tool(
                f"\U0001f916 {info['card_label']}", False)
            sess.subagent_count_this_turn += 1
            added += 1
        if added:
            sess.stream_dirty = True
            self.registry.mark_dirty()
            log.info("[%s] adopted card: %d agents of the job back on it",
                     sess.label, added)

    @staticmethod
    def _restore_card_clock(sess: TrackedSession, now_mono: float) -> str:
        """Put back the restored card's clock (roadmap 8.101) from the
        anchor the previous run saved (``restored_card_started_wall``, read
        once here), for an adopted card and a restored prompt (8.102)
        alike. Returns how, for the log line."""
        started_wall = sess.restored_card_started_wall
        sess.restored_card_started_wall = 0.0
        elapsed = time.time() - started_wall if started_wall else -1.0
        if 0.0 <= elapsed < now_mono:
            # The turn's start as the card counted it (answered permission
            # waits discounted): the card's counter, the answer's time and
            # the transcript reads that skip earlier turns' text
            # (turn_entered_wall) all go from it, across the restart.
            sess.busy_started_at = now_mono - elapsed
            sess.busy_started_wall = sess.turn_entered_wall = started_wall
            clock = f"its clock at {elapsed:.0f}s"
        elif not sess.busy_started_at:
            # No start the clocks can place (a state file written before
            # 8.101): counted from the adoption, never left unset, because
            # idle-recovery measures how long a session has been BUSY from
            # this stamp and would otherwise never release it.
            sess.busy_started_at = now_mono
            clock = "its clock restarted (no saved start)"
        else:
            clock = "its clock kept"
        return clock

    def _open_prompt_drop_reason(self, name: str, sess: TrackedSession,
                                 rec: dict, live_names: set) -> str | None:
        """Why the saved prompt *rec* must not be restored, or None."""
        if name not in live_names:
            return "session not alive"
        # Load leaves a live session UNKNOWN (or GONE with a backfilled
        # gone_at). Anything else means a hook landed between the hook
        # receiver's start and here: a newer PermissionRequest
        # (INTERACTIVE), a PreToolUse (BUSY: answered) or a Stop (IDLE).
        # The live state wins, IDLE included (unlike 8.101's adoption).
        if sess.status not in (Status.GONE, Status.UNKNOWN):
            return "session already moved"
        if rec["kind"] == "separate" and rec["chat_id"] != (
                resolve_chat_id_int(sess) or 0):
            return "chat changed"  # a chat migration rewrote ids (8.87)
        # Not "the tail is the pending tool_use": Claude Code does not
        # write it while its dialog waits, so only a contradiction drops
        # the prompt (see saved_prompt_evidence).
        evidence = saved_prompt_evidence(
            sess.transcript_path, rec["shown_wall"], rec["tool_use_id"],
            rec["perm"]["tool_name"])
        if evidence in ("answered", "moved_on"):
            # The transcript shows the dialog closed: an old answer button
            # on its message types nothing (8.102). Not for an unreadable
            # transcript, which proves nothing.
            sess.mark_prompt_closed(rec["card_msg_id"] if rec["kind"] == "inline"
                                    else rec["msg_id"])
        return {"none": None,
                "answered": "answered in the transcript",
                "moved_on": "transcript moved on"}.get(
                    evidence, "transcript unreadable")

    def _restore_open_prompt(self, name: str, sess: TrackedSession,
                             rec: dict, live_names: set) -> bool:
        """Bring *sess* back waiting on the prompt the state file kept
        (roadmap 8.102), or drop that prompt. True when restored.

        Restored: INTERACTIVE with the prompt rebuilt from *rec*, no
        animation, the card left as the chat shows it (the "Waiting"
        frame with these very buttons, whose callback data resolves
        through 8.103's persisted index; a repaint would wipe the tool
        rows the restart lost). The prompt's buttons answer it: the busy
        card's through ``pending_permission``, a separate message's
        because it is registered as this prompt's surface again. The
        answer goes through the parked hook if it still waits, else by
        keystrokes, exactly as before a restart.

        Synchronous on purpose: no hook can interleave with the decision.
        """
        reason = self._open_prompt_drop_reason(name, sess, rec, live_names)
        if reason is not None:
            log.info("[%s] saved permission prompt dropped - %s",
                     sess.label, reason)
            return False
        now_mono = time.monotonic()
        now_wall = time.time()
        card = sess.busy_msg_id if sess.busy_msg_id and sess.busy_msg_id > 0 else 0
        # Its socket is live: not a GONE entry for /resume any more.
        sess.gone_at = None
        if card:
            sess.card_adopt_until = now_mono + CARD_ADOPT_SECONDS
        # A real turn entry first (turn stamps, turn_seq): the answer's
        # INTERACTIVE -> BUSY resumes this turn and stamps none of that.
        self.registry.transition(name, Status.BUSY, preserve_job_state=False)
        if card:
            # The turn's own card (8.57 R1), as an adoption claims it.
            sess.card_turn_seq = sess.turn_seq
        # No turn start is coming to clear it (as in 8.101).
        sess.job_reclaim_pending = False
        self._restore_card_clock(sess, now_mono)
        # The whole wait is discounted at the answer (the saved anchor
        # counted the open wait as time so far), never past now.
        waited = min(max(now_wall - rec["shown_wall"], 0.0), now_mono)
        wait_started_at = max(now_mono - waited, sess.busy_started_at or 0.0)
        where = self._rebuild_open_prompt(sess, rec, wait_started_at)
        self.registry.transition(name, Status.INTERACTIVE)
        # So the next save keeps the prompt (a second restart).
        sess.interactive_entered_at = wait_started_at
        # The INTERACTIVE watchdog counts its silence from here, not from
        # the turn's start before the restart.
        sess.last_hook_at = now_mono
        # And so does the watchdog's quiet time of Claude's own (8.120).
        sess.parent_hook_at = now_mono
        # The prompt's tool is in flight once answered (its PostToolUse
        # clears this): without it, idle-recovery could end the answered
        # turn on a quiet transcript whose tail is the previous turn's end.
        sess.pending_tool_started_at = now_mono
        self._stop_animation(sess)
        log.info("[%s] permission prompt restored after restart - waiting "
                 "for an answer (%s)", sess.label, where)
        return True

    def _rebuild_open_prompt(self, sess: TrackedSession, rec: dict,
                             wait_started_at: float) -> str:
        """The live prompt objects for *rec*: ``pending_permission`` for
        an inline prompt, ``pending_prompt_msg`` (registered as a prompt
        surface) for a separate one. Returns where its buttons are."""
        # The turn asked something: its card is not an empty one.
        sess.turn_prompt_shown = True
        perm = rec["perm"]
        question = perm["question"]
        # A prompt saved by an older daemon may still hold raw direction
        # controls: shown as markers, like a live one (aipager.bidi_guard).
        summary = bidi_guard.reveal(perm["tool_summary"])
        tool_info: dict = {"name": perm["tool_name"],
                           "summary": summary,
                           "tool_use_id": rec["tool_use_id"]}
        if "input_digest" in rec:
            # Its own call's end still closes it, no other's (8.102).
            tool_info["input_digest"] = rec["input_digest"]
        if question is not None:
            q = {"question": question["question"],
                 "options": [dict(o) for o in question["options"]],
                 "multiSelect": False}
            q = bidi_guard.reveal_questions({"questions": [q]})["questions"][0]
            tool_info["input"] = {"questions": [q]}
        else:
            tool_info.update(input={},
                             always_available=perm["always_available"],
                             standing_rule_suggestion=perm["standing_rule_suggestion"],
                             detail=bidi_guard.reveal(perm["detail"]))
            if perm.get("outside_reads_question") is True:
                # A typed Allow must still not answer it (roadmap 8.142).
                tool_info["outside_reads_question"] = True
            if isinstance(perm.get("rm_clock"), dict):
                # Claude Code's risky-removal countdown (roadmap 8.128):
                # the card's clock line and the refused close, as before.
                tool_info["rm_clock"] = dict(perm["rm_clock"])
        # Its message holds an open prompt again (8.102).
        sess.reopen_prompt_surface(rec["card_msg_id"] if rec["kind"] == "inline"
                                   else rec["msg_id"])
        if rec["kind"] == "inline":
            if question is not None:
                sess.pending_permission = {
                    "ask_question": True, "question": q["question"],
                    "options": q["options"], "questions": [q],
                    "current_idx": 0, "multi_select": False,
                    "cursor_pos": 0, "selected": set(),
                    "tool_info": tool_info,
                    "wait_started_at": wait_started_at,
                    "shown_wall": rec["shown_wall"],
                }
            else:
                sess.pending_permission = {
                    "tool_summary": summary,
                    "tool_info": tool_info,
                    "wait_started_at": wait_started_at,
                    "shown_wall": rec["shown_wall"],
                    "hook_reply": (dict(perm["hook_reply"])
                                   if perm["hook_reply"] else None),
                }
            sess.pending_prompt_msg = None
            return f"inline card {rec['card_msg_id']}"
        sep_perm: dict = {"tool_summary": summary,
                          "tool_info": tool_info,
                          "wait_started_at": wait_started_at,
                          "shown_wall": rec["shown_wall"]}
        if question is not None:
            sep_perm["ask_question"] = True
            sep_perm["question"] = q["question"]
            keyboard = self._build_ask_keyboard(
                sess, sess.label, {"questions": [q]})[1]
        else:
            sep_perm["hook_reply"] = (dict(perm["hook_reply"])
                                      if perm["hook_reply"] else None)
            keyboard = self._separate_permission_keyboard(sess)
        token = new_prompt_token()
        sess.pending_permission = None
        sess.pending_prompt_msg = {
            # aipager's own right-to-left marks are dropped, not shown as
            # markers; any other control is still revealed.
            "text": bidi_guard.reveal(bidi_guard.strip_own_marks(rec["text"])),
            "keyboard": keyboard,
            "summary": bidi_guard.reveal(bidi_guard.strip_own_marks(rec["summary"])),
            "prompt_token": token,
            "msg_id": rec["msg_id"], "chat_id": rec["chat_id"],
            "perm": sep_perm,
        }
        if "text_unclocked" in rec:
            # Its text without the clock line, as the text (roadmap 8.151).
            sess.pending_prompt_msg["text_unclocked"] = bidi_guard.reveal(
                bidi_guard.strip_own_marks(rec["text_unclocked"]))
        # Its message answers this prompt again. Not track_message: the
        # message map is persisted already, and tracking would move
        # last_active_session.
        self.register_prompt_surface(rec["chat_id"], rec["msg_id"], sess, token)
        return f"separate msg {rec['msg_id']}"

    async def recover_sessions(self) -> None:
        """Clean up orphaned busy messages from a previous daemon lifecycle
        (:meth:`_recover_sessions`). Whatever it decides, and however it
        returns, no session keeps the job's agents the previous run saved
        afterwards: only an adopted card takes them, and a session that was
        not adopted (an interim, a closed card, a restored prompt, a GONE
        one) never reopens a job without its card. Its running agents (the
        answer's block, the pin) stay."""
        try:
            await self._recover_sessions()
        finally:
            for sess in self.registry.all_sessions().values():
                sess.restored_job_agents = []

    async def _recover_sessions(self) -> None:
        """Clean up orphaned busy messages from a previous daemon lifecycle.

        For every session with a persisted ``busy_msg_id`` left over from
        the previous daemon run, try to edit the message to a terminal
        state ("Daemon restarted" if the dtach session is still alive,
        "Session ended" otherwise) — which also takes its Stop button
        away. Returns a summary log line so the outcome of each daemon
        startup is visible in `aipager logs`.

        Roadmap 8.55: a live session whose transcript shows its turn still
        running keeps its card instead — ADOPTED: since 8.101 the session
        is BUSY again at once and the card ticks on
        (:meth:`_adopt_running_card`, which also says how a misjudged
        adoption is released); its Stop finishes it as usual. And a card a
        previous run owed a delete (``pending_card_deletes``) is deleted
        now.

        Roadmap 8.102: before all that, a session the state file saved
        waiting on a permission prompt is restored as waiting on it
        (:meth:`_restore_open_prompt`), its card kept as is (outcome
        ``restored``); a saved prompt that cannot be restored is dropped,
        and a dropped separate prompt's message loses its buttons.
        """
        if not self._app:
            return
        bot = self._app.bot
        live_names = set(await inject.list_sessions())

        # Roadmap 8.102: a session waiting on a permission prompt comes
        # back waiting on it, or its saved prompt is dropped. First, and
        # with no await, so no hook can interleave with the decision; and
        # independent of the card loop below, which a separate prompt with
        # no card never reaches and whose "turn still running" reading
        # misses a prompt whose tool_use is not on disk yet.
        restored: set[str] = set()
        unkeyed: list[tuple[TrackedSession, dict]] = []
        for name, sess in list(self.registry.all_sessions().items()):
            rec = sess.restored_open_prompt
            if rec is None:
                continue
            sess.restored_open_prompt = None  # read once
            loaded_status = sess.status
            try:
                was_restored = self._restore_open_prompt(
                    name, sess, rec, live_names)
            except Exception as exc:  # noqa: BLE001 - never block the start
                # Dropped, never a daemon that dies on every start: the
                # session is left to the card handling below (8.101), in
                # the status it was loaded with.
                log.warning("[%s] saved permission prompt dropped - %s: %s",
                            sess.label, type(exc).__name__, exc)
                sess.pending_permission = None
                sess.pending_prompt_msg = None
                sess.status = loaded_status
                was_restored = False
            if was_restored:
                restored.add(name)
            elif rec["kind"] == "separate":
                unkeyed.append((sess, rec))
        if restored:
            self.registry.mark_dirty()

        # "⏳ Queued" lines the previous run sent and never deleted: their
        # messages' fate is unknown now, so no line may outlive a restart.
        if self.registry.queued_line_deletes:
            await self._delete_owed_queued_lines(bot)
            self.registry.mark_dirty()

        for sess in self.registry.all_sessions().values():
            if sess.pending_card_deletes:
                await self._delete_pending_cards(bot, sess)
                self.registry.mark_dirty()

        # A dropped separate prompt's message keeps buttons that would type
        # into a session no longer waiting on it: taken off, best effort.
        for sess, rec in unkeyed:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=rec["chat_id"] or resolve_chat_id(sess),
                    message_id=rec["msg_id"], reply_markup=None)
            except Exception as e:  # noqa: BLE001 - best effort
                log.info("[%s] dropped prompt msg %d kept its buttons: %s",
                         sess.label, rec["msg_id"], e)

        targets = [(name, sess) for name, sess in self.registry.all_sessions().items()
                   if sess.busy_msg_id and sess.busy_msg_id > 0]
        if not targets:
            return

        outcomes: dict[str, int] = {}
        stop_early = False
        for name, sess in targets:
            if name in restored:
                # Its card carries the restored prompt (8.102): kept as is,
                # even when the bot is blocked (no edit is attempted).
                outcomes["restored"] = outcomes.get("restored", 0) + 1
                continue
            if stop_early:
                # Bot is blocked — clear remaining busy_msg_ids without trying
                # to edit (which would just generate more Forbidden noise).
                sess.busy_msg_id = None
                outcomes["skipped_blocked"] = outcomes.get("skipped_blocked", 0) + 1
                continue
            try:
                if name in live_names and self._turn_still_running(sess):
                    self._adopt_running_card(name, sess)
                    outcomes["adopted"] = outcomes.get("adopted", 0) + 1
                    continue
                sess.restored_card_started_wall = 0.0  # only an adoption reads it
                outcome = await self._recover_busy_message(
                    bot, name, sess, live_names)
            except Exception as exc:  # noqa: BLE001 - never block the start
                # One session's failure never stops the others' recovery
                # or the daemon's start; its card is left as it is.
                log.warning("[%s] busy card %s not recovered - %s: %s",
                            sess.label, sess.busy_msg_id,
                            type(exc).__name__, exc)
                outcome = "error:" + type(exc).__name__
            key = outcome.split(":", 1)[0]  # "error:foo" → "error"
            outcomes[key] = outcomes.get(key, 0) + 1
            if outcome == "blocked":
                stop_early = True

        # One summary line, easy to grep in `aipager logs`.
        summary = ", ".join(f"{n} {k}" for k, n in sorted(outcomes.items()))
        suffix = ""
        if stop_early:
            suffix = "  (bot blocked — stopping retries)"
        log.info("recovered %d sessions: %s%s", len(targets), summary, suffix)
        self.registry.mark_dirty()

    async def _update_bot_commands(self) -> None:
        """Register bot commands (/ menu) and update persistent keyboard.

        Always runs on the first call after daemon startup, even when
        there are no sessions, so Telegram's server-side command cache
        from a previous run (stale ``/jim`` / ``/john`` entries) is
        cleared and the persistent keyboard appears immediately. On
        subsequent calls it short-circuits when nothing changed.
        """
        if not self._app:
            return
        # What this refresh renders, for the session monitor's comparison.
        self.registry.refreshed_live = self.registry.live_names()

        if self.scopes is None:
            await self._update_bot_commands_global()
        else:
            await self._update_bot_commands_per_scope()

        # Send/update persistent keyboard (always main — first run or
        # session list changed). In multi-scope each chat gets its own
        # keyboard, and only when its sessions differ from what its
        # keyboard shows; a global broadcast would leak labels.
        if self.scopes is None:
            if self._keyboard_deferred:
                # Held until the Mini App URL lands. The hold was for the
                # keyboard's App button, which is gone since 2026-10-12;
                # it now only delays this keyboard (see
                # defer_first_keyboard).
                return
            await self._send_keyboard(level="main")
        else:
            await self._sync_scope_keyboards()

    async def _sync_scope_keyboards(self) -> None:
        """Multi-scope: re-send a chat's main reply keyboard when the
        sessions it would list differ from the ones the chat's keyboard
        shows (``registry.keyboard_labels``, which every shared main
        keyboard send records). Without this a chat kept the keyboard of
        its last /start or menu tap: a new session had no button.

        Never a keyboard for nothing: none when the labels match (most
        calls: /status, a scan, the first call after a restart with
        nothing changed), none to a chat with no record yet (a fresh
        install, or the first start of a version that keeps the record:
        the current labels are recorded instead, so every chat is not
        sent a keyboard at once), none while one is owed to a flood mute
        (the lift's flush sends the current one), and none again for
        labels whose send just failed (a blocked DM, or a transient
        error): the next change of labels, a /start or a menu tap brings
        the chat up to date, as before this refresh existed.

        Overlapping calls (several triggers spawn this) take the chat's
        lock in turn: the second compares against what the first sent
        and sends nothing for the same labels. A shared main keyboard
        another path has on its way with these labels counts as sent.
        """
        for scope in list(self.scopes or ()):
            chat_id = scope.chat_id
            try:
                await self._sync_scope_keyboard(chat_id)
            except Exception:
                log.warning("Keyboard refresh failed for chat %s", chat_id,
                            exc_info=True)

    async def _sync_scope_keyboard(self, chat_id: int) -> None:
        """One chat's part of :meth:`_sync_scope_keyboards`."""
        locks = self._keyboard_sync_locks
        lock = locks.get(chat_id)
        if lock is None:
            lock = locks[chat_id] = asyncio.Lock()
        async with lock:
            current = self.registry.live_labels(chat_id)
            shown = self.registry.keyboard_labels_for(chat_id)
            if shown is None:
                self.registry.set_keyboard_labels(chat_id, current)
                return
            if shown == current:
                return
            if self._keyboard_inflight.get(chat_id) == current:
                return
            if _chat_key(chat_id) in self._keyboard_owed:
                return
            if chat_id in self.__dict__.get("_unreachable_warned", ()):
                return  # a group the bot cannot reach this run (8.94g)
            failed = self._keyboard_sync_failed
            if failed.get(chat_id) == current:
                return  # this very keyboard failed: wait for a change
            log.info("Chat %s's sessions changed - sending its keyboard "
                     "again (%s)", chat_id, ", ".join(sorted(current)) or "none")
            await self._send_keyboard(level="main", chat_id=chat_id)
            if self.registry.keyboard_labels_for(chat_id) != current:
                # Not sent. Any shared main keyboard that goes out later
                # (/start, « Back, a mute's owed flush) clears the mark.
                failed[chat_id] = current

    @staticmethod
    def _command_list(labels: set[str], *, group: bool = False,
                      tr=None) -> list[BotCommand]:
        """The / menu (4.6): one `/label` per live session first (what is
        tapped most), then the frequent commands. The rare ones (kill,
        restart, rename, delete, diff, clearqueue, whoami, update) still
        work when typed, and live in /status → ⋮ or /help.

        ``group``: a group's menu has no `/app` (roadmap 8.91d): the Mini
        App opens only from a private chat.

        ``tr``: the chat's language (English when None): every
        description is rendered through it; the command words stay as
        they are. A description is one field of the / list, not a message
        line, so in a right-to-left language it is marked at its start
        only (`Tr.lead`): the end mark would only cost one of its 40
        characters."""
        tr = tr or _english()
        commands = []
        for label in sorted(labels):
            command = _label_command(label)
            if command is None:
                # Debug, not warning: a capitalised session name is a
                # perfectly reasonable thing for a user to pick, and this
                # fires on every menu refresh for as long as it lives.
                log.debug("No /shortcut for %r — not a valid Telegram "
                          "command; the session is still reachable by "
                          "keyboard button and by typing it in full", label)
                continue
            commands.append(BotCommand(command, tr.lead(tr.text(_CMD_TALK, session=label))))
        commands += [BotCommand(name, tr.lead(tr.text(msg))) for name, msg in _CMD_DESCRIPTIONS]
        # Read late (not module-level) so a live `aipager miniapp enable`
        # + restart is reflected without re-importing this module.
        from aipager.config import MINIAPP_ENABLED
        if MINIAPP_ENABLED and not group:
            commands.append(BotCommand("app", tr.lead(tr.text(_CMD_APP))))
        return commands

    @classmethod
    def _menu_button_webapp(cls, chat_id, url: str):
        """*chat_id*'s Mini App menu button: its text in the chat's
        language, and the link carrying that language (``?lang=``, none
        for English) so the page's first frame is already in it."""
        from telegram import MenuButtonWebApp, WebAppInfo

        from aipager.bot import kbwords, miniapp_link
        tr = cls._menu_tr(chat_id)
        return MenuButtonWebApp(text=kbwords.KB_APP,
                                web_app=WebAppInfo(url=miniapp_link.with_lang(url, tr.code)))

    @staticmethod
    def _menu_tr(chat_id):
        """The language a chat's `/` menu is registered in."""
        from aipager import i18n
        try:
            return i18n.for_chat(int(chat_id))
        except (TypeError, ValueError):
            return i18n.get(i18n.default_code())

    async def _on_language_changed(self, chat_id: int, *, keyboard: bool = True) -> None:
        """A chat's language in force changed (multilingual design, 7.2):
        its `/` menu (the cache key includes the language, so this
        re-registers it), its main reply keyboard and its menu button are
        sent again, all through the limiter-bound bot, ONCE each. Never
        called when the language did not change. *keyboard* False (a
        change nobody chose: the person's Telegram language moved) leaves
        the keyboard to its next normal send, so no message is posted.

        The menu alone, not :meth:`_update_bot_commands`: in single-scope
        mode that also sends the main keyboard, which this sends below,
        and the chat would get two."""
        try:
            if self.scopes is None:
                await self._update_bot_commands_global()
            else:
                await self._update_bot_commands_per_scope()
        except Exception:
            log.warning("Language change: menu refresh failed for %s", chat_id,
                        exc_info=True)
        if keyboard:
            try:
                await self._send_keyboard(level="main", chat_id=chat_id)
            except Exception:
                log.warning("Language change: keyboard re-send failed for %s", chat_id,
                            exc_info=True)
        await self._set_menu_button_for(chat_id)

    async def _set_menu_button_for(self, chat_id: int) -> None:
        """Set *chat_id*'s Mini App menu button again, as
        :meth:`publish_miniapp_url` does for every chat that may have one.
        Nothing for a chat with no button (a group, no Mini App)."""
        url = getattr(self, "_miniapp_url", "") or ""
        if not self._app or not url or chat_id not in self._miniapp_button_chats():
            return
        try:
            await self._app.bot.set_chat_menu_button(
                chat_id=chat_id, menu_button=self._menu_button_webapp(chat_id, url))
        except Exception:
            log.warning("Language change: menu button failed for %s", chat_id,
                        exc_info=True)

    async def _update_bot_commands_global(self) -> None:
        """Single global `/menu` (legacy / single-scope mode). Cached by
        (language, labels): a language switch re-registers it."""
        from aipager.config import CHAT_ID
        labels = self.registry.live_labels()
        tr = self._menu_tr(CHAT_ID)
        first_run = self._registered_labels is None
        if (not first_run and labels == self._registered_labels
                and tr.code == self._registered_lang):
            return  # no change
        try:
            await self._app.bot.set_my_commands(self._command_list(
                labels, group=group_intake.is_group_chat(CHAT_ID), tr=tr))
            self._registered_labels = labels
            self._registered_lang = tr.code
            log.info("Bot commands updated: status, stop + %s",
                     ", ".join(sorted(labels)) or "(none)")
        except Exception:
            log.warning("Failed to set bot commands", exc_info=True)
            if first_run:
                self._registered_labels = labels
                self._registered_lang = tr.code

    # ---- Mini App launch button ----------------------------------------

    def _miniapp_button_chats(self) -> list[int]:
        """Private chats that may be handed the Mini App URL.

        Deliberately an explicit list rather than "all private chats".
        ``set_chat_menu_button`` with no ``chat_id`` sets the bot's
        *default* menu button, which would show the Mini App — and so
        disclose the tunnel hostname — to anyone who so much as opens a
        chat with the bot. A Mini App URL is usable over the raw
        internet once obtained (see
        :meth:`AuthMixin._is_personal_mode_operator`), and this exact
        class of leak was already caught once, on ``/app``.

        Group scopes are skipped because they cannot have one: every
        Mini App launch surface is private-chat-only in the Bot API, and
        a group ``chat_id`` has no menu button to set.
        """
        return self._served_private_chats()

    def _served_private_chats(self) -> list[int]:
        """The private chats this install serves: every DM scope, else a
        positive ``CHAT_ID`` (personal mode). The Mini App button and the
        multilingual launch (offer, first-contact line) use exactly these."""
        if self.scopes is not None:
            return [s.chat_id for s in self.scopes
                    if s.kind == "dm" and s.chat_id > 0]
        # Personal and team mode share one configured chat. In practice
        # that means only personal mode gets a button: `doctor.check_team`
        # requires a team install's CHAT_ID to equal team.yaml's
        # `group_id`, which is a group — so the `> 0` test below returns
        # nothing for it. That is the correct outcome (a group has no
        # menu button), reached by the same rule rather than a special
        # case, and it is why the rule is a sign test and not a mode test.
        try:
            chat_id = int(CHAT_ID)
        except (TypeError, ValueError):
            return []
        # A negative id is a group: no menu button exists there.
        return [chat_id] if chat_id > 0 else []

    def defer_first_keyboard(self) -> None:
        """Hold the startup keyboard until the Mini App URL is known.

        Built so the first keyboard of a run carried the App button the
        managed tunnel's URL was needed for. The reply keyboard has no
        App button since 2026-10-12 (Telegram gives a Mini App opened
        from a keyboard button no init data), so the hold no longer
        changes what the keyboard shows: it only delays the startup
        keyboard until the tunnel lands or the timeout fires, still as
        one keyboard message per start.

        Released by :meth:`publish_miniapp_button` (on a real URL) or
        by :meth:`release_deferred_keyboard`'s timeout, so a
        tunnel that never comes up cannot cost the user their keyboard.
        """
        self._keyboard_deferred = True

    async def release_deferred_keyboard(self) -> None:
        """Send the held keyboard, if one is still held. Idempotent.

        Never raises: it runs from a fire-and-forget timeout task and
        from the publish path, and neither may take the daemon down.
        """
        if not self._keyboard_deferred:
            return
        if self.scopes is not None or not self._app:
            self._keyboard_deferred = False
            return
        # Not cleared here (roadmap 8.17c R4): `_send_keyboard` clears the
        # hold itself, synchronously before its first await — so a second
        # concurrent release still finds nothing to do — and puts it back
        # when a flood mute refuses the send, recording the keyboard as
        # owed for the monitor's catch-up. Clearing it first, as this did
        # until 0.7.14, made that restore put back `False`: a restart
        # during a ban consumed the startup keyboard into the mute.
        try:
            await self._send_keyboard(level="main")
        except Exception:
            # A failure that is not the mute is an attempt, as it always
            # was: drop the hold rather than keep it blocking every later
            # commands refresh's keyboard.
            self._keyboard_deferred = False
            log.warning("Could not send the deferred keyboard", exc_info=True)

    async def flush_owed_keyboards(self) -> int:
        """Send the main keyboards a flood mute refused (roadmap 8.17c).
        Returns how many went out. Never raises.

        The session monitor runs this after every scan (``tick``), which
        makes it the LAST step of the post-ban catch-up: the scan has just
        flushed each session's held answers and sent any owed card. A
        chat still muted, or with an answer still held (a delivery that
        failed for a non-mute reason stays held for a few ticks), keeps
        its keyboard owed — nothing overtakes an answer. The keyboard is
        an answer-class send, so minimal mode does not hold it back; the
        limiter paces it like any other.
        """
        if not self._keyboard_owed or not self._app:
            return 0
        from aipager.bot.held import HELD

        sent = 0
        for key, chat_id in list(self._keyboard_owed.items()):
            if key not in self._keyboard_owed:
                continue  # paid meanwhile, by a send awaited above
            target = chat_id if chat_id is not None else CHAT_ID
            if MUTE.is_muted(target) or HELD.count(_chat_key(target)):
                continue
            log.info("sending chat %s the main keyboard its flood mute "
                     "held back", key)
            try:
                await self._send_keyboard(level="main", chat_id=chat_id)
            except Exception:
                self._keyboard_owed.pop(key, None)
                log.warning("Could not send the owed keyboard", exc_info=True)
                continue
            # `_send_keyboard` re-owes it only if a mute refused it again.
            if key not in self._keyboard_owed:
                sent += 1
        return sent

    def prime_miniapp_url(self, url: str) -> None:
        """Record the launch URL before the first keyboard goes out.

        :meth:`start` ends by calling ``_update_bot_commands``, which in
        personal mode sends the persistent keyboard straight away — long
        before the Mini App server has started and
        :meth:`publish_miniapp_button` has run. The keyboard used this
        for its App button (gone since 2026-10-12); a URL known this
        early also means the startup keyboard is not held
        (``cli/daemon.py`` holds it only while the URL is unknown).

        Makes no Telegram call and sets no menu button: that still waits
        until the server is confirmed listening. If the server then
        fails to start, ``publish_miniapp_button("")`` clears this.
        """
        self._miniapp_url = url

    async def publish_miniapp_button(self, url: str) -> None:
        """Show (or remove) the Mini App button in each authorized chat.

        ``url`` empty means "there is no Mini App right now" — the Mini
        App is disabled, its server failed to start, or no public HTTPS
        URL resolves. That case restores the ``/`` commands menu rather
        than leaving last run's button pointing at a port nothing is
        listening on; a button that opens a broken page is worse than no
        button, and it would otherwise survive every restart.

        A URL is probed first. Publishes run one at a time, and one that
        began before the last applied real URL is dropped (a slow startup
        probe of a Tailscale URL never replaces the tunnel's verified
        one).

        Failures are logged per chat and never raised: this runs during
        startup, and one blocked or unknown chat must not cost the other
        scopes their button, let alone take the daemon down.
        """
        await self._publish_miniapp_button(url, probe=True)

    async def publish_managed_miniapp_button(self, url: str) -> None:
        """:meth:`publish_miniapp_button` without the probe: the managed
        tunnel's own callback, whose manager probed the URL already (while
        watching cloudflared), so a URL is probed exactly once."""
        await self._publish_miniapp_button(url, probe=False)

    async def _publish_miniapp_button(self, url: str, *, probe: bool) -> None:
        # Numbered as it begins, before any await: the order the drop rule
        # below judges by.
        self._miniapp_publish_seq = getattr(self, "_miniapp_publish_seq", 0) + 1
        seq = self._miniapp_publish_seq

        # Verify before advertising. The daemon used to publish whatever
        # URL config held, unchecked — so when an ephemeral tunnel died the
        # button spun forever on the phone, looking exactly like a working
        # one. A URL nobody has confirmed is worse than no button: no button
        # is an honest absence, a dead button is a broken promise.
        #
        # Runs here rather than in resolve_public_url() because the URL is
        # resolved before the Mini App server is listening; only by publish
        # time is a positive result meaningful.
        if url and probe:
            from aipager.miniapp.tunnel import probe_public_url
            if not await probe_public_url(url):
                log.warning(
                    "Mini App URL %s did not answer - publishing no button. "
                    "The Mini App will be unavailable until it is reachable.",
                    url,
                )
                url = ""

        if getattr(self, "_miniapp_publish_lock", None) is None:
            self._miniapp_publish_lock = asyncio.Lock()
        async with self._miniapp_publish_lock:
            if seq < getattr(self, "_miniapp_applied_url_seq", 0):
                log.debug("Mini App button publish dropped: a newer URL was published "
                          "after it began")
                return
            if url:
                self._miniapp_applied_url_seq = seq
            await self._apply_miniapp_button(url)

    async def _apply_miniapp_button(self, url: str) -> None:
        """The body of a publish, under the publish lock."""
        from telegram import MenuButtonCommands

        previous = getattr(self, "_miniapp_url", "") or ""
        self._miniapp_url = url
        if not self._app:
            return          # same guard every sibling that touches _app.bot uses

        try:
            chats = self._miniapp_button_chats()
            # Each chat's button in that chat's language, its link too.
            buttons = {
                chat_id: (self._menu_button_webapp(chat_id, url)
                          if url else MenuButtonCommands())
                for chat_id in chats
            }
        except Exception:
            # The docstring promises this never raises, so the work
            # BEFORE the API call has to be covered too — otherwise the
            # guarantee holds only for the one line that happens to sit
            # inside the loop's try.
            #
            # Fail closed: if the URL could not even be made into a
            # button, the inline App buttons must not go on offering it
            # either, or the surfaces would disagree about whether there
            # is a Mini App at all.
            self._miniapp_url = ""
            log.warning("Could not build the Mini App menu button", exc_info=True)
            if previous:
                await self._bars_follow_miniapp_url()
            return

        # The pinned bars carry the same URL on their App button: refresh
        # them now (pinned_tick starts a task, so this await returns at
        # once) instead of leaving a dead address on the bar until some
        # session changes state.
        if url != previous:
            await self._bars_follow_miniapp_url()

        # Released only on a REAL url. The daemon calls this once with
        # "" immediately after starting the tunnel manager — before any
        # tunnel exists. (Releasing there once sent a keyboard without
        # the App button, which the keyboard no longer has.) The timeout
        # in cli/daemon.py is what covers a tunnel that never arrives.
        if url:
            await self.release_deferred_keyboard()

        for chat_id in chats:
            try:
                # chat_id is passed ALWAYS and BY KEYWORD — see
                # _miniapp_button_chats for why the no-chat_id form is
                # not an acceptable shortcut here.
                await self._app.bot.set_chat_menu_button(
                    chat_id=chat_id, menu_button=buttons[chat_id],
                )
            except Exception:
                log.warning(
                    "Failed to set the Mini App menu button for chat %s",
                    chat_id, exc_info=True,
                )
        log.info(
            "Mini App menu button %s for %d chat(s)",
            "published" if url else "cleared", len(chats),
        )

    async def _bars_follow_miniapp_url(self) -> None:
        """Hand a Mini App URL change to the pinned bars (dashboard's
        `pinned_app_changed`). Never raises, like its caller."""
        try:
            await self.pinned_app_changed()
        except Exception:
            log.debug("pinned bars not told about the Mini App URL change",
                      exc_info=True)

    def _all_notify_chat_ids(self) -> list[int]:
        """Every chat that gets the one-time startup auth warning.

        Note the breadth: in a team setup this is every member of every
        configured group, which is exactly why the text they receive is
        machine-free (see :mod:`aipager.bot.auth_notice`).

        Multi-scope: every configured scope's chat_id. Legacy: the
        single CHAT_ID, parsed the same defensively as
        :meth:`_miniapp_button_chats` does at its personal-mode branch.
        Empty (never raises) when nothing is configured.
        """
        if self.scopes is not None:
            return [s.chat_id for s in self.scopes]
        try:
            return [int(CHAT_ID)]
        except (TypeError, ValueError):
            return []

    async def send_startup_notice(self, notice) -> None:
        """Send the one-time startup auth warning to every chat, each in its
        own language.

        Called only when Claude is genuinely unauthenticated and the
        recovery sweep found nothing that works — a healthy start sends
        nothing. *notice* is a ``claude_bootstrap.AuthNotice``, worded by
        :mod:`aipager.bot.auth_notice`, which names no machine detail;
        never ``format_provenance``'s journal lines.

        Fire-and-forget from ``_run_daemon()`` — called once, after
        :meth:`start` has already begun polling, so a slow or failing
        send can never delay ``recover_sessions()`` or the session
        monitor. Sent via ``transport._send_with_retry`` (not a bare
        ``send_message``) so it honours the same flood-control backoff
        every other outbound message does. Failures are logged per chat
        and never raised — same discipline as
        :meth:`publish_miniapp_button`.
        """
        if not self._app:
            return
        from aipager import i18n
        from aipager.bot import auth_notice

        for chat_id in self._all_notify_chat_ids():
            try:
                try:
                    text = auth_notice.render(notice, self._menu_tr(chat_id))
                except Exception:
                    # The one message that says no session can log in: in
                    # English rather than not at all.
                    log.warning("Startup notice for chat %s could not be worded "
                                "in its language; sending it in English", chat_id,
                                exc_info=True)
                    text = auth_notice.render(notice, i18n.get("en"))
                await _send_with_retry(self._app.bot, chat_id=chat_id, text=text)
            except FloodMuted as e:
                # R4: never a startup send into a ban.
                log.info("Startup notice to chat %s skipped — Telegram "
                         "flood-muted for another %ds", chat_id, e.retry_after)
            except Exception:
                log.warning(
                    "Failed to send startup notice to chat %s", chat_id,
                    exc_info=True,
                )

    async def _update_bot_commands_per_scope(self) -> None:
        """Per-chat `/menu` via ``BotCommandScopeChat`` so each scope's
        autocomplete lists only its own session labels (Phase G)."""
        for scope in self.scopes:
            labels = self.registry.live_labels(scope.chat_id)
            tr = self._menu_tr(scope.chat_id)
            prev = self._registered_scope_labels.get(scope.chat_id)
            # Keyed by (language, labels): a language switch re-registers.
            if (prev is not None and labels == prev
                    and self._registered_scope_lang.get(scope.chat_id) == tr.code):
                continue
            try:
                await self._app.bot.set_my_commands(
                    self._command_list(
                        labels, group=group_intake.is_group_chat(scope.chat_id), tr=tr),
                    scope=BotCommandScopeChat(chat_id=scope.chat_id),
                )
                self._registered_scope_labels[scope.chat_id] = labels
                self._registered_scope_lang[scope.chat_id] = tr.code
                log.info("Bot commands for %s: status, stop + %s",
                         scope.chat_id, ", ".join(sorted(labels)) or "(none)")
            except ChatMigrated as e:
                # The chat is named only inside `scope=`, so the rate
                # limiter cannot tell which chat moved (roadmap 8.87).
                chat_migration.note_chat_migrated(scope.chat_id, e.new_chat_id)
                if prev is None:
                    self._registered_scope_labels[scope.chat_id] = labels
                    self._registered_scope_lang[scope.chat_id] = tr.code
            except Exception as e:
                # E.g. a group the bot isn't a member of: log + skip. A
                # group it cannot reach at all gets ONE warning per run,
                # shared with the start-time lookup (8.94g); this path also
                # covers a group added by a live reload, never looked up.
                if (group_intake.is_group_chat(scope.chat_id)
                        and chat_migration.is_unreachable_chat_error(e)):
                    chat_migration.warn_unreachable_group(self, scope, e)
                else:
                    log.warning("Failed to set bot commands for scope %s",
                                scope.chat_id, exc_info=True)
                if prev is None:
                    self._registered_scope_labels[scope.chat_id] = labels
                    self._registered_scope_lang[scope.chat_id] = tr.code
