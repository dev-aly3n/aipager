"""The session page's section order, as served.

The operator's order: header, (waiting beacon / activity), Latest reply,
Settings, Info, Changed files + Timeline, then Session settings. The
Changed files / Timeline disclosures once sat under "Session settings",
which read as if they were settings; they go straight after Info. Nothing
in the page script moves these sections, so the served markup is the
order on screen (the browser black-box suite checks the rendered page).
"""

from __future__ import annotations

from html.parser import HTMLParser

import pytest

from aipager.miniapp.static import SOURCE_INDEX_HTML, index_html

# Each section by an id it carries (the disclosures by their two toggles).
ORDER = [
    "detail-header",
    "detail-waiting",
    "detail-activity",
    "detail-preview",
    "detail-settings",
    "detail-info",
    "tab-diff",
    "tab-timeline",
    "session-settings-title",
    "session-settings-groups",
    "session-settings-readonly",
    "session-settings-reset",
]


class _Ids(HTMLParser):
    """Every id inside #view-detail in document order, each with the ids of
    the elements it is nested in."""

    VOID = {"input", "br", "img", "hr", "meta", "link", "source", "wbr", "use"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str | None] = []
        self.inside = False
        self.depth = 0
        self.found: list[tuple[str, tuple[str | None, ...]]] = []

    def handle_starttag(self, tag, attrs):
        ident = dict(attrs).get("id")
        if ident == "view-detail":
            self.inside, self.depth = True, 0
            return
        if not self.inside or tag in self.VOID:
            return
        if ident:
            self.found.append((ident, tuple(self.stack)))
        self.stack.append(ident)

    def handle_startendtag(self, tag, attrs):
        ident = dict(attrs).get("id")
        if self.inside and ident:
            self.found.append((ident, tuple(self.stack)))

    def handle_endtag(self, tag):
        if not self.inside or tag in self.VOID:
            return
        if not self.stack:
            self.inside = False       # </section> of #view-detail
            return
        self.stack.pop()


def _detail_ids(page: str) -> list[tuple[str, tuple[str | None, ...]]]:
    parser = _Ids()
    parser.feed(page)
    assert parser.found, "no #view-detail in the page"
    return parser.found


PAGES = [
    pytest.param(SOURCE_INDEX_HTML, id="as-written"),
    pytest.param(index_html(), id="served"),
]


@pytest.mark.parametrize("page", PAGES)
def test_session_page_sections_keep_the_operators_order(page):
    ids = [i for i, _ in _detail_ids(page)]
    missing = [i for i in ORDER if i not in ids]
    assert not missing, f"sections missing from #view-detail: {missing}"
    assert [i for i in ids if i in ORDER] == ORDER


@pytest.mark.parametrize("page", PAGES)
def test_changed_files_and_timeline_sit_between_info_and_session_settings(page):
    ids = [i for i, _ in _detail_ids(page)]
    info = ids.index("detail-info")
    title = ids.index("session-settings-title")
    for toggle in ("tab-diff", "tab-timeline", "panel-diff", "panel-timeline"):
        at = ids.index(toggle)
        assert info < at < title, f"{toggle} is not between Info and Session settings"


@pytest.mark.parametrize("page", PAGES)
def test_the_disclosures_are_not_inside_another_section(page):
    """Not nested in the Info card or under the Session settings groups:
    their parent carries no id, and nothing above it inside the page does."""
    nesting = dict(_detail_ids(page))
    for toggle in ("tab-diff", "tab-timeline"):
        assert all(parent is None for parent in nesting[toggle]), nesting[toggle]
