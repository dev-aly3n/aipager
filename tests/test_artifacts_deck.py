"""aipager.artifacts.deck: a Slides deck read in parts through the
connector and drawn as one page. The helper is a fake answering like the
connector did in a read-only look at a real deck (2026-12-13): list_files
with the deck's own files and the type's, read_file by ``paths`` (one
base64 resource per file) or by ``path`` (text between the untrusted
tags), read_asset (an SVG as tagged text, a JPEG as a base64 resource)."""

from __future__ import annotations

import base64
import hashlib
import json
import re

import pytest

from aipager.artifacts import deck as dk
from aipager.artifacts import service as sv

SLUG = "d1"
TAG = "untrusted-document-0123456789ab"
SVG_ID = "a" * 32
JPG_ID = "b" * 32
FONT_ID = "c" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
JPG = b"\xff\xd8\xff\xe0jpeg-bytes"
FONT = b"wOF2font"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _index(**extra) -> dict:
    return {"v": 5, "lists": "css", "format": {"v": 1, "shared": ["deck.css"]},
            "title": "Deck", "order": ["one", "two", "../evil", "missing"],
            "faces": {"body": {"family": "Inter",
                               "href": "https://fonts.googleapis.com/css2?family=Inter:wght@400;600"},
                      "brand": {"family": "Brand Sans", "src": f"/_blob/{FONT_ID}"}},
            **extra}


def _files(index: dict | None = None) -> dict[str, bytes]:
    return {
        "project/deck.json": json.dumps(index if index is not None else _index()).encode(),
        "project/deck.css": b".title { color: navy } /* </style><script>x()</script> */",
        "project/slides/one.html": (f'<section id="one"><h1 class="title">One</h1>'
                                    f'<img src="/_blob/{SVG_ID}"><aside>notes</aside></section>').encode(),
        "project/slides/two.html": (f'<section id="two"><img src="_blob/{JPG_ID}">'
                                    f'<x-shape kind="ellipse"></x-shape></section>').encode(),
    }


