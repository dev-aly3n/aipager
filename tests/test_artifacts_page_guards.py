"""The Mini App page's own guards around an artifact's frame (static/_app.py):
the frame's sandbox, which messages it may send, which links open (and
only on the person's tap), the frame leaving with its page, and a frame
that navigates itself being closed. Read from the page's source; the link
check also runs in node."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from aipager.miniapp.static._app import APP_JS


def _function(name: str) -> str:
    """The source of ``function <name>(...) {...}`` in the page script."""
    start = APP_JS.index(f"function {name}(")
    depth = 0
    for i in range(APP_JS.index("{", start), len(APP_JS)):
        if APP_JS[i] == "{":
            depth += 1
        elif APP_JS[i] == "}":
            depth -= 1
            if depth == 0:
                return APP_JS[start:i + 1]
    raise AssertionError(name)


def test_the_frame_is_sandboxed_with_scripts_only():
    show = _function("artShowFrame")
    assert re.findall(r'setAttribute\("sandbox", "([^"]*)"\)', show) == ["allow-scripts"]
    for loose in ("allow-same-origin", "allow-popups", "allow-top-navigation", "allow-forms",
                  "allow-modals"):
        assert loose not in APP_JS, loose


def _run_handler(source: str, data: dict, *, frame: str = "{contentWindow: FRAME_WIN}",
                 overlay: str = "null") -> dict:
    """Run the page's onFrameMessage in node with stand-ins and report what
    it did: closed the frame, or offered a link."""
    script = (
        "var FRAME_WIN = {name: 'frame'}, OTHER_WIN = {name: 'other'};"
        f"var art = {{frame: {frame}}}, did = {{}};"
        f"var overlayCloser = {overlay};"
        "var ART_LEAVING_KEY = 'aipagerLeaving', ART_LINK_KEY = 'aipagerOpenLink';"
        "var ART_OWN_PAGE_KEY = 'aipagerOwnPage';"
        "function artClearFrame() { did.closed = true; art.frame = null; }"
        "function artWait() {} function t(k) { return k; } function openExternal() {}"
        "function artLinkOk(u) { return typeof u === 'string' && u.indexOf('https://') === 0; }"
        "function openConfirm(o) { did.offered = o.body; }"
        + _function("onFrameMessage")
        + f"\nonFrameMessage({{source: {source}, data: {json.dumps(data)}}});"
        "process.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


LEAVE = {"aipagerLeaving": 1}
LINK = {"aipagerOpenLink": "https://example.org/doc"}


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
@pytest.mark.parametrize("source, data, expected", [
    ("FRAME_WIN", LEAVE, {"closed": True}),
    # Review 4: Chromium sends the last message of a page leaving from a
    # script in its head with no source.
    ("null", LEAVE, {"closed": True}),
    ("OTHER_WIN", LEAVE, {}),
    ("FRAME_WIN", LINK, {"offered": "https://example.org/doc"}),
    ("null", LINK, {}),
    ("OTHER_WIN", LINK, {}),
], ids=["leave-own", "leave-sourceless", "leave-other", "link-own", "link-sourceless",
        "link-other"])
def test_which_messages_the_frame_may_send(source, data, expected):
    assert _run_handler(source, data) == expected


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_a_leaving_page_takes_its_link_question_with_it():
    assert _run_handler("FRAME_WIN", LEAVE, overlay="function () { did.overlay_closed = true; }") \
        == {"overlay_closed": True, "closed": True}


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
@pytest.mark.parametrize("source", ["null", "FRAME_WIN"])
def test_with_no_frame_open_a_message_does_nothing(source):
    assert _run_handler(source, LEAVE, frame="null") == {}


def test_a_link_from_the_page_waits_for_the_persons_tap():
    handler = _function("onFrameMessage")
    assert "openExternal(" not in handler.split("onConfirm")[0]
    assert "openConfirm(" in handler
    assert "onConfirm: function () { openExternal(url); }" in handler
    assert "if (!artLinkOk(url)" in handler


def test_leaving_the_page_removes_the_frame():
    show_view = _function("showView")
    assert 'if (currentView.type === "artifact" && name !== "artifact") { artClearFrame(); }' \
        in show_view
    clear = _function("artClearFrame")
    assert "art.frame.parentNode.removeChild(art.frame)" in clear
    assert "art.frame = null;" in clear


def test_a_frame_that_loads_a_second_time_is_closed():
    show = _function("artShowFrame")
    assert "if (loads === 1) { artWait(\"none\"); return; }" in show
    after = show.split("if (loads === 1)")[1]
    assert "artClearFrame();" in after and "ui.artifacts.navigated" in after


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
@pytest.mark.parametrize("url, ok", [
    ("https://example.org/x", True), ("HTTPS://example.org", True),
    ("http://example.org", False), ("javascript:alert(1)", False),
    ("data:text/html,x", False), (" https://example.org", False),
    ("https://" + "a" * 2050, False), (5, False), (None, False)])
def test_only_https_links_are_offered(url, ok):
    script = _function("artLinkOk") + f"\nprocess.stdout.write(String(artLinkOk({json.dumps(url)})));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.stdout == ("true" if ok else "false"), out.stderr


def test_the_owner_sees_why_artifacts_are_unavailable():
    pick = _function("artReasonKey")
    for reason, key in (("no_login", "ui.artifacts.unavailable"),
                        ("unsupported", "ui.artifacts.too_old"),
                        ("not_found", "ui.artifacts.no_connector")):
        assert f'reason === "{reason}"' in pick and key in pick
    assert pick.rstrip().endswith('return "ui.artifacts.unreachable";\n  }') or \
        'return "ui.artifacts.unreachable";' in pick


def test_a_leaving_page_closes_its_frame():
    handler = _function("onFrameMessage")
    head = handler.split("openConfirm(")[0]
    assert "data[ART_LEAVING_KEY]" in head and "artClearFrame();" in head


def test_the_page_says_it_is_leaving_before_its_own_code_runs():
    from aipager.artifacts import page
    built = page.build(b"<html><head><script>evil()</script></head><body></body></html>").decode()
    shim = built.index(page.SHIM)
    assert shim < built.index("evil()")
    # Capture: a page's own capture listener cannot stop them (review 3).
    assert "addEventListener('pagehide',bye,true)" in page.SHIM
    assert "addEventListener('beforeunload',bye,true)" in page.SHIM
    assert page.LEAVING_MESSAGE_KEY + ":1" in page.SHIM
    assert 'ART_LEAVING_KEY = "' + page.LEAVING_MESSAGE_KEY + '"' in APP_JS


def _run_row(item: dict) -> dict:
    """Build a list row with artRow in node, tap it, and report its text
    lines and what the tap did."""
    script = (
        "var did = {};"
        "function El(tag, cls) { this.tag = tag; this.className = cls || ''; this.kids = [];"
        "  this.textContent = ''; this.on = {};"
        "  var self = this; this.classList = { add: function (c) { self.className += ' ' + c; } }; }"
        "El.prototype.appendChild = function (k) { this.kids.push(k); };"
        "El.prototype.setAttribute = function () {};"
        "El.prototype.addEventListener = function (n, f) { this.on[n] = f; };"
        "function make(tag, cls) { return new El(tag, cls); }"
        "function icon() { return ''; } function plain(s) { return s; }"
        "function t(k) { return k; } function tn(k, n) { return k + ':' + n; }"
        "function formatAge() { return 'age'; }"
        "function openExternal(u) { did.external = u; }"
        "function openArtifact(s) { did.opened = s; }"
        + re.search(r"var ART_KIND_ICONS = \{[^}]*\};", APP_JS).group(0) + "\n"
        + _function("artLinkOk") + "\n" + _function("artRow") + "\n" + _function("artOwnerActs")
        + f"\nvar row = artRow({json.dumps(item)}, true).kids[0]; row.on.click();"
        "did.lines = row.kids[1].kids.map(function (k) { return k.textContent; });"
        "process.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_a_typed_row_says_where_it_opens_and_a_tap_stays_in_the_app():
    # The browser never opens straight from a row: the page in the app
    # offers Open on claude.ai for a deliberate second tap.
    did = _run_row({"slug": "s2", "title": "Deck", "outside": True,
                    "url": "https://claude.ai/artifact/s2"})
    assert did == {"opened": "s2", "lines": ["Deck", "ui.artifacts.opens_outside"]}


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_a_plain_row_opens_in_the_app():
    did = _run_row({"slug": "s1", "title": "Report"})
    assert did == {"opened": "s1", "lines": ["Report"]}


def test_an_open_answered_opens_outside_shows_the_claude_ai_note():
    body = _function("openArtifact")
    assert 'r.status === 409 && d.error === "opens_outside"' in body
    assert 't("ui.artifacts.opens_outside_note")' in body
    # The Open on claude.ai button shows from the answer's url, set before.
    assert body.index('getElementById("art-site").hidden') < body.index("r.status === 409")


def test_an_artifacts_page_takes_the_whole_window():
    # Operator, 2026-12-13: "the header is too large and don't let people
    # see properly". The app's header goes on the artifact's page only.
    from aipager.miniapp.static._styles import CSS
    show_view = _function("showView")
    assert 'root.classList.toggle("is-art", name === "artifact");' in show_view
    assert "html.is-art .app-head { display: none; }" in CSS
    rule = re.search(r"html\.is-art #view-artifact:not\(\[hidden\]\) \{([^}]*)\}", CSS)
    assert rule, "the artifact view's full-window rule"
    body = rule.group(1)
    assert "position: fixed; inset: 0;" in body and "display: flex; flex-direction: column;" in body
    assert "var(--safe-top)" in body and "var(--safe-bottom)" in body
    # Under the dialogs (a link's question opens over the page).
    own = int(re.search(r"z-index: (\d+)", body).group(1))
    overlay = re.search(r"\n  \.overlay \{([^}]*)\}", CSS).group(1)
    assert own < int(re.search(r"z-index: (\d+)", overlay).group(1))
    assert "html.is-art .art-stage { flex: 1 1 auto; height: auto; min-height: 0; }" in CSS
    # The title is one line.
    title = re.search(r"\n  \.art-title \{([^}]*)\}", CSS).group(1)
    assert "white-space: nowrap" in title and "text-overflow: ellipsis" in title
    # The app's own problem (the sign-in expired: reopen from /app) shows
    # over the page, not under it.
    err = re.search(r"html\.is-art #error \{([^}]*)\}", CSS)
    assert err and "position: fixed" in err.group(1)
    assert own < int(re.search(r"z-index: (\d+)", err.group(1)).group(1))
