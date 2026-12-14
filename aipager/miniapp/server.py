"""Loopback-only HTTP server embedding aipager's read-only Mini App.

Same start()/stop() coroutine shape as :class:`aipager.session_monitor.
SessionMonitor` and :class:`aipager.dtach.hook_receiver.HookReceiver` —
runs on the daemon's own event loop, never spawns a second one.

Security-critical: the host aiohttp binds to is hardcoded to
``127.0.0.1`` right below. Do not add a "host" option, read it from
config, or take it from args/env "for flexibility" — a tunnel is the
sole intended ingress. See design.md's threat model.

That tunnel is normally the Cloudflare quick tunnel aipager starts and
supervises itself (:mod:`aipager.miniapp.tunnel_manager`), which is why
this docstring no longer says the ingress is "always operator-installed,
never bundled": it was written before that existed, and the product
contract is now that the user installs aipager and runs nothing else.
An operator-provided URL is still honoured as an override.
"""

from __future__ import annotations

import functools
import gzip
import hashlib
import logging
import os
import re
import time
from typing import TYPE_CHECKING

from aipager import perm_modes, term_dialog
from aipager.i18n import Command, Msg
from aipager.miniapp import chat_lines
from aipager.miniapp.artifact_routes import ArtifactRoutesMixin
from aipager.miniapp.phrase import say
from aipager.miniapp.webapp_sdk import WebAppSdk

if TYPE_CHECKING:
    from aiohttp import web

    from aipager.bot import TelegramBot
    from aipager.state import SessionRegistry

log = logging.getLogger(__name__)


def reinstall_with_miniapp_hint() -> str:
    """The command that repairs an install missing the Mini App.

    aiohttp is a **base** dependency now, so reaching this hint no longer
    means "you forgot an extra" — it means the install is broken or
    partial (an interrupted upgrade, a hand-pruned venv, a distro package
    that unbundled it). A plain reinstall is therefore the fix; naming
    the old ``[miniapp]`` extra here would imply the user did something
    wrong when they did not.

    Matched to whichever installer actually owns this aipager, so the
    line can be pasted as-is instead of making the reader work out which
    of four package managers applies to them.

    Lives here rather than in ``aipager.miniapp.cli`` because ``doctor``
    needs it too, and a health check importing a CLI command module is
    backwards — the dependency should point at the thing being described,
    not at one of the things describing it.
    """
    try:
        from aipager.updater import _detect_installer
        installer = _detect_installer()
    except Exception:
        installer = None
    from aipager.install_source import reinstall_hint
    return reinstall_hint(installer)


def miniapp_extra_available() -> bool:
    """Is ``aiohttp`` importable, i.e. can the Mini App actually serve?

    ``aiohttp`` is a base dependency, so on any intact install this is
    simply true. It is still checked — cheaply, via import machinery
    rather than by importing — because "intact" is an assumption, and
    the cost of being wrong about it is a feature that fails silently.
    An interrupted upgrade or a hand-pruned venv lands here.

    Exists because three surfaces need the same answer and used to
    disagree: ``aipager miniapp enable`` printed a green tick without
    checking, ``/app`` blamed a missing tunnel, and ``doctor`` had no
    opinion at all — so an install whose Mini App could never start
    reported "13 ok · 0 warn · 0 fail".
    """
    from importlib.util import find_spec

    try:
        return find_spec("aiohttp") is not None
    except Exception:
        # Deliberately broad. `doctor.run_all()` wraps its checks in
        # nothing at all, so anything escaping this function takes down
        # the entire `aipager doctor` command rather than greying out one
        # row — and a broken meta-path finder can raise something no
        # narrower clause anticipates. Reporting "not available" is the
        # safe answer: it warns, it never blocks.
        return False


class MiniAppUnavailable(Exception):
    """Raised from :meth:`MiniAppServer.start` when ``aiohttp`` isn't
    installed. Mirrors :class:`aipager.bot.voice.VoiceUnavailable`."""


# Write-rate ceiling. A human tapping settings buttons never approaches
# this; a loop hammering the route over the tunnel does.
_WRITE_WINDOW_SECONDS = 60.0
_WRITE_MAX_PER_WINDOW = 30

# Auth-failure log budget. The crypto itself is cheap (two HMAC-SHA256);
# the amplifier under a flood is the *logging* — one log.info per
# rejection plus one aiohttp access-log line, both synchronous writes to
# journald from inside the single event loop that also runs Telegram
# polling and the session monitor. So we keep verifying every request
# (cheap, and never locking out the legitimate user) and instead cap how
# often a rejection may write to the log, reporting a suppressed count
# once per window.
#
# Deliberately NOT a per-IP limiter: the server binds loopback and sits
# behind a tunnel, so EVERY request — attacker and operator alike —
# arrives from 127.0.0.1. Per-IP buckets would collapse into one, and a
# flood would lock the operator out of their own daemon.
_AUTH_LOG_WINDOW_SECONDS = 60.0
_AUTH_LOG_MAX_PER_WINDOW = 10

# Concurrency cap for /api/sessions/{label}/diff, which shells out to up
# to 103 git subprocesses per call (3 fixed + MAX_FILES). Unbounded, a
# caller looping it is a fork bomb by proxy against the event loop.
#
# One at a time, but WAITING rather than refusing: two people in a group
# opening diffs at the same moment is legitimate and must still return two
# correct results (pinned by
# test_concurrent_diff_requests_for_different_sessions_stay_isolated). Only
# a caller that cannot get a slot within the bounded wait is refused, which
# is the flood case. Serialising costs latency; refusing outright would have
# cost a working feature.
_DIFF_MAX_CONCURRENCY = 1
_DIFF_QUEUE_WAIT_SECONDS = 10.0


# The answer route's refusal when the session is not on a prompt. One
# body for both places it can be detected (the route's own status guard
# and the shared resend core racing an answer). Its ``detail`` is a Msg
# (equal to the English); the route answers it in the viewer's language
# (``_body``).
_ANSWER_NOT_WAITING_BODY = {
    "error": "not_waiting",
    "detail": Msg("app.err.answer_not_waiting", "This session isn't waiting on you any more.",
                  note="Answer in chat: the prompt was answered or went away meanwhile"),
}
_ANSWER_SEND_FAILED_BODY = {
    "error": "send_failed",
    "detail": Msg("app.err.answer_send_failed", "Couldn't post the prompt to the chat.",
                  note="Answer in chat: Telegram refused the message"),
}
_ANSWER_CHAT_BUSY_BODY = {
    "error": "chat_busy",
    "detail": Msg("app.err.answer_chat_busy", "Telegram is busy. Try again in a moment.",
                  note="Answer in chat: Telegram asked aipager to slow down"),
}


def _body(base: dict, tr) -> dict:
    """*base* with its ``detail`` in *tr*'s language."""
    return {**base, "detail": tr.text(base["detail"])}


def _chat_tr(chat_id):
    """The language of what everyone in *chat_id* sees: a line the Mini
    App posts there, whoever acted."""
    from aipager import i18n
    return i18n.for_chat(chat_id)


def _parked_response(tr, label: str):
    """409 for an action that would type into a session parked on a
    Claude Code background job: bring it back first."""
    from aiohttp import web

    from aipager.bot.session_ops import BG_TOAST_REFUSED_PARKED
    return web.json_response(
        {"error": "parked", "detail": tr.text(BG_TOAST_REFUSED_PARKED, session=label)},
        status=409)


def _bg_refusal_response(tr, outcome, label: str):
    """409 for an outcome a Claude Code background job refused (``bg_busy``,
    ``bg_stop_failed``, ``bg_no_conversation``) or a bring-back of a
    session that is not parked (``not_parked``), with ``detail`` in the
    viewer's language; None for any other reason. ``bg_busy`` carries
    ``can_force``: the page asks, and asks again with ``force``."""
    from aiohttp import web

    from aipager import bg_text
    reason = getattr(outcome, "reason", None)
    if reason == "bg_busy":
        return web.json_response({"error": "bg_busy", "detail": tr.text(_BG_BUSY, session=label),
                                  "can_force": True}, status=409)
    if reason == "bg_stop_failed":
        return web.json_response({
            "error": "bg_stop_failed",
            "detail": tr.text(_BG_STOP_FAILED, session=label,
                              error=bg_text.bg_error(tr, outcome)),
        }, status=409)
    if reason == "bg_no_conversation":
        return web.json_response({
            "error": "bg_no_conversation",
            "detail": tr.text(_BG_NO_CONVERSATION, session=label),
        }, status=409)
    if reason == "not_parked":
        return _not_parked_response(tr, label)
    return None


def _not_parked_response(tr, label: str):
    """409: Bring it back for a session that is not in Claude Code's
    background."""
    from aiohttp import web
    return web.json_response({
        "error": "not_parked", "detail": tr.text(_BG_NOT_PARKED, session=label),
    }, status=409)


async def _force_flag(request) -> bool | None:
    """The optional ``{"force": bool}`` body of bringback, restart and
    resume: False when there is no body, or it is not a JSON object (the
    page sent none before); None (a 400) when ``force`` is there and is
    not a boolean."""
    try:
        body = await request.json()
    except Exception:
        return False
    if not isinstance(body, dict) or "force" not in body:
        return False
    force = body["force"]
    return force if isinstance(force, bool) else None


def _route_name(request) -> str:
    """``POST /api/sessions/{label}/bringback``: the route as the logs name
    it, from the matched resource (the label stays a placeholder)."""
    try:
        path = request.match_info.route.resource.canonical
    except Exception:
        path = request.path
    return f"{request.method} {path}"


def _bad_force():
    from aiohttp import web
    return web.json_response({"error": "bad_request"}, status=400)


def _model_refusals() -> dict:
    """A model switch's refusal code -> its sentence (sessions.py's)."""
    from aipager.miniapp import sessions
    return {
        "not_live": sessions.MODEL_SWITCH_NOT_LIVE_REASON,
        "busy": sessions.MODEL_SWITCH_BUSY_REASON,
        "prompt_open": sessions.MODEL_SWITCH_PROMPT_OPEN_REASON,
        "unknown": sessions.MODEL_SWITCH_UNKNOWN_REASON,
        "switch_pending": sessions.MODEL_SWITCH_PENDING_REASON,
    }


# The sentences the write routes answer with, in the viewer's language.
# Their ``error`` codes are ids and never change.
_FULL_NEEDS_ADMIN = Msg("app.err.full_needs_admin", "Full access mode requires admin.",
                        note="Full access is the permission mode (as in /mode)")
_MODE_SEND_FAILED = Msg("app.err.mode_send_failed",
                        "Couldn't reach the session's terminal - mode not changed.",
                        note="The key presses for an Ask/Auto mode switch could not be sent")
_BAD_MODE = Msg("app.err.bad_mode", "Pick Ask, Auto or Full access mode.",
                note="The permission mode sent was not one of the three (as in /mode)")
_NAME_TAKEN = Msg("app.err.name_taken", "A session named {session} already exists in this chat.",
                  eg={"session": "x1"})
_NOT_RESENDABLE = Msg("app.err.not_resendable",
                      "This prompt can't be re-sent. Answer it in the terminal.",
                      note="Answer in chat: this prompt can only be answered where it runs")
_KILL_STILL_RUNNING = Msg("app.err.kill_still_running",
                          "Could not kill - the process is still running. Try again.",
                          note="Kill (end a session's process) did not take")
_RESUMING = Msg("app.err.resuming",
                "This session is being resumed right now. Try again in a moment.")
_ALREADY_RUNNING = Msg("app.err.already_running", "This session is already running.",
                       note="Resume: the session is not finished")
_DELETE_RUNNING = Msg("app.err.delete_running",
                      "Session is still running. Use Kill to stop it first.",
                      note="Delete needs a finished session; Kill is the menu item")
_NOT_RUNNING = Msg("app.err.not_running", "Session isn't running.")
_ALREADY_RESTARTING = Msg("app.err.already_restarting",
                          "This session is already restarting - wait a moment.")
_PERMS_STILL_STOPPING = Msg("app.err.perms_still_stopping",
                            "{session} is still stopping - mode not changed. "
                            "Try again in a moment.", eg={"session": "x1"},
                            note="Switching the permission mode restarts the session; "
                                 "the old one has not stopped yet")
_RESTART_STILL_STOPPING = Msg("app.err.restart_still_stopping",
                              "{session} is still stopping. Try again in a moment.",
                              eg={"session": "x1"})
_SEND_FAILED = Msg("app.err.send_failed", "Couldn't send {command}.",
                   eg={"command": "/compact"},
                   note="Typing a command into the session failed")
_PICK_MODEL = Msg("app.err.pick_model", "Pick a model.")
_RESUMED_IN_AUTO = Msg("app.err.resumed_in_auto", "Resumed {session} in Auto mode: {reason}",
                       eg={"session": "x1", "reason": "Full access mode needs an admin."},
                       note="Resumed, but in Auto (the permission mode, as in /mode), not Full "
                            "access; the reason is a whole sentence of its own")
_CHAT_DM = Msg("app.chat.dm", "DM", note="Mini App chat switcher: a private chat with no "
                                          "name (short)")
_CHAT_GROUP = Msg("app.chat.group", "Group",
                  note="Mini App chat switcher: a group with no name (short)")

# A session whose conversation moved into a Claude Code background job
# (``bringback``, and ``restart``/``resume`` when a job holds the
# conversation). Plain text: the page shows ``detail`` as it is.
_BG_BUSY = Msg("app.err.bg_busy",
               "{session} is still working in Claude Code's background: stop that work and "
               "bring the conversation back here?", eg={"session": "x1"},
               note="Mini App: asked before stopping a busy Claude Code background job that "
                    "holds the session's conversation; the page's two buttons follow "
                    "(Stop and bring back, Leave it)")
_BG_STOP_FAILED = Msg("app.err.bg_stop_failed",
                      "Could not bring {session} back from Claude Code's background: {error}",
                      eg={"session": "x1", "error": "claude stop did not answer in time"},
                      note="Mini App: bringing the session back failed; {error} is one of "
                           "bg.err.*")
_BG_NO_CONVERSATION = Msg("app.err.bg_no_conversation",
                          "Claude Code has no saved conversation to bring {session} back with.",
                          eg={"session": "x1"},
                          note="Mini App: nothing to resume when bringing the session back "
                               "from Claude Code's background")
_BG_NOT_PARKED = Msg("app.err.not_parked", "{session} is not in Claude Code's background.",
                     eg={"session": "x1"},
                     note="Mini App: Bring it back asked for a session that is not in a "
                          "Claude Code background job")


# The header the page names the chosen chat in, on every API call (roadmap
# 8.73, D-A). One channel only, so no route can read the chat from
# somewhere else. Absent or empty: the default chat (_default_chat).
SCOPE_HEADER = "X-Aipager-Scope"

# A Telegram chat id as the page sends it: an optional minus and up to 19
# digits, no leading zero, nothing else (no spaces, no "+", no exponent).
_CHAT_ID_RE = re.compile(r"-?[1-9][0-9]{0,18}")


# A catalog named by its current version never changes: kept a year.
_CACHE_IMMUTABLE = "private, max-age=31536000, immutable"

# The catalog route's one path segment: a language code and ".json".
_CATALOG_NAME_RE = re.compile(r"([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2})\.json")


def _parse_chat_id(raw: str) -> int | None:
    """*raw* as a chat id, or ``None`` when it is not exactly one."""
    if not isinstance(raw, str) or _CHAT_ID_RE.fullmatch(raw) is None:
        return None
    return int(raw)



@functools.cache
def _close_card_key():
    """The request key a session action sets, so the close runs only after
    it succeeded (see `_build_app`'s middleware). A typed `RequestKey`
    where aiohttp has one (3.10+; a plain str key warns there)."""
    from aiohttp import web
    make = getattr(web, "RequestKey", None)
    return make("aipager_close_card", tuple) if make else "aipager_close_card"


@functools.cache
def _auth_user_key():
    """The request key :meth:`MiniAppServer._authenticate_user` sets to the
    caller's user id once they are authenticated (the middleware's close
    of the problem report note capture keys on it)."""
    from aiohttp import web
    make = getattr(web, "RequestKey", None)
    return make("aipager_auth_user", int) if make else "aipager_auth_user"


@functools.cache
def _telegram_user_key():
    """The request key holding the verified initData ``user`` dict (its
    ``language_code`` picks the viewer's Mini App language). Cached: a
    ``RequestKey`` matches only itself."""
    from aiohttp import web
    make = getattr(web, "RequestKey", None)
    return make("aipager_user", dict) if make else "aipager_user"


