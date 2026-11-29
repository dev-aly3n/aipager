"""The Mini App's warning callout and effort control.

Telegram has no warning colour, so the callout is drawn only with theme
tokens: the amber pair (``--warn-*`` are ``--need-*`` / ``--lamp-need``,
which follow the light and dark schemes), with ``role="alert"`` and a ⚠️,
and both it and the effort's segmented control fit a 320 px phone in every
language (a real browser, when playwright-core and Chromium are there:
``AIPAGER_PLAYWRIGHT_CORE`` / ``AIPAGER_CHROMIUM``, as the Sessions view's
narrow-layout test)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from aipager.i18n import locales
from aipager.miniapp import ui_text
from aipager.miniapp.static import index_html
from aipager.miniapp.static._app import APP_JS
from aipager.miniapp.static._styles import CSS as STYLES_CSS

HARNESS = Path(__file__).parent / "js" / "miniapp_effort_layout.js"
WIDTHS = [320, 360, 390]


def _rule(selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", STYLES_CSS)
    assert m, selector
    return m.group(1)


def test_the_warning_tokens_are_the_amber_pair():
    root = STYLES_CSS
    assert "--warn-ink: var(--need-ink);" in root
    assert "--warn-soft: var(--need-soft);" in root
    assert "--warn-line: var(--lamp-need);" in root


def test_the_callout_uses_only_the_warning_tokens():
    body = _rule(".callout-warning")
    assert "var(--warn-soft)" in body and "var(--warn-line)" in body
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", body)
    assert "var(--warn-ink)" in _rule(".callout-title")


def test_the_page_draws_it_as_an_alert_with_a_warning_sign():
    i = APP_JS.index('warn.className = "callout-warning";')
    block = APP_JS[i:i + 400]
    assert 'warn.setAttribute("role", "alert");' in block
    assert '"⚠️ " + t("ui.warn.title")' in block


def test_the_segments_stay_left_to_right_and_wrap_default_below():
    assert 'seg.setAttribute("dir", "ltr");' in APP_JS
    assert "flex-wrap: wrap" in _rule(".seg")
    assert "flex: 1 1 100%" in _rule(".seg-btn.seg-default")
    assert "min-width: 0" in _rule(".seg-btn")


def _words(code: str) -> dict:
    cat = ui_text.catalog(code) if code != "en" else None
    strings = (cat or {}).get("strings", {})

    def w(msg, n=None):
        own = strings.get(msg.key)
        if n is not None:
            forms = own if isinstance(own, dict) else {"other": msg.other}
            return (forms.get("other") or msg.other).replace("{n}", str(n))
        return own if isinstance(own, str) else str(msg)
    return {"default": w(ui_text.EFFORT_DEFAULT), "faster": w(ui_text.EFFORT_FASTER),
            "smarter": w(ui_text.EFFORT_SMARTER), "title": w(ui_text.WARN_TITLE),
            "body": w(ui_text.WARN_BODY), "cheaper": w(ui_text.WARN_CHEAPER),
            "go": w(ui_text.WARN_GO, 12), "cancel": w(ui_text.BTN_CANCEL)}


@pytest.fixture(scope="module")
def node_bin():
    exe = shutil.which("node") or shutil.which("nodejs")
    if not exe:
        pytest.skip("node not available")
    return exe


def _run(node_bin, tmp_path, page_fn=index_html, langs=None):
    cfg = {"widths": WIDTHS, "langs": [
        {"code": code, "page": page_fn(lang=code) if code != "en" else page_fn(),
         "words": _words(code)}
        for code in locales.LOCALES if not langs or code in langs]}
    path = tmp_path / "cfg.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    proc = subprocess.run([node_bin, str(HARNESS), str(path)], capture_output=True,
                          text=True, timeout=600, env=dict(os.environ, TMPDIR=str(tmp_path)))
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    if "skip" in out:
        pytest.skip(out["skip"])
    return out


def test_callout_and_segments_fit_narrow_phones(node_bin, tmp_path):
    out = _run(node_bin, tmp_path)
    assert out["errors"] == []
    assert len(out["runs"]) == len(locales.LOCALES) * len(WIDTHS)
    bad = {f"{r['lang']}@{r['width']}": r["problems"] for r in out["runs"] if r["problems"]}
    assert bad == {}, json.dumps(bad, ensure_ascii=False, indent=1)


def test_the_harness_sees_a_segment_past_its_control(node_bin, tmp_path):
    """Guard the guard: segments that may not shrink overflow the row."""
    def broken(**kw):
        page = index_html(**kw)
        return page.replace("</style>", ".seg{flex-wrap:nowrap!important}"
                            ".seg-btn{min-width:90px!important;flex:none!important}</style>", 1)
    out = _run(node_bin, tmp_path, page_fn=broken, langs={"en"})
    assert out["errors"] == []
    assert all(r["problems"] for r in out["runs"] if r["width"] == 320), out["runs"]
