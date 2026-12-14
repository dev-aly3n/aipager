"""Virtual lists in the Mini App (operator, 2026-12-14: "we should have a
scrolling select box instead of showing every artifact in there. if there
was too many? ... the scrolling list must be virtual list. also for
artifact tab").

The share page's checklists sit in a box of their own that scrolls, with a
search field when they are long, and draw only the rows in sight; ticks
live in the chosen map, so scrolling and searching never lose or add one.
The Artifacts tab draws only the rows of cards near the screen. The page's
functions run in node with small stand-ins; the real page is checked in
Chromium by hand (2,000 made-up artifacts, 300 made-up people)."""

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


def _var(name: str) -> str:
    return re.search(rf"var {name} = [^;]*;", APP_JS).group(0)


_DOM = """
var did = { syncs: 0 };
function El(tag, cls) { this.tag = tag; this.className = cls || ''; this.kids = []; this.attrs = {};
  this.on = {}; this.style = {}; this.hidden = false; this.textContent = ''; this.value = '';
  this.checked = false; this.indeterminate = false; this.disabled = false; this.scrollTop = 0;
  this.parentNode = null; var self = this;
  this.classList = { add: function (c) { self.className += ' ' + c; } }; }
Object.defineProperty(El.prototype, 'innerHTML', {
  get: function () { return ''; },
  set: function (v) { if (v === '') { this.kids.forEach(function (k) { k.parentNode = null; }); this.kids = []; } } });
El.prototype.appendChild = function (k) { this.kids.push(k); k.parentNode = this; return k; };
El.prototype.removeChild = function (k) { var i = this.kids.indexOf(k); if (i < 0) { throw new Error('not a child'); }
  this.kids.splice(i, 1); k.parentNode = null; return k; };
El.prototype.setAttribute = function (k, v) { this.attrs[k] = v; };
El.prototype.addEventListener = function (n, f) { this.on[n] = f; };
var els = {};
var document = { getElementById: function (id) { return els[id] || (els[id] = new El('div')); },
                 createElement: function (tag) { return new El(tag); } };
var window = {};
function make(tag, cls) { return new El(tag, cls); }
function plain(s) { return s; }
function t(k) { return k; }
function tn(k, n) { return k + ':' + n; }
function shareSync() { did.syncs += 1; }
"""


