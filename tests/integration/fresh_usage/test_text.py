"""The new text: every language renders the checked line and the failure
note without em dashes, and the hook stays free of i18n (design.md
success criterion 13)."""

from __future__ import annotations

import pytest

from aipager import i18n
from aipager.bot.usage_cmd import UsageAccess, usage_html, usage_view
from aipager.statusline_file import Window
from aipager.usage_refresh import CheckResult
from aipager.usage_store import Reading, Snapshot

NOW = 1_794_470_400.0
KEY = "saved||/home/alice/.claude"
ALL = UsageAccess(None, "all", True)
LANGS = ["en", "ar", "de", "es", "fa", "fr", "id", "it", "ko", "pt-BR", "ru", "tr", "uk",
         "vi", "zh-Hans"]
AGES = [0, 120, 2 * 3600, 3 * 86400]


def _snap(*plan):
    return Snapshot(plan=tuple(plan), today=(0, 0, 0, 0), week=(0, 0, 0, 0),
                    days=tuple((f"d{i}", (0, 0, 0, 0)) for i in range(7)), models=(),
                    behind=False)


def _checked(age=0, key=KEY):
    return Reading(key=key, kind="saved", host="", session="", seen_at=NOW - age,
                   windows={"five_hour": Window(42, int(NOW) + 3600)}, scope=0,
                   source="check")


def _fresh(lang, age):
    view = usage_view(_snap(_checked(age)), ALL, i18n.get(lang), NOW)
    return view["plan"]["logins"][0]["fresh"]


@pytest.mark.parametrize("age,form", [
    pytest.param(0, "(just now)", id="now"),
    pytest.param(59, "(just now)", id="59s"),
    pytest.param(60, "(1 minute ago)", id="60s"),
    pytest.param(120, "(2 minutes ago)", id="2min"),
    pytest.param(3600, "(1 hour ago)", id="1h"),
    pytest.param(2 * 3600, "(2 hours ago)", id="2h"),
    pytest.param(86400, "(1 day ago)", id="1d"),
    pytest.param(3 * 86400, "(3 days ago)", id="3d"),
])
def test_english_checked_line_relative_form(age, form):
    assert f"{form}, checked with Claude Code." in _fresh("en", age)


def test_english_checked_line_starts_with_as_of():
    assert _fresh("en", 0).startswith("As of ")


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("age", AGES, ids=["now", "min", "hours", "days"])
def test_checked_line_has_no_em_dash(lang, age):
    assert "—" not in _fresh(lang, age)


@pytest.mark.parametrize("lang", LANGS)
def test_checked_line_names_claude_code(lang):
    assert "Claude Code" in _fresh(lang, 0)


@pytest.mark.parametrize("lang", [code for code in LANGS if code != "en"])
def test_checked_line_is_translated(lang):
    assert _fresh(lang, 0) != _fresh("en", 0)


@pytest.mark.parametrize("lang", LANGS)
def test_failure_note_has_no_em_dash(lang):
    view = usage_view(_snap(), ALL, i18n.get(lang), NOW,
                      check=CheckResult("failed", KEY, reason="timeout"))
    assert "—" not in view["plan"]["note"]


@pytest.mark.parametrize("lang", [code for code in LANGS if code != "en"])
def test_failure_note_is_translated(lang):
    def note(code):
        return usage_view(_snap(), ALL, i18n.get(code), NOW,
                          check=CheckResult("failed", KEY, reason="timeout"))["plan"]["note"]
    assert note(lang) != note("en")


@pytest.mark.parametrize("lang", LANGS)
def test_failure_reply_renders_in_every_language(lang):
    text = str(usage_html(_snap(_checked()), ALL, i18n.get(lang), NOW,
                          check=CheckResult("failed", KEY, reason="eof")))
    assert "—" not in text


def test_the_hook_import_closure_does_not_load_usage_refresh():
    """usage_refresh is daemon-side only (design.md: not in the hook
    import closure)."""
    import subprocess
    import sys
    code = ("import sys; import aipager.dtach.notify_hook; "
            "print('aipager.usage_refresh' in sys.modules, 'aipager.i18n' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, check=True).stdout.split()
    assert out == ["False", "False"]