#: The Mini App's App language group (the multilingual design, 7.0/7.2).
_APP_LANGUAGE_TITLE = Msg("app.language.title", "App language",
                          note="Mini App Settings: the viewer's own language for aipager")
_APP_LANGUAGE_HINT = Msg("app.language.hint",
                         "Only aipager's own text. Claude's answers don't change.",
                         note="Mini App: the line under App language (what it changes)")

#: Methods that only read: everything else the Mini App sends is an action.
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def accepts_gzip(accept_encoding: str) -> bool:
    """Whether an ``Accept-Encoding`` header value takes gzip: named with
    a quality above 0, or, when gzip is not named, ``*`` above 0. A
    quality that is not a number counts as 0."""
    star = False
    for part in accept_encoding.split(","):
        name, _, params = part.partition(";")
        name = name.strip().lower()
        quality = 1.0
        for param in params.split(";"):
            key, _, value = param.partition("=")
            if key.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        if name in ("gzip", "x-gzip"):
            return quality > 0
        if name == "*":
            star = quality > 0
    return star


class MiniAppServer(ArtifactRoutesMixin):
    """``GET /`` (static shell) + read-only authenticated JSON routes.

    Stage 1 shipped ``/api/status``; stage 2 adds ``/api/sessions``,
    ``/api/sessions/{label}`` and ``/api/sessions/{label}/diff``. Every
    route stays strictly GET-only — none of them accept anything else.
    """

    def __init__(self, bot: "TelegramBot", registry: "SessionRegistry", port: int):
        self.bot = bot
        self.registry = registry
        self.port = port
        self._runner = None  # aiohttp.web.AppRunner | None, set in start()
        # monotonic — only used to compute an uptime delta, never
        # persisted or compared across process restarts.
        self._started_at = time.monotonic()
        # user_id -> recent write timestamps, for _allow_write.
        self._write_hits: dict = {}
        # Auth-failure log budget (see _log_auth_failure). Global, not
        # per-caller: an unauthenticated request has no identity to key on.
        self._auth_log_hits: list = []
        self._auth_log_suppressed = 0
        # How long POST /api/sessions/{label}/model waits for the
        # statusline to report the new model before answering
        # "unconfirmed". An attribute so tests can shorten it.
        from aipager.bot.session_ops import MODEL_SWITCH_CONFIRM_SECONDS
        self.model_confirm_seconds = MODEL_SWITCH_CONFIRM_SECONDS
        # The same for POST /api/sessions/{label}/effort (None: the core's).
        self.effort_confirm_seconds = None
        # Lazily created so constructing the server needs no running loop
        # (tests build it outside asyncio).
        self._diff_sem = None
        # Telegram's Mini App SDK, served from this origin when we have
        # a copy — see miniapp/webapp_sdk.py for the fetch/cache chain
        # and _handle_index for what the page does when we do not.
        self._sdk = WebAppSdk()
        # The page's bytes, as is and gzipped, per variant (roadmap
        # 8.117): built once, the first time each variant is asked for.
        self._page_cache: dict[tuple[bool, str], tuple[bytes, bytes]] = {}
        # A viewer's chat refresh after they changed App language here,
        # held so a running one is never garbage-collected.
        self._language_tasks: set = set()

    def _build_app(self) -> "web.Application":
        """Construct the aiohttp Application. Split out from start() so
        tests can exercise routes via aiohttp's test client without a
        real TCP bind."""
        from aiohttp import web

        @web.middleware
        async def _close_card_after_action(request, handler):
            # A session action (or create) that went through closes the
            # caller's open /new Name card and rename question in chat: a refused one (403,
            # 429, a bad body) changes nothing.
            resp = await handler(request)
            target = request.get(_close_card_key())
            if target is not None and getattr(resp, "status", 500) < 400:
                from aipager.bot import new_flow, session_parity
                new_flow.close_open_card(self.bot, *target)
                # Their rename question in chat too (the same rule).
                session_parity.close_rename(self.bot, *target)
            # The problem report note capture (8.112) closes on ANY other
            # action: every successful authenticated write, whatever the
            # route (a preference, an update, a folder), not only the
            # session actions above.
            user_id = request.get(_auth_user_key())
            if (user_id is not None and request.method not in _READ_METHODS
                    and getattr(resp, "status", 500) < 400):
                from aipager.bot import report_flow
                report_flow.close_note(self.bot, user_id)
            return resp

        app = web.Application(middlewares=[_close_card_after_action])
        app.router.add_get("/", self._handle_index)
        # The one asset the page loads besides itself. Unauthenticated by
        # necessity, like GET / — the page loads it BEFORE it has any
        # initData, because this script is what produces initData. Public
        # bytes, not a secret; same trust level as the page itself.
        app.router.add_get("/telegram-web-app.js", self._handle_webapp_sdk)
        # The bundled fonts (aipager/miniapp/fonts.py). Unauthenticated
        # like the two above: the stylesheet fetches them without
        # initData. Only a fixed list of names; the bytes are public.
        app.router.add_get("/fonts/{name}", self._handle_font)
        app.router.add_get("/api/status", self._handle_status)
        # The chats the caller may switch between (roadmap 8.73, D-A).
        app.router.add_get("/api/chats", self._handle_chats)
        # The page's own text in the viewer's language (multilingual
        # phase 4). Under /api/ and behind the same gate as every route:
        # the page only ever talks to its own API.
        app.router.add_get("/api/i18n/{name}", self._handle_i18n)
        app.router.add_get("/api/sessions", self._handle_sessions)
        # The only route in aipager that can spawn a process. Gated
        # like chat's /new: can_prompt to create at all, plus admin
        # for Auto mode, and the working directory is checked against
        # an allow-list server-side (miniapp/launch.py).
        app.router.add_post("/api/sessions", self._handle_session_create)
        app.router.add_get("/api/session-options", self._handle_session_options)
        # Creating a folder is its own route rather than a field on the
        # create request: a launch that fails after the mkdir would leave
        # a stray directory behind, and the picker needs the new path
        # back so it can offer it *selected* before the operator commits.
        app.router.add_post("/api/directories", self._handle_directory_create)
        app.router.add_get("/api/sessions/{label}", self._handle_session_detail)
        app.router.add_get("/api/sessions/{label}/diff", self._handle_session_diff)
        # Session detail-page write actions (Stop/Kill/Resume/Delete) — all
        # four share their real implementation with chat's own /stop, /kill
        # and /resume via aipager.bot.session_ops's *_core methods, and are
        # gated by _can_prompt_user (not _is_admin_user), the same bar chat
        # itself applies for the identical capability (design.md
        # Authorization).
        app.router.add_post("/api/sessions/{label}/stop", self._handle_session_stop)
        app.router.add_post("/api/sessions/{label}/kill", self._handle_session_kill)
        app.router.add_post("/api/sessions/{label}/bringback",
                            self._handle_session_bringback)
        app.router.add_post(
            "/api/sessions/{label}/resume", self._handle_session_resume,
        )
        app.router.add_delete("/api/sessions/{label}", self._handle_session_delete)
        # Six more session-menu actions (design.md: perms switch, clear
        # queue, compact, clear conversation, restart, rename). Same
        # five-step shape as the four routes above; perms additionally
        # requires _may_use_full_access when the switch targets Full access.
        app.router.add_post("/api/sessions/{label}/perms", self._handle_session_perms)
        app.router.add_post(
            "/api/sessions/{label}/clearqueue", self._handle_session_clearqueue,
        )
        app.router.add_post(
            "/api/sessions/{label}/compact", self._handle_session_compact,
        )
        # Clear conversation: types Claude Code's /clear (in-app confirm
        # first), through the same core as the chat's Commands -> Clear.
        app.router.add_post(
            "/api/sessions/{label}/clear", self._handle_session_clear,
        )
        app.router.add_post(
            "/api/sessions/{label}/restart", self._handle_session_restart,
        )
        app.router.add_post(
            "/api/sessions/{label}/rename", self._handle_session_rename,
        )
        # Switch a RUNNING session's model (roadmap 8.35). Same shape as
        # the actions above; types `/model <name>` through the same
        # injection helper the chat's Models keyboard uses.
        app.router.add_post(
            "/api/sessions/{label}/model", self._handle_session_model,
        )
        # The same for its effort level (`/effort <level>`).
        app.router.add_post(
            "/api/sessions/{label}/effort", self._handle_session_effort,
        )
        # The chat's model and effort for new sessions (/settings -> New
        # sessions), and the "also switch the running sessions" step.
        app.router.add_get("/api/new-session-defaults",
                           self._handle_new_session_defaults_get)
        app.router.add_post("/api/new-session-defaults/apply",
                            self._handle_new_session_defaults_apply)
        app.router.add_put("/api/new-session-defaults/{field}",
                           self._handle_new_session_defaults_put)
        # "Answer in chat" (roadmap 8.44, 8.31 parity): re-send the pending
        # prompt with its answer keyboard into the chat, exactly as the
        # pinned bar's Answer button does. Nothing is typed into the PTY;
        # the answer itself still goes through the chat's own buttons.
        app.router.add_post(
            "/api/sessions/{label}/answer", self._handle_session_answer,
        )
        app.router.add_get("/api/preferences", self._handle_preferences_get)
        # Self-update (roadmap 8.36): admin-only, and — in personal mode —
        # operator-only, via the same `_is_update_admin` rule `/update` uses.
        # Both drive the bot's one UpdateManager, so the chat and the app
        # always show the same job.
        # Plan limits and tokens (roadmap 8.131): owner and admins, the
        # same rule and the same rendered view as the chat's /usage.
        app.router.add_get("/api/usage", self._handle_usage)
        app.router.add_get("/api/update", self._handle_update_get)
        app.router.add_post("/api/update/{action}", self._handle_update_post)
        # Problem reports (roadmap 8.112): the Mini App's own report page.
        # Owner only, from their private chat. A draft is built and kept
        # here; a send sends that kept draft plus the note the page showed.
        app.router.add_post("/api/report/draft", self._handle_report_draft)
        app.router.add_post("/api/report/send", self._handle_report_send)
        # The Mini App's first mutating route. PUT (not POST) because
        # setting a field to a value is idempotent by construction — the
        # same request twice leaves the same state. The field lives in the
        # path so batch 4's per-session variant can slot in beside it as
        # /api/sessions/{label}/preferences/{field} without reshaping this.
        app.router.add_put("/api/preferences/{field}", self._handle_preferences_put)
        # Claude's artifacts (aipager.artifacts, miniapp/artifact_routes.py):
        # the list, opening one, the owner's share page, and the page
        # itself. That last one carries no initData (a frame cannot send
        # it): a one-use ticket from /api/artifacts/open is its gate, so it
        # is GET only, never HEAD (a prefetch would spend the ticket).
        app.router.add_get("/api/artifacts", self._handle_artifacts_get)
        app.router.add_post("/api/artifacts/open", self._handle_artifacts_open)
        app.router.add_get("/api/artifacts/shares", self._handle_artifact_shares_get)
        app.router.add_post("/api/artifacts/shares", self._handle_artifact_shares_post)
        app.router.add_post("/api/artifacts/delete", self._handle_artifact_delete)
        app.router.add_post("/api/artifacts/delete/answer",
                             self._handle_artifact_delete_answer)
        app.router.add_get("/artifact-view/{ticket}/{path:.+}", self._handle_artifact_site_file,
                           allow_head=False)
        app.router.add_get("/artifact-view/{ticket}", self._handle_artifact_view,
                           allow_head=False)
        # /settings → 🎨 Appearance (button colours), chat-wide: the same
        # gate, rate limit and chat mirror line as a chat preference.
        app.router.add_put("/api/appearance/{field}", self._handle_appearance_put)
        # The viewer's own App language (the multilingual design, 7.2):
        # personal, so any member may set it, never admin-gated, and it is
        # written to the viewer's own private-chat entry, never to the chat
        # being looked at, and never posted into a chat.
        app.router.add_put("/api/app-language", self._handle_app_language_put)
        # Per-session preference overrides (batch 4) — same shape as the
        # scope-wide route above, one path segment deeper. GET is any
        # scope member (matches _handle_session_detail); PUT/DELETE are
        # gated by _can_prompt_user, not _is_admin_user (design.md
        # Authorization).
        app.router.add_get(
            "/api/sessions/{label}/preferences", self._handle_session_preferences_get,
        )
        app.router.add_put(
            "/api/sessions/{label}/preferences/{field}",
            self._handle_session_preferences_put,
        )
        app.router.add_delete(
            "/api/sessions/{label}/preferences/{field}",
            self._handle_session_preferences_delete,
        )
        return app

    async def start(self) -> None:
        try:
            from aiohttp import web
        except ImportError as e:
            raise MiniAppUnavailable(
                "aiohttp is missing, so the Mini App server cannot start. "
                "It ships with aipager, so this means the install is "
                "incomplete. Repair it with:\n"
                f"    {reinstall_with_miniapp_hint()}"
            ) from e

        app = self._build_app()
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        # Host is hardcoded to loopback — see module docstring. Never
        # read from config, args, or env.
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        # Warm Telegram's SDK in the background so the first phone to
        # open the page already gets it from this origin. Returns
        # immediately and never raises — a failure just means the page
        # loads the script from telegram.org, as it always used to.
        self._sdk.prefetch()
        log.info("Mini App server listening on 127.0.0.1:%d", self.port)

    async def stop(self) -> None:
        self._sdk.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            log.info("Mini App server stopped")

    async def _handle_index(self, request):
        from aiohttp import web

        from aipager.miniapp.static import index_html, page_language

        # Which host the page loads Telegram's SDK from is decided here,
        # per request, by whether we actually have the script: from this
        # origin when we do (one reachable host for the whole page), from
        # telegram.org when we do not (exactly the pre-8.18 page). get()
        # never waits on a fetch, so this cannot slow a page load down.
        body = await self._sdk.get()
        sdk_from_self = body is not None
        # The link's language (``?lang=``, set by the bot from the chat's):
        # the first frame is already in it, so the page never flashes
        # English. Display only, and only a language a person may pick
        # (anything else is the English page): the viewer's language still
        # comes from initData and preferences once the page asks the API.
        # Normalised BEFORE it keys the cache, which therefore holds at
        # most one page per enabled language.
        lang = page_language(request.query.get("lang"))
        key = (sdk_from_self, lang)
        cached = self._page_cache.get(key)
        if cached is None:
            raw = index_html(sdk_from_self=sdk_from_self, lang=lang).encode("utf-8")
            cached = (raw, gzip.compress(raw, compresslevel=9, mtime=0))
            self._page_cache[key] = cached
        raw, packed = cached
        # Roadmap 8.117: about a quarter of the bytes for a client that
        # takes gzip (Telegram's in-app browsers all do); the exact same
        # page, uncompressed, for one that does not say so.
        headers = {"Vary": "Accept-Encoding"}
        if accepts_gzip(request.headers.get("Accept-Encoding", "")):
            headers["Content-Encoding"] = "gzip"
            return web.Response(body=packed, content_type="text/html",
                                charset="utf-8", headers=headers)
        return web.Response(body=raw, content_type="text/html",
                            charset="utf-8", headers=headers)

    async def _handle_webapp_sdk(self, request):
        """``GET /telegram-web-app.js`` — Telegram's SDK from our origin.

        No auth gate here, on purpose (see the route comment). A day of
        client caching matches the daemon's own refresh cadence; the 503
        is ``no-store`` so a phone never caches the failure.

        The 503 is close to unreachable in practice: a page rendered
        while the daemon had no copy points its ``<script>`` at
        telegram.org instead, so nothing asks us for a script we do not
        have. It stays as the honest answer for anything that asks
        anyway (a stale tab, a probe) — and a page that somehow got the
        empty answer fails exactly as it did before this feature existed:
        no ``window.Telegram``, so the app's own ``if (!initData)`` guard
        shows its message.
        """
        from aiohttp import web

        body = await self._sdk.get()
        if body is None:
            return web.Response(
                status=503, text="Telegram Mini App SDK unavailable",
                content_type="text/plain", headers={"Cache-Control": "no-store"},
            )
        return web.Response(
            body=body, content_type="application/javascript", charset="utf-8",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    async def _handle_font(self, request):
        """``GET /fonts/<name>`` - one of the bundled fonts, by a name on
        the fixed list only (``fonts.FONT_FILES``); 404 for anything else.
        No auth gate (see the route comment). A name carries its font's
        version, so the answer is cached for a year."""
        from aiohttp import web

        from aipager.miniapp import fonts

        body = fonts.font_bytes(request.match_info["name"])
        if body is None:
            return web.Response(status=404, headers={"Cache-Control": "no-store"})
        return web.Response(body=body, content_type=fonts.FONT_CONTENT_TYPE,
                            headers={"Cache-Control": fonts.FONT_CACHE_CONTROL,
                                     "X-Content-Type-Options": "nosniff"})

    async def _authenticate(self, request, route_name: str):
        """Shared auth gate for every JSON route: header read → initData
        verify → scope resolve. Returns the caller's ``scope_chat_id``
        (an ``int``) on success, or a ready-to-return ``web.Response``
        on failure — callers do ``result = await self._authenticate(...);
        if isinstance(result, web.Response): return result``.

        Not a new authorization system: calls ``verify_init_data`` and the
        membership check (``_may_open``, the chat chosen by the
        ``X-Aipager-Scope`` header or the default chat) from one place
        instead of once per handler (design.md Decision 5). Every
        rejection path returns the same fixed, generic body per error
        class so a prober can't distinguish "bad signature" from
        "unknown user" from the outside — the same rule stage 1 applied
        to ``/api/status`` alone, now shared by every route.
        """
        result = await self._authenticate_user(request, route_name)
        if isinstance(result, tuple):
            return result[0]
        return result

    async def _authenticate_user(self, request, route_name: str):
        """The single implementation of the gate. Returns
        ``(scope_chat_id, user_id)`` or a ready-to-return ``web.Response``.

        Write routes need the user id twice over: to apply the same admin
        rule chat applies (``AuthMixin._is_admin_user``) and to attribute
        the change in the chat mirror. :meth:`_authenticate` is the
        narrower read-route view onto this same function — deliberately a
        delegation rather than a second copy, because two hand-maintained
        copies of an auth gate drift, and every later batch copies
        whichever one it happens to read first.
        """
        from aiohttp import web

        from aipager.config import BOT_TOKEN
        from aipager.miniapp.auth import (
            InitDataMissingError,
            InitDataSignatureError,
            InitDataStaleError,
            verify_init_data,
        )

        # Check the header's presence and validity BEFORE touching the
        # registry (design.md's non-negotiable).
        init_data = request.headers.get("X-Telegram-Init-Data", "")
        try:
            user = verify_init_data(init_data, BOT_TOKEN)
        except InitDataMissingError:
            self._log_auth_failure(route_name, "missing/malformed initData")
            return web.json_response({"error": "unauthorized"}, status=401)
        except InitDataSignatureError:
            self._log_auth_failure(route_name, "bad signature")
            return web.json_response({"error": "unauthorized"}, status=401)
        except InitDataStaleError:
            self._log_auth_failure(route_name, "stale auth_date")
            return web.json_response({"error": "unauthorized"}, status=401)
        except Exception:
            # FAIL CLOSED on anything unforeseen. This is not theoretical:
            # hmac.compare_digest raises TypeError for a non-ASCII `hash`,
            # which an unauthenticated caller controls entirely —
            #   hash=%C3%A9  ->  TypeError: comparing strings with
            #                   non-ASCII characters is not supported
            # With only the three specific excepts above, that escaped to
            # aiohttp as a 500 plus a full traceback on every request,
            # from anyone who could reach the port. An auth gate must
            # never turn an unexpected error into anything but a refusal.
            self._log_auth_failure(route_name, "malformed initData (rejected)",
                                   exc_info=True)
            return web.json_response({"error": "unauthorized"}, status=401)

        user_id = user.get("id")
        chats = self._member_chats(user_id)
        if not chats:
            log.info("miniapp: %s rejected (403) — user not a scope member", route_name)
            return web.json_response({"error": "forbidden"}, status=403)

        # Which of the caller's chats this request is about (roadmap 8.73,
        # D-A). Named by the page in one header on every call; absent or
        # empty means the default chat. A value that names a chat is
        # checked for membership and never "corrected" to another chat: a
        # forged or stale chat is refused, so no request can act on (or
        # be judged by the role in) a chat the caller did not choose.
        raw = request.headers.get(SCOPE_HEADER, "")
        if raw:
            scope_chat_id = _parse_chat_id(raw)
            if scope_chat_id is None:
                log.info("miniapp: %s rejected (400) — malformed chat", route_name)
                return web.json_response({"error": "bad_request"}, status=400)
            if not self._may_open(user_id, scope_chat_id):
                log.info("miniapp: %s rejected (403) — not a member of the chosen chat",
                         route_name)
                return web.json_response({"error": "forbidden"}, status=403)
        else:
            scope_chat_id = self._default_chat(user_id, chats)

        log.debug("miniapp: %s authorized (scope_chat_id=%s)", route_name, scope_chat_id)
        try:
            request[_auth_user_key()] = user_id
            request[_telegram_user_key()] = user
        except TypeError:  # a bare stand-in request (tests): nothing to close
            pass
        return scope_chat_id, user_id

    async def _handle_status(self, request):
        from aiohttp import web

        result = await self._authenticate(request, "/api/status")
        if isinstance(result, web.Response):
            return result
        return web.json_response(self._build_status_payload(result))

    async def _handle_chats(self, request):
        """``GET /api/chats``: every chat the caller may open, in
        aipager.yaml order, with its name for the switcher and which one
        this request resolved to (the default when it named none). The
        page sends a chosen chat back as ``X-Aipager-Scope``."""
        from aiohttp import web

        result = await self._authenticate_user(request, "/api/chats")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        tr = self._viewer_tr(request, user_id)
        body = {
            "chats": [
                {"scope": str(chat_id), "label": self._chat_label(chat_id, tr)}
                for chat_id in self._member_chats(user_id)
            ],
            "current": str(scope_chat_id),
        }
        return web.json_response(self._with_ui(body, tr))

    async def _handle_i18n(self, request):
        """``GET /api/i18n/<code>.json``: the page's own strings in one
        language (only those it has; the page falls back to its English).
        Cached for a year when the URL names the current version
        (``?v=``, from the ``ui`` entry), never cached otherwise."""
        from aiohttp import web

        from aipager.miniapp import ui_text

        result = await self._authenticate_user(request, "/api/i18n")
        if isinstance(result, web.Response):
            return result
        m = _CATALOG_NAME_RE.fullmatch(request.match_info.get("name", ""))
        body = ui_text.catalog(m.group(1)) if m else None
        if body is None:
            return web.json_response({"error": "not_found"}, status=404)
        raw = ui_text.canonical(body)
        version = hashlib.sha256(raw).hexdigest()[:16]
        headers = {
            "Vary": "Accept-Encoding",
            "Cache-Control": (_CACHE_IMMUTABLE if request.query.get("v") == version
                              else "no-cache"),
        }
        if accepts_gzip(request.headers.get("Accept-Encoding", "")):
            headers["Content-Encoding"] = "gzip"
            raw = gzip.compress(raw, compresslevel=9, mtime=0)
        return web.Response(body=raw, content_type="application/json", charset="utf-8",
                            headers=headers)

    async def _handle_sessions(self, request):
        from aiohttp import web

        result = await self._authenticate_user(request, "/api/sessions")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        payload = self._build_sessions_payload(scope_chat_id)
        # Whether this caller may act (prompt) in this chat, so the grid's
        # "needs you" tray can grey out "Answer in chat" with a reason
        # instead of offering a tap that would only 403.
        payload["can_act"] = bool(self.bot._can_prompt_user(user_id, scope_chat_id))
        return web.json_response(payload)

    async def _handle_session_create(self, request):
        from aiohttp import web

        from aipager.config import MODEL_CHOICES
        from aipager.miniapp.launch import (
            allowed_roots,
            validate_cwd,
            validate_model,
            validate_session_name,
        )
        from aipager.state import Status

        result = await self._authenticate_user(request, "POST /api/sessions")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result

        # Creating a session is the same capability as driving one — the
        # same gate batch 4 established for session-scoped writes. A
        # READ_ONLY member cannot prompt, so must not be able to spawn.
        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info("miniapp: session create rejected (403) — caller cannot prompt")
            return web.json_response({"error": "forbidden"}, status=403)
        # Starting one from the app: once it succeeds, their open /new
        # Name card in chat must not take their next message as a name.
        request[_close_card_key()] = (scope_chat_id, user_id)
        if not self._allow_write(user_id):
            log.info("miniapp: session create rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)

        tr = self._viewer_tr(request, user_id)
        name, err = validate_session_name(body.get("name"))
        if err:
            return web.json_response({"error": "bad_request", "detail": say(tr, err)},
                                     status=400)

        # The mode: "ask", "auto" or "full". An older page sends
        # `skip_perms: true` for what was then bypass (Full access now);
        # neither means the chat's New sessions default for this viewer.
        may_full = bool(self.bot._may_use_full_access(user_id, scope_chat_id))
        if "mode" in body:
            mode = body.get("mode")
            if not perm_modes.is_mode(mode):
                return web.json_response({"error": "bad_request",
                                          "detail": tr.text(_BAD_MODE)}, status=400)
        elif body.get("skip_perms") is True:
            mode = perm_modes.FULL
        else:
            mode = self._default_new_mode(scope_chat_id, may_full)
        # Full access is gated in chat (`/new !name`: an admin, or the
        # member in their own DM, AuthMixin._may_use_full_access).
        # Without the same gate here, the Mini App would be a way to get
        # --dangerously-skip-permissions that chat deliberately denies.
        if mode == perm_modes.FULL and not may_full:
            return web.json_response(
                {"error": "forbidden", "detail": tr.text(_FULL_NEEDS_ADMIN)},
                status=403,
            )

        # Someone whose turns are confined to the session's folder may not
        # start in `/`, the home folder or a folder above it (roadmap 8.79).
        confined = bool(self.bot._is_confined_user(user_id, scope_chat_id))
        # A role without can_manage starts only inside its members' root
        # folder (no folder chosen: the root itself).
        from aipager import member_root
        root = member_root.restricted_root(self.bot, user_id, scope_chat_id)
        candidate = body.get("cwd")
        if root is not None:
            if not candidate and root != member_root.NOWHERE:
                candidate = root
            refusal = (member_root.launch_refusal(self.bot, user_id, scope_chat_id,
                                                  candidate)
                       if candidate is None or isinstance(candidate, str) else "")
            if refusal:
                return web.json_response(
                    {"error": "bad_request", "detail": say(tr, refusal)}, status=400)
        cwd, err = validate_cwd(
            candidate,
            allowed_roots(self.registry, scope_chat_id, confined=confined, root=root),
            confined=confined,
        )
        if err:
            return web.json_response({"error": "bad_request", "detail": say(tr, err)},
                                     status=400)

        # The model may be one of the chat keyboard's aliases or a full
        # name the CLI accepts ("claude-opus-5"), so it is pattern-checked
        # rather than enumerated. It is NOT queued as a `/model` prompt: a
        # queued prompt drains on the session's first IDLE, which is after
        # the operator's first real message has been answered, so it
        # produced a spurious second turn and a duplicate answer. It goes
        # to the launch as `--model`.
        chosen_model, err = validate_model(body.get("model"), MODEL_CHOICES)
        if err:
            return web.json_response({"error": "bad_request", "detail": say(tr, err)},
                                     status=400)
        # The effort: one of Claude Code's levels, "" for its own default;
        # absent, the chat's New sessions effort. Passed as `--effort`.
        from aipager.miniapp.launch import validate_effort
        if "effort" in body:
            chosen_effort, err = validate_effort(body.get("effort"))
            if err:
                return web.json_response({"error": "bad_request", "detail": say(tr, err)},
                                         status=400)
        else:
            from aipager import preferences
            chosen_effort = preferences.get_new_session_defaults(scope_chat_id or 0).effort

        # Answer a name collision before spawning anything. Chat offers
        # Resume/Replace/Cancel buttons here; the Mini App says so inline
        # so the operator renames instead of getting a failed POST.
        existing = self.registry.find_by_label(
            name, scope_chat_id=scope_chat_id, include_gone=True,
        )
        if existing is not None and (
            existing.status != Status.GONE or existing.claude_session_id
        ):
            return web.json_response({
                "error": "conflict",
                "detail": tr.text(_NAME_TAKEN, session=name),
            }, status=409)

        session_name, err = await self.bot.create_session(
            name, scope_chat_id=scope_chat_id, mode=mode,
            cwd=cwd or None, driver_user_id=user_id,
            model=chosen_model or None,
            **({"effort": chosen_effort} if chosen_effort else {}),
        )
        if not session_name:
            log.info("miniapp: session create failed — launch refused")
            # The launch's own words, as they come (English until their
            # owner renders them in a language).
            return web.json_response({"error": "launch_failed", "detail": say(tr, err)},
                                     status=400)

        await self._mirror_session_created(scope_chat_id, name, mode, cwd)
        return web.json_response({"label": name, "session_name": session_name})

    @staticmethod
    def _default_new_mode(scope_chat_id, may_full: bool) -> str:
        """What a new session started by this viewer gets when they do not
        choose: the chat's New sessions mode (Auto unless it says
        otherwise), Auto in place of Full access for someone who may not
        use it (*may_full*: ``_may_use_full_access``;
        ``new_flow.resolve_new_session_settings``'s rule)."""
        from aipager import preferences
        stored = preferences.get_new_session_defaults(scope_chat_id or 0).mode
        return perm_modes.narrowest_allowed(stored, may_full)

    async def _mirror_session_created(self, scope_chat_id, label, mode, cwd) -> None:
        """Announce the new session in chat. Best-effort — the process is
        already running by now, so a failed notification must not turn a
        successful launch into an error the operator might retry. In the
        chat's language, as every line below."""
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.session_created(_chat_tr(scope_chat_id), label,
                                                mode, cwd),
            )
        except Exception:
            log.debug("miniapp: session-created mirror failed", exc_info=True)

    async def _handle_directory_create(self, request):
        """Create one folder inside a directory this scope already works in.

        The only route in aipager that writes to the filesystem outside
        its own config. It is contained the same way the create route is:
        the parent goes through the unchanged `validate_cwd`, the leaf is
        a single validated path segment, and the result is re-resolved
        after the mkdir before it is handed back.
        """
        from aiohttp import web

        from aipager.miniapp.launch import (
            allowed_roots,
            create_directory,
            remember_created,
        )

        result = await self._authenticate_user(request, "POST /api/directories")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result

        # Same gate as creating a session: a READ_ONLY member cannot
        # prompt, so must not be able to write to the operator's disk.
        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info("miniapp: directory create rejected (403) — caller cannot prompt")
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: directory create rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)

        # Any folder this chat works in may be the parent, the home folder
        # included; a confined caller's new folder must still be a project
        # folder, and is remembered so they can start in it (roadmap 8.79).
        # A role without can_manage creates folders only inside its
        # members' root folder.
        from aipager import member_root
        root = member_root.restricted_root(self.bot, user_id, scope_chat_id)
        parent = body.get("parent")
        if root is not None:
            if not parent and root != member_root.NOWHERE:
                parent = root
            refusal = member_root.folder_refusal(root, parent)
            if refusal:
                return web.json_response({
                    "error": "bad_request",
                    "detail": say(self._viewer_tr(request, user_id), refusal),
                }, status=400)
        path, existed, err = create_directory(
            parent, body.get("name"),
            allowed_roots(self.registry, scope_chat_id, root=root),
            confined=bool(self.bot._is_confined_user(user_id, scope_chat_id)),
        )
        if err:
            return web.json_response({
                "error": "bad_request", "detail": say(self._viewer_tr(request, user_id), err),
            }, status=400)
        if not existed:
            remember_created(scope_chat_id, path)

        log.info("miniapp: directory ready (existed=%s)", existed)
        if not existed:
            await self._mirror_directory_created(scope_chat_id, path)
        return web.json_response({"path": path, "existed": existed})

    async def _mirror_directory_created(self, scope_chat_id, path) -> None:
        """Tell the chat a folder appeared on the operator's machine.

        Every other Mini App write mirrors, and this one writes to disk
        from a phone — the chat is the only channel the operator actually
        reads. Only a genuinely new folder is announced: reporting the
        reuse of an existing one would be noise for a no-op.
        """
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.folder_created(_chat_tr(scope_chat_id), path),
            )
        except Exception:
            log.debug("miniapp: directory-created mirror failed", exc_info=True)

    async def _handle_session_options(self, request):
        """Directory choices + the scope's defaults, for the create form.

        The picker is seeded server-side from directories this scope has
        actually used: the client never proposes a path the server has not
        already sanctioned, and the same list is what `validate_cwd`
        checks against.
        """
        from aiohttp import web

        from aipager import preferences
        from aipager.bot.settings_menu import settings_schema
        from aipager.miniapp.launch import allowed_roots
        from aipager.preferences import get_preferences

        result = await self._authenticate_user(request, "/api/session-options")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result

        prefs = get_preferences(scope_chat_id)
        from aipager.config import MODEL_CHOICES, model_hint

        # A role without can_manage: its members' root folder (created
        # now) and the folders inside it, the root being the default.
        from aipager import member_root
        root = member_root.restricted_root(self.bot, user_id, scope_chat_id)
        roots = allowed_roots(self.registry, scope_chat_id, root=root)
        # Which entry is the one a session lands in when nobody picks. The
        # client tags it `default` instead of offering a second "Default"
        # choice beside it — since _PROJECT_DIR became a root, the two were
        # the same directory listed twice. Reported only when it is really
        # in the list: `allowed_roots` drops it for `/` or a missing path,
        # and a tag pointing at nothing would be worse than no tag.
        from aipager.dtach import inject
        try:
            project_dir = os.path.realpath(inject._PROJECT_DIR or "")
        except OSError:
            project_dir = ""
        default_directory = project_dir if project_dir in roots else ""
        if root is not None:
            default_directory = roots[0] if roots else ""
        may_full = bool(self.bot._may_use_full_access(user_id, scope_chat_id))

        return web.json_response({
            "directories": roots,
            "default_directory": default_directory,
            # One source of truth for model names — the same list the chat
            # keyboard offers, so the two surfaces cannot drift.
            #
            # An alias means "the latest of that family" (`claude --help`:
            # "Provide an alias for the latest model ... or a model's full
            # name"), so no version is baked in here — a hardcoded "Opus 5"
            # would be wrong the day the next one ships. The running
            # session reports its actual version via the statusline, and
            # that is what the grid and session page display.
            "models": [
                {"label": label, "hint": model_hint(label)}
                for label, _send in MODEL_CHOICES
            ],
            "schema": settings_schema(tr=self._viewer_tr(request, user_id)),
            "scope_defaults": {
                "layout": prefs.layout,
                "simple_formatting": prefs.simple_formatting,
                "answer_length": prefs.answer_length,
                "language_level": prefs.language_level,
                "diff_preview": prefs.diff_preview,
                "card_age_decay": prefs.card_age_decay,
            },
            "can_create": bool(self.bot._can_prompt_user(user_id, scope_chat_id)),
            # Ask and Auto are everyone's; Full access is for admins and
            # the member in their own DM (_may_use_full_access). The form
            # starts on what /new would give this viewer.
            "can_use_full": may_full,
            "default_mode": self._default_new_mode(scope_chat_id, may_full),
            # Claude Code's effort levels, and the chat's default ("" =
            # Claude Code's own) the form starts on.
            "efforts": list(preferences.NEW_SESSION_EFFORTS),
            "default_effort": preferences.get_new_session_defaults(scope_chat_id or 0).effort,
        })

    async def _handle_preferences_get(self, request):
        from aiohttp import web

        from aipager.bot import report_flow
        from aipager.bot.settings_menu import settings_schema
        from aipager.preferences import get_preferences

        result = await self._authenticate_user(request, "/api/preferences")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result

        prefs = get_preferences(scope_chat_id)
        return web.json_response(self._with_ui({
            # Schema and values travel together so the client never keeps
            # its own copy of the option list — one source of truth, shared
            # with the /settings inline keyboard. In the viewer's language.
            "schema": settings_schema(tr=self._viewer_tr(request, user_id)),
            "values": {
                "layout": prefs.layout,
                "simple_formatting": prefs.simple_formatting,
                "answer_length": prefs.answer_length,
                "language_level": prefs.language_level,
                "diff_preview": prefs.diff_preview,
                "card_age_decay": prefs.card_age_decay,
            },
            # Lets the UI disable controls it knows will be refused rather
            # than offering a button that always 403s. The server still
            # enforces it — this is a hint, not the gate.
            "can_edit": bool(self.bot._may_change_chat_settings(user_id, scope_chat_id)),
            # Whether to show the Updates block. A hint only: /api/update
            # enforces the same rule itself.
            "can_update": bool(self.bot._is_update_admin(user_id, scope_chat_id)),
            # Whether to show "Report a problem" (8.112): the owner, in a
            # private chat. A hint only: /api/report/draft and
            # /api/report/send check it themselves.
            "can_report": bool(isinstance(scope_chat_id, int) and scope_chat_id > 0
                               and report_flow.is_owner(self.bot, user_id)),
            # The viewer's own App language: personal, never admin-gated.
            "app_language": self._app_language_payload(request, user_id),
            # Button colours (/settings → 🎨 Appearance): chat-wide, the
            # same edit rule as the preferences above.
            "appearance": self._appearance_payload(request, user_id, scope_chat_id),
        }, self._viewer_tr(request, user_id)))

    @staticmethod
    def _viewer_language_code(request):
        try:
            user = request.get(_telegram_user_key())
        except (AttributeError, TypeError):
            user = None
        code = user.get("language_code") if isinstance(user, dict) else None
        return code if isinstance(code, str) else None

    def _viewer_tr(self, request, user_id=None):
        """The viewer's language (their private chat's choice, else
        English while detection is off): what the Mini App shows them,
        whichever chat they are looking at. Never the language of a line
        posted into a chat (that is the chat's, ``i18n.for_chat``)."""
        from aipager import i18n
        if user_id is None:
            try:
                user_id = request.get(_auth_user_key())
            except (AttributeError, TypeError):
                user_id = None
        return i18n.for_viewer(user_id, self._viewer_language_code(request))

    @staticmethod
    def _with_ui(body: dict, tr) -> dict:
        """*body* plus ``ui`` (the code, its direction and the catalog
        version) when *tr* is not English; an English body is unchanged."""
        from aipager.miniapp import ui_text
        ui = ui_text.ui_payload(tr)
        if ui is not None:
            body["ui"] = ui
        return body

    def _app_language_payload(self, request, user_id) -> dict:
        """The App language group: its title and the 7.0 hint in the
        viewer's language, the stored choice (``auto`` when none), the
        language in force, and the choices in their own names."""
        from aipager import i18n
        from aipager.bot import language_menu
        from aipager.i18n.locales import enabled_codes
        language_code = self._viewer_language_code(request)
        tr = i18n.for_viewer(user_id, language_code)
        options = [{"value": language_menu.AUTO_TOKEN, "label": tr.text(language_menu.AUTO)}]
        options += [{"value": c, "label": language_menu.endonym(c)} for c in enabled_codes()]
        return {
            "title": tr.text(_APP_LANGUAGE_TITLE),
            "hint": tr.text(_APP_LANGUAGE_HINT),
            "value": language_menu.current_choice(
                user_id if isinstance(user_id, int) and not isinstance(user_id, bool) else None,
                private=True, telegram_code=language_code),
            "effective": tr.code,
            "options": options,
        }

    async def _handle_app_language_put(self, request):
        """``PUT /api/app-language`` ``{"value": "auto" | <code>}``: the
        viewer's own language for aipager's text (their DM's entry). Any
        member, rate limited; 400 for anything but Automatic or a language
        a person may pick."""
        from aiohttp import web

        from aipager import i18n
        from aipager.bot import language_menu
        from aipager.i18n.locales import is_selectable
        from aipager.preferences import UI_LANGUAGE_AUTO, set_ui_language

        result = await self._authenticate_user(request, "/api/app-language")
        if isinstance(result, web.Response):
            return result
        _scope_chat_id, user_id = result
        if not self._allow_write(user_id):
            log.info("miniapp: app language write rejected (429) - rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        value = body.get("value") if isinstance(body, dict) else None
        if value == language_menu.AUTO_TOKEN:
            code = UI_LANGUAGE_AUTO
        elif isinstance(value, str) and is_selectable(value):
            code = value
        else:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            return web.json_response({"error": "bad_request"}, status=400)
        before = i18n.for_chat(user_id).code
        try:
            set_ui_language(user_id, code)
        except ValueError:
            return web.json_response({"error": "bad_request"}, status=400)
        if i18n.for_chat(user_id).code != before:
            self._refresh_private_chat(user_id)
        tr = i18n.for_viewer(user_id, self._viewer_language_code(request))
        return web.json_response(self._with_ui({
            "value": value,
            "effective": tr.code,
            "confirmation": tr.text(language_menu.CHANGED,
                                    language=language_menu.endonym(tr.code)),
        }, tr))

    def _refresh_private_chat(self, user_id: int) -> None:
        """The viewer's private chat after their language changed here, the
        same refresh /language does (its `/` menu and its Mini App menu
        button, whose link carries the language), through the bot's
        limiter-bound path. Nothing is posted into the chat (no keyboard
        message: the change was made in the app). In the background, so
        the answer never waits on Telegram; never raises."""
        import asyncio

        changed = getattr(self.bot, "_on_language_changed", None)
        if changed is None:
            return
        try:
            task = asyncio.get_running_loop().create_task(changed(user_id, keyboard=False))
        except Exception:
            log.warning("miniapp: could not refresh the chat after a language change",
                        exc_info=True)
            return
        self._language_tasks.add(task)
        task.add_done_callback(self._language_tasks.discard)

    # ---- problem reports ---------------------------------------------------

    async def _report_gate(self, request, route_name: str):
        """The report routes' one gate: ``(scope_chat_id, user_id)`` for the
        owner in a private chat within the write budget, else the refusal.
        Order: 401, 403 (not a member), 409 no owner, 403 not the owner,
        403 not a private chat, 429."""
        from aiohttp import web

        from aipager.bot import report_flow

        result = await self._authenticate_user(request, route_name)
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if report_flow.resolve_owner(self.bot) is None:
            log.info("miniapp: %s refused (409) - no single owner chat", route_name)
            return web.json_response({"error": "no_owner"}, status=409)
        if not report_flow.is_owner(self.bot, user_id):
            log.info("miniapp: %s refused (403) - not the owner", route_name)
            return web.json_response({"error": "forbidden"}, status=403)
        # The same rule as `can_report`: reports go from the private chat.
        if not (type(scope_chat_id) is int and scope_chat_id > 0):
            log.info("miniapp: %s refused (403) - not a private chat", route_name)
            return web.json_response({"error": "private_only"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: %s refused (429) - rate limited", route_name)
            return web.json_response({"error": "too_many_requests"}, status=429)
        # Opening or sending a report is another action: the caller's open
        # Name card, rename question and note capture close (the middleware,
        # only when this request succeeds).
        request[_close_card_key()] = (scope_chat_id, user_id)
        return scope_chat_id, user_id

    async def _handle_report_draft(self, request):
        """Build a problem report for the owner and keep it as a draft."""
        from aiohttp import web

        from aipager.bot import report_drafts
        from aipager.report import schema as sc

        result = await self._report_gate(request, "report draft")
        if isinstance(result, web.Response):
            return result
        _scope_chat_id, user_id = result
        from aipager import i18n
        viewer = i18n.for_viewer(user_id, self._viewer_language_code(request))
        draft = await report_drafts.open_draft(self.bot, user_id)
        if draft is None:
            log.info("miniapp: report draft refused (503) - not built")
            return web.json_response({"error": "not_built"}, status=503)
        return web.json_response({
            "draft": draft.id,
            "report": draft.report,
            # The exact text sent with no note: the page shows it, and
            # renders the same text with the note added as the last key.
            "preview": draft.preview.decode("utf-8"),
            "areas": report_drafts.areas(draft.report, tr=viewer),
            "note_max": sc.NOTE_MAX,
            "expires_in": report_drafts.DRAFT_TTL,
        })

    async def _handle_report_send(self, request):
        """Send the owner's kept draft plus the note the page showed."""
        from aiohttp import web

        from aipager.bot import report_drafts

        result = await self._report_gate(request, "report send")
        if isinstance(result, web.Response):
            return result
        _scope_chat_id, user_id = result
        from aipager import i18n
        viewer = i18n.for_viewer(user_id, self._viewer_language_code(request))
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - any unreadable body is a bad request
            body = None
        # Only the draft id and the note are read: the server sends its
        # own kept draft, never a report from the page.
        draft_id = body.get("draft") if isinstance(body, dict) else None
        note = body.get("note", "") if isinstance(body, dict) else None
        if not (isinstance(draft_id, str) and 1 <= len(draft_id) <= 64
                and isinstance(note, str) and len(note) <= report_drafts.NOTE_INPUT_MAX):
            log.info("miniapp: report send refused (400) - bad request")
            return web.json_response({"error": "bad_request"}, status=400)
        draft = report_drafts.lookup(self.bot, user_id, draft_id)
        if draft is None:
            log.info("miniapp: report send refused (410) - draft gone")
            return web.json_response({"error": "draft_gone"}, status=410)
        if draft.state == "sending":
            log.info("miniapp: report send refused (409) - already sending")
            return web.json_response({"error": "sending"}, status=409)
        if draft.state == "done" or draft.report is None:
            outcome, reference = draft.result or (report_drafts.FAILED, None)
            reply = report_drafts.reply_for(outcome, reference, tr=viewer)
            return web.json_response({"outcome": reply.outcome, "reference": reply.reference,
                                      "line": reply.line, "retry": False, "repeat": True})
        status, expected, candidate = report_drafts.check_note(draft, note)
        if status == "changed":
            log.info("miniapp: report send refused (422) - note not normalized")
            return web.json_response({"error": "note_changed", "note": expected}, status=422)
        if candidate is None:
            log.info("miniapp: report send refused (422) - note refused")
            return web.json_response({"error": "note_refused"}, status=422)
        reply = await report_drafts.send_draft(self.bot, draft, candidate)
        # The line in the viewer's language, from the outcome's id.
        line = report_drafts.reply_for(reply.outcome, reply.reference, tr=viewer).line
        return web.json_response({"outcome": reply.outcome, "reference": reply.reference,
                                  "line": line, "retry": reply.retry, "repeat": False})

    # ---- usage (roadmap 8.131) ------------------------------------------

    def _usage_access(self, user_id, scope_chat_id):
        """The /usage access rule for the Mini App. The page is private to
        its viewer, so it never narrows to a group's view."""
        from aipager.bot import usage_cmd
        return usage_cmd.usage_access(self.bot, user_id, scope_chat_id, for_group=False)

    async def _handle_usage(self, request):
        """Plan limits and tokens, rendered in the viewer's language by
        the same view the chat's /usage uses. 403 for anyone but the
        owner and admins (personal mode: the operator). A 200 first asks
        Claude Code for fresh plan limits (``usage_refresh``; aiohttp
        serves other requests meanwhile, the page shows its loading
        state)."""
        from aiohttp import web

        from aipager import usage_refresh, usage_store
        from aipager.bot import usage_cmd

        result = await self._authenticate_user(request, "/api/usage")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        access = self._usage_access(user_id, scope_chat_id)
        if access is None:
            log.info("miniapp: usage rejected (403) - not an admin")
            return web.json_response({"error": "forbidden"}, status=403)
        check = await usage_refresh.refresh_for_view()
        usage_store.scan(self.bot.registry, force=True)
        now = time.time()
        tr = self._viewer_tr(request, user_id)
        body = usage_cmd.usage_view(usage_store.snapshot(access.scopes, now=now), access, tr,
                                    now, check=check)
        return web.json_response(self._with_ui(body, tr))

    # ---- self-update -----------------------------------------------------

    _UPDATE_CONTROLS = ("restart-now", "wait-more", "cancel")
    # The pre-8.43 per-product start routes: they start nothing any more.
    _UPDATE_RETIRED = ("claude", "aipager", "both")

    async def _handle_update_get(self, request):
        """The running job only, with no version lookup: the page asks
        POST /api/update/check for that (a tap on Check for updates, or
        the Settings tab opened)."""
        from aiohttp import web

        result = await self._authenticate_user(request, "/api/update")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if not self.bot._is_update_admin(user_id, scope_chat_id):
            log.info("miniapp: update status rejected (403) — not an admin")
            return web.json_response({"error": "forbidden"}, status=403)
        from aipager import config, self_update
        from aipager.miniapp.tunnel import get_managed_tunnel_url

        manager = self.bot.updates
        return web.json_response({
            "job": manager.snapshot(),
            # In-process, no lookup: the restart watch compares it with the
            # version the job installed to know the new daemon answered.
            "version": self_update.running_version(),
            # Set in the daemon an update restarted into (8.45).
            "restarted": manager.last_restart,
            # A managed quick tunnel gets a new hostname every run, so a
            # page open across the restart can never reach the new daemon:
            # unless the restart keeps the tunnel (MINIAPP_KEEP_TUNNEL), when
            # the page waits for the new daemon on the same address. If the
            # keep fails after all, the wait ends on "reopen the app in a
            # moment", still the right advice.
            "url_changes_on_restart": (not config.MINIAPP_PUBLIC_URL
                                       and bool(get_managed_tunnel_url())
                                       and not config.MINIAPP_KEEP_TUNNEL),
            # A newer aipager installed and waiting for a restart, or hooks
            # already running newer code (no lookup): the Restart now banner.
            "waiting": manager.waiting_info(),
        })

    async def _handle_update_post(self, request):
        from aiohttp import web

        from aipager.bot.update_flow import KINDS, check_payload

        result = await self._authenticate_user(request, "POST /api/update/{action}")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if not self.bot._is_update_admin(user_id, scope_chat_id):
            log.info("miniapp: update action rejected (403) — not an admin")
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: update action rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        action = request.match_info["action"]
        manager = self.bot.updates
        if action in self._UPDATE_RETIRED:
            log.info("miniapp: retired update route %s refused (410)", action)
            return web.json_response({"error": "menu_out_of_date"}, status=410)
        if action == "check":
            if manager.shutting_down:
                return web.json_response({"error": "shutting_down"}, status=503)
            if manager.busy:
                # As in chat: no lookup while an update runs or its
                # restart is pending.
                return web.json_response({"error": "update_in_progress"}, status=409)
            status = await manager.check()
            # A group scope: no install paths, as in the chat's /update.
            private = isinstance(scope_chat_id, int) and scope_chat_id > 0
            payload = dict(status)
            if not private:
                ap = dict(payload.get("aipager") or {})
                src = dict(ap.get("source") or {})
                src["describe"] = src.get("describe_short")
                src["detail"] = None
                ap["source"] = src
                payload["aipager"] = ap
            # `check` is what the page shows (the shared offer), in the
            # viewer's own language; the raw versions stay alongside it for
            # diagnostics.
            from aipager import i18n
            viewer = i18n.for_viewer(user_id, self._viewer_language_code(request))
            payload["check"] = check_payload(status, show_paths=private, tr=viewer)
            payload["job"] = manager.snapshot()
            return web.json_response(payload)
        if action == "restart":
            # Restart now: run the installed aipager (no body needed).
            res = await manager.start_restart(chat_id=scope_chat_id, user_id=user_id,
                                              origin="miniapp")
            if not res.ok:
                status = 503 if res.error == "shutting_down" else 409
                return web.json_response({"error": res.error}, status=status)
            return web.json_response({"job": res.job}, status=202)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if action in self._UPDATE_CONTROLS:
            job_id = body.get("job_id") if isinstance(body, dict) else None
            if not isinstance(job_id, int) or isinstance(job_id, bool):
                return web.json_response({"error": "bad_request"}, status=400)
            res = manager.control(action, job_id)
            if not res.ok:
                return web.json_response({"error": res.error}, status=409)
            return web.json_response({"job": res.job})
        if action != "start":
            return web.json_response({"error": "bad_request"}, status=400)
        kind = body.get("kind") if isinstance(body, dict) else None
        if not isinstance(kind, str) or kind not in KINDS:
            return web.json_response({"error": "bad_request"}, status=400)
        res = await manager.start_offer(kind, chat_id=scope_chat_id, user_id=user_id,
                                        origin="miniapp")
        if not res.ok:
            # 503: the daemon is stopping, try again once it is back; every
            # other refusal is a conflict with the current state (409).
            status = 503 if res.error == "shutting_down" else 409
            return web.json_response({"error": res.error}, status=status)
        return web.json_response({"job": res.job}, status=202)

    async def _handle_preferences_put(self, request):
        from aiohttp import web

        from aipager.preferences import get_preferences, set_preference

        result = await self._authenticate_user(request, "/api/preferences/{field}")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result

        # Authentication proves *a* scope member; changing a setting that
        # affects everyone in a group is admin-gated, exactly as the
        # `_:set:<section>:<value>` callback is in chat, and a person's own
        # private chat is theirs to change (the same rule as /settings there).
        if not self.bot._may_change_chat_settings(user_id, scope_chat_id):
            log.info("miniapp: preferences write rejected (403) - may not change this chat's settings")
            return web.json_response({"error": "forbidden"}, status=403)

        if not self._allow_write(user_id):
            log.info("miniapp: preferences write rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        field = request.match_info["field"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict) or "value" not in body:
            return web.json_response({"error": "bad_request"}, status=400)
        value = body["value"]

        # `field` is validated by set_preference below; an unknown one never
        # reaches the comparison, so a plain getattr is enough here.
        before = getattr(get_preferences(scope_chat_id), field, None)
        try:
            # set_preference is the allow-list: it validates field name and
            # value BEFORE touching cache or disk and raises ValueError
            # otherwise. Reusing it means the Mini App cannot accept a value
            # chat would reject.
            prefs = set_preference(scope_chat_id, field, value)
        except ValueError:
            log.info("miniapp: preferences write rejected (400) — invalid field/value")
            return web.json_response({"error": "bad_request"}, status=400)

        after = getattr(prefs, field)
        if after != before:
            # Mirror to chat so the chat log stays the single audit trail —
            # only on a real change, so re-tapping the active option does
            # not spam the scope.
            await self._mirror_preference_change(scope_chat_id, user_id, field, after)

        return web.json_response({
            "values": {
                "layout": prefs.layout,
                "simple_formatting": prefs.simple_formatting,
                "answer_length": prefs.answer_length,
                "language_level": prefs.language_level,
                "diff_preview": prefs.diff_preview,
                "card_age_decay": prefs.card_age_decay,
            },
            "changed": after != before,
        })

    def _appearance_payload(self, request, user_id, scope_chat_id) -> dict:
        from aipager.bot import appearance
        tr = self._viewer_tr(request, user_id)
        return {"schema": appearance.appearance_schema(tr=tr),
                "values": appearance.values(scope_chat_id)}

    async def _handle_appearance_put(self, request):
        """One appearance choice for the chat: the same gate, rate limit
        and chat mirror line as ``/api/preferences/{field}``."""
        from aiohttp import web

        from aipager import preferences
        from aipager.bot import appearance

        result = await self._authenticate_user(request, "/api/appearance/{field}")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if not self.bot._may_change_chat_settings(user_id, scope_chat_id):
            log.info("miniapp: appearance write rejected (403) - may not change this chat's settings")
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: appearance write rejected (429) - rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        field = request.match_info["field"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict) or "value" not in body:
            return web.json_response({"error": "bad_request"}, status=400)
        before = appearance.values(scope_chat_id).get(field)
        try:
            preferences.set_appearance(scope_chat_id, field, body["value"])
        except ValueError:
            log.info("miniapp: appearance write rejected (400) - invalid field/value")
            return web.json_response({"error": "bad_request"}, status=400)
        now = appearance.values(scope_chat_id)
        if now[field] != before:
            await self._mirror_preference_change(scope_chat_id, user_id, field, now[field])
        return web.json_response({"values": now, "changed": now[field] != before})

    def _log_auth_failure(self, route_name: str, reason: str,
                          *, exc_info: bool = False) -> None:
        """Log a rejection, but at most ``_AUTH_LOG_MAX_PER_WINDOW`` per
        window, reporting the suppressed count when the flood subsides.

        Rejections still happen at full speed — only the logging is
        budgeted. See the constant's comment for why this is global
        rather than per-IP.
        """
        now = time.monotonic()
        self._auth_log_hits = [
            t for t in self._auth_log_hits if now - t < _AUTH_LOG_WINDOW_SECONDS
        ]
        if len(self._auth_log_hits) >= _AUTH_LOG_MAX_PER_WINDOW:
            self._auth_log_suppressed += 1
            return
        self._auth_log_hits.append(now)
        if self._auth_log_suppressed:
            log.warning(
                "miniapp: %d further auth rejection(s) suppressed in the last %.0fs",
                self._auth_log_suppressed, _AUTH_LOG_WINDOW_SECONDS,
            )
            self._auth_log_suppressed = 0
        log.info("miniapp: %s rejected (401) — %s", route_name, reason,
                 exc_info=exc_info)

    def _allow_write(self, user_id) -> bool:
        """Crude per-user write budget. The page is reachable over a public
        tunnel, so an unbounded write route plus any future bug is a bad
        combination; a human tapping settings buttons never approaches this
        ceiling."""
        now = time.monotonic()
        hits = [t for t in self._write_hits.get(user_id, ()) if now - t < _WRITE_WINDOW_SECONDS]
        if len(hits) >= _WRITE_MAX_PER_WINDOW:
            self._write_hits[user_id] = hits
            return False
        hits.append(now)
        self._write_hits[user_id] = hits
        return True

    async def _mirror_preference_change(self, scope_chat_id, user_id, field, value) -> None:
        """Post a one-line note to the originating chat. Best-effort: a
        failed mirror must never fail the write that already happened."""
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.setting_changed(_chat_tr(scope_chat_id), field, value),
            )
        except Exception:
            log.debug("miniapp: preference mirror to chat failed", exc_info=True)

    # ---- per-session preference overrides (batch 4) ----------------------

    def _session_preferences_values(self, sess) -> dict:
        """The ``values`` block shared by GET/PUT/DELETE on a session's
        preferences — one entry per settable field, each carrying the four
        numbers the client needs and nothing it has to compute itself:

        - ``effective``: what this session will actually use right now —
          from :func:`resolve_preferences`, WITH the override applied.
        - ``scope_default``: the scope's own current value — from
          :func:`get_preferences`, WITHOUT any override. Deliberately a
          second, independent call rather than derived from ``effective``:
          design.md's mechanic requires the "default" tag to track the
          scope's value regardless of what this session chose, and the two
          numbers must never be allowed to contaminate each other.
        - ``override_value``: the raw stored override, or ``None`` when
          unset.
        - ``overridden``: whether an override is stored at all — independent
          of whether it happens to equal the scope default (mechanic case
          2: "explicitly set to the same value as the scope" still counts
          as overridden).

        The client then does zero resolution of its own: per option,
        ``selected = option.value == values[field].effective`` and
        ``default_tag = option.value == values[field].scope_default``.
        """
        from aipager.preferences import get_preferences, resolve_preferences
        from aipager.state import PREFERENCE_OVERRIDE_FIELDS

        overrides = sess.preference_overrides()
        effective = resolve_preferences(sess.scope_chat_id or 0, overrides)
        scope_default = get_preferences(sess.scope_chat_id or 0)
        return {
            field: {
                "effective": getattr(effective, field),
                "scope_default": getattr(scope_default, field),
                "override_value": overrides.get(field),
                "overridden": field in overrides,
            }
            for field in PREFERENCE_OVERRIDE_FIELDS
        }

    async def _resolve_own_scope_session(self, request, route_name: str):
        """Shared auth → label-resolution prelude for all three session-
        preference routes. Returns ``(sess, scope_chat_id, user_id)`` on
        success, or a ready-to-return ``web.Response``.

        Mirrors ``_handle_session_detail``'s pattern exactly:
        ``find_by_label(..., include_gone=True)`` scoped to the caller's
        own ``scope_chat_id`` so a foreign-scope label 404s byte-identically
        to one that doesn't exist anywhere — this stage adds no new way to
        probe for a session's existence across scopes. ``include_gone=True``
        because viewing (and, for a GONE-but-not-yet-evicted session,
        adjusting) its settings is as legitimate a read as the session
        detail page already treats it.
        """
        from aiohttp import web

        result = await self._authenticate_user(request, route_name)
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result

        label = request.match_info["label"]
        sess = self.registry.find_by_label(
            label, scope_chat_id=scope_chat_id, include_gone=True,
        )
        if sess is None:
            log.info("miniapp: %s rejected (404) — not found in scope", route_name)
            return web.json_response({"error": "not_found"}, status=404)

        if request.method != "GET" and "preferences" not in route_name:
            # Acting on a session from the app: once it succeeds, the
            # person's open /new Name card in chat must not take their
            # next message as a name (new_flow.close_if_moved_on is the
            # chat side of this).
            request[_close_card_key()] = (scope_chat_id, user_id)

        return sess, scope_chat_id, user_id

    async def _handle_session_preferences_get(self, request):
        from aiohttp import web

        from aipager.bot.settings_menu import settings_schema

        result = await self._resolve_own_scope_session(
            request, "/api/sessions/{label}/preferences",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        return web.json_response({
            "schema": settings_schema(tr=self._viewer_tr(request, user_id)),
            "values": self._session_preferences_values(sess),
            # can_edit here is _can_prompt_user, NOT _is_admin_user — see
            # design.md Authorization. A READ_ONLY member reads fine
            # (scope membership alone gates GET) but sees controls greyed
            # out, exactly as the scope-wide Settings tab does for a
            # non-admin.
            "can_edit": bool(self.bot._can_prompt_user(user_id, scope_chat_id)),
        })

    async def _handle_session_preferences_put(self, request):
        from aiohttp import web

        from aipager.preferences import is_valid_value
        from aipager.state import PREFERENCE_OVERRIDE_FIELDS

        result = await self._resolve_own_scope_session(
            request, "/api/sessions/{label}/preferences/{field}",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        # Session-scoped write: gated by _can_prompt_user, NOT
        # _is_admin_user. Anyone already authorized to drive this session
        # could achieve the same effect turn by turn; admin-gating a
        # durable version of that would be strictly more restrictive than
        # the capability this caller already holds (design.md
        # Authorization). READ_ONLY members fail this and get 403.
        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session preferences write rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)

        if not self._allow_write(user_id):
            log.info("miniapp: session preferences write rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        field = request.match_info["field"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict) or "value" not in body:
            return web.json_response({"error": "bad_request"}, status=400)
        value = body["value"]

        # Same allow-list a scope write validates through
        # (set_preference's is_valid_value) — the UI is not the gate, and
        # a session override can never accept a value chat's /settings
        # would reject.
        if field not in PREFERENCE_OVERRIDE_FIELDS or not is_valid_value(field, value):
            log.info("miniapp: session preferences write rejected (400) — invalid field/value")
            return web.json_response({"error": "bad_request"}, status=400)

        before = sess.preference_overrides().get(field)
        setattr(sess, PREFERENCE_OVERRIDE_FIELDS[field], value)
        self.registry.mark_dirty()

        # `None -> "short"` counts as changed even when "short" already
        # equals the scope default — an explicit choice was just recorded
        # (design.md mechanic case 2), so this compares the override
        # itself, never `effective`.
        changed = before != value
        if changed:
            await self._mirror_session_preference_change(
                scope_chat_id, sess.label, field, value, reset=False,
            )

        return web.json_response({
            "values": self._session_preferences_values(sess),
            "changed": changed,
        })

    async def _handle_session_preferences_delete(self, request):
        from aiohttp import web

        from aipager.preferences import get_preferences
        from aipager.state import PREFERENCE_OVERRIDE_FIELDS

        result = await self._resolve_own_scope_session(
            request, "/api/sessions/{label}/preferences/{field}",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session preferences delete rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)

        if not self._allow_write(user_id):
            log.info("miniapp: session preferences delete rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        field = request.match_info["field"]
        if field not in PREFERENCE_OVERRIDE_FIELDS:
            return web.json_response({"error": "bad_request"}, status=400)

        attr = PREFERENCE_OVERRIDE_FIELDS[field]
        # Idempotent: clearing an already-unset field is a no-op — no
        # write, no mirror, still 200 with changed: false.
        had_override = getattr(sess, attr) is not None
        if had_override:
            setattr(sess, attr, None)
            self.registry.mark_dirty()
            new_value = getattr(get_preferences(scope_chat_id or 0), field)
            await self._mirror_session_preference_change(
                scope_chat_id, sess.label, field, new_value, reset=True,
            )

        return web.json_response({
            "values": self._session_preferences_values(sess),
            "changed": had_override,
        })

    async def _mirror_session_preference_change(
        self, scope_chat_id, session_label: str, field: str, value, *, reset: bool,
    ) -> None:
        """Same purpose as :meth:`_mirror_preference_change`, extended to
        name the session — the chat log stays the audit trail for a
        per-session override too, even though `/settings` itself is not
        touched (design.md: "`/settings` in chat stays scope-level,
        unchanged"). Best-effort: a failed mirror must never fail a write
        that already happened.
        """
        try:
            text = chat_lines.session_setting_changed(
                _chat_tr(scope_chat_id), session_label, field, value, reset)
            await self.bot._app.bot.send_message(chat_id=scope_chat_id, text=text)
        except Exception:
            log.debug("miniapp: session preference mirror to chat failed", exc_info=True)

    async def _handle_session_detail(self, request):
        from aiohttp import web

        from aipager.miniapp.sessions import session_detail

        # include_gone=True: viewing a finished session's final
        # timeline/diff is a legitimate, safe read (design.md Decision
        # 5). Resolved only within the caller's own scope — a label
        # belonging to a different scope must 404 identically to one
        # that doesn't exist anywhere. _resolve_own_scope_session does
        # this identical lookup and returns the identical 404 body/log
        # line as the inline block this replaces.
        result = await self._resolve_own_scope_session(
            request, "/api/sessions/{label}",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        can_act = self.bot._can_prompt_user(user_id, scope_chat_id)
        # Only the mode switch's availability reads it (sessions.py): may
        # this viewer pick Full access here.
        may_full = self.bot._may_use_full_access(user_id, scope_chat_id)
        return web.json_response(
            session_detail(sess, time.monotonic(), can_act=can_act, is_admin=may_full,
                           tr=self._viewer_tr(request, user_id)),
        )

    async def _handle_session_diff(self, request):
        from aiohttp import web

        from aipager.miniapp.diff import collect_diff

        result = await self._authenticate(request, "/api/sessions/{label}/diff")
        if isinstance(result, web.Response):
            return result
        scope_chat_id = result

        label = request.match_info["label"]
        sess = self.registry.find_by_label(
            label, scope_chat_id=scope_chat_id, include_gone=True,
        )
        if sess is None:
            log.info("miniapp: /api/sessions/{label}/diff rejected (404) — not found in scope")
            return web.json_response({"error": "not_found"}, status=404)

        # sess.cwd is the ONLY source of the path handed to git — it is
        # stamped server-side from the SessionStart hook payload
        # (dtach/hook_receiver.py:269-271) and never comes from this
        # request. There is no code path from an HTTP parameter to a
        # `cwd` argument passed to git (design.md Decision 2).
        #
        # Serialised: this call shells out to up to 103 git subprocesses,
        # so concurrent callers would multiply that against the same event
        # loop that runs Telegram polling and the session monitor. Refuse
        # rather than queue — a queued request would still be holding a
        # connection when its diff is long stale.
        import asyncio
        if self._diff_sem is None:
            self._diff_sem = asyncio.Semaphore(_DIFF_MAX_CONCURRENCY)
        try:
            await asyncio.wait_for(self._diff_sem.acquire(),
                                   timeout=_DIFF_QUEUE_WAIT_SECONDS)
        except (asyncio.TimeoutError, TimeoutError):
            log.info("miniapp: /api/sessions/{label}/diff rejected (429) — "
                     "collector busy for %.0fs", _DIFF_QUEUE_WAIT_SECONDS)
            return web.json_response({"error": "too_many_requests"}, status=429)
        try:
            return web.json_response(await collect_diff(sess.cwd))
        finally:
            self._diff_sem.release()

    # ---- session detail-page write actions (Stop/Kill/Resume/Delete) -----
    #
    # Every one of the four follows the same five-step shape
    # _handle_session_preferences_put already uses:
    # _resolve_own_scope_session -> _can_prompt_user (403) ->
    # _allow_write (429) -> action-specific state guard (409/400) ->
    # the shared session_ops core, then mirror to chat on success only.

    async def _handle_session_stop(self, request):
        from aiohttp import web

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/stop",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session stop rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session stop rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        # In a group the busy card names who stopped it (roadmap 8.91c).
        outcome = await self.bot._stop_session_core(
            sess, by=self.bot._actor_label(user_id, scope_chat_id))
        if not outcome.ok:
            from aipager.miniapp.sessions import NOT_BUSY_REASON
            tr = self._viewer_tr(request, user_id)
            # A parked session's Stop is a forced bring-back: its failure
            # says why, never "nothing to stop".
            refused = _bg_refusal_response(tr, outcome, outcome.label)
            if refused is not None:
                return refused
            from aipager.bot import stop_text
            if getattr(outcome, "reason", "") in stop_text.STOP_REFUSALS:
                # A session whose turn has ended: a dialog of Claude's own
                # is open, or its agents could not be stopped (8.121 F5).
                return web.json_response({
                    "error": outcome.reason,
                    "detail": stop_text.refusal(tr, outcome, html=False),
                }, status=409)
            return web.json_response({
                "error": "not_busy", "detail": tr.text(NOT_BUSY_REASON),
            }, status=409)

        await self._mirror_session_stopped(
            scope_chat_id, outcome.label, outcome.dropped, outcome,
        )
        body = {
            "status": "stopped", "label": outcome.label, "dropped": outcome.dropped,
        }
        from aipager.state import STOP_END_JOB, STOP_KILL_AGENTS
        if getattr(outcome, "mode", "") in (STOP_KILL_AGENTS, STOP_END_JOB):
            # The agents stopped, the shells left running, and what the
            # app's notice says, in the viewer's language (8.121 F5). Any
            # other Stop keeps today's payload and the app's own notice.
            from aipager.bot import stop_text
            body["agents"] = getattr(outcome, "agents", 0)
            body["shells"] = getattr(outcome, "shells", 0)
            body["detail"] = stop_text.stopped_line(
                self._viewer_tr(request, user_id), outcome, html=False)
        return web.json_response(body)

    async def _handle_session_answer(self, request):
        """``POST /api/sessions/{label}/answer``: re-send the session's
        pending prompt into the caller's chat through the pinned bar's own
        path (``DashboardMixin._resend_pending_prompt``), which registers
        the copy as a prompt surface so a stale copy refuses. No chat
        mirror line: the re-sent prompt IS the visible effect."""
        from aiohttp import web

        from aipager.bot.dashboard import (
            RESEND_BUSY,
            RESEND_NOT_RESENDABLE,
            RESEND_NOT_WAITING,
            RESEND_SEND_ERRORS,
            RESEND_SENT,
            RESEND_THROTTLE_ERRORS,
        )
        from aipager.state import Status

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/answer",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session answer rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session answer rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        tr = self._viewer_tr(request, user_id)
        if sess.status != Status.INTERACTIVE and not term_dialog.peer_waiting(sess):
            # Not on a prompt, nor on Claude Code's held message from
            # another session (its card is what "Answer in chat" re-sends).
            return web.json_response(_body(_ANSWER_NOT_WAITING_BODY, tr), status=409)

        # Every failure of the send answers JSON, never aiohttp's bare 500
        # or empty 504. Caught here, not in the shared helper, so the
        # pinned bar's tap keeps its behaviour byte-identical.
        try:
            outcome = await self.bot._resend_pending_prompt(scope_chat_id, sess)
        except RESEND_THROTTLE_ERRORS:
            log.info("miniapp: session answer throttled by Telegram (503)")
            return web.json_response(_body(_ANSWER_CHAT_BUSY_BODY, tr), status=503)
        except RESEND_SEND_ERRORS as e:
            # Telegram refused the send (network, timeout, bad request).
            log.info("miniapp: session answer send failed (502): %s",
                     type(e).__name__)
            return web.json_response(_body(_ANSWER_SEND_FAILED_BODY, tr), status=502)
        except Exception:
            # Anything else: a transport OSError, a bug, or an
            # asyncio.TimeoutError (the builtin TimeoutError, which aiohttp
            # would otherwise turn into an empty 504). Logged in full,
            # answered with the same fixed sentence. CancelledError is a
            # BaseException and still propagates.
            log.exception("miniapp: session answer send failed (502)")
            return web.json_response(_body(_ANSWER_SEND_FAILED_BODY, tr), status=502)
        if outcome == RESEND_SENT:
            return web.json_response({"status": "sent", "label": sess.label})
        if outcome == RESEND_NOT_WAITING:
            return web.json_response(_body(_ANSWER_NOT_WAITING_BODY, tr), status=409)
        if outcome == RESEND_NOT_RESENDABLE:
            return web.json_response({
                "error": "not_resendable", "detail": tr.text(_NOT_RESENDABLE),
            }, status=409)
        if outcome == RESEND_BUSY:
            return web.json_response(_body(_ANSWER_CHAT_BUSY_BODY, tr), status=503)
        return web.json_response(_body(_ANSWER_SEND_FAILED_BODY, tr), status=502)

    async def _handle_session_kill(self, request):
        from aiohttp import web

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/kill",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session kill rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session kill rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        outcome = await self.bot._kill_session_core(sess.name, sess.label)
        if outcome.result == "killed":
            await self._mirror_session_killed(scope_chat_id, outcome.label)
            return web.json_response({"status": "killed", "label": outcome.label})
        if outcome.result == "still_running":
            return web.json_response({
                "error": "still_running",
                "detail": self._viewer_tr(request, user_id).text(_KILL_STILL_RUNNING),
            }, status=409)
        if outcome.result == "resuming":
            # NOT the 404 fallthrough below: the session very much exists,
            # its resume is simply mid-launch (roadmap 8.16).
            return web.json_response({
                "error": "resuming",
                "detail": self._viewer_tr(request, user_id).text(_RESUMING),
            }, status=409)
        # "not_found": the dtach socket was already gone by the time we
        # looked (a post-lookup race). Deliberately the SAME minimal body
        # as the route-level 404 above, not a distinct code — both cases
        # produce the identical, correct client reaction: treat the
        # session as gone and return to the grid (design.md Risks).
        return web.json_response({"error": "not_found"}, status=404)

    async def _handle_session_resume(self, request):
        from aiohttp import web

        from aipager.miniapp.sessions import NO_TRANSCRIPT_REASON

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/resume",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session resume rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        force = await _force_flag(request)
        if force is None:
            return _bad_force()
        if not self._allow_write(user_id):
            log.info("miniapp: session resume rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        label = sess.label
        # No mode choice here: the Mini App resumes in the session's own
        # saved mode, like chat's bare `/resume <name>`, and like it brings
        # a session saved in Full access back in Auto for anyone who is
        # not an admin (roadmap 8.83).
        override, full_refused = self.bot._resume_full_gate(
            sess, None, user_id, scope_chat_id)
        refused = self._outside_root_response(request, sess, scope_chat_id, user_id)
        if refused is not None:
            return refused
        if force:
            outcome = await self.bot._do_resume_core(
                sess, mode_override=override, driver_user_id=user_id, force=True)
        else:
            outcome = await self.bot._do_resume_core(
                sess, mode_override=override, driver_user_id=user_id)
        tr = self._viewer_tr(request, user_id)
        if outcome.reason == "not_gone":
            return web.json_response({
                "error": "not_gone", "detail": tr.text(_ALREADY_RUNNING),
            }, status=409)
        if outcome.reason == "no_transcript":
            return web.json_response({
                "error": "no_transcript", "detail": say(tr, NO_TRANSCRIPT_REASON),
            }, status=409)
        if outcome.reason == "launch_failed":
            # Matches the existing _handle_session_create precedent of
            # mapping a launch failure to 400.
            return web.json_response({
                "error": "launch_failed", "detail": say(tr, outcome.err),
            }, status=400)
        refused = _bg_refusal_response(tr, outcome, label)
        if refused is not None:
            # A Claude Code background job holds the conversation: never
            # a 200 (bg_busy asks, can_force).
            return refused

        await self._mirror_session_resumed(
            scope_chat_id, label, in_auto=full_refused)
        if full_refused:
            from aipager.bot.transport import RESUME_FULL_NEEDS_ADMIN
            return web.json_response({
                "status": "resumed", "label": label, "mode": perm_modes.AUTO,
                "detail": tr.text(_RESUMED_IN_AUTO, session=label,
                                  reason=say(tr, RESUME_FULL_NEEDS_ADMIN)),
            })
        return web.json_response({"status": "resumed", "label": label})

    async def _handle_session_delete(self, request):
        from aiohttp import web

        from aipager.state import Status

        result = await self._resolve_own_scope_session(
            request, "DELETE /api/sessions/{label}",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session delete rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session delete rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        if sess.status != Status.GONE:
            return web.json_response({
                "error": "conflict",
                "detail": self._viewer_tr(request, user_id).text(_DELETE_RUNNING),
            }, status=409)
        # GONE stays true for the whole of a resume's launch, so the check
        # above passes while the session is coming back; removing it here
        # would strand that resume on an orphan (roadmap 8.16).
        if sess.is_resuming():
            return web.json_response({
                "error": "resuming",
                "detail": self._viewer_tr(request, user_id).text(_RESUMING),
            }, status=409)

        label = sess.label
        # registry.remove() does NOT call mark_dirty() itself (state.py)
        # — easy to forget, called out explicitly here and in design.md
        # Risks. Without this, a page refresh would still show the
        # session because the registry never persists the removal.
        self.registry.remove(sess.name)
        self.registry.mark_dirty()

        await self._mirror_session_deleted(scope_chat_id, label)
        return web.json_response({"status": "deleted", "label": label})

    # ---- session detail-page write actions: perms / clearqueue /
    #      compact / restart / rename (design.md: "Mini App session menu
    #      actions") -----------------------------------------------------
    #
    # Same five-step shape as Stop/Kill/Resume/Delete above:
    # _resolve_own_scope_session -> _can_prompt_user (403) -> [admin
    # check, perms only] -> _allow_write (429) -> action-specific state
    # guard (409/400) -> the shared session_ops core -> mirror to chat on
    # success only.

    def _restart_outcome_response(self, outcome, *, still_stopping_detail: str, tr=None):
        """Map a :class:`~aipager.bot.session_ops.RestartOutcome`'s
        failure reasons to the JSON response the route should return.
        Returns ``None`` when ``outcome.ok`` — the caller then builds
        its own success body.

        Shared between perms and restart: both routes call all the way
        through to :meth:`~aipager.bot.session_ops.SessionOpsMixin.
        _kill_and_relaunch_core`, so both refuse with the identical set
        of reasons — only the still-stopping wording differs per route.
        ``tr``: the viewer's language (None: English).
        """
        from aiohttp import web

        if tr is None:
            from aipager import i18n
            tr = i18n.get("en")
        if outcome.reason == "not_live":
            return web.json_response({
                "error": "not_live", "detail": tr.text(_NOT_RUNNING),
            }, status=409)
        if outcome.reason == "already_restarting":
            return web.json_response({
                "error": "already_restarting", "detail": tr.text(_ALREADY_RESTARTING),
            }, status=409)
        if outcome.reason == "still_stopping":
            return web.json_response({
                "error": "still_stopping", "detail": still_stopping_detail,
            }, status=409)
        if outcome.reason == "launch_failed":
            return web.json_response({
                "error": "launch_failed", "detail": say(tr, outcome.err),
            }, status=400)
        # A Claude Code background job in the way: never a 200.
        return _bg_refusal_response(tr, outcome, outcome.label)

    def _outside_root_response(self, request, sess, scope_chat_id, user_id):
        """403 when a role without can_manage asks to resume, restart or
        switch a session working outside its members' root folder, else
        None (``member_root.relaunch_refusal``)."""
        from aiohttp import web

        from aipager import member_root
        refusal = member_root.relaunch_refusal(self.bot, user_id, scope_chat_id,
                                               sess.cwd)
        if not refusal:
            return None
        log.info("miniapp: relaunch rejected (403) — session outside the caller's root")
        return web.json_response({
            "error": "forbidden",
            "detail": say(self._viewer_tr(request, user_id), refusal),
        }, status=403)

    async def _handle_session_perms(self, request):
        from aiohttp import web

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/perms",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session perms rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)

        # The target is the client's: three modes leave nothing to toggle.
        # It is validated here, and the admin rule applied to it, exactly
        # as chat's /mode does: Full access needs an admin, or the member
        # in their own DM (_may_use_full_access); Ask and Auto, and leaving
        # Full access, do not.
        tr = self._viewer_tr(request, user_id)
        try:
            body = await request.json()
        except Exception:
            body = None
        target = body.get("mode") if isinstance(body, dict) else None
        if not perm_modes.is_mode(target):
            return web.json_response({"error": "bad_request",
                                      "detail": tr.text(_BAD_MODE)}, status=400)
        # "Stop and bring back" after a 409 bg_busy (a Claude Code
        # background job in the way of the restart): the same switch, forced.
        force = body.get("force", False)
        if not isinstance(force, bool):
            return web.json_response({"error": "bad_request"}, status=400)
        if (target == perm_modes.FULL
                and not self.bot._may_use_full_access(user_id, scope_chat_id)):
            log.info("miniapp: session perms rejected (403) - may not use Full access here")
            from aipager.miniapp.sessions import PERMS_ADMIN_REQUIRED_REASON
            return web.json_response(
                {"error": "forbidden", "detail": say(tr, PERMS_ADMIN_REQUIRED_REASON)},
                status=403,
            )

        if not self._allow_write(user_id):
            log.info("miniapp: session perms rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        refused = self._outside_root_response(request, sess, scope_chat_id, user_id)
        if refused is not None:
            return refused

        outcome = (await self.bot._mode_switch_core(sess, target, force=True) if force
                   else await self.bot._mode_switch_core(sess, target))
        if outcome.reason == "parked":
            return _parked_response(tr, outcome.label)
        if outcome.reason == "already":
            return web.json_response({"status": "already", "label": outcome.label,
                                      "mode": target})
        if outcome.reason == "dialog_open":
            from aipager.miniapp.sessions import MODE_PROMPT_OPEN_REASON
            return web.json_response({"error": "prompt_open",
                                      "detail": say(tr, MODE_PROMPT_OPEN_REASON)},
                                     status=409)
        if outcome.reason == "starting":
            return web.json_response({"error": "not_live",
                                      "detail": tr.text(_NOT_RUNNING)}, status=409)
        if outcome.reason == "send_failed":
            return web.json_response({"error": "send_failed",
                                      "detail": tr.text(_MODE_SEND_FAILED)}, status=502)
        if outcome.reason == "sent":
            await self._mirror_session_mode_sent(sess, scope_chat_id, outcome.label, target)
            return web.json_response({"status": "sent", "label": outcome.label,
                                      "mode": target, "pending": True})
        resp = self._restart_outcome_response(
            outcome,
            still_stopping_detail=tr.text(_PERMS_STILL_STOPPING, session=outcome.label),
            tr=tr,
        )
        if resp is not None:
            return resp

        await self._mirror_session_perms_switched(
            scope_chat_id, outcome.label, target,
        )
        return web.json_response({
            "status": "switched", "label": outcome.label, "mode": target,
        })

    async def _handle_session_clearqueue(self, request):
        from aiohttp import web

        from aipager.miniapp.sessions import QUEUE_EMPTY_REASON

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/clearqueue",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session clearqueue rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session clearqueue rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        outcome = await self.bot._clear_queue_core(sess)
        if not outcome.ok:
            return web.json_response({
                "error": "queue_empty",
                "detail": say(self._viewer_tr(request, user_id), QUEUE_EMPTY_REASON),
            }, status=409)

        await self._mirror_session_queue_cleared(
            scope_chat_id, outcome.label, outcome.dropped,
        )
        return web.json_response({
            "status": "cleared", "label": outcome.label, "dropped": outcome.dropped,
        })

    async def _handle_session_compact(self, request):
        from aiohttp import web

        from aipager.miniapp.sessions import QUEUE_FULL_REASON

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/compact",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session compact rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session compact rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        outcome = await self.bot._compact_session_core(sess, driver_user_id=user_id)
        tr = self._viewer_tr(request, user_id)
        if outcome.reason == "parked":
            return _parked_response(tr, outcome.label)
        if outcome.reason == "not_live":
            return web.json_response({
                "error": "not_live", "detail": tr.text(_NOT_RUNNING),
            }, status=409)
        if outcome.reason == "queue_full":
            return web.json_response({
                "error": "queue_full", "detail": say(tr, QUEUE_FULL_REASON),
            }, status=409)
        if outcome.reason == "send_failed":
            return web.json_response({
                "error": "send_failed",
                "detail": tr.text(_SEND_FAILED, command=Command("/compact")),
            }, status=400)

        await self._mirror_session_compacted(scope_chat_id, outcome.label)
        # "queued" when the session was busy, "sent" when it ran
        # immediately (IDLE) — outcome.reason already carries the exact
        # distinction, straight from _compact_session_core.
        return web.json_response({"status": outcome.reason, "label": outcome.label})

    async def _handle_session_clear(self, request):
        """Clear conversation: ``/clear`` typed into the session, refused
        (409) while it cannot take it now (never queued: the page asked
        before this request, so it must not run later unseen)."""
        from aiohttp import web

        from aipager.bot.session_ops import CLEAR_COMMAND
        from aipager.bot.transport import NEEDS_ADMIN_REPLY
        from aipager.miniapp.sessions import (
            CLEAR_BUSY_REASON, CLEAR_PROMPT_OPEN_REASON, CLEAR_WAITING_REASON,
        )

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/clear",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session clear rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session clear rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        outcome = await self.bot._clear_session_core(
            sess, driver_user_id=user_id, chat_id=scope_chat_id)
        tr = self._viewer_tr(request, user_id)
        reason = outcome.reason
        if reason in ("not_live", "missing"):
            return web.json_response({
                "error": "not_live", "detail": tr.text(_NOT_RUNNING),
            }, status=409)
        refused = {
            "busy": CLEAR_BUSY_REASON,
            "prompt_open": CLEAR_PROMPT_OPEN_REASON,
            "waiting": CLEAR_WAITING_REASON,
        }.get(reason)
        if refused is not None:
            return web.json_response({
                "error": reason, "detail": say(tr, refused),
            }, status=409)
        if reason == "already_cleared":
            # A clear from a confirm already went in on this turn.
            from aipager.bot.session_parity import TOAST_MOVED_ON_CLEAR
            return web.json_response({
                "error": reason,
                "detail": tr.text(TOAST_MOVED_ON_CLEAR, session=outcome.label),
            }, status=409)
        if reason == "parked":
            return _parked_response(tr, outcome.label)
        if reason == "needs_admin":
            # Clear is off the Commands keyboard: /clear needs an admin's role.
            return web.json_response({
                "error": "forbidden", "detail": say(tr, NEEDS_ADMIN_REPLY),
            }, status=403)
        if reason != "sent":
            return web.json_response({
                "error": "send_failed",
                "detail": tr.text(_SEND_FAILED, command=Command(CLEAR_COMMAND)),
            }, status=400)

        await self._mirror_session_conversation_cleared(scope_chat_id, outcome.label)
        return web.json_response({"status": "sent", "label": outcome.label})

    async def _handle_session_restart(self, request):
        from aiohttp import web

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/restart",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session restart rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        force = await _force_flag(request)
        if force is None:
            return _bad_force()
        if not self._allow_write(user_id):
            log.info("miniapp: session restart rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        refused = self._outside_root_response(request, sess, scope_chat_id, user_id)
        if refused is not None:
            return refused

        # A parked session's restart is a bring-back (session_ops B1),
        # which says so in the chat itself (bg.back): no second line.
        was_parked = bool(sess.parked_job)
        if force:
            outcome = await self.bot._restart_session_core(sess, force=True)
        else:
            outcome = await self.bot._restart_session_core(sess)
        tr = self._viewer_tr(request, user_id)
        resp = self._restart_outcome_response(
            outcome,
            still_stopping_detail=tr.text(_RESTART_STILL_STOPPING, session=outcome.label),
            tr=tr,
        )
        if resp is not None:
            return resp

        if not was_parked:
            await self._mirror_session_restarted(scope_chat_id, outcome.label)
        return web.json_response({"status": "restarted", "label": outcome.label})

    async def _handle_session_bringback(self, request):
        """``POST /api/sessions/{label}/bringback {"force": bool}``: bring a
        session parked on a Claude Code background job back into its own
        terminal (``_bring_back_core``), or, for a finished session whose
        conversation a live background job holds, resume it there (the
        R2 resume: an idle job is stopped first). ``force`` also stops a
        busy job; without it a busy job answers 409 ``bg_busy`` with
        ``can_force``, and the page asks. Who may: Restart's check
        (``_bring_back_refusal``)."""
        from aiohttp import web

        from aipager.state import Status

        result = await self._resolve_own_scope_session(request, _route_name(request))
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        refusal = self.bot._bring_back_refusal(sess, user_id, scope_chat_id)
        if refusal in ("prompt", "foreign"):
            log.info("miniapp: session bringback rejected (403) — %s", refusal)
            return web.json_response({"error": "forbidden"}, status=403)
        force = await _force_flag(request)
        if force is None:
            return _bad_force()
        if not self._allow_write(user_id):
            log.info("miniapp: session bringback rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        refused = self._outside_root_response(request, sess, scope_chat_id, user_id)
        if refused is not None:
            return refused

        tr = self._viewer_tr(request, user_id)
        label = sess.label
        if sess.status == Status.GONE:
            return await self._bring_back_ended(request, sess, scope_chat_id, user_id,
                                                force, tr)
        outcome = await self.bot._bring_back_core(sess, force=force)
        refused = _bg_refusal_response(tr, outcome, outcome.label or label)
        if refused is not None:
            return refused
        resp = self._restart_outcome_response(
            outcome,
            still_stopping_detail=tr.text(_RESTART_STILL_STOPPING, session=outcome.label),
            tr=tr,
        )
        if resp is not None:
            return resp
        # _bring_back_core said bg.back in the session's chat itself (the
        # mirror): that chat is this scope's, so nothing more is posted.
        return web.json_response({"status": "brought_back", "label": outcome.label})

    async def _bring_back_ended(self, request, sess, scope_chat_id, user_id, force, tr):
        """Bring it back for a finished session: only when a live Claude
        Code background job holds its conversation (else ``not_parked``),
        then the resume path, which stops that job first (R2)."""
        from aiohttp import web

        from aipager.miniapp.sessions import NO_TRANSCRIPT_REASON
        from aipager.session_monitor import SessionMonitor
        label = sess.label
        if not SessionMonitor._held_conversation(sess):
            return _not_parked_response(tr, label)
        override, _full_refused = self.bot._resume_full_gate(
            sess, None, user_id, scope_chat_id)
        if force:
            outcome = await self.bot._do_resume_core(
                sess, mode_override=override, driver_user_id=user_id, force=True)
        else:
            outcome = await self.bot._do_resume_core(
                sess, mode_override=override, driver_user_id=user_id)
        refused = _bg_refusal_response(tr, outcome, label)
        if refused is not None:
            return refused
        if outcome.reason == "not_gone":
            return web.json_response({
                "error": "not_gone", "detail": tr.text(_ALREADY_RUNNING),
            }, status=409)
        if outcome.reason == "no_transcript":
            return web.json_response({
                "error": "no_transcript", "detail": say(tr, NO_TRANSCRIPT_REASON),
            }, status=409)
        if outcome.reason == "launch_failed":
            return web.json_response({
                "error": "launch_failed", "detail": say(tr, outcome.err),
            }, status=400)
        await self._mirror_session_brought_back(scope_chat_id, label)
        return web.json_response({"status": "brought_back", "label": label})

    async def _handle_session_model(self, request):
        """``POST /api/sessions/{label}/model {"model": ...}``.

        The model is a picker label or a free-typed name, validated by the
        launch picker's own :func:`~aipager.miniapp.launch.validate_model`
        (same list, same pattern check). The answer waits for the proof:
        ``switched`` with the model the statusline now reports, or
        ``unconfirmed`` when it did not change within
        :attr:`model_confirm_seconds` — the page shows "switching…" for
        exactly as long as this request is open.
        """
        from aiohttp import web

        from aipager.bot.session_ops import await_model_change, settle_default
        from aipager.config import MODEL_CHOICES
        from aipager.miniapp.launch import validate_model
        from aipager.miniapp.sessions import MODEL_SWITCH_UNCONFIRMED

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/model",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session model rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session model rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)
        tr = self._viewer_tr(request, user_id)
        model, err = validate_model(body.get("model"), MODEL_CHOICES)
        if err or not model:
            return web.json_response({
                "error": "bad_request", "detail": say(tr, err or _PICK_MODEL),
            }, status=400)

        outcome = await self.bot._switch_model_core(
            sess, model, driver_user_id=user_id,
        )
        if not outcome.ok:
            if outcome.reason == "parked":
                return _parked_response(tr, outcome.label)
            if outcome.reason == "send_failed":
                return web.json_response({
                    "error": "send_failed",
                    "detail": tr.text(_SEND_FAILED, command=Command("/model")),
                }, status=400)
            # Chosen by the refusal's code, never by its words; the core's
            # own key when it gave one (``switch_pending`` has two: a model
            # or an effort switch pending).
            refusal = (outcome.detail if isinstance(outcome.detail, Msg)
                       else _model_refusals().get(outcome.reason, outcome.detail))
            return web.json_response(
                {"error": outcome.reason, "detail": say(tr, refusal)}, status=409,
            )

        await self._mirror_session_model(scope_chat_id, outcome.label, model)
        new_model = await await_model_change(
            sess, outcome.previous_model, timeout=self.model_confirm_seconds,
        )
        # Claude Code saves a typed /model as the default for new sessions
        # too: the page says so when it did. A member's switch puts the old
        # default back instead, confirmed or not.
        saved = await settle_default(self.bot, sess, user_id, scope_chat_id,
                                     confirmed=bool(new_model))
        if new_model:
            return web.json_response({
                "status": "switched", "label": outcome.label,
                "model": new_model, "previous_model": outcome.previous_model,
                "saved_default": saved is not None,
            })
        return web.json_response({
            "status": "unconfirmed", "label": outcome.label,
            "model": sess.model_name or "", "requested": model,
            "detail": say(tr, MODEL_SWITCH_UNCONFIRMED),
        })

    async def _handle_session_effort(self, request):
        """``POST /api/sessions/{label}/effort {"level": ...}``.

        Types ``/effort <level>`` through the chat's own core
        (``_switch_effort_core``: the same refusals, the dialog guard, the
        hold), then answers once the switch is known: ``switched``,
        ``downgraded``, ``kept``, ``already``, ``cancelled_dialog`` or
        ``unconfirmed``. A refusal is a 409 with its code."""
        from aiohttp import web

        from aipager.bot.session_ops import (
            EFFORT_LEVELS,
            EFFORT_REFUSAL_MSGS,
            EffortResult,
            effort_result_text,
        )

        result = await self._resolve_own_scope_session(
            request, "/api/sessions/{label}/effort",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result
        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info("miniapp: session effort rejected (403) — caller cannot prompt")
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session effort rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        level = body.get("level") if isinstance(body, dict) else None
        if not isinstance(level, str) or level not in EFFORT_LEVELS:
            return web.json_response({"error": "bad_request"}, status=400)
        tr = self._viewer_tr(request, user_id)
        outcome = await self.bot._switch_effort_core(sess, level, driver_user_id=user_id)
        if outcome.reason == "already":
            return web.json_response({
                "status": "already", "label": outcome.label, "effort": sess.effort_level,
                "previous_effort": sess.effort_level, "requested": level,
                "saved_default": False,
                "detail": effort_result_text(tr, outcome.label,
                                             EffortResult("already", sess.effort_level or ""),
                                             level),
            })
        if not outcome.ok:
            if outcome.reason == "parked":
                return _parked_response(tr, outcome.label)
            if outcome.reason == "send_failed":
                return web.json_response({
                    "error": "send_failed",
                    "detail": tr.text(_SEND_FAILED, command=Command("/effort")),
                }, status=400)
            refusal = EFFORT_REFUSAL_MSGS.get(outcome.reason, outcome.detail)
            return web.json_response(
                {"error": outcome.reason, "detail": say(tr, refusal)}, status=409)
        await self._mirror_line(scope_chat_id, chat_lines.effort_switched(
            _chat_tr(scope_chat_id), outcome.label, level))
        confirmed, saved = await self.bot._confirm_effort_switch(
            sess, user_id=user_id, chat_id=scope_chat_id,
            timeout=self.effort_confirm_seconds)
        return web.json_response({
            "status": confirmed.code, "label": outcome.label,
            "effort": sess.effort_level, "previous_effort": outcome.previous_effort,
            "requested": level, "saved_default": saved is not None,
            "detail": effort_result_text(tr, outcome.label, confirmed, level),
        })

    async def _mirror_line(self, scope_chat_id, text: str, *, html: bool = False) -> None:
        """Post one line to the chat. Best-effort."""
        try:
            kwargs = {"parse_mode": "HTML"} if html else {}
            await self.bot._app.bot.send_message(chat_id=scope_chat_id, text=text, **kwargs)
        except Exception:
            log.debug("miniapp: mirror to chat failed", exc_info=True)

    def _new_session_defaults_payload(self, request, user_id, scope_chat_id) -> dict:
        from aipager import preferences
        from aipager.config import MODEL_CHOICES, model_hint

        from aipager.state import Status

        stored = preferences.get_new_session_defaults(scope_chat_id or 0)
        labels = sorted(s.label for s in self.registry.all_sessions(scope_chat_id).values()
                        if s.label and s.status != Status.GONE)
        running = len(labels)
        return {
            "model": stored.model,
            "effort": stored.effort,
            "models": [{"label": label, "hint": model_hint(label)}
                       for label, _send in MODEL_CHOICES],
            "efforts": list(preferences.NEW_SESSION_EFFORTS),
            "can_change": bool(self.bot._may_change_chat_settings(user_id, scope_chat_id)),
            "running": running,
            "running_labels": labels,
        }

    async def _handle_new_session_defaults_get(self, request):
        """``GET /api/new-session-defaults``: the chat's model and effort for
        new sessions, the choices, whether the viewer may change them, and
        how many sessions run in the chat."""
        from aiohttp import web

        result = await self._authenticate_user(request, "/api/new-session-defaults")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        return web.json_response(
            self._new_session_defaults_payload(request, user_id, scope_chat_id))

    async def _handle_new_session_defaults_put(self, request):
        """``PUT /api/new-session-defaults/{field} {"value": ...}``: store the
        chat's model or effort for new sessions (the /settings rule: a
        group's admin, a private chat's person). Never switches a running
        session: ``offer_running`` tells the page to ask."""
        from aiohttp import web

        from aipager import preferences
        from aipager.config import MODEL_CHOICES

        result = await self._authenticate_user(request, "/api/new-session-defaults/{field}")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if not self.bot._may_change_chat_settings(user_id, scope_chat_id):
            log.info("miniapp: new-session default rejected (403)")
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: new-session default rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        field = request.match_info["field"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if field not in ("model", "effort") or not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)
        value = body.get("value")
        if not isinstance(value, str):
            return web.json_response({"error": "bad_request"}, status=400)
        if field == "effort" and value == "auto":
            value = ""
        if field == "model" and value and value not in {lbl for lbl, _c in MODEL_CHOICES}:
            return web.json_response({"error": "bad_request"}, status=400)
        scope = scope_chat_id or 0
        before = getattr(preferences.get_new_session_defaults(scope), field)
        try:
            preferences.set_new_session_default(scope, field, value)
        except ValueError:
            return web.json_response({"error": "bad_request"}, status=400)
        changed = value != before
        if changed:
            await self._mirror_line(scope_chat_id, chat_lines.new_session_default(
                _chat_tr(scope_chat_id), field, value))
        payload = self._new_session_defaults_payload(request, user_id, scope_chat_id)
        offer = changed and payload["running"] > 0 and not (field == "model" and not value)
        return web.json_response({
            "values": {"model": payload["model"], "effort": payload["effort"]},
            "changed": changed, "offer_running": bool(offer), "running": payload["running"],
            "running_labels": payload["running_labels"],
        })

    async def _handle_new_session_defaults_apply(self, request):
        """``POST /api/new-session-defaults/apply {field, value,
        confirm_reread, sessions}``: switch the chat's running sessions to
        the stored default, each through its per-session core, and report
        each one. The model needs ``confirm_reread: true`` (the page's
        warning); *value* must still be the stored default. *sessions*
        (optional): the labels the page's offer named, so one that ended
        since is reported as ended."""
        from aiohttp import web

        from aipager import preferences
        from aipager.bot import model_effort

        result = await self._authenticate_user(request, "/api/new-session-defaults/apply")
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if not self.bot._may_change_chat_settings(user_id, scope_chat_id):
            log.info("miniapp: apply defaults rejected (403)")
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: apply defaults rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)
        field, value = body.get("field"), body.get("value")
        if field not in ("model", "effort") or not isinstance(value, str):
            return web.json_response({"error": "bad_request"}, status=400)
        if field == "effort" and value == "auto":
            value = ""
        if field == "model" and body.get("confirm_reread") is not True:
            return web.json_response({"error": "confirm_required"}, status=400)
        scope = scope_chat_id or 0
        stored = getattr(preferences.get_new_session_defaults(scope), field)
        if value != stored or (field == "model" and not value):
            return web.json_response({"error": "stale"}, status=400)
        applying = model_effort._applying(self.bot)
        if scope in applying:
            return web.json_response({"error": "apply_running"}, status=409)
        expected = body.get("sessions")
        if not isinstance(expected, list):
            expected = None
        else:
            expected = [x for x in expected[:200] if isinstance(x, str) and len(x) <= 64]
        applying.add(scope)
        try:
            results = await self.bot._apply_default_to_running(scope, user_id, field, value,
                                                               expected)
        finally:
            applying.discard(scope)
        tr = self._viewer_tr(request, user_id)
        await self._mirror_line(scope_chat_id, model_effort.render_report(
            _chat_tr(scope_chat_id), field, value, results), html=True)
        out = []
        for r in results:
            entry = {"label": r.label, "result": r.result}
            if r.reason:
                entry["reason"] = r.reason
            if r.now:
                entry["now"] = r.now
            entry["detail"] = (model_effort.reason_text(tr, field, r.reason or r.result, r.label)
                               if r.result in ("skipped", "cancelled_dialog") else "")
            out.append(entry)
        return web.json_response({
            "field": field, "value": value, "results": out,
            # What Claude Code saved as its own default for new sessions
            # meanwhile (an owner's or admin's switch), one line each.
            "saved_notes": model_effort.saved_default_lines(tr, field, results, kind="text"),
        })

    async def _handle_session_rename(self, request):
        from aiohttp import web

        from aipager.miniapp.launch import validate_session_name
        from aipager.state import Status

        result = await self._resolve_own_scope_session(
            request, "POST /api/sessions/{label}/rename",
        )
        if isinstance(result, web.Response):
            return result
        sess, scope_chat_id, user_id = result

        if not self.bot._can_prompt_user(user_id, scope_chat_id):
            log.info(
                "miniapp: session rename rejected (403) — "
                "caller cannot prompt this session",
            )
            return web.json_response({"error": "forbidden"}, status=403)
        if not self._allow_write(user_id):
            log.info("miniapp: session rename rejected (429) — rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "bad_request"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)

        tr = self._viewer_tr(request, user_id)
        new_label, err = validate_session_name(body.get("label"))
        if err:
            return web.json_response({"error": "bad_request", "detail": say(tr, err)},
                                     status=400)

        previous_label = sess.label
        if new_label != previous_label:
            # Same collision rule POST /api/sessions applies (design.md
            # Unknown 3): a GONE session with a resumable transcript
            # still blocks. find_by_label now prefers a live session over
            # a gone twin, so a collision would no longer make lookups
            # non-deterministic — but the resumed twin would still shadow
            # this one's history the moment it went GONE too.
            existing = self.registry.find_by_label(
                new_label, scope_chat_id=scope_chat_id, include_gone=True,
            )
            if existing is not None and (
                existing.status != Status.GONE or existing.claude_session_id
            ):
                return web.json_response({
                    "error": "conflict",
                    "detail": tr.text(_NAME_TAKEN, session=new_label),
                }, status=409)

        outcome = await self.bot._rename_session_core(sess, new_label)
        if outcome.changed:
            await self._mirror_session_renamed(
                scope_chat_id, outcome.previous_label, outcome.new_label,
            )
        return web.json_response({
            "status": "renamed", "label": outcome.new_label,
            "previous_label": outcome.previous_label, "changed": outcome.changed,
        })

    async def _mirror_session_perms_switched(
        self, scope_chat_id, label, mode,
    ) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.perms_switched(_chat_tr(scope_chat_id), label, mode),
            )
        except Exception:
            log.debug("miniapp: session-perms-switched mirror failed", exc_info=True)

    async def _mirror_session_mode_sent(self, sess, scope_chat_id, label, mode) -> None:
        """Say in chat that an Ask/Auto switch was sent; that line is what
        Claude Code's confirmation (or its refusal) edits later
        (aipager/bot/mode_switch.py)."""
        from aipager.bot import mode_switch
        try:
            sent = await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.mode_sent(_chat_tr(scope_chat_id), label, mode),
            )
        except Exception:
            log.debug("miniapp: session-mode-sent mirror failed", exc_info=True)
            return
        mode_switch.attach_reply(sess, scope_chat_id,
                                 getattr(sent, "message_id", None), "mirror")

    async def _mirror_session_queue_cleared(self, scope_chat_id, label, dropped) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.queue_cleared(_chat_tr(scope_chat_id), label, dropped),
            )
        except Exception:
            log.debug("miniapp: session-queue-cleared mirror failed", exc_info=True)

    async def _mirror_session_compacted(self, scope_chat_id, label) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.compacted(_chat_tr(scope_chat_id), label),
            )
        except Exception:
            log.debug("miniapp: session-compacted mirror failed", exc_info=True)

    async def _mirror_session_conversation_cleared(self, scope_chat_id, label) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.conversation_cleared(_chat_tr(scope_chat_id), label),
            )
        except Exception:
            log.debug("miniapp: conversation-cleared mirror failed", exc_info=True)

    async def _mirror_session_model(self, scope_chat_id, label, model) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.model_switched(_chat_tr(scope_chat_id), label, model),
            )
        except Exception:
            log.debug("miniapp: session-model mirror failed", exc_info=True)

    async def _mirror_session_restarted(self, scope_chat_id, label) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.restarted(_chat_tr(scope_chat_id), label),
            )
        except Exception:
            log.debug("miniapp: session-restarted mirror failed", exc_info=True)

    async def _mirror_session_renamed(
        self, scope_chat_id, previous_label, new_label,
    ) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.renamed(_chat_tr(scope_chat_id), previous_label, new_label),
            )
        except Exception:
            log.debug("miniapp: session-renamed mirror failed", exc_info=True)

    async def _mirror_session_stopped(self, scope_chat_id, label, dropped,
                                      outcome=None) -> None:
        """Best-effort — the stop already happened; a failed mirror must
        never fail (or appear to undo) a write that already landed."""
        try:
            text = chat_lines.stopped(_chat_tr(scope_chat_id), label, dropped,
                                      outcome=outcome)
            await self.bot._app.bot.send_message(chat_id=scope_chat_id, text=text)
        except Exception:
            log.debug("miniapp: session-stopped mirror failed", exc_info=True)

    async def _mirror_session_killed(self, scope_chat_id, label) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.killed(_chat_tr(scope_chat_id), label),
            )
        except Exception:
            log.debug("miniapp: session-killed mirror failed", exc_info=True)

    async def _mirror_session_resumed(self, scope_chat_id, label,
                                      in_auto: bool = False) -> None:
        try:
            text = chat_lines.resumed(_chat_tr(scope_chat_id), label, in_auto)
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id, text=text,
            )
        except Exception:
            log.debug("miniapp: session-resumed mirror failed", exc_info=True)

    async def _mirror_session_brought_back(self, scope_chat_id, label) -> None:
        """``bg.back`` in the chat, for a finished session the app brought
        back from Claude Code's background through the resume path (a
        parked session's bring-back core says it itself)."""
        from aipager.bg_text import BG_BACK
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=_chat_tr(scope_chat_id).html(BG_BACK, session=label),
                parse_mode="HTML",
            )
        except Exception:
            log.debug("miniapp: session-brought-back mirror failed", exc_info=True)

    async def _mirror_session_deleted(self, scope_chat_id, label) -> None:
        try:
            await self.bot._app.bot.send_message(
                chat_id=scope_chat_id,
                text=chat_lines.deleted(_chat_tr(scope_chat_id), label),
            )
        except Exception:
            log.debug("miniapp: session-deleted mirror failed", exc_info=True)

    def _single_chat(self, user_id) -> int | None:
        """Personal and legacy (team) mode: the one chat the daemon serves,
        if *user_id* may see it, else ``None``. Unchanged by the chat
        switcher: these installs have exactly one chat."""
        from aipager.config import CHAT_ID
        try:
            chat_id = int(CHAT_ID)
        except (TypeError, ValueError):
            return None

        if self.bot.team is not None:
            return chat_id if self.bot.team.get(user_id) is not None else None

        # Personal mode: no allow-list configured. This is NOT the same
        # trust model as a DM in personal mode today — a DM's /status
        # never leaves Telegram and is rate-limited/friction-bounded by
        # the Telegram client itself, whereas this credential (and the
        # tunnel URL that produced it) is usable over the raw internet
        # once obtained. So, unlike every other personal-mode command,
        # require the caller to actually BE the operator rather than
        # "any Telegram user with a validly-signed initData" — see
        # AuthMixin._is_personal_mode_operator.
        if not self.bot._is_personal_mode_operator(user_id):
            return None
        return chat_id

    def _may_open(self, user_id, chat_id) -> bool:
        """Authorization only — never re-derives the allow-list rules.

        Whether *user_id* may see and act in *chat_id* through the Mini
        App at all (what they may DO there is their role in that chat,
        checked per route). A valid HMAC only proves "some Telegram
        user", never "an authorized one" (design.md threat model item 6).
        Scope mode: a member of that chat's scope (``member_in_chat``, the
        one lookup chat handlers use). Personal and legacy mode: the one
        chat, when the user may see it. Callers pass a user id that
        ``_member_chats`` accepted and a parsed chat id.
        """
        if self.bot.scopes is not None:
            return self.bot.member_in_chat(user_id, chat_id) is not None
        return chat_id == self._single_chat(user_id)

    def _member_chats(self, user_id) -> list[int]:
        """Every chat *user_id* may open in the Mini App, in aipager.yaml
        order (roadmap 8.73, D-A). Empty means "not a member of anything".
        Personal and legacy mode: at most the one chat."""
        # A JSON `true` is an int in Python and equals 1: never a user id.
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            return []
        if self.bot.scopes is not None:
            return [scope.chat_id for scope in self.bot.scopes
                    if self._may_open(user_id, scope.chat_id)]
        chat_id = self._single_chat(user_id)
        return [] if chat_id is None else [chat_id]

    def _default_chat(self, user_id, chats) -> int | None:
        """The chat a request that names none is about.

        The chat the app was opened from would come first, but Telegram
        never says: a Mini App opened from an inline ``web_app`` button,
        a keyboard ``web_app`` button or the chat menu button (the only
        three ways aipager hands it out, and all three work only in the
        private chat with the bot) gets no ``start_param``, ``chat_type``
        or ``chat_instance`` in its initData. Those are sent only for a
        direct link (``t.me/<bot>/<app>?startapp=``) or the attachment
        menu, which aipager does not use. So the app is always opened
        from the user's own DM with the bot, and the default is their DM
        scope when they have one, else the first chat they belong to.
        """
        if not chats:
            return None
        # A private chat's id is its peer's user id, so the caller's own DM
        # is the chat whose id is theirs (a DM scope lists exactly its
        # owner; personal mode's one chat is the operator's).
        if user_id in chats:
            return user_id
        return chats[0]

    def _chat_label(self, chat_id, tr=None) -> str:
        """A chat's name for the switcher: its aipager.yaml label (the
        wizard names a DM "<person> DM"), never its id. A chat without
        one is "DM" or "Group" in *tr*'s language (None: English)."""
        scope = self.bot._scope_for(chat_id) if self.bot.scopes is not None else None
        if scope is not None and scope.label:
            return scope.label
        return say(tr, _CHAT_DM if chat_id > 0 else _CHAT_GROUP)

    def _build_status_payload(self, scope_chat_id: int) -> dict:
        from aipager import __version__
        from aipager.statusline_file import latest_stats

        now = time.monotonic()
        sessions = []
        for sess in self.registry.all_sessions(scope_chat_id).values():
            last_active = (
                round(now - sess.last_hook_at) if sess.last_hook_at else None
            )
            stats = latest_stats(sess)
            sessions.append({
                "label": sess.label,
                "status": sess.status.name.lower(),
                "model": stats["model"],
                "context_pct": stats["context_pct"],
                "cost_usd": stats["cost_usd"],
                "last_active_seconds_ago": last_active,
            })

        bot_user = getattr(self.bot._app, "bot", None) if self.bot._app else None
        bot_username = getattr(bot_user, "username", "") or ""
        return {
            "daemon": {
                "version": __version__,
                "bot_username": bot_username,
                "uptime_seconds": round(now - self._started_at),
            },
            "sessions": sessions,
        }

    def _build_sessions_payload(self, scope_chat_id: int) -> dict:
        """Grid payload for ``GET /api/sessions``. Deliberately never
        invokes ``git`` — the polled endpoint stays fast regardless of
        pending diffs (design.md Decision 5). Applies the same
        ``hidden_from_status`` filter chat's ``/status`` uses
        (``bot/handlers.py:454-460``) to GONE sessions — stage 1's
        ``_build_status_payload`` never applied it; this closes that
        gap without touching stage 1's builder.
        """
        from aipager import __version__
        from aipager.miniapp.sessions import (
            grid_totals,
            session_summary,
            sort_for_display,
        )
        from aipager.state import Status

        now = time.monotonic()
        sessions = [
            session_summary(sess, now)
            for sess in self.registry.all_sessions(scope_chat_id).values()
            if not (sess.status == Status.GONE and sess.hidden_from_status)
        ]
        # Ordered server-side so the rule (waiting first, gone last, then
        # most-recently-active) is one pure function pytest can pin, rather
        # than a comparator buried in the page's JavaScript.
        sessions = sort_for_display(sessions)

        bot_user = getattr(self.bot._app, "bot", None) if self.bot._app else None
        bot_username = getattr(bot_user, "username", "") or ""
        return {
            "daemon": {
                "version": __version__,
                "bot_username": bot_username,
                "uptime_seconds": round(now - self._started_at),
            },
            "totals": grid_totals(sessions),
            "sessions": sessions,
        }


__all__ = ["MiniAppServer", "MiniAppUnavailable"]
