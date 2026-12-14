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
function restoreTabScroll() {}   // tests/test_miniapp_back_scroll.py
function t(k) { return k; } function setText(el, s) { el.text = s; }
function artReasonKey(r) { return 'reason:' + r; }
function artRow(it) { return { slug: it.slug }; }
// The virtual grid gets the items (tests/test_artifacts_virtual_lists.py
// covers how it draws them).
function artGrid(items) { document.getElementById('art-list').kids = items.map(artRow); }
function artDraw() { did.artDraws = (did.artDraws || 0) + 1; }
var updatesAutoWanted = false;
var L = { code: 'en' };
var art = { data: null, sig: '' };
var mainTab = 'sessions';
"""

_FUNCS = ("markMainTab", "setMainTab", "openArtifactsTab", "renderArtifacts", "showGrid")


def _run(steps: str) -> dict:
    """Run *steps* (JavaScript) against the page's tab functions."""
    tabs = re.search(r"var MAIN_TABS = \[[^\]]*\];", APP_JS).group(0)
    # The page's own list of states that show the list (and the tab).
    shown = re.search(r"var ART_SHOWN = \{[^}]*\};", APP_JS).group(0)
    script = (_SHIM + tabs + "\n" + shown + "\n" + "\n".join(_function(f) for f in _FUNCS) + "\n" + steps
              + "\ndid.mainTab = mainTab; did.view = currentView.type;"
              "did.tabHidden = els['maintab-artifacts'].hidden; did.barScroll = els.tabbar.scrollLeft;"
              "did.note = els['art-note'] ? { hidden: els['art-note'].hidden, text: els['art-note'].text } : null;"
              "did.list = els['art-list'] ? { hidden: els['art-list'].hidden, n: els['art-list'].kids.length } : null;"
              "did.share = els['art-share-btn'] ? els['art-share-btn'].hidden : null;"
              "did.retry = els['art-list-retry'] ? els['art-list-retry'].hidden : null;"
              "did.artData = art.data;"
              "did.active = {}; ['sessions','artifacts','usage','settings'].forEach(function (n) {"
              "  did.active[n] = !!document.getElementById('maintab-' + n).cls['is-active']; });"
              "process.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_OK = "art.data = { state: 'ok', owner: true, can_share: true, items: [{ slug: 's1' }] };"


# -- the page's markup ------------------------------------------------------------

def test_four_tabs_in_order_all_in_the_first_paint():
    # Operator, 2026-12-13: "the first look 3 tabs and then after a few
    # sec 4th tab coming into the page". Every tab is in the markup, none
    # waits for an answer, and the script never hides one.
    bar = SHELL_HTML[SHELL_HTML.index('<nav class="tabbar"'):SHELL_HTML.index("</nav>")]
    ids = re.findall(r'id="maintab-(\w+)"', bar)
    assert ids == ["sessions", "artifacts", "usage", "settings"]
    for tab in re.findall(r'<button[^>]*id="maintab-\w+"[^>]*>', bar):
        assert not re.search(r"\shidden(\s|>|=)", tab), tab
    assert 'data-i18n="ui.artifacts.title"' in bar
    assert not re.search(r'getElementById\("maintab-[a-z]+"\)\s*\.hidden\s*=', APP_JS)
    # The list's own box is shown from the start too (its page decides).
    assert re.search(r'<div id="art-wrap" class="shelf art-wrap">', SHELL_HTML)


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
def test_nothing_shared_says_so_and_shows_no_list(state):
    # "hidden" is what the server sends a member with nothing shared; any
    # state the page does not know reads the same (no titles, no Share).
    did = _run(f"art.data = {{ state: '{state}', owner: true, can_share: true,"
               f" items: [{{ slug: 's1' }}] }}; setMainTab('artifacts');")
    assert did["tabHidden"] is False and did["view"] == "artifacts"
    assert did["note"] == {"hidden": False, "text": "ui.artifacts.none_shared"}
    assert did["list"] == {"hidden": True, "n": 0}
    assert did["share"] is True and did["retry"] is True


@needs_node
def test_before_the_first_answer_the_tab_says_it_is_loading():
    did = _run("setMainTab('artifacts');")
    assert did["view"] == "artifacts" and did["tabHidden"] is False
    assert did["note"] == {"hidden": False, "text": "ui.artifacts.list_loading"}
    assert did["list"]["hidden"] is True and did["share"] is True


@needs_node
def test_a_member_whose_list_is_not_ready_is_not_told_nothing_was_shared():
    for state, line in (("loading", "ui.artifacts.list_loading"), ("failed", "ui.artifacts.failed")):
        did = _run(f"art.data = {{ state: '{state}', owner: false, items: [] }}; setMainTab('artifacts');")
        assert did["note"] == {"hidden": False, "text": line}
        assert did["retry"] is True and did["share"] is True


def _load(answer: str, before: str = "") -> dict:
    """artLoad in node with the list request answering *answer* (a JS
    promise expression), after *before* (JavaScript; nothing read yet by
    default)."""
    script = (_SHIM + "var chatList = [];"
              + "function artFetch() { return " + answer + "; }"
              "var ART_LOADING_POLL_MS = 2000, ART_LIST_EVERY_MS = 30000;"
              + re.search(r"var ART_SHOWN = \{[^}]*\};", APP_JS).group(0)
              + re.search(r"var ART_UNANSWERED = \{[^}]*\};", APP_JS).group(0)
              + "\n" + _function("renderArtifacts") + "\n" + _function("artLoad")
              + "\n" + before + "\nartLoad(false); setTimeout(function () {"
              "did.data = art.data; did.note = document.getElementById('art-note').text;"
              "did.retry = document.getElementById('art-list-retry').hidden;"
              "process.stdout.write(JSON.stringify(did)); }, 20);")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
@pytest.mark.parametrize("answer", ["Promise.resolve({ status: 500, data: {} })",
                                    "Promise.reject(new Error('offline'))"],
                         ids=["server-error", "network-error"])
def test_a_list_never_answered_says_so_with_try_again(answer):
    # Review, 2026-12-13: the tab must not say "loading" for ever.
    did = _load(answer)
    assert did["data"]["state"] == "failed" and did["data"]["unanswered"] is True
    assert did["note"] == "ui.artifacts.failed" and did["retry"] is False


def _retry_handler() -> str:
    """The body of the Try again button's click handler."""
    start = APP_JS.index('getElementById("art-list-retry").addEventListener("click", function () {')
    body = APP_JS[APP_JS.index("{", APP_JS.index("function ()", start)) + 1:]
    return body[:body.index("\n  });")]


@needs_node
@pytest.mark.parametrize("answer", ["Promise.resolve({ status: 500, data: {} })",
                                    "Promise.reject(new Error('offline'))"],
                         ids=["server-error", "network-error"])
@pytest.mark.parametrize("owner", [True, False])
def test_a_failed_try_again_says_so_again(answer, owner):
    # Review 2: Try again's placeholder must not turn a second failure
    # into "loading" for ever.
    before = (f"art.data = {{ state: 'failed', owner: {json.dumps(owner)}, items: [] }};"
              + _retry_handler().replace("artLoad(true);", ""))
    did = _load(answer, before=before)
    assert did["data"]["state"] == "failed" and did["data"]["unanswered"] is True
    assert did["note"] == "ui.artifacts.failed" and did["retry"] is False


@needs_node
@pytest.mark.parametrize("owner", [True, False])
def test_try_again_keeps_whose_list_it_is(owner):
    did = _run(f"art.data = {{ state: 'failed', owner: {json.dumps(owner)}, items: [] }};"
               "function artLoad() {}" + _retry_handler())
    assert did["note"]["text"] == "ui.artifacts.list_loading"
    # The owner flag decides Try again and Share; it is not invented.
    assert did["artData"]["owner"] is owner and did["artData"]["retrying"] is True
    assert did["retry"] is True


@needs_node
@pytest.mark.parametrize("answer", ["Promise.resolve({ status: 500, data: {} })",
                                    "Promise.reject(new Error('offline'))"],
                         ids=["server-error", "network-error"])
def test_a_later_failure_keeps_the_list_it_had(answer):
    did = _load(answer, before="art.data = { state: 'ok', owner: true, items: [{ slug: 's1' }] };")
    assert did["data"]["state"] == "ok" and did["data"]["items"] == [{"slug": "s1"}]


@needs_node
def test_the_owners_list_shows_with_share():
    did = _run(_OK + "setMainTab('artifacts');")
    assert did["note"]["hidden"] is True
    assert did["list"] == {"hidden": False, "n": 1} and did["share"] is False


@needs_node
def test_the_list_going_away_leaves_the_tab_and_the_viewer_where_they_are():
    did = _run(_OK + "setMainTab('artifacts');"
                     "art.data = { state: 'hidden', items: [] }; renderArtifacts();")
    assert did["tabHidden"] is False
    assert did["mainTab"] == "artifacts" and did["view"] == "artifacts"
    assert did["note"]["text"] == "ui.artifacts.none_shared" and did["list"]["hidden"] is True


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


def test_a_chat_switch_on_the_tab_stays_on_it():
    body = _function("refreshChatView")
    assert '} else if (mainTab === "artifacts") {' in body
    branch = body[body.index('mainTab === "artifacts"'):]
    assert branch.index("openArtifactsTab();") < branch.index("} else {")


# -- the cards ---------------------------------------------------------------------

def _card(item: dict, owner: bool = True) -> dict:
    """Build a card with artRow in node and report its parts."""
    script = (
        "var did = {};"
        "function El(tag, cls) { this.tag = tag; this.className = cls || ''; this.kids = [];"
        "  this.textContent = ''; this.innerHTML = ''; this.on = {}; this.attrs = {};"
        "  var self = this; this.classList = { add: function (c) { self.className += ' ' + c; } }; }"
        "El.prototype.appendChild = function (k) { this.kids.push(k); };"
        "El.prototype.setAttribute = function (k, v) { this.attrs[k] = v; };"
        "El.prototype.addEventListener = function (n, f) { this.on[n] = f; };"
        "function make(tag, cls) { return new El(tag, cls); }"
        "function icon(n, cls) { return '[' + n + (cls ? ' ' + cls : '') + ']'; }"
        "function plain(s) { return s; } function t(k) { return k; }"
        "function tn(k, n) { return k + ':' + n; } function formatAge() { return 'age'; }"
        "function openArtifact(s) { did.opened = s; }"
        "function openArtActions(s, from, onPage) { did.menu = [s, from.className, onPage]; }"
        + re.search(r"var ART_KIND_ICONS = \{[^}]*\};", APP_JS).group(0) + "\n"
        + _function("artRow") + "\n" + _function("artOwnerActs")
        + f"\nvar cell = artRow({json.dumps(item)}, {json.dumps(owner)});"
        "var c = cell.kids[0]; c.on.click();"
        "did.cell = cell.className;"
        "did.more = cell.kids.length > 1 ? cell.kids[1].attrs['aria-label'] : null;"
        "if (cell.kids.length > 1) { cell.kids[1].on.click(); }"
        "var th = c.kids[0], tx = c.kids[1];"
        "did.cls = c.className; did.thumb = th.className; did.icon = th.innerHTML;"
        "did.thumbHidden = th.attrs['aria-hidden'];"
        "did.badge = th.kids.map(function (k) { return k.className + ' ' + k.innerHTML; });"
        "did.lines = tx.kids.map(function (k) { return k.textContent; });"
        "did.dir = tx.kids[0].attrs.dir;"
        "process.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
@pytest.mark.parametrize("kind,icon", [("page", "web"), ("deck", "deck"), ("doc", "page"),
                                       ("sheet", "sheet"), ("design", "design"),
                                       ("typed", "spark"), ("unknown", "web"), (None, "web")])
def test_a_card_shows_its_kind(kind, icon):
    item = {"slug": "s1", "title": "Report"}
    if kind is not None:
        item["kind"] = kind
    did = _card(item)
    shown = kind if kind in ("page", "deck", "doc", "sheet", "design", "typed") else "page"
    assert did["thumb"] == "art-thumb art-k-" + shown
    assert did["icon"] == f"[{icon} art-kind]"
    assert did["opened"] == "s1" and did["cls"] == "art-card"


@needs_node
def test_a_card_that_opens_only_on_claude_ai_carries_the_badge():
    # Operator: "those that we wont open have an icon showing that".
    did = _card({"slug": "s2", "title": "Plan", "kind": "doc", "outside": True,
                 "updated": 1797000000, "shared": 0})
    assert did["badge"] == ["art-out [open]"]
    # The badge is a picture; its meaning is in the card's text.
    assert did["thumbHidden"] == "true"
    assert did["lines"] == ["Plan", "ui.artifacts.opens_outside", "age"]
    assert did["opened"] == "s2", "a tap still opens the page in the app first"
    plain = _card({"slug": "s3", "title": "Map", "kind": "page", "updated": 1797000000})
    assert plain["badge"] == [] and plain["lines"] == ["Map", "age"]


@needs_node
def test_a_card_says_how_many_it_is_shared_with_to_the_owner_only():
    item = {"slug": "s1", "title": "Report", "shared": 2}
    assert _card(item)["lines"] == ["Report", "ui.artifacts.shared_with:2"]
    assert _card(item, owner=False)["lines"] == ["Report"]
    assert _card(item)["dir"] == "auto"


def test_the_cards_are_a_grid_with_two_line_titles():
    # The rows are drawn virtually: columns as an auto-fill grid of cards at
    # least 128 px wide would have them (tests/test_artifacts_virtual_lists.py).
    grid = re.search(r"\n  \.art-grid \{([^}]*)\}", CSS).group(1)
    assert "position: relative;" in grid
    row = re.search(r"\n  \.art-vrow \{([^}]*)\}", CSS).group(1)
    assert "display: grid;" in row and "gap: var(--s3);" in row
    assert "var ART_CARD_MIN = 128;" in APP_JS and "var ART_GAP = 12;" in APP_JS
    name = re.search(r"\n  \.art-name \{([^}]*)\}", CSS).group(1)
    assert "-webkit-line-clamp: 2;" in name and "overflow: hidden;" in name
    out = re.search(r"\n  \.art-out \{([^}]*)\}", CSS).group(1)
    assert "inset-inline-end:" in out, "the badge sits at the end corner in both directions"
    assert '<div id="art-list" class="art-grid" hidden></div>' in SHELL_HTML
    for sym in ("web", "deck", "page", "sheet", "design", "spark", "open"):
        assert f'<symbol id="i-{sym}"' in SHELL_HTML, sym


def test_the_server_names_each_kind():
    from aipager.artifacts.deck import SLIDES_TYPE
    from aipager.artifacts.service import Item

    def item(**kw):
        return Item(slug="s", title="t", version="v", url="u", **kw)
    assert item().kind == "page"
    assert item(typed=True, mine=True, type_slug=SLIDES_TYPE).kind == "deck"
    assert item(typed=True, type_slug=SLIDES_TYPE).kind == "deck"   # shared to the owner
    assert item(typed=True, type_slug="c8f0b311-af6a-4d22-a07b-61eb818fc35d").kind == "doc"
    assert item(typed=True, type_slug="c8d96734-5e32-4d19-8f44-7bfb7f01b7e0").kind == "sheet"
    assert item(typed=True, type_slug="23336be2-ea67-47fa-abc1-ead8c645a326").kind == "design"
    assert item(typed=True, type_title="Design  System").kind == "design"
    assert item(typed=True, type_title="Docs").kind == "doc"
    assert item(typed=True, type_title="Whiteboards").kind == "typed"
    assert item(typed=True).kind == "typed"


@needs_node
def test_opening_the_tab_draws_its_cards():
    # The cards are drawn virtually and measured only on screen: opening the
    # tab draws them even when the list itself did not change.
    did = _run(_OK + "renderArtifacts(); setMainTab('artifacts');")
    assert did.get("artDraws") == 1
