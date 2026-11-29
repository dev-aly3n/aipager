"""The Mini App warning callout (design.md criterion 17): the page the
server hands out carries a warning callout built from the warning theme
tokens, announced as an alert. Layout at 320 px needs a browser and is not
covered here."""

from __future__ import annotations

import re

import pytest


@pytest.fixture
def page(rig, run_async, h):
    async def fn(c):
        r = await c.get("/")
        return r.status, await r.text()
    status, text = rig.http(run_async, fn)
    assert status == 200
    return text


def _rule(page, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", page)
    return m.group(1) if m else ""


def test_page_has_the_warning_callout_rule(page):
    assert _rule(page, ".callout-warning")


def test_callout_uses_the_warning_tokens(page):
    body = _rule(page, ".callout-warning")
    assert "var(--warn-" in body


@pytest.mark.parametrize("token", ["--warn-ink", "--warn-soft", "--warn-line"])
def test_warning_tokens_are_defined(page, token):
    assert re.search(re.escape(token) + r"\s*:", page)


@pytest.mark.parametrize("token,source", [("--warn-ink", "--need-ink"),
                                          ("--warn-soft", "--need-soft"),
                                          ("--warn-line", "--lamp-need")])
def test_warning_tokens_follow_the_amber_theme_pair(page, token, source):
    """design.md 8: the tokens follow the amber pair, so both schemes
    (and the light override) colour the callout."""
    assert re.search(re.escape(token) + r"\s*:\s*var\(" + re.escape(source) + r"\)", page)


def test_the_callout_is_announced_as_an_alert(page):
    assert re.search(r"""role=["']alert["']|role["']?\s*[,:=]\s*["']alert["']|"""
                     r"""setAttribute\(\s*["']role["']\s*,\s*["']alert["']""", page)


def test_the_callout_carries_the_warning_sign(page):
    assert "⚠️" in page or "\\u26a0" in page.lower()
