"""Back returns to where the list was (operator, 2026-12-13: "when we hit
back and it get back to the list, it dont reset scroll to top and instead
remain at the previous point").

A top-level tab remembers its scroll when one of its pages opens (an
artifact, the Share page, a session); Back restores it a frame later,
clamped to the page's length now. A tab switch or a chat switch forgets
it. The page's own functions run in node with a small shim."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from aipager.miniapp.static._app import APP_JS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


def _function(name: str) -> str:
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


_SHIM = """
var did = { scrolls: [], frames: 0 };
var window = { pageYOffset: 0, innerHeight: 700,
  scrollTo: function (x, y) { did.scrolls.push(y); window.pageYOffset = y; },
  requestAnimationFrame: function (f) { did.frames += 1; frames.push(f); } };
var frames = [];
function flush() { var f = frames; frames = []; f.forEach(function (g) { g(); }); }
var document = { documentElement: { scrollHeight: 5000 },
  getElementById: function () { return { classList: { toggle: function () {} } }; } };
var currentView = { type: 'grid' };
function showView(name) { keepTabScroll(name); currentView = { type: name }; }
function cancelRenameInline() {} function closeOverlay() {} function pollTick() {}
function openUsage() { showView('usage'); }
function openArtifactsTab() { showView('artifacts'); }
function markMainTab(n) { mainTab = n; }
function loadSettings() {} var updatesAutoWanted = false;
function artDraw() { did.drawnAt = (did.drawnAt || []).concat([window.pageYOffset]); }
var mainTab = 'sessions';
"""


def _run(steps: str) -> dict:
    views = re.search(r"var VIEWS = \{.*?\n  \};", APP_JS, re.S).group(0)
    keep = re.search(r"var tabScroll = Object\.create\(null\);", APP_JS).group(0)
    script = (_SHIM + views + "\n" + keep + "\n"
              + "\n".join(_function(f) for f in ("keepTabScroll", "restoreTabScroll",
                                                 "showGrid", "setMainTab"))
              + "\n" + steps + "\ndid.y = window.pageYOffset; did.view = currentView.type;"
              "did.kept = tabScroll;"
              "process.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_back_to_the_artifacts_list_returns_to_where_it_was():
    did = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 1234;"
               "showView('artifact'); window.pageYOffset = 0; showGrid(); flush();")
    assert did["view"] == "artifacts" and did["y"] == 1234
    assert did["frames"] == 1, "restored after the page is drawn"


@pytest.mark.parametrize("page", ["artifact", "share"])
def test_both_pages_of_the_artifacts_tab_come_back(page):
    did = _run(f"mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 640;"
               f"showView('{page}'); window.pageYOffset = 0; showGrid(); flush();")
    assert did["y"] == 640


@pytest.mark.parametrize("page", ["detail", "new"])
def test_back_to_the_sessions_returns_to_where_they_were(page):
    did = _run(f"showView('grid'); window.pageYOffset = 900; showView('{page}');"
               "window.pageYOffset = 0; showGrid(); flush();")
    assert did["view"] == "grid" and did["y"] == 900


def test_back_to_settings_from_the_report_page():
    did = _run("mainTab = 'settings'; showView('settings'); window.pageYOffset = 300;"
               "showView('report'); window.pageYOffset = 0; showGrid(); flush();")
    assert did["view"] == "settings" and did["y"] == 300


def test_a_shorter_list_is_scrolled_to_its_end_not_past_it():
    did = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 4000;"
               "showView('artifact'); document.documentElement.scrollHeight = 1500;"
               "showGrid(); flush();")
    assert did["y"] == 800                       # 1500 - 700


def test_a_tab_switch_starts_without_the_old_place():
    did = _run("showView('grid'); window.pageYOffset = 900; showView('detail');"
               "window.pageYOffset = 0; setMainTab('artifacts'); flush();")
    assert did["kept"] == {}, "the tab bar forgot the place"
    assert did["scrolls"] == []


def test_a_place_is_used_once():
    did = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 500;"
               "showView('artifact'); window.pageYOffset = 0; showGrid(); flush();"
               "window.pageYOffset = 0; showView('artifact'); showGrid(); flush();")
    # The second page opened from the top: Back keeps the top.
    assert did["scrolls"] == [500]
    assert did["kept"] == {}, "nothing is left behind after Back"


def test_a_page_left_before_the_frame_is_not_scrolled():
    # Back, then straight into another page before the frame: no jump there.
    did = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 500;"
               "showView('artifact'); window.pageYOffset = 0; showGrid();"
               "showView('artifact'); flush();")
    assert did["scrolls"] == []


def test_switching_between_pages_of_a_tab_keeps_the_tabs_place():
    # A page to a page (artifact -> share) is not leaving a tab.
    mid = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 700;"
               "showView('artifact'); window.pageYOffset = 0; showView('share');")
    assert mid["kept"] == {"artifacts": 700}, "only a tab has a place"
    did = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 700;"
               "showView('artifact'); window.pageYOffset = 0; showView('share'); showGrid(); flush();")
    assert did["y"] == 700


def test_a_chat_switch_forgets_the_places():
    body = _function("resetChatState")
    assert "tabScroll = Object.create(null);" in body
    assert "tabScroll = Object.create(null);" in _function("setMainTab")
    assert "keepTabScroll(name);" in _function("showView")


def test_the_places_are_per_tab():
    did = _run("showView('grid'); window.pageYOffset = 900; showView('detail');"
               "mainTab = 'artifacts'; currentView = { type: 'artifacts' }; window.pageYOffset = 50;"
               "showView('artifact'); showGrid(); flush();")
    assert json.loads(json.dumps(did))["y"] == 50


def test_back_to_the_artifacts_draws_its_cards_in_the_same_frame():
    # The cards are drawn virtually: drawn right after the scroll, at the
    # place it went to (no blank frame); another tab draws none.
    did = _run("mainTab = 'artifacts'; showView('artifacts'); window.pageYOffset = 1234;"
               "showView('artifact'); window.pageYOffset = 0; showGrid(); flush();")
    assert did["drawnAt"] == [1234]
    did = _run("showView('grid'); window.pageYOffset = 900; showView('detail');"
               "window.pageYOffset = 0; showGrid(); flush();")
    assert "drawnAt" not in did
