"""Shared helpers for the fresh plan usage black-box tests.

Public surface only (entrypoints.md): usage_refresh's CheckResult,
parse_usage_answer, checkable_login, refresh, refresh_for_view, stop_all and
constants; usage_store's note_check / note_plan / newer_than_check /
plan_keys / plan_key / plan_windows / snapshot / save_if_dirty / load /
read; usage_cmd.handle_usage_cmd / drain_replies / usage_view /
usage_html; GET /api/usage; and the conftest ``fake_usage_check``."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

from aipager.scope import Member, Scope

OWNER = 900000001
ADMIN = 900000004
USER = 900000002
GROUP = -4000000001
BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
CHECKED = "checked with Claude Code."
FAILED_LINE = "Claude Code could not check the plan limits just now."


def scopes():
    return [
        Scope(chat_id=OWNER, kind="dm", label="owner", members=(
            Member(id=OWNER, label="alice", role="owner"),)),
        Scope(chat_id=ADMIN, kind="dm", label="dave", members=(
            Member(id=ADMIN, label="dave", role="admin"),)),
        Scope(chat_id=USER, kind="dm", label="bob", members=(
            Member(id=USER, label="bob", role="user"),)),
        Scope(chat_id=GROUP, kind="group", label="team", members=(
            Member(id=OWNER, label="alice", role="owner"),
            Member(id=ADMIN, label="dave", role="admin"),
            Member(id=USER, label="bob", role="user"))),
    ]


def update(user_id, chat_id):
    upd = MagicMock()
    upd.message = MagicMock()
    upd.message.text = "/usage"
    upd.message.chat = MagicMock(id=chat_id)
    upd.message.reply_text = AsyncMock()
    upd.effective_user = MagicMock(id=user_id, language_code=None)
    upd.effective_chat = MagicMock(id=chat_id, type="private" if chat_id > 0 else "group")
    upd.effective_message = upd.message
    return upd


def replies(upd) -> list[str]:
    return [str(c.args[0]) for c in upd.message.reply_text.await_args_list]


async def usage(bot, upd):
    from aipager.bot import usage_cmd
    await usage_cmd.handle_usage_cmd(bot, upd, MagicMock())
    await usage_cmd.drain_replies()


def run_usage(bot, upd, run_async) -> list[str]:
    run_async(usage(bot, upd))
    return replies(upd)


def typing_calls(bot) -> list:
    out = []
    for call in bot._app.bot.send_chat_action.await_args_list:
        values = list(call.args) + list(call.kwargs.values())
        if "typing" in values:
            out.append(values)
    return out


def hdr(user_id, scope=None):
    fields = {"auth_date": str(int(time.time())),
              "user": json.dumps({"id": user_id, "first_name": "T"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    headers = {"X-Telegram-Init-Data": urlencode(fields)}
    if scope is not None:
        headers["X-Aipager-Scope"] = str(scope)
    return headers


async def api_get(bot, headers, *, also=None):
    """GET /api/usage on a real aiohttp test server; *also* is an extra
    coroutine run concurrently with the request."""
    from aiohttp.test_utils import TestClient, TestServer

    from aipager.miniapp.server import MiniAppServer
    srv = MiniAppServer(bot, bot.registry, port=8765)
    client = TestClient(TestServer(srv._build_app()))
    await client.start_server()
    try:
        async def one():
            r = await client.get("/api/usage", headers=headers)
            try:
                body = await r.json()
            except Exception:
                body = None
            return r.status, body
        if also is None:
            return await one()
        got, _ = await asyncio.gather(one(), also)
        return got
    finally:
        await client.close()


async def until(pred, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def plan_text(text: str) -> str:
    """The plan part of a /usage reply (before the tokens section)."""
    return text.split("<b>Tokens", 1)[0]
