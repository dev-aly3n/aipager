"""/usage and the Mini App's Usage page with a plan-limits check
(aipager.usage_refresh): the checked freshness line, the "could not
check" note, the reply sent from a background task, and who starts a
check at all. Checks run against ``fake_usage_check`` (tests/conftest.py)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer
from telegram.error import RetryAfter

from aipager import claude_paths, i18n, usage_refresh, usage_store
from aipager.bot import usage_cmd
from aipager.bot.flood import MUTE, FloodMuted
from aipager.bot.flood_budget import FloodSkipped
from aipager.bot.usage_cmd import UsageAccess, usage_html, usage_view
from aipager.claude_bootstrap import SessionLogin
from aipager.miniapp.server import MiniAppServer
from aipager.policy import load_policy
from aipager.scope import Member, Scope
from aipager.statusline_file import Window
from aipager.usage_refresh import CheckResult
from aipager.usage_store import Reading, Snapshot

OWNER, ADMIN, USER = 111, 555, 777
GROUP = -100
NOW = 1_794_000_000.0
EN = i18n.get("en")
ALL = UsageAccess(None, "all", True)
MANAGED = UsageAccess(frozenset({GROUP}), "managed", True)
GROUP_VIEW = UsageAccess(frozenset({GROUP}), "chat", False)
FAILED_LINE = "Claude Code could not check the plan limits just now."
BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
KEY = "saved||/home/alice/.claude"


@pytest.fixture(autouse=True)
def _utc_clock(monkeypatch):
    monkeypatch.setattr(usage_store, "localtime", time.gmtime)
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


def _reading(*, source="check", key=KEY, seen_at=NOW, session="", scope=0):
    return Reading(key=key, kind="saved", host="", session=session, seen_at=seen_at,
                   windows={"seven_day": Window(61, int(NOW) + 86400)}, scope=scope,
                   source=source)


def _snap(*plan):
    return Snapshot(plan=tuple(plan), today=(0, 0, 0, 0), week=(0, 0, 0, 0),
                    days=tuple((f"d{i}", (0, 0, 0, 0)) for i in range(7)), models=(),
                    behind=False)


# ---- the checked freshness line ---------------------------------------------------------

@pytest.mark.parametrize("age, line", [
    (0, "As of 08:00 (just now), checked with Claude Code."),
    (59, "As of 07:59 (just now), checked with Claude Code."),
    (60, "As of 07:59 (1 minute ago), checked with Claude Code."),
    (125, "As of 07:57 (2 minutes ago), checked with Claude Code."),
    (3600, "As of 07:00 (1 hour ago), checked with Claude Code."),
    (2 * 86400 + 5, "As of 07:59 (2 days ago), checked with Claude Code."),
], ids=["now", "59s", "1min", "2min", "1h", "2d"])
def test_a_checked_reading_says_it_was_checked_with_claude_code(age, line):
    now = 1_794_470_400.0   # 08:00 UTC
    reading = _reading(seen_at=now - age)
    assert usage_view(_snap(reading), ALL, EN, now)["plan"]["logins"][0]["fresh"] == line


def test_a_checked_line_names_no_session_for_any_admin():
    for access in (ALL, MANAGED):
        fresh = usage_view(_snap(_reading()), access, EN, NOW)["plan"]["logins"][0]["fresh"]
        assert fresh.endswith("checked with Claude Code.")
        assert "session" not in fresh


def test_a_status_line_reading_keeps_its_session_line():
    reading = _reading(source="statusline", session="frontend")
    fresh = usage_view(_snap(reading), ALL, EN, NOW)["plan"]["logins"][0]["fresh"]
    assert fresh.endswith("(just now), from session frontend.")


def test_the_checked_line_is_italic_in_the_reply():
    assert "<i>As of " in usage_html(_snap(_reading()), ALL, EN, NOW)
    assert "checked with Claude Code.</i>" in usage_html(_snap(_reading()), ALL, EN, NOW)


def test_the_checked_line_is_translated():
    fa = usage_view(_snap(_reading()), ALL, i18n.get("fa"), NOW)["plan"]["logins"][0]["fresh"]
    assert "Claude Code" in fa and "checked with" not in fa


# ---- the failure note ---------------------------------------------------------------------

def test_a_failed_check_notes_the_reading_of_its_sign_in():
    other = _reading(source="statusline", key="saved||/home/alice/.claude-work",
                     session="backend")
    view = usage_view(_snap(_reading(source="statusline", session="frontend"), other), ALL, EN,
                      NOW, check=CheckResult("failed", KEY, reason="timeout"))
    notes = [login["note"] for login in view["plan"]["logins"]]
    assert notes == [FAILED_LINE, None]
    assert view["plan"]["note"] is None


def test_a_failed_check_without_a_reading_of_its_sign_in_notes_the_plan():
    other = _reading(source="statusline", key="saved||/home/alice/.claude-work")
    view = usage_view(_snap(other), ALL, EN, NOW,
                      check=CheckResult("failed", KEY, reason="eof"))
    assert view["plan"]["logins"][0]["note"] is None
    assert view["plan"]["note"] == FAILED_LINE


def test_a_failed_check_with_no_sign_in_known_notes_the_plan():
    view = usage_view(_snap(_reading()), ALL, EN, NOW,
                      check=CheckResult("failed", "", reason="error"))
    assert view["plan"]["note"] == FAILED_LINE
    assert view["plan"]["logins"][0]["note"] is None


def test_the_reply_puts_the_note_after_the_freshness_line():
    text = str(usage_html(_snap(_reading(source="statusline", session="frontend")), ALL, EN,
                          NOW, check=CheckResult("failed", KEY, reason="timeout")))
    assert text.count(FAILED_LINE) == 1
    assert text.index("from session frontend.") < text.index(f"<i>{FAILED_LINE}</i>")


def test_the_reply_puts_a_plan_note_before_the_no_limits_text():
    text = str(usage_html(_snap(), ALL, EN, NOW,
                          check=CheckResult("failed", KEY, reason="timeout")))
    assert text.count(FAILED_LINE) == 1
    assert text.index(f"<i>{FAILED_LINE}</i>") < text.index("Plan limits show here")


@pytest.mark.parametrize("check", [
    None, CheckResult("ok", KEY, {"seven_day": Window(61, int(NOW) + 86400)}),
    CheckResult("unavailable", KEY), CheckResult("unsupported", KEY), CheckResult("skipped"),
], ids=["none", "ok", "unavailable", "unsupported", "skipped"])
def test_only_a_failed_check_adds_a_note(check):
    for snap in (_snap(_reading()), _snap()):
        view = usage_view(snap, ALL, EN, NOW, check=check)
        assert view["plan"]["note"] is None
        assert all(login["note"] is None for login in view["plan"]["logins"])
        assert FAILED_LINE not in str(usage_html(snap, ALL, EN, NOW, check=check))


def test_a_group_reply_never_notes_a_check():
    view = usage_view(_snap(_reading()), GROUP_VIEW, EN, NOW,
                      check=CheckResult("failed", KEY, reason="timeout"))
    assert view["plan"]["note"] is None and view["plan"]["logins"] == []


# ---- the command ---------------------------------------------------------------------------

@pytest.fixture
def env(monkeypatch, tmp_path):
    current: dict[str, str] = {}
    monkeypatch.setattr(usage_refresh, "_session_env", lambda: dict(current))
    default = tmp_path / "work"
    default.mkdir()
    monkeypatch.setattr("aipager.dtach.inject._PROJECT_DIR", str(default))
    return current


@pytest.fixture
def bot(mk_bot):
    b = mk_bot(scopes=[
        Scope(chat_id=OWNER, kind="dm", label="owner", members=(
            Member(id=OWNER, label="alice", role="owner"),)),
        Scope(chat_id=GROUP, kind="group", label="team", members=(
            Member(id=OWNER, label="alice", role="owner"),
            Member(id=ADMIN, label="dave", role="admin"),
            Member(id=USER, label="bob", role="user"))),
    ])
    b.policy = load_policy(Path("/nonexistent/policy.yaml"), Path("/nonexistent/policy.d"))
    b._app.bot.send_chat_action = AsyncMock()
    b._app.bot.username = "aipager_test_bot"
    return b


def _update(user_id, chat_id):
    update = MagicMock()
    update.message = MagicMock()
    update.message.text = "/usage"
    update.message.chat = MagicMock(id=chat_id)
    update.message.reply_text = AsyncMock()
    update.effective_user = MagicMock(id=user_id, language_code=None)
    update.effective_chat = MagicMock(id=chat_id,
                                      type="private" if chat_id > 0 else "group")
    update.effective_message = update.message
    return update


def _replies(update) -> list[str]:
    return [str(c.args[0]) for c in update.message.reply_text.await_args_list]


def _usage(bot, update, run_async):
    async def go():
        await usage_cmd.handle_usage_cmd(bot, update, MagicMock())
        await usage_cmd.drain_replies()
        await asyncio.sleep(0)
    run_async(go())
    return _replies(update)


def _home_login():
    return SessionLogin("saved", "", str(claude_paths.locate({}).config_home))


def test_the_owner_gets_the_checked_limits(bot, env, fake_usage_check, run_async):
    (text,) = _usage(bot, _update(OWNER, OWNER), run_async)
    assert "5-hour window: 42% used" in text
    assert "This week (all models): 61% used" in text
    assert "checked with Claude Code." in text
    assert FAILED_LINE not in text
    assert len(fake_usage_check.spawns) == 1


def test_an_admin_in_a_managed_chat_gets_a_check_too(bot, env, fake_usage_check,
                                                    run_async, monkeypatch):
    # An admin's /usage from a chat they manage (the reply is private to
    # them: usage_access with for_group False shows the plan).
    monkeypatch.setattr(usage_cmd, "usage_access",
                        lambda b, u, c, for_group=False: MANAGED)
    bot._authorize = AsyncMock(return_value=True)
    (text,) = _usage(bot, _update(ADMIN, ADMIN), run_async)
    assert len(fake_usage_check.spawns) == 1
    assert "checked with Claude Code." in text and "session" not in text.split("Tokens")[0]


def test_a_typing_action_is_sent_while_checking(bot, env, fake_usage_check, run_async):
    _usage(bot, _update(OWNER, OWNER), run_async)
    call = bot._app.bot.send_chat_action.await_args
    assert call.kwargs["chat_id"] == OWNER and call.kwargs["action"] == "typing"


def test_a_failed_check_keeps_the_last_reading_and_says_so(bot, env, fake_usage_check,
                                                          run_async):
    usage_store.note_plan("frontend", {"seven_day": Window(33, int(time.time()) + 86400)},
                          _home_login())
    fake_usage_check.no_windows()
    (text,) = _usage(bot, _update(OWNER, OWNER), run_async)
    assert "This week (all models): 33% used" in text
    assert text.count(FAILED_LINE) == 1


def test_a_failed_check_with_no_reading_says_so_once(bot, env, fake_usage_check, run_async):
    fake_usage_check.spawn_error = FileNotFoundError("claude")
    (text,) = _usage(bot, _update(OWNER, OWNER), run_async)
    assert text.count(FAILED_LINE) == 1
    assert "Plan limits show here" in text


def test_the_handler_returns_before_the_check_ends(bot, env, fake_usage_check, run_async,
                                                   monkeypatch):
    monkeypatch.setattr(usage_refresh, "CHECK_ANSWER_TIMEOUT", 0.2)
    monkeypatch.setattr(usage_refresh, "TERM_GRACE", 0.01)
    fake_usage_check.hang = True
    update = _update(OWNER, OWNER)

    async def go():
        await usage_cmd.handle_usage_cmd(bot, update, MagicMock())
        sent_at_return = list(update.message.reply_text.await_args_list)
        await usage_cmd.drain_replies()
        return sent_at_return
    sent_at_return = run_async(go())
    assert sent_at_return == []
    (text,) = _replies(update)
    assert FAILED_LINE in text


def test_the_reply_goes_out_when_the_check_raises(bot, env, run_async, monkeypatch):
    async def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(usage_refresh, "refresh_for_view", boom)
    (text,) = _usage(bot, _update(OWNER, OWNER), run_async)
    assert FAILED_LINE in text


def test_a_group_usage_starts_no_check_and_replies_at_once(bot, env, fake_usage_check,
                                                           run_async):
    update = _update(OWNER, GROUP)
    run_async(usage_cmd.handle_usage_cmd(bot, update, MagicMock()))
    (text,) = _replies(update)
    assert "Plan limits are not shown in a group." in text
    assert fake_usage_check.spawns == []
    bot._app.bot.send_chat_action.assert_not_awaited()


def test_a_member_who_is_not_an_admin_starts_no_check(bot, env, fake_usage_check, run_async):
    (text,) = _usage(bot, _update(USER, GROUP), run_async)
    assert text == "🚫 Only an admin can see usage."
    assert fake_usage_check.spawns == []


def test_a_skipped_check_shows_the_reply_as_before(bot, env, fake_usage_check, run_async):
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "tok"
    (text,) = _usage(bot, _update(OWNER, OWNER), run_async)
    assert fake_usage_check.spawns == []
    assert FAILED_LINE not in text and "checked with" not in text


# ---- the typing action ------------------------------------------------------------------------

def test_no_typing_into_a_muted_chat(bot, monkeypatch, run_async):
    monkeypatch.setattr(MUTE, "is_muted", lambda chat: True)
    run_async(usage_cmd._send_typing(bot, OWNER))
    bot._app.bot.send_chat_action.assert_not_awaited()


@pytest.mark.parametrize("exc", [FloodSkipped(OWNER, "sendChatAction"),
                                 FloodMuted(30, OWNER), RuntimeError("x")],
                         ids=["skipped", "muted", "other"])
def test_a_refused_typing_action_is_swallowed(bot, run_async, exc):
    bot._app.bot.send_chat_action = AsyncMock(side_effect=exc)
    run_async(usage_cmd._send_typing(bot, OWNER))   # no raise
    bot._app.bot.send_chat_action.assert_awaited_once()


def test_a_ban_answered_to_the_typing_action_mutes_the_chat(bot, monkeypatch, run_async):
    muted = []
    monkeypatch.setattr(MUTE, "mute", lambda chat, secs, source="": muted.append(
        (chat, secs, source)))
    bot._app.bot.send_chat_action = AsyncMock(side_effect=RetryAfter(500))
    run_async(usage_cmd._send_typing(bot, OWNER))
    assert muted == [(OWNER, 500, "sendChatAction")]


def test_a_small_429_on_the_typing_action_does_not_mute(bot, monkeypatch, run_async):
    muted = []
    monkeypatch.setattr(MUTE, "mute", lambda *a, **k: muted.append(a))
    bot._app.bot.send_chat_action = AsyncMock(side_effect=RetryAfter(3))
    run_async(usage_cmd._send_typing(bot, OWNER))
    assert muted == []


def test_the_typing_loop_repeats_until_cancelled(bot, monkeypatch, run_async):
    monkeypatch.setattr("aipager.config.TYPING_INDICATOR_INTERVAL", 0.01)

    async def go():
        task = asyncio.get_running_loop().create_task(usage_cmd._typing_loop(bot, OWNER))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run_async(go())
    assert bot._app.bot.send_chat_action.await_count >= 2


def test_the_typing_stops_when_the_reply_is_sent(bot, env, fake_usage_check, run_async,
                                                 monkeypatch):
    monkeypatch.setattr("aipager.config.TYPING_INDICATOR_INTERVAL", 0.01)

    async def go():
        await usage_cmd.handle_usage_cmd(bot, _update(OWNER, OWNER), MagicMock())
        await usage_cmd.drain_replies()
        count = bot._app.bot.send_chat_action.await_count
        await asyncio.sleep(0.05)
        return count, bot._app.bot.send_chat_action.await_count
    before, after = run_async(go())
    assert before == after


# ---- the Mini App ---------------------------------------------------------------------------

def _hdr(user_id, scope=None):
    fields = {"auth_date": str(int(time.time())),
              "user": json.dumps({"id": user_id, "first_name": "T"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    headers = {"X-Telegram-Init-Data": urlencode(fields)}
    if scope is not None:
        headers["X-Aipager-Scope"] = str(scope)
    return headers


def _api(bot, run_async, headers):
    srv = MiniAppServer(bot, bot.registry, port=8765)

    async def go():
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            r = await client.get("/api/usage", headers=headers)
            try:
                body = await r.json()
            except Exception:
                body = None
            return r.status, body
        finally:
            await client.close()
            if usage_refresh._reapers:
                await asyncio.gather(*list(usage_refresh._reapers))
    return run_async(go())


def test_the_page_gets_the_checked_limits(bot, env, fake_usage_check, run_async):
    status, body = _api(bot, run_async, _hdr(OWNER, OWNER))
    assert status == 200
    (login,) = body["plan"]["logins"]
    assert [w["pct"] for w in login["windows"]] == [42, 61]
    assert login["fresh"].endswith("checked with Claude Code.")
    assert login["note"] is None and body["plan"]["note"] is None
    assert len(fake_usage_check.spawns) == 1


def test_the_page_says_when_the_check_failed(bot, env, fake_usage_check, run_async):
    fake_usage_check.answer = None
    status, body = _api(bot, run_async, _hdr(OWNER, OWNER))
    assert status == 200
    assert body["plan"]["note"] == FAILED_LINE


def test_the_page_and_the_command_share_a_recent_check(bot, env, fake_usage_check, run_async):
    _api(bot, run_async, _hdr(OWNER, OWNER))
    _usage(bot, _update(OWNER, OWNER), run_async)
    assert len(fake_usage_check.spawns) == 1


@pytest.mark.parametrize("who", ["member", "no-auth"])
def test_a_refused_page_starts_no_check(bot, env, fake_usage_check, run_async, who):
    headers = _hdr(USER, GROUP) if who == "member" else {}
    status, _ = _api(bot, run_async, headers)
    assert status in (401, 403)
    assert fake_usage_check.spawns == []


@pytest.mark.parametrize("exc, reached", [
    (FloodSkipped(OWNER, "sendChatAction"), False), (FloodMuted(30, OWNER), False),
    (RuntimeError("x"), True), (None, True),
], ids=["skipped", "muted", "other", "sent"])
def test_the_shared_typing_sender_says_whether_telegram_was_reached(bot, run_async, exc,
                                                                    reached):
    from aipager.bot.animation import send_typing_action
    bot._app.bot.send_chat_action = AsyncMock(side_effect=exc)
    assert run_async(send_typing_action(bot._app.bot, OWNER, "usage")) is reached


def test_a_failing_typing_sender_never_breaks_usage(bot, run_async, monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("x")
    monkeypatch.setattr("aipager.bot.animation.send_typing_action", boom)
    run_async(usage_cmd._send_typing(bot, OWNER))   # no raise
