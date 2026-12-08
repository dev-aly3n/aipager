"""The Mini App's running-sessions dialog and its warning callout.

Telegram has no warning colour, so the callout is drawn only with theme
tokens: the amber pair (``--warn-*`` are ``--need-*`` / ``--lamp-need``,
which follow the light and dark schemes), with ``role="alert"`` and a ⚠️.
The question, the warning and the report open in the page's confirm dialog
and fit a 320 px phone in every language (a real browser, when
playwright-core and Chromium are there: ``AIPAGER_PLAYWRIGHT_CORE`` /
``AIPAGER_CHROMIUM``, as the Sessions view's narrow-layout test)."""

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


def test_session_page_controls_are_the_new_shape():
    """The session page's Effort is six stops and its mode a three-way
    control; the old dropdown key and the old segmented control (and its
    styles) are gone, while the New session and per-chat forms keep
    Effort as the Model-style dropdown."""
    assert "renderEffortSegments" not in APP_JS
    assert not re.search(r"\.seg(-btn|-ends)?\b", STYLES_CSS)
    assert 'key: "session-effort"' not in APP_JS
    assert "function renderEffortSteps(data)" in APP_JS
    assert "function renderModeControl(data)" in APP_JS
    assert ".effort-stop" in STYLES_CSS and ".mode-seg-btn" in STYLES_CSS
    for key in ("ns:effort", "new:effort"):
        assert f'key: "{key}"' in APP_JS, key


def test_the_model_sheet_warning_is_an_alert():
    """The model sheet carries the same warning callout as the running
    sessions dialog: role alert, the ⚠️ title, the two sentences."""
    i = APP_JS.index("function openModelSheet()")
    body = APP_JS[i:APP_JS.index("\n  function ", i + 10)]
    assert 'warningCallout(["ui.model.warn_body", "ui.model.warn_cheaper"])' in body
    j = APP_JS.index("function warningCallout(keys)")
    block = APP_JS[j:j + 600]
    assert 'setAttribute("role", "alert")' in block
    assert '"⚠️ " + t("ui.warn.title")' in block


def test_the_question_opens_in_the_confirm_dialog():
    """No in-page card: the question, warning and report are the dialog's."""
    page = index_html()
    assert "settings-ns-offer" not in page and "ns-offer" not in STYLES_CSS
    assert 'id="confirm-extra"' in page and 'id="confirm-actions"' in page
    i = APP_JS.index("function renderNsModal()")
    body = APP_JS[i:APP_JS.index("var nsSeq = 0;")]
    assert body.count("openConfirm({") == 4


def _words(code: str) -> dict:
    cat = ui_text.catalog(code) if code != "en" else None
    strings = (cat or {}).get("strings", {})

    def w(msg, n=None, **values):
        own = strings.get(msg.key)
        if n is not None:
            forms = own if isinstance(own, dict) else {"other": msg.other}
            text = (forms.get("other") or msg.other).replace("{n}", str(n))
        else:
            text = own if isinstance(own, str) else str(msg)
        for k, v in values.items():
            text = text.replace("{" + k + "}", v)
        return text
    return {"question": w(ui_text.NS_OFFER_MODEL, 12, value="Opus 5.5"),
            "only": w(ui_text.NS_ONLY), "also": w(ui_text.NS_ALSO),
            "title": w(ui_text.WARN_TITLE), "body": w(ui_text.WARN_BODY),
            "cheaper": w(ui_text.WARN_CHEAPER), "go": w(ui_text.WARN_GO, 12),
            "cancel": w(ui_text.BTN_CANCEL), "report": w(ui_text.NS_REPORT_TITLE),
            "switched": w(ui_text.NS_RESULT_SWITCHED, now="Opus 5.5"),
            "next": w(ui_text.NS_EFFORT_NEXT), "close": w(ui_text.BTN_CLOSE)}


@pytest.fixture(scope="module")
def node_bin():
    exe = shutil.which("node") or shutil.which("nodejs")
    if not exe:
        pytest.skip("node not available")
    return exe


def _run(node_bin, tmp_path, page_fn=index_html, langs=None, shots=None):
    cfg = {"widths": WIDTHS, "langs": [
        {"code": code, "page": page_fn(lang=code) if code != "en" else page_fn(),
         "words": _words(code)}
        for code in locales.LOCALES if not langs or code in langs]}
    if shots:
        cfg["shots"] = shots
    path = tmp_path / "cfg.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    proc = subprocess.run([node_bin, str(HARNESS), str(path)], capture_output=True,
                          text=True, timeout=600, env=dict(os.environ, TMPDIR=str(tmp_path)))
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    if "skip" in out:
        pytest.skip(out["skip"])
    return out


def test_the_dialog_fits_narrow_phones(node_bin, tmp_path):
    out = _run(node_bin, tmp_path, shots=os.environ.get("AIPAGER_DIALOG_SHOTS"))
    assert out["errors"] == []
    assert len(out["runs"]) == len(locales.LOCALES) * len(WIDTHS)
    bad = {f"{r['lang']}@{r['width']}": r["problems"] for r in out["runs"] if r["problems"]}
    assert bad == {}, json.dumps(bad, ensure_ascii=False, indent=1)


def test_the_harness_sees_a_button_past_the_dialog(node_bin, tmp_path):
    """Guard the guard: side-by-side answers that may not shrink overflow."""
    def broken(**kw):
        page = index_html(**kw)
        return page.replace("</style>", ".modal-actions.is-stacked{flex-direction:row!important}"
                            ".modal-btn{flex:none!important;white-space:nowrap}</style>", 1)
    out = _run(node_bin, tmp_path, page_fn=broken, langs={"en"})
    assert out["errors"] == []
    assert all(any(p.startswith("question:") for p in r["problems"])
               for r in out["runs"] if r["width"] == 320), out["runs"]