class FakeDeckHelper:
    def __init__(self, files: dict[str, bytes] | None = None):
        self.files = files if files is not None else _files()
        self.calls: list[tuple[str, dict]] = []
        self.paths_blocks = True           # read_file by paths answers resources
        self.bad_sha: set[str] = set()     # paths whose resource bytes are wrong
        self.assets = {SVG_ID: ("image/svg+xml", SVG), JPG_ID: ("image/jpeg", JPG),
                       FONT_ID: ("font/woff2", FONT)}
        self.asset_extra: dict[str, dict] = {}
        self.raise_on: dict[str, Exception] = {}
        self.path_text: dict[str, str] = {}      # what a read by path answers instead
        self.path_parts: dict[str, list[str]] = {}   # a read by path in parts
        self.extra_blocks: list[dict] = []

    def _list(self) -> str:
        own = [{"path": p, "size": len(b), "content_type": "text/plain", "sha256": _sha(b)}
               for p, b in self.files.items()]
        typ = [{"path": "index.html", "size": 47000, "content_type": "text/html",
                "sha256": "0" * 64, "of_type": True},
               {"path": "project/ds/ref.css", "size": 10, "ref": "x"}]
        return "Authorship notice.\n" + json.dumps(
            {"note": "n", "files": own + typ, "slug": SLUG, "version": "v7#x"})

    async def call(self, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        if tool in self.raise_on:
            raise self.raise_on[tool]
        if tool == "list_files":
            return self._list()
        if tool == "read_file":
            path = arguments["path"]
            if path in self.path_parts:
                parts = self.path_parts[path]
                i = arguments.get("offset", 0)
                summary = {"path": path, **({"next_offset": i + 1} if i + 1 < len(parts) else {})}
                return json.dumps(summary) + f"<{TAG}>{parts[i]}</{TAG}>"
            body = self.path_text.get(path, self.files[path].decode())
            summary = {"path": path, "owned_by_user": True, "version": "v7"}
            return json.dumps(summary) + f"<{TAG}>{body}</{TAG}>reminder"
        raise AssertionError(tool)

    async def call_blocks(self, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        if tool in self.raise_on:
            raise self.raise_on[tool]
        if tool == "read_file":
            paths = arguments["paths"]
            summary = {"files": [{"uri": f"artifact://{SLUG}/{p}", "path": p} for p in paths]}
            blocks = []
            if self.paths_blocks:
                for p in paths:
                    data = b"tampered" if p in self.bad_sha else self.files[p]
                    blocks.append({"type": "resource", "resource": {
                        "uri": f"artifact://{SLUG}/{p}", "mimeType": "text/plain",
                        "blob": base64.b64encode(data).decode()}})
            return json.dumps(summary), self.extra_blocks + blocks
        if tool == "read_asset":
            mime, data = self.assets[arguments["id"]]
            summary = {"content_type": mime, "opaque_id": arguments["id"],
                       "sha256": _sha(data), "size_bytes": len(data),
                       **self.asset_extra.get(arguments["id"], {})}
            if mime == "image/svg+xml":
                return json.dumps(summary) + f"<{TAG}>{data.decode()}</{TAG}>", []
            return json.dumps(summary), [{"type": "resource", "resource": {
                "uri": f"artifact-asset://{SLUG}/{arguments['id']}", "mimeType": mime,
                "blob": base64.b64encode(data).decode()}}]
        raise AssertionError(tool)

    def tools(self):
        return [c[0] for c in self.calls]


def _read(helper, limit=8 * 1024 * 1024):
    import asyncio
    return asyncio.run(dk.read(helper, SLUG, limit=limit))


# ---- reading ----------------------------------------------------------------------------

def test_list_files_keeps_only_the_decks_own_files():
    version, own = dk.parse_files(FakeDeckHelper()._list())
    assert version == "v7"
    assert sorted(own) == ["project/deck.css", "project/deck.json",
                           "project/slides/one.html", "project/slides/two.html"]


@pytest.mark.parametrize("path", ["../x", "project/../x", "index.html", 5])
def test_list_files_refuses_paths_outside_project(path):
    text = json.dumps({"files": [{"path": path, "size": 1, "sha256": "0" * 64}]})
    assert dk.parse_files(text)[1] == {}


def test_list_files_without_files_is_a_deck_error():
    with pytest.raises(dk.DeckError):
        dk.parse_files('{"note": "This artifact is a Claude Sheet"}')


def test_a_deck_is_read_in_three_calls_and_one_per_picture():
    helper = FakeDeckHelper()
    deck = _read(helper)
    assert helper.tools() == ["list_files", "read_file", "read_file",
                              "read_asset", "read_asset", "read_asset"]
    # The slides in deck.json's order; a bad id and a missing file are left out.
    assert [s for s, _h in deck.slides] == ["one", "two"]
    assert helper.calls[2][1]["paths"] == ["project/slides/one.html",
                                           "project/slides/two.html", "project/deck.css"]
    assert set(deck.assets) == {SVG_ID, JPG_ID, FONT_ID}
    assert deck.assets[SVG_ID] == ("image/svg+xml", SVG)
    assert deck.assets[JPG_ID] == ("image/jpeg", JPG)
    assert deck.version == "v7"


def test_a_file_whose_bytes_do_not_match_is_read_again_by_path():
    helper = FakeDeckHelper()
    helper.bad_sha = {"project/slides/two.html"}
    deck = _read(helper)
    assert ("read_file", {"slug": SLUG, "path": "project/slides/two.html"}) in helper.calls
    assert "tampered" not in dict(deck.slides)["two"]


def test_paths_with_no_file_blocks_fall_back_to_one_read_per_file():
    helper = FakeDeckHelper()
    helper.paths_blocks = False
    deck = _read(helper)
    assert [s for s, _h in deck.slides] == ["one", "two"]
    by_path = [c[1]["path"] for c in helper.calls if c[0] == "read_file" and "path" in c[1]]
    assert by_path == ["project/deck.json", "project/slides/one.html",
                       "project/slides/two.html", "project/deck.css"]


def test_an_inline_deck_reads_no_css():
    index = _index()
    del index["format"]
    helper = FakeDeckHelper(_files(index))
    deck = _read(helper)
    assert deck.css == "" and "project/deck.css" not in helper.calls[2][1]["paths"]


@pytest.mark.parametrize("files, reason", [
    ({}, "no_index"),
    ({"project/deck.json": b"not json"}, "index_json"),
    ({"project/deck.json": b"[1]"}, "index_json"),
    ({"project/deck.json": b'{"v": 5}'}, "no_order"),
    ({"project/deck.json": b'{"order": ["gone"]}'}, "no_slides"),
], ids=["no-index", "bad-json", "not-object", "no-order", "no-slides"])
def test_a_deck_that_cannot_be_drawn_says_why(files, reason):
    with pytest.raises(dk.DeckError) as e:
        _read(FakeDeckHelper(files))
    assert e.value.reason == reason


def test_a_deck_past_the_limit_is_too_big():
    with pytest.raises(dk.TooBig):
        _read(FakeDeckHelper(), limit=100)


@pytest.mark.parametrize("extra", [
    {"sha256": "0" * 64}, {"next_byte_offset": 4096}, {"content_type": "text/html"}],
    ids=["bad-sha", "in-parts", "not-a-picture"])
def test_a_picture_that_cannot_be_trusted_or_read_whole_is_left_out(extra):
    helper = FakeDeckHelper()
    helper.asset_extra = {JPG_ID: extra}
    assert JPG_ID not in _read(helper).assets


# ---- drawing -----------------------------------------------------------------------------

def test_the_page_inlines_pictures_and_fonts_and_keeps_the_slides_in_order():
    deck = _read(FakeDeckHelper())
    html, partial = dk.build(deck, title="Q4 <plan>")
    page = html.decode()
    assert page.startswith("<!doctype html>")
    assert "<title>Q4 &lt;plan&gt;</title>" in page
    assert page.index('id="one"') < page.index('id="two"')
    assert "/_blob/" not in page and "_blob/" not in page
    assert "data:image/svg+xml;base64," + base64.b64encode(SVG).decode() in page
    assert "data:image/jpeg;base64," + base64.b64encode(JPG).decode() in page
    assert ('@font-face { font-family: "Brand Sans"; src: url("data:font/woff2;base64,'
            + base64.b64encode(FONT).decode() + '") }') in page
    assert ('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
            'family=Inter:wght@400;600">') in page
    assert "width: 1920px !important" in page
    assert partial is True                      # an x-shape draws only on claude.ai


def test_the_decks_css_cannot_end_its_style_early():
    page = dk.build(_read(FakeDeckHelper()), title="t")[0].decode()
    assert "</style><script>x()" not in page and "<\\/style><script>x()" in page


def test_a_4_3_deck_is_1440_wide_and_plain_slides_are_whole():
    deck = _read(FakeDeckHelper())
    deck.index["size"] = "4:3"
    deck.slides = deck.slides[:1]
    html, partial = dk.build(deck, title="t")
    assert b"width: 1440px !important" in html and b"(1440);" in html
    assert partial is False


@pytest.mark.parametrize("face", [
    {"family": "X", "href": "https://evil.example/css2?family=X"},
    {"family": "X", "href": "https://fonts.googleapis.com/css2?family=X\"><script>"},
    {"family": "X\"; } body { x", "src": f"/_blob/{FONT_ID}"},
    {"family": "X", "src": "https://evil.example/font.woff2"},
], ids=["other-host", "quote-break", "bad-family", "remote-src"])
def test_a_font_that_is_not_google_fonts_or_an_own_file_is_left_out(face):
    deck = _read(FakeDeckHelper())
    deck.index["faces"] = {"f": face}
    page = dk.build(deck, title="t")[0].decode()
    assert "evil.example" not in page and "<script>\"" not in page
    assert "@font-face" not in page and "fonts.googleapis.com" not in page


def test_an_unread_picture_keeps_its_address_which_the_page_cannot_load():
    deck = _read(FakeDeckHelper())
    del deck.assets[SVG_ID]
    page = dk.build(deck, title="t")[0].decode()
    assert f"/_blob/{SVG_ID}" in page


# ---- the service ---------------------------------------------------------------------------

class DeckServiceHelper(FakeDeckHelper):
    """list_artifacts / get_artifact too, for the service."""

    def __init__(self, rel="mine", type_slug=dk.SLIDES_TYPE):
        super().__init__()
        self.rel, self.type_slug = rel, type_slug

    async def call(self, tool, arguments):
        if tool == "list_artifacts":
            self.calls.append((tool, dict(arguments)))
            return json.dumps({"artifacts": [{
                "slug": SLUG, "title": "Deck", "version": "v7", "rel": self.rel,
                "made_from_type": True, "type_slug": self.type_slug,
                "url": f"https://claude.ai/artifact/{SLUG}"}]})
        if tool == "get_artifact":
            self.calls.append((tool, dict(arguments)))
            return json.dumps({"slug": SLUG, "version": "v7"})
        if tool == "read_artifact":
            raise AssertionError("a deck is never read with read_artifact")
        return await super().call(tool, arguments)


def test_the_owners_deck_opens_in_the_app_and_is_kept_by_version(run_async):
    helper = DeckServiceHelper()
    svc = sv.ArtifactService(helper)
    item = run_async(svc.listing()).items[0]
    assert item.deck and not item.outside and item.shareable
    opened = run_async(svc.open(SLUG, owner=True, person=111))
    assert opened.status == "ok" and b'id="two"' in opened.page.html
    assert opened.page.partial is True and opened.page.version == "v7"
    reads = helper.tools().count("list_files")
    assert run_async(svc.open(SLUG, owner=True, person=111)).status == "ok"
    assert helper.tools().count("list_files") == reads       # kept: not read again


@pytest.mark.parametrize("rel, type_slug", [
    ("shared", dk.SLIDES_TYPE),                # served to its owner only
    ("mine", "c8f0b311-0000-0000-0000-000000000000"),   # a Doc
], ids=["shared-deck", "doc"])
def test_other_typed_artifacts_still_open_on_claude_ai(run_async, rel, type_slug):
    helper = DeckServiceHelper(rel=rel, type_slug=type_slug)
    svc = sv.ArtifactService(helper)
    item = run_async(svc.listing()).items[0]
    assert item.outside and not item.deck and not item.shareable
    opened = run_async(svc.open(SLUG, owner=True, person=111))
    assert (opened.status, opened.url) == ("opens_outside", f"https://claude.ai/artifact/{SLUG}")
    assert helper.tools() == ["list_artifacts"]


def test_a_deck_that_cannot_be_drawn_opens_on_claude_ai(run_async, caplog):
    helper = DeckServiceHelper()
    helper.files = {}
    svc = sv.ArtifactService(helper)
    run_async(svc.listing())
    with caplog.at_level("INFO", logger="aipager.artifacts.service"):
        opened = run_async(svc.open(SLUG, owner=True, person=111))
    assert (opened.status, opened.url) == ("opens_outside", f"https://claude.ai/artifact/{SLUG}")
    assert any("deck not drawn (no_index)" in r.getMessage() for r in caplog.records)


def test_a_deck_too_big_says_so(run_async, monkeypatch):
    monkeypatch.setattr(sv, "PAGE_LIMIT", 50)
    svc = sv.ArtifactService(DeckServiceHelper())
    run_async(svc.listing())
    assert run_async(svc.open(SLUG, owner=True, person=111)).status == "too_big"


def test_a_slide_file_the_order_leaves_out_comes_last():
    files = _files()
    files["project/slides/extra.html"] = b'<section id="extra">x</section>'
    deck = _read(FakeDeckHelper(files))
    assert [s for s, _h in deck.slides] == ["one", "two", "extra"]


def test_inline_decks_and_flat_slides_size_boxes_with_padding_in():
    deck = _read(FakeDeckHelper())
    page = dk.build(deck, title="t")[0].decode()
    assert "section[data-flat], section[data-flat] * { box-sizing: border-box }" in page
    assert "body > section, body > section * { box-sizing: border-box }" not in page
    del deck.index["format"]
    page = dk.build(deck, title="t")[0].decode()
    assert "body > section, body > section * { box-sizing: border-box }" in page


def test_a_file_from_the_type_is_never_the_decks_own_even_under_project():
    text = json.dumps({"files": [{"path": "project/slides/x.html", "size": 1,
                                  "sha256": "0" * 64, "of_type": True}]})
    assert dk.parse_files(text)[1] == {}


def test_an_order_id_that_is_not_a_slide_id_is_never_read():
    files = _files(_index(order=["one", "a.b"]))
    files["project/slides/a.b.html"] = b'<section id="ab">x</section>'
    helper = FakeDeckHelper(files)
    deck = _read(helper)
    assert [s for s, _h in deck.slides] == ["one", "two"]     # two: a file, so last
    assert all("a.b" not in json.dumps(c[1]) for c in helper.calls)


def test_slides_past_the_limit_are_not_even_read():
    helper = FakeDeckHelper()
    with pytest.raises(dk.TooBig):
        _read(helper, limit=200)
    assert helper.tools() == ["list_files", "read_file"]     # deck.json only


# ---- review 1: errors, unchecked re-reads, pictures, caps ------------------------------------

from aipager.artifacts import helper as art_helper  # noqa: E402


def test_a_picture_the_connector_refuses_is_an_empty_box_not_a_lost_deck():
    files = _files()
    files["project/slides/two.html"] = f'<section id="two"><img src="_blob/{JPG_ID}"></section>'.encode()
    helper = FakeDeckHelper(files)
    orig = helper.call_blocks

    async def refuse_jpg(tool, arguments):
        if tool == "read_asset" and arguments["id"] == JPG_ID:
            raise art_helper.ToolError("gone")
        return await orig(tool, arguments)
    helper.call_blocks = refuse_jpg
    deck = _read(helper)
    assert JPG_ID not in deck.assets and SVG_ID in deck.assets
    html, partial = dk.build(deck, title="t")
    assert partial is True and f"_blob/{JPG_ID}".encode() in html


@pytest.mark.parametrize("tool", ["list_files", "read_file"])
def test_the_connector_refusing_a_file_is_a_deck_error(tool):
    helper = FakeDeckHelper()
    helper.raise_on[tool] = art_helper.ToolError("no")
    with pytest.raises(dk.DeckError) as e:
        _read(helper)
    assert e.value.reason == "refused"


def test_a_helper_that_cannot_serve_is_not_a_deck_error():
    helper = FakeDeckHelper()
    helper.raise_on["list_files"] = art_helper.Unavailable("timeout")
    with pytest.raises(art_helper.Unavailable):
        _read(helper)


def test_a_file_read_again_by_path_must_match_its_sha256():
    helper = FakeDeckHelper()
    helper.paths_blocks = False
    helper.path_text["project/slides/one.html"] = '<section id="one"><h1>cut sh'
    with pytest.raises(dk.DeckError) as e:
        _read(helper)
    assert e.value.reason == "file_mismatch"


def test_a_file_read_by_path_may_lose_only_its_last_newline():
    files = _files()
    files["project/slides/one.html"] += b"\n"
    helper = FakeDeckHelper(files)
    helper.paths_blocks = False
    helper.path_text["project/slides/one.html"] = files["project/slides/one.html"].decode()[:-1]
    assert [s for s, _h in _read(helper).slides] == ["one", "two"]


def test_a_file_in_parts_is_joined_by_lines():
    files = _files()
    files["project/slides/one.html"] = b'<section id="one">\n<p>a</p>\n</section>'
    helper = FakeDeckHelper(files)
    helper.paths_blocks = False
    helper.path_parts["project/slides/one.html"] = ['<section id="one">\n<p>a</p>', "</section>"]
    assert dict(_read(helper).slides)["one"] == files["project/slides/one.html"].decode()


def test_a_file_in_too_many_parts_is_too_big(monkeypatch):
    monkeypatch.setattr(dk, "TEXT_PARTS_MAX", 2)
    helper = FakeDeckHelper()
    helper.paths_blocks = False
    helper.path_parts["project/deck.json"] = ["{", "", "}"]
    with pytest.raises(dk.TooBig):
        _read(helper)


def test_a_file_read_by_path_in_another_shape_is_a_deck_error():
    helper = FakeDeckHelper()
    helper.paths_blocks = False
    orig = helper.call

    async def odd(tool, arguments):
        if tool == "read_file":
            helper.calls.append((tool, dict(arguments)))
            return "no summary, no tags"
        return await orig(tool, arguments)
    helper.call = odd
    with pytest.raises(dk.DeckError) as e:
        _read(helper)
    assert e.value.reason == "file_shape"


def test_a_block_for_a_file_not_asked_for_is_ignored():
    helper = FakeDeckHelper()
    helper.extra_blocks = [{"type": "resource", "resource": {
        "uri": f"artifact://{SLUG}/project/slides/zzz.html",
        "blob": base64.b64encode(b"<section>evil</section>").decode()}},
        {"type": "resource", "resource": {"uri": "artifact://other/project/deck.json",
                                          "blob": base64.b64encode(b"{}").decode()}}]
    deck = _read(helper)
    assert [s for s, _h in deck.slides] == ["one", "two"]
    assert "evil" not in json.dumps(deck.slides)


def test_a_picture_with_no_sha256_is_left_out():
    helper = FakeDeckHelper()
    helper.asset_extra = {JPG_ID: {"sha256": None}}
    assert JPG_ID not in _read(helper).assets


def test_a_videos_own_file_is_never_read_and_its_poster_is():
    vid, poster = "d" * 32, "e" * 32
    files = _files()
    files["project/slides/two.html"] = (
        f'<section id="two"><img src="/_blob/{poster}" data-video="/_blob/{vid}"></section>'
    ).encode()
    helper = FakeDeckHelper(files)
    helper.assets[poster] = ("image/jpeg", JPG)
    deck = _read(helper)
    asked = [c[1]["id"] for c in helper.calls if c[0] == "read_asset"]
    assert vid not in asked and poster in asked
    assert dk.build(deck, title="t")[1] is False       # the poster shows: nothing missing


def test_a_design_system_picture_marks_the_page_partial():
    deck = _read(FakeDeckHelper())
    deck.slides = [("one", '<section id="one"><img src="project/ds/brand/logo.png"></section>')]
    assert dk.build(deck, title="t")[1] is True


def test_pictures_past_the_limit_make_the_deck_too_big():
    helper = FakeDeckHelper()
    files_size = sum(len(b) for p, b in helper.files.items() if p != "project/deck.json")
    big = b"\xff" * 3000
    helper.assets[JPG_ID] = ("image/jpeg", big)
    with pytest.raises(dk.TooBig):
        _read(helper, limit=files_size + 2000)


def test_the_slide_and_picture_caps_hold(monkeypatch):
    monkeypatch.setattr(dk, "SLIDES_MAX", 1)
    monkeypatch.setattr(dk, "ASSETS_MAX", 1)
    helper = FakeDeckHelper()
    deck = _read(helper)
    assert [s for s, _h in deck.slides] == ["one"]
    assert [c[0] for c in helper.calls].count("read_asset") == 1


def test_result_blocks_keeps_the_other_blocks_and_the_text():
    body = {"content": [{"type": "text", "text": "a"}, {"type": "resource", "resource": {}},
                        "junk", {"type": "text", "text": "b"}]}
    assert art_helper.result_blocks(body) == ("ab", [{"type": "resource", "resource": {}}])
    with pytest.raises(art_helper.ToolError):
        art_helper.result_blocks({"isError": True, "content": []})


def test_stale_order_entries_never_push_real_slides_past_the_cap(monkeypatch):
    monkeypatch.setattr(dk, "SLIDES_MAX", 2)
    deck = _read(FakeDeckHelper(_files(_index(order=["gone1", "gone2", "one", "two"]))))
    assert [s for s, _h in deck.slides] == ["one", "two"]


def test_slides_are_scaled_with_a_transform_never_css_zoom():
    # CSS zoom computes a slide's text at its shrunk size, which a browser's
    # minimum font size then floors (Telegram's WebKit did, live 2026-12-13:
    # card text too big, slides cut off); a transform scales the finished
    # layout instead.
    page = dk.build(_read(FakeDeckHelper()), title="t")[0].decode()
    assert "b.transform='scale('+k+')'" in page and "b.transformOrigin='0 0'" in page
    # Out of the flow, so the page scrolls by the scaled slides, not the
    # full-size ones; the root takes the scaled height for the background.
    assert "b.position='absolute'" in page
    assert "var k=s*z,h=document.body.scrollHeight*k;" in page
    assert "r.style.height=h+'px';" in page
    assert "zoom" not in page
    assert "html { overflow-x: hidden; -webkit-text-size-adjust: 100%" in page


def test_the_page_has_its_own_magnifier_on_top_of_the_fit():
    # Telegram's Mini App window does not pinch to zoom on phones (operator,
    # 2026-12-13: "I like people can zoom"): the page magnifies itself.
    page = dk.build(_read(FakeDeckHelper()), title="t")[0].decode()
    # The scale is the fit times the person's factor, so a refit (a resize,
    # the fonts arriving) keeps the factor.
    assert "s=Math.max(0.05,r.clientWidth/W);var k=s*z,h=document.body.scrollHeight*k;" in page
    # The factor stays between 1 and 5.
    assert "z=Math.min(5,Math.max(1,n));" in page
    # Magnified, the page does not scroll (a phone's browser widens its
    # window to a page wider than the screen): the body moves, never past
    # the slides' edges.
    assert "r.style.overflow=z>1?'hidden':'';s=Math.max(0.05,r.clientWidth/W);" in page
    assert "r.style.height='100%';if(scrollX||scrollY){scrollTo(0,0)}" in page
    assert "tx=Math.max(0,Math.min(tx,W*k-r.clientWidth));" in page
    assert "ty=Math.max(0,Math.min(ty,h-r.clientHeight));" in page
    assert "b.transform='translate('+(-tx)+'px,'+(-ty)+'px) scale('+k+')'" in page
    # Back at 1 the page scrolls again, from where the person was.
    assert "else{tx=0;ty=0;r.style.height=h+'px';" in page
    assert "if(z===1){scrollTo(x*s-cx,y*s-cy)}" in page
    # The browser leaves pinching and double taps to the page.
    assert "touch-action: pan-x pan-y;" in page
    # A phone's browser never shrinks the page to fit the magnified slides
    # (Chromium widened its window to them without this).
    assert '<meta name="viewport" content="width=device-width, initial-scale=1, minimum-scale=1">' in page
    # At 1 no touch listener blocks scrolling: the browser never waits for
    # the script to start a scroll (suspected in the slides drawing late
    # while scrolling on an Android phone, live 2026-12-13).
    for kind in ("touchstart", "touchmove", "touchend"):
        regs = re.findall(r"addEventListener\('" + kind + r"',function\(e\)\{.*?\}\},\{passive:(\w+)\}\)", page)
        assert regs == ["true"], (kind, regs)
    assert "addEventListener('touchcancel',function(){pin=null;pan=null;tap=null;moved=true},{passive:true});" in page
    # Magnified, one blocking listener keeps a drag on the slides only, and
    # it goes again at 1.
    assert ("if(z>1!==lk){lk=z>1;if(lk){addEventListener('touchmove',hold,{passive:false})}"
            "else{removeEventListener('touchmove',hold,{passive:false})}}") in page
    assert "function hold(e){if(z>1&&e.cancelable){e.preventDefault()}}" in page
    # One finger moves the slides only while magnified; at 1 it scrolls.
    assert "if(pan&&z>1){var q=t[0]," in page
    assert "pan=z>1?(grab(t[0]),pan):null" in page
    # iOS sends gesture events beside the touches: one pinch, not two.
    assert "addEventListener('gesturechange',function(e){e.preventDefault();if(pin){return}" in page
    assert "addEventListener('gesturestart',function(e){e.preventDefault();g0=z}" in page
    # A touch double tap is not followed by a second flip from its dblclick
    # (and two quick double clicks with a mouse both count).
    assert "addEventListener('dblclick',function(e){if(Date.now()-tz>600){" in page
    assert "tap=null;tz=now;flip(" in page
    assert "function flip(cx,cy){magnify(" in page
    # A drag or a pinch is not a tap.
    assert "if(t.length||moved||e.changedTouches.length!==1){return}" in page
    # ctrl and the wheel (a trackpad pinch) magnifies; a plain wheel scrolls
    # at 1 and moves the slides while magnified.
    assert "if(e.ctrlKey){e.preventDefault();" in page
    assert "if(z>1){e.preventDefault();v=null;tx+=e.deltaX*u;ty+=e.deltaY*u;fit()}" in page


def test_animations_end_at_once_as_in_the_types_preview():
    # The Slides type's own preview finishes CSS animations and cancels
    # endless ones (reference/viewer.md): slides that scroll by are still.
    page = dk.build(_read(FakeDeckHelper()), title="t")[0].decode()
    assert ("if(document.getAnimations){document.getAnimations().forEach(function(a){"
            "try{a.finish()}catch(e){a.cancel()}})}") in page
    # Inside fix(), which runs once the page is parsed.
    assert page.index("function fix(){") < page.index("document.getAnimations()") < page.index("function fit(){")


def test_the_page_has_no_overscroll_effect():
    # Android's stretch at the top or bottom of a fling made the slides
    # flash while it redrew them (operator, 2026-12-13: "only when I snap
    # scroll and reach the top or bottom").
    page = dk.build(_read(FakeDeckHelper()), title="t")[0].decode()
    assert "touch-action: pan-x pan-y; overscroll-behavior: none }" in page
