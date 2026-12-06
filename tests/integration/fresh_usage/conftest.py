"""Fixtures for the fresh plan usage black-box tests (entrypoints.md only).

The sessions' environment is steered through the process environment
(daemon_secrets.build_session_env starts from it): every variable that
picks a sign-in kind is removed first, so the default is the plain
claude.ai sign-in of the redirected tmp home."""

from __future__ import annotations

import pytest

from aipager import usage_refresh, usage_store

from ._kit import BOT_TOKEN, scopes

_SIGN_IN_VARS = (
    "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "CLAUDECODE", "CLAUDE_DTACH_SESSION", "CLAUDE_CONFIG_DIR",
)


@pytest.fixture(autouse=True)
def _plain_sign_in(monkeypatch):
    for var in _SIGN_IN_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setattr(usage_store, "localtime", __import__("time").gmtime)


@pytest.fixture
def clock(monkeypatch):
    """The reuse windows' clock (``usage_refresh._monotonic``)."""
    now = [10_000.0]
    monkeypatch.setattr(usage_refresh, "_monotonic", lambda: now[0])
    return now


@pytest.fixture
def fast_timeouts(monkeypatch):
    monkeypatch.setattr(usage_refresh, "CHECK_ANSWER_TIMEOUT", 0.2)
    monkeypatch.setattr(usage_refresh, "EXIT_GRACE", 0.05)
    monkeypatch.setattr(usage_refresh, "TERM_GRACE", 0.05)


@pytest.fixture
def bot(mk_bot):
    from aipager.policy import load_policy
    from pathlib import Path
    from unittest.mock import AsyncMock
    b = mk_bot(scopes=scopes())
    b.policy = load_policy(Path("/nonexistent/policy.yaml"), Path("/nonexistent/policy.d"))
    b._app.bot.send_chat_action = AsyncMock()
    b._app.bot.username = "aipager_test_bot"
    return b
