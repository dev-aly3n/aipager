"""The Mini App's Artifacts tab (operator, 2026-12-13: "where we show
artifacts are not good ... have a scrollable tabs and have a 4th tab").

The list moved from under the sessions to a top-level tab of its own. The
tab shows exactly when the list does, a viewer on it is taken to Sessions
when the list goes, Back from an artifact or the share page returns to it,
it reads its list while open, and the tab bar scrolls sideways instead of
breaking a label. The page's functions run in node with a small shim."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from aipager.miniapp.static._app import APP_JS
from aipager.miniapp.static._shell import HTML_BODY as SHELL_HTML
from aipager.miniapp.static._styles import CSS

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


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


def _section(sid: str) -> str:
    start = SHELL_HTML.index(f'<section id="{sid}"')
    return SHELL_HTML[start:SHELL_HTML.index("</section>", start)]


_SHIM = """
var did = { views: [], loads: [], polls: 0, usage: 0, settings: 0 };
var els = {};
function El(id) { this.id = id; this.hidden = false; this.kids = []; this.cls = {};
  var self = this;
  this.classList = { toggle: function (c, on) { self.cls[c] = !!on; } };
  this.innerHTML = ''; }
El.prototype.appendChild = function (k) { this.kids.push(k); };
El.prototype.getBoundingClientRect = function () { return this.rect || { left: 0, right: 10 }; };
var document = { getElementById: function (id) { return els[id] || (els[id] = new El(id)); } };
els['maintab-artifacts'] = new El('maintab-artifacts');
els['maintab-artifacts'].hidden = true;
// The bar shows 0-100; the Artifacts tab sticks out past its end by 50.
els.tabbar = new El('tabbar'); els.tabbar.rect = { left: 0, right: 100 }; els.tabbar.scrollLeft = 0;
els['maintab-artifacts'].rect = { left: 90, right: 150 };
var currentView = { type: 'grid' };
function showView(name) { currentView = { type: name }; did.views.push(name); }
function artLoad(force) { did.loads.push(!!force); }
function pollTick() { did.polls += 1; }
function openUsage() { did.usage += 1; currentView = { type: 'usage' }; }
function loadSettings() { did.settings += 1; }
function cancelRenameInline() {} function closeOverlay() {}
function t(k) { return k; } function setText(el, s) { el.text = s; }
function artReasonKey(r) { return 'reason:' + r; }
function artRow(it) { return { slug: it.slug }; }
var updatesAutoWanted = false;
var L = { code: 'en' };
var art = { data: null, sig: '' };
var mainTab = 'sessions';
"""

_FUNCS = ("markMainTab", "setMainTab", "openArtifactsTab", "leaveArtifactsTab",
          "renderArtifacts", "showGrid")


def _run(steps: str) -> dict:
    """Run *steps* (JavaScript) against the page's tab functions."""
    tabs = re.search(r"var MAIN_TABS = \[[^\]]*\];", APP_JS).group(0)
    # The page's own list of states that show the list (and the tab).
    shown = re.search(r"var ART_SHOWN = \{[^}]*\};", APP_JS).group(0)
    script = (_SHIM + tabs + "\n" + shown + "\n" + "\n".join(_function(f) for f in _FUNCS) + "\n" + steps
              + "\ndid.mainTab = mainTab; did.view = currentView.type;"
              "did.tabHidden = els['maintab-artifacts'].hidden; did.barScroll = els.tabbar.scrollLeft;"
              "did.active = {}; ['sessions','artifacts','usage','settings'].forEach(function (n) {"
              "  did.active[n] = !!document.getElementById('maintab-' + n).cls['is-active']; });"
              "process.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_OK = "art.data = { state: 'ok', owner: true, can_share: true, items: [{ slug: 's1' }] };"


# -- the page's markup ------------------------------------------------------------

def test_four_tabs_in_order_and_the_artifacts_one_starts_hidden():
    bar = SHELL_HTML[SHELL_HTML.index('<nav class="tabbar"'):SHELL_HTML.index("</nav>")]
    ids = re.findall(r'id="maintab-(\w+)"', bar)
    assert ids == ["sessions", "artifacts", "usage", "settings"]
    tab = re.search(r'<button[^>]*id="maintab-artifacts"[^>]*>', bar).group(0)
    assert " hidden" in tab, "the tab waits for the list"
    assert 'data-i18n="ui.artifacts.title"' in bar


def test_the_list_lives_on_its_own_page_not_under_the_sessions():
    assert 'id="art-wrap"' in _section("view-artifacts")
    assert 'id="art-list"' in _section("view-artifacts")
    assert "art-" not in _section("view-grid")
    assert re.search(r'artifacts: \{ section: "view-artifacts", topLevel: true, '
                     r'polls: "grid" \}', APP_JS)


def test_the_tab_polls_as_the_sessions_do():
    # The sessions read notices an expired sign-in or a lost connection and
    # keeps the waiting badge live (review 1); the list is read after it.
    assert re.search(r'artifacts: \{[^}]*polls: "grid" \}', APP_JS)
    body = _function("pollTick")
    grid = body[body.index('if (mode === "grid") {'):]
    assert grid.index('apiFetch("/api/sessions")') < grid.index("renderGrid(data);") \
        < grid.index("artLoad(false);")
    assert ".catch(handleFetchError)" in grid


def test_the_tab_bar_scrolls_sideways_instead_of_breaking_a_label():
    bar = re.search(r"\n  \.tabbar \{([^}]*)\}", CSS).group(1)
    assert "overflow-x: auto;" in bar and "scrollbar-width: none;" in bar
    assert ".tabbar::-webkit-scrollbar { display: none; }" in CSS
    assert ".tabbar-btn { min-width: max-content; padding: 0 6px; }" in CSS
    assert ".tabbar-label { line-height: 18px; text-align: center; white-space: nowrap; }" in CSS
    # Nothing may still wrap a tab's label or its count.
    tab_rules = re.findall(r"\.tabbar-(?:btn|label)\s*\{([^}]*)\}", CSS)
    assert not [r for r in tab_rules if "flex-wrap: wrap" in r or "overflow-wrap" in r]


# -- the tab in node -------------------------------------------------------------

@needs_node
@pytest.mark.parametrize("state", ["hidden", "none", "", "weird"])
def test_no_tab_for_a_list_that_is_not_shown(state):
    # "hidden" is what the server sends a member with nothing shared.
    did = _run(f"art.data = {{ state: '{state}', items: [{{ slug: 's1' }}] }}; renderArtifacts();")
    assert did["tabHidden"] is True


@needs_node
def test_the_tab_shows_exactly_when_the_list_does():
    assert _run("renderArtifacts();")["tabHidden"] is True
    assert _run(_OK + "renderArtifacts();")["tabHidden"] is False
    gone = _run(_OK + "renderArtifacts(); art.data = { state: 'hidden', items: [] }; renderArtifacts();")
    assert gone["tabHidden"] is True


@needs_node
def test_opening_the_tab_shows_its_list_and_reads_it():
    did = _run(_OK + "renderArtifacts(); setMainTab('artifacts');")
    assert did["view"] == "artifacts" and did["mainTab"] == "artifacts"
    assert did["loads"] == [False]
    assert did["active"] == {"sessions": False, "artifacts": True, "usage": False,
                             "settings": False}
    assert did["barScroll"] == 50, "the bar scrolls the chosen tab into sight"


@needs_node
def test_back_from_an_artifact_returns_to_the_tab():
    did = _run(_OK + "renderArtifacts(); setMainTab('artifacts');"
                     "showView('artifact'); showGrid();")
    assert did["view"] == "artifacts" and did["views"][-1] == "artifacts"
    assert did["polls"] == 0, "Back opens the tab; the poll timer reads the sessions"
    share = _run(_OK + "renderArtifacts(); setMainTab('artifacts'); showView('share'); showGrid();")
    assert share["view"] == "artifacts"


@needs_node
def test_back_from_a_session_still_returns_to_sessions():
    did = _run(_OK + "renderArtifacts(); setMainTab('sessions'); showView('detail'); showGrid();")
    assert did["view"] == "grid" and did["mainTab"] == "sessions"


@needs_node
def test_on_the_tab_when_the_list_goes_the_viewer_lands_on_sessions():
    did = _run(_OK + "renderArtifacts(); setMainTab('artifacts');"
                     "art.data = { state: 'hidden', items: [] }; renderArtifacts();")
    assert did["mainTab"] == "sessions" and did["view"] == "grid"
    assert did["active"]["sessions"] is True and did["active"]["artifacts"] is False
    assert did["tabHidden"] is True


@needs_node
def test_on_an_artifact_when_the_list_goes_back_lands_on_sessions():
    # The page on screen stays; only where Back goes changes.
    did = _run(_OK + "renderArtifacts(); setMainTab('artifacts'); showView('artifact');"
                     "art.data = { state: 'hidden', items: [] }; renderArtifacts();")
    assert did["view"] == "artifact" and did["mainTab"] == "sessions"
    back = _run(_OK + "renderArtifacts(); setMainTab('artifacts'); showView('artifact');"
                      "art.data = { state: 'hidden', items: [] }; renderArtifacts(); showGrid();")
    assert back["view"] == "grid"


@needs_node
def test_a_hidden_list_off_the_tab_changes_no_tab():
    did = _run(_OK + "renderArtifacts(); setMainTab('usage');"
                     "art.data = { state: 'hidden', items: [] }; renderArtifacts();")
    assert did["mainTab"] == "usage" and did["view"] == "usage"


def test_a_chat_switch_on_the_tab_stays_on_it():
    body = _function("refreshChatView")
    assert '} else if (mainTab === "artifacts") {' in body
    branch = body[body.index('mainTab === "artifacts"'):]
    assert branch.index("openArtifactsTab();") < branch.index("} else {")