def _node(body: str, *functions: str, prelude: str = "") -> dict:
    script = (_DOM + prelude + "\n".join(_function(f) for f in functions) + "\n" + body
              + "\nprocess.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ---- the window -------------------------------------------------------------------

@pytest.mark.parametrize("args,want", [
    ((0, 52, 0, 312, 4), [0, 0]),              # nothing to draw
    ((10, 0, 0, 312, 4), [0, 0]),              # no row height yet
    ((3, 52, 0, 312, 4), [0, 3]),              # fewer rows than fit
    ((1000, 52, 0, 312, 4), [0, 10]),          # top: 6 in sight + 4 below
    ((1000, 52, 5200, 312, 4), [96, 110]),     # rows 100-105 in sight
    ((1000, 52, 51900, 312, 4), [994, 1000]),  # the end
    ((1000, 52, -300, 312, 4), [0, 5]),        # overscrolled above the top
    ((1000, 52, 99999, 312, 4), [1000, 1000]),  # past the end
    ((1000, 52, 0, -5, 4), [0, 0]),            # a nonsense height draws nothing
])
def test_the_window_holds_the_rows_in_sight_and_a_few_more(args, want):
    did = _node(f"did.r = vRange({', '.join(map(str, args))});", "vRange")
    assert did["r"] == want


@pytest.mark.parametrize("width,cols", [(328, 2), (267, 1), (268, 2), (408, 3), (100, 1), (0, 1)])
def test_columns_follow_the_width_as_an_auto_fill_grid(width, cols):
    did = _node(f"did.c = artColumns({width});", "artColumns",
                prelude=_var("ART_CARD_MIN") + _var("ART_GAP"))
    assert did["c"] == cols


# ---- the search -------------------------------------------------------------------

_ROWS = [{"id": "a", "title": "Quarterly Report"}, {"id": "b", "title": "گزارش فصلی"},
         {"id": "c", "title": "Plan", "sub": "team, ops"}, {"id": "d", "title": "ＷＩＤＥ Ｐｌａｎ"},
         {"id": "e", "title": "İstanbul notes"}]


@pytest.mark.parametrize("query,ids", [
    ("", ["a", "b", "c", "d", "e"]), ("   ", ["a", "b", "c", "d", "e"]),
    ("report", ["a"]), ("REPORT", ["a"]), ("گزارش", ["b"]), ("ops", ["c"]),
    ("wide", ["d"]), ("plan", ["c", "d"]), ("zzz", []), (" plan ", ["c", "d"])],
    ids=["empty", "spaces", "word", "case", "persian", "detail", "width", "two", "none", "trimmed"])
def test_the_search_matches_names_and_details_in_any_script(query, ids):
    did = _node(f"did.ids = pickFilter({json.dumps(_ROWS)}, {json.dumps(query)})"
                ".map(function (r) {{ return r.id; }});", "pickFilter", "pickFold")
    assert did["ids"] == ids


# ---- the checklist ----------------------------------------------------------------

_PICK = ("vRange", "pickFold", "pickFilter", "pickRow", "pickList")
_PICK_VARS = "".join(_var(n) for n in ("PICK_ROW_H", "PICK_ROWS_SHOWN", "PICK_SEARCH_AT",
                                       "V_OVERSCAN")) + "var pickState = Object.create(null);"


def _rows(n):
    """JavaScript that makes *n* made-up rows (a long list is too big for
    the command line)."""
    return ("(function () { var out = []; for (var i = 0; i < " + str(n) + "; i++) {"
            " out.push({ id: 's' + i, title: 'Made-up artifact ' + i, dir: 'auto' }); }"
            " return out; })()")


def _pick(n, body, chosen="{}"):
    return _node(f"var host = document.getElementById('share-what'); host.id = 'share-what';"
                 f"var rows = {_rows(n)}; var chosen = {chosen};"
                 "pickList(host, rows, chosen);"
                 "var parts = {}; host.kids.forEach(function (k) { parts[k.className.split(' ')[0] || k.tag] = k; });"
                 "var box = parts['pick-box'], all = host.kids.filter(function (k) {"
                 "  return k.className.indexOf('pick-all') >= 0; })[0];"
                 "function rowsDrawn() { return box.kids.filter(function (k) { return k.className.indexOf('pick-v') >= 0; }); }"
                 "function titles() { return rowsDrawn().map(function (k) { return k.kids[1].kids[0].textContent; }); }"
                 "function tick(i) { var r = rowsDrawn().filter(function (k) { return k.attrs['aria-posinset'] === String(i + 1); })[0];"
                 "  r.kids[0].checked = !r.kids[0].checked; r.kids[0].on.change(); }"
                 "function search(q) { parts['pick-search'].value = q; parts['pick-search'].on.input(); }"
                 "function scrollTo(y) { box.scrollTop = y; box.on.scroll(); }"
                 + body + "did.chosen = Object.keys(chosen).sort();", *_PICK, prelude=_PICK_VARS)


def test_a_long_list_draws_only_the_rows_in_sight():
    did = _pick(2000, "did.drawn = rowsDrawn().length; did.first = titles()[0];"
                "did.spacer = box.kids[0].style.height; did.box = box.style.height;"
                "did.size = rowsDrawn()[0].attrs['aria-setsize'];"
                "scrollTo(52 * 1000); did.after = titles(); did.drawnAfter = rowsDrawn().length;"
                "did.top = rowsDrawn().map(function (k) { return k.style.top; })[0];")
    assert did["drawn"] == 10 and did["first"] == "Made-up artifact 0"
    assert did["spacer"] == f"{2000 * 52}px" and did["box"] == f"{6 * 52}px"
    assert did["size"] == "2000"
    assert did["drawnAfter"] == 14
    assert did["after"][0] == "Made-up artifact 996" and "Made-up artifact 1005" in did["after"]
    assert did["top"] == f"{996 * 52}px"


def test_a_short_list_shows_every_row_and_no_search():
    did = _pick(3, "did.drawn = rowsDrawn().length; did.search = !!parts['pick-search'];"
                "did.box = box.style.height;")
    assert did == {"syncs": 0, "drawn": 3, "search": False, "box": f"{3 * 52}px",
                   "chosen": []}


def test_ticks_stay_when_their_rows_scroll_away_and_come_back():
    did = _pick(500, "tick(2); scrollTo(52 * 300); scrollTo(0);"
                "did.back = rowsDrawn().filter(function (k) { return k.attrs['aria-posinset'] === '3'; })[0].kids[0].checked;"
                "did.count = parts['pick-count'].textContent;")
    assert did["chosen"] == ["s2"] and did["back"] is True
    assert did["count"] == "ui.share.selected:1"


def test_select_all_ticks_only_what_the_search_shows():
    did = _pick(30, "search('artifact 1'); did.shown = rowsDrawn().length;"
                "all.kids[0].checked = true; all.kids[0].on.change();"
                "search(''); did.allAfter = [all.kids[0].checked, all.kids[0].indeterminate];"
                "did.count = parts['pick-count'].textContent;")
    # "artifact 1" matches 1 and 10-19: eleven rows.
    assert did["shown"] == 10                               # 6 in sight + 4 below
    assert did["chosen"] == sorted(["s1"] + [f"s{i}" for i in range(10, 20)])
    assert did["allAfter"] == [False, True]
    assert did["count"] == "ui.share.selected:11"


def test_untick_all_with_a_search_keeps_the_others():
    chosen = json.dumps({f"s{i}": True for i in range(30)})
    did = _pick(30, "search('artifact 2'); all.kids[0].checked = false; all.kids[0].on.change();",
                chosen=chosen)
    gone = {"s2"} | {f"s{i}" for i in range(20, 30)}
    assert did["chosen"] == sorted(f"s{i}" for i in range(30) if f"s{i}" not in gone)


def test_ticks_survive_a_search_and_its_end():
    did = _pick(40, "tick(5); search('artifact 3'); did.hiddenCount = parts['pick-count'].textContent;"
                "tick(0); search('');"
                "did.count = parts['pick-count'].textContent;")
    # The count is of every tick, also those the search hides.
    assert did["hiddenCount"] == "ui.share.selected:1"
    assert did["chosen"] == ["s3", "s5"] and did["count"] == "ui.share.selected:2"


def test_a_search_with_no_match_says_so_and_select_all_is_off():
    did = _pick(20, "search('nothing like it'); did.none = parts['pick-none'].hidden;"
                "did.box = box.hidden; did.all = [all.kids[0].disabled, all.kids[0].checked];")
    assert did["none"] is False and did["box"] is True and did["all"] == [True, False]


def test_the_search_starts_empty_on_a_new_visit_and_stays_on_a_redraw():
    did = _node("var host = document.getElementById('share-what'); host.id = 'share-what';"
                f"var rows = {_rows(20)}; var chosen = {{}};"
                "pickList(host, rows, chosen);"
                "var s = host.kids[0]; s.value = 'artifact 1'; s.on.input();"
                "pickList(host, rows, chosen); did.kept = host.kids[0].value;"
                "pickState = Object.create(null); pickList(host, rows, chosen);"
                "did.fresh = host.kids[0].value;", *_PICK, prelude=_PICK_VARS)
    assert did["kept"] == "artifact 1" and did["fresh"] == ""


def test_the_count_line_is_hidden_with_nothing_ticked():
    did = _pick(10, "did.hidden = parts['pick-count'].hidden; tick(0); did.after = parts['pick-count'].hidden;")
    assert did["hidden"] is True and did["after"] is False


# ---- the cards ----------------------------------------------------------------------

_GRID = ("vRange", "artColumns", "artCardHeight", "artSetLayout", "artLayout", "artClearRows",
         "artRowOf", "artDraw", "artGrow", "artGrid", "artDrawSoon", "artOnScroll", "artOnFonts",
         "artListen")
_GRID_VARS = (_var("ART_CARD_MIN") + _var("ART_GAP") + _var("ART_OVERSCAN") + _var("ART_PROBES_MAX")
              + "var artV = { items: [], owner: false, cols: 1, rowH: 0, width: 0,"
                " drawn: Object.create(null), frame: 0, keptKey: '', keptH: 0 };"
              "var L = { code: 'en' };"
              "function formatAge(sec) { return Math.floor(sec / 86400) + 'd'; }"
              # A page as a browser keeps it: the list starts 200 px down, the
              # page ends 100 px under it, and a scroll stays within the page.
              "window.pageYOffset = 0; window.innerHeight = 740;"
              "function pageMax() { var h = parseFloat(document.getElementById('art-list').style.height) || 0;"
              "  return Math.max(0, 200 + h + 100 - window.innerHeight); }"
              "window.scrollTo = function (x, y) { window.pageYOffset = Math.max(0, Math.min(pageMax(), y));"
              "  did.scrolled = window.pageYOffset; };"
              "var currentView = { type: 'artifacts' };"
              "var probed = [];"
              "function artRow(it) { var c = new El('div', 'art-cell'); c.slug = it.slug;"
              "  if (it.slug === 'probe') { probed.push(it); }"
              "  c.offsetHeight = it.slug === 'probe' ? 200 + (it.shared ? 20 : 0) + (it.outside ? 20 : 0) : 0;"
              "  c.card = { scrollHeight: (window.tall && window.tall[it.slug]) || window.cardDefault || 200 };"
              "  return c; }"
              "El.prototype.querySelectorAll = function (sel) { return sel === '.art-card'"
              "  ? this.kids.map(function (c) { return c.card; }) : []; };")


def _grid(n, body, width=328, top=200, height=740, body_prelude=""):
    # *top*: where the list starts on screen (the page scrolled 200 - top).
    # Every card has a share count and opens outside: 240 px tall.
    items = ("(function () { var out = []; for (var i = 0; i < " + str(n) + "; i++) {"
             " out.push({ slug: 'a' + i, title: 'Made-up ' + i, shared: 1, outside: true }); }"
             " return out; })()")
    return _node(f"var list = document.getElementById('art-list'); list.clientWidth = {width};"
                 f"window.pageYOffset = {200 - top};"
                 "list.getBoundingClientRect = function () { return { top: 200 - window.pageYOffset }; };"
                 # A shorter list pulls the page up by itself, as a browser does.
                 "var heightNow = ''; Object.defineProperty(list.style, 'height', {"
                 "  get: function () { return heightNow; },"
                 "  set: function (v) { heightNow = v; window.pageYOffset = Math.min(window.pageYOffset, pageMax()); } });"
                 f"window.innerHeight = {height};" + body_prelude +
                 "function rows() { return list.kids.map(function (r) { return r; }); }"
                 "function shown() { var out = []; rows().forEach(function (r) {"
                 "  r.kids.forEach(function (c) { out.push(c.slug); }); }); return out; }"
                 f"artGrid({items}, true);" + body, *_GRID, prelude=_GRID_VARS)


def test_the_grid_draws_only_the_rows_near_the_screen():
    did = _grid(2000, "did.rows = rows().length; did.first = shown()[0];"
                "did.height = list.style.height; did.rowH = artV.rowH; did.cols = artV.cols;"
                "did.size = rows()[0].kids[0].attrs['aria-setsize'];"
                "did.cells = shown().length;")
    # 2 columns, the tallest card is 240 px: rows 252 px apart. In sight
    # from 0 to 540 px of the list: rows 0-2, then 3 more.
    assert did["cols"] == 2 and did["rowH"] == 240
    assert did["height"] == f"{1000 * 252 - 12}px"
    assert did["rows"] == 6 and did["cells"] == 12 and did["first"] == "a0"
    assert did["size"] == "2000"


def test_scrolling_draws_the_rows_in_sight_and_drops_the_rest():
    did = _grid(2000, "window.pageYOffset = 200 - (-252 * 500); artDraw();"
                "did.rows = rows().map(function (r) { return r.style.top; });"
                "did.first = shown()[0]; did.pos = rows()[0].kids[0].attrs['aria-posinset'];")
    assert did["rows"][0] == f"{497 * 252}px" and len(did["rows"]) == 9
    assert did["first"] == "a994" and did["pos"] == "995"


def test_rows_already_drawn_are_kept_not_redrawn():
    did = _grid(100, "var a = rows()[1]; window.pageYOffset = 200 - (-252); artDraw(); did.same = rows().indexOf(a) >= 0;")
    assert did["same"] is True


def test_a_new_width_measures_again_and_redraws():
    did = _grid(100, "list.clientWidth = 900; artDraw(); did.cols = artV.cols;"
                "did.perRow = rows()[0].kids.length; did.tmpl = rows()[0].style.gridTemplateColumns;")
    assert did["cols"] == 6 and did["perRow"] == 6
    assert did["tmpl"] == "repeat(6, minmax(0, 1fr))"


def test_off_screen_the_grid_waits_to_be_measured():
    did = _grid(100, "", width=0)
    assert did["syncs"] == 0
    did = _grid(100, "did.rows = rows().length;", width=0)
    assert did["rows"] == 0


def test_another_view_draws_nothing():
    did = _grid(100, "artClearRows(); currentView = { type: 'grid' }; artDraw(); did.rows = rows().length;")
    assert did["rows"] == 0


def test_the_last_row_may_be_short():
    did = _grid(5, "did.perRow = rows().map(function (r) { return r.kids.length; });"
                "did.height = list.style.height;")
    assert did["perRow"] == [2, 2, 1] and did["height"] == f"{3 * 252 - 12}px"


def test_the_card_height_is_the_tallest_probe_and_the_probes_go():
    did = _grid(4, "did.rowH = artV.rowH; did.left = list.kids.filter(function (k) {"
                "  return k.className === 'art-cell'; }).length;")
    assert did["rowH"] == 240 and did["left"] == 0


def test_no_items_draw_nothing_and_clear_the_height():
    did = _grid(0, "did.height = list.style.height; did.rows = rows().length;")
    assert did["height"] == "" and did["rows"] == 0



def test_one_hidden_card_is_measured_for_each_kind_of_card():
    # Each different set of lines under a title (share count, where it
    # opens, age as shown) gets its own hidden card; the tallest wins.
    did = _node("var list = document.getElementById('art-list'); list.clientWidth = 328;"
                "list.getBoundingClientRect = function () { return { top: 200 }; };"
                "window.innerHeight = 740; var now = Date.now() / 1000;"
                "artGrid([{ slug: 'a', shared: 3, updated: now - 86400 },"
                " { slug: 'b', shared: 3, updated: now - 86400 },"
                " { slug: 'c', shared: 21, updated: now - 86400 },"
                " { slug: 'f', shared: 3, outside: true, updated: now - 86400 },"
                " { slug: 'd', outside: true, updated: now - 40 * 86400 },"
                " { slug: 'e' }], true);"
                "did.probes = probed.map(function (p) { return [p.shared || 0, !!p.outside]; });"
                "did.rowH = artV.rowH;", *_GRID, prelude=_GRID_VARS)
    assert did["probes"] == [[3, False], [21, False], [3, True], [0, True], [0, False]]
    assert did["rowH"] == 240


def test_a_viewer_who_is_not_the_owner_is_not_measured_by_share_counts():
    did = _node("var list = document.getElementById('art-list'); list.clientWidth = 328;"
                "list.getBoundingClientRect = function () { return { top: 200 }; };"
                "window.innerHeight = 740;"
                "artGrid([{ slug: 'a', shared: 3 }, { slug: 'b', shared: 21 }], false);"
                "did.n = probed.length;", *_GRID, prelude=_GRID_VARS)
    assert did["n"] == 1


def test_a_card_taller_than_the_row_grows_every_row():
    did = _grid(100, "did.before = artV.rowH;", body_prelude="window.tall = { a7: 268 };")
    assert did["before"] == 268


def test_rows_only_grow():
    did = _grid(100, "window.tall = { a7: 100 }; artV.width = 0; artDraw(); did.h = artV.rowH;")
    assert did["h"] == 240


def test_only_newly_drawn_rows_are_read():
    did = _grid(100, "var reads = 0; El.prototype.querySelectorAll = function () { reads += 1; return []; };"
                "artDraw(); did.reads = reads;")
    assert did["reads"] == 0, "rows already on screen are not read again"


def test_scrolling_draws_once_per_frame_and_only_on_the_tab():
    did = _grid(100, "var frames = []; window.requestAnimationFrame = function (f) { frames.push(f); return 1; };"
                "artOnScroll(); artOnScroll(); artOnScroll(); did.queued = frames.length;"
                "frames[0](); artOnScroll(); did.after = frames.length;"
                "currentView = { type: 'grid' }; artV.frame = 0; artOnScroll(); did.offTab = frames.length;")
    assert did["queued"] == 1 and did["after"] == 2 and did["offTab"] == 2


def test_a_late_font_measures_again():
    did = _grid(100, "window.tall = { a1: 300 }; window.requestAnimationFrame = null; artOnFonts();"
                "did.h = artV.rowH;")
    assert did["h"] == 300



def test_a_new_share_visit_starts_with_no_search():
    did = _node("var pickState = { 'share-what': { q: 'old' } };"
                "var shr = { data: null, what: {}, who: {}, open: {}, seq: 0, busy: false };"
                "function shareStatus() {} function showView(v) { did.view = v; }"
                "function artFetch() { return { then: function () {} }; }"
                "openShare(); did.state = Object.keys(pickState);", "openShare")
    assert did["state"] == [] and did["view"] == "share"


@pytest.mark.parametrize("chosen,rows,key,want", [
    ({"s1": True, "s2": True}, [{"slug": "s1"}, {"slug": "s3"}], "slug", ["s1"]),
    ({"111": True}, [{"id": 111}, {"id": "222"}], "id", ["111"]),
    ({"s1": True}, None, "slug", []),
    ({}, [{"slug": "s1"}], "slug", []),
    ({"toString": True}, [{"slug": "s1"}], "slug", []),
], ids=["gone-row", "numeric-id", "no-rows", "nothing-ticked", "proto-key"])
def test_share_sends_only_ticks_of_rows_still_listed(chosen, rows, key, want):
    did = _node(f"did.out = shareTicked({json.dumps(chosen)}, {json.dumps(rows)}, {json.dumps(key)});",
                "shareTicked")
    assert did["out"] == want



def test_a_grown_height_is_kept_when_the_list_is_read_again():
    # The every-minute list read must not shrink the rows back.
    did = _grid(100, "did.grown = artV.rowH; window.tall = {};"
                "artGrid(artV.items.slice(), true); did.after = artV.rowH;",
                body_prelude="window.tall = { a7: 268 };")
    assert did["grown"] == 268 and did["after"] == 268


def test_a_font_may_measure_smaller():
    did = _grid(100, "window.tall = {}; window.requestAnimationFrame = null; artOnFonts();"
                "did.h = artV.rowH;", body_prelude="window.tall = { a7: 268 };")
    assert did["h"] == 240


def test_growing_keeps_the_card_at_the_top_of_the_screen_in_place():
    # 500 rows of 252 px scrolled past; they grow to 280: the page moves
    # by what the rows above grew.
    did = _grid(2000, "did.before = did.scrolled || 0;"
                "window.tall = { a1000: 268 }; window.pageYOffset = 200 - (-252 * 500); artDraw(); did.moved = did.scrolled;"
                "did.h = artV.rowH;")
    assert did["before"] == 0 and did["h"] == 268
    assert did["moved"] == 200 + 252 * 500 + 500 * 28, "row 500 at the top as before"


def test_a_new_width_keeps_the_first_card_in_sight():
    # 2 columns to 6: the card at the top (item 1000) is now on row 166.
    did = _grid(2000, "window.pageYOffset = 200 - (-252 * 500); artDraw(); list.clientWidth = 900; artDraw();"
                "did.moved = did.scrolled;")
    assert did["moved"] == 200 + 166 * 252, "row 166 (items 996-1001) at the top"


def test_no_move_above_the_list():
    did = _grid(100, "window.tall = { a1: 268 }; artV.width = 0; artDraw(); did.moved = did.scrolled || 0;")
    assert did["moved"] == 0


def test_the_card_border_counts_when_growing():
    did = _grid(100, "El.prototype.querySelectorAll = function () { return [{ scrollHeight: 260,"
                " offsetHeight: 262, clientHeight: 260 }]; }; window.pageYOffset = 200 - (-252 * 10); artDraw();"
                "did.h = artV.rowH;")
    assert did["h"] == 262


def test_the_cards_listen_to_scroll_resize_and_fonts():
    did = _node("var heard = []; window.addEventListener = function (n, f, o) {"
                "  heard.push([n, f === artOnScroll, !!(o && o.passive)]); };"
                "document.fonts = { addEventListener: function (n, f) { heard.push([n, f === artOnFonts, false]); } };"
                "artListen(); did.heard = heard;", *_GRID, prelude=_GRID_VARS)
    assert did["heard"] == [["scroll", True, True], ["resize", True, False],
                            ["loadingdone", True, False]]
    assert "\n  artListen();\n" in APP_JS, "set up once, when the page starts"


def test_share_and_its_button_use_only_ticks_of_rows_still_listed():
    did = _node("var shr = { busy: false, data: { artifacts: [{ slug: 's1' }], people: [{ id: '222' }] },"
                "  what: { s1: true, gone: true }, who: { '222': true, '999': true } };"
                "function sharePost(b) { did.sent = b; }"
                "var btn = document.getElementById('share-go');"
                "shareGo(); shareSync(); did.disabled = btn.disabled;"
                "shr.what = { gone: true }; shareSync(); did.onlyGone = btn.disabled;",
                "shareTicked", "shareGo", "shareSync")
    assert did["sent"] == {"add": {"people": ["222"], "slugs": ["s1"]}}
    assert did["disabled"] is False and did["onlyGone"] is True



def _top_item(js_after):
    """Scroll to row *r0*, change the layout with *js_after*, and report
    which item is at the top of the screen before and after."""
    return ("function topItem() { var y = window.pageYOffset - 200;"
            "  return Math.floor(y / (artV.rowH + ART_GAP)) * artV.cols; }"
            "did.before = topItem();" + js_after + "did.after = topItem();")


@pytest.mark.parametrize("fraction", [0.3, 0.6, 0.75, 0.95])
def test_turning_the_phone_keeps_the_card_at_the_top(fraction):
    # 2 columns become 5: the list gets much shorter, and a far-down place
    # must not be pulled to the top of the list (review 3).
    row = int(1000 * fraction)
    did = _grid(2000, f"window.pageYOffset = 200 + 252 * {row}; artDraw();"
                + _top_item("list.clientWidth = 700; artDraw();"))
    assert did["before"] == row * 2
    assert abs(did["after"] - did["before"]) < 5, did


def test_a_shorter_card_near_the_end_keeps_the_card_at_the_top():
    did = _grid(2000, "window.pageYOffset = 200 + 252 * 990; artDraw(); did.before = 990 * 2;"
                "artV.keptKey = ''; window.tall = {}; window.cardDefault = 170;"
                "artRow = (function (orig) { return function (it) { var c = orig(it);"
                "  if (it.slug === 'probe') { c.offsetHeight = 180; } return c; }; })(artRow);"
                "artV.width = 0; artDraw();"
                "did.after = Math.floor((window.pageYOffset - 200) / (artV.rowH + ART_GAP)) * artV.cols;"
                "did.h = artV.rowH;")
    assert did["h"] == 180 and abs(did["after"] - did["before"]) <= 2, did


def test_a_top_in_the_gap_stays_in_the_gap():
    # The screen's top 6 px into the 12 px gap under row 500.
    did = _grid(2000, "window.tall = { a1002: 300 }; window.pageYOffset = 200 + 252 * 500 + 246;"
                "artDraw();"
                "did.y = window.pageYOffset; did.h = artV.rowH;")
    assert did["h"] == 300
    assert did["y"] == 200 + 312 * 500 + 300 + 6


def test_the_minutes_redraw_measures_only_new_kinds_of_card():
    did = _grid(100, "var before = probed.length; artGrid(artV.items.slice(), true);"
                "did.again = probed.length - before;"
                "artGrid(artV.items.concat([{ slug: 'n', shared: 7, outside: true }]), true);"
                "did.newKind = probed.length - before;")
    assert did["again"] == 0 and did["newKind"] == 1


def test_share_listens_to_its_button():
    assert 'document.getElementById("share-go").addEventListener("click", shareGo);' in APP_JS



def test_the_share_box_hands_the_scroll_on_to_the_page_at_its_ends():
    # Operator, 2026-12-14: "when we reach to the end of scrolling select,
    # more scroll in that direction should scroll the page".
    from aipager.miniapp.static._styles import CSS
    box = re.search(r"\n  \.pick-box \{([^}]*)\}", CSS).group(1)
    assert "overflow-y: auto;" in box and "overscroll-behavior" not in box
