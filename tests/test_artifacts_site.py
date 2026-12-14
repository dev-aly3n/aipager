"""An artifact of several files (a built site) in the Mini App: its files
read whole (aipager.artifacts.site), kept with its page, and served to its
frame under its ticket (service.site_file, /artifact-view/<ticket>/<path>)
with a CSP scoped to that ticket's path. Operator, 2026-12-13: a built
site showed unstyled because only its index.html was served.

The site here is made up (a Vite-like build); the helper is a fake that
answers like the connector."""

from __future__ import annotations

import base64
import hashlib
import json

import pytest

from aipager.artifacts import page as art_page
from aipager.artifacts import service as sv
from aipager.artifacts import site as art_site
from tests.test_artifacts_miniapp import OWNER, BOB, _hdr, _requests, _server
from tests.test_artifacts_service import FakeHelper, _entry, _list_answer, _read_answer
from tests.test_miniapp_preferences_api import BOT_TOKEN


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)

FILES = {
    "index.html": ("text/html", b"<!doctype html><html><head>"
                   b'<script type="module" crossorigin src="assets/main-a1.js"></script>'
                   b'<link rel="stylesheet" crossorigin href="assets/site-b2.css">'
                   b'</head><body><h1 id="h">Made-up site</h1>'
                   b'<a href="page2.html">Two</a></body></html>'),
    "page2.html": ("text/html", b"<!doctype html><p id=two>Page two</p>"),
    "assets/main-a1.js": ("text/javascript", b"import {v} from './chunk-c3.js'; window.V = v;"),
    "assets/chunk-c3.js": ("text/javascript", b"export const v = 7;"),
    "assets/site-b2.css": ("text/css", b"#h{color:rgb(1,2,3)}"),
    "assets/dot.png": ("image/png", bytes(range(256)) * 4),
    "data.json": ("application/json", b'{"ok": true}'),
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeSite(FakeHelper):
    """FakeHelper plus a site at s1: list_files and read_file by paths."""

    def __init__(self, files=FILES, *, version="v1", list_version=None, contract="0.0.0"):
        super().__init__()
        self.files = dict(files)
        self.list_version = list_version or version
        self.versions["s1"] = version
        self.pages["s1"] = [_read_answer(self.files["index.html"][1].decode(), version=version,
                                         files=sorted(self.files), contract=contract)]
        self.drop: set[str] = set()          # files read_file by paths leaves out
        self.corrupt: set[str] = set()       # files it answers with other bytes
        self.extra_entries: list[dict] = []

    async def call(self, tool, arguments):
        if tool == "list_files":
            self.calls.append((tool, dict(arguments)))
            entries = [{"path": p, "size": len(d), "content_type": ct, "sha256": _sha(d)}
                       for p, (ct, d) in sorted(self.files.items())]
            return json.dumps({"files": entries + self.extra_entries,
                               "slug": arguments["slug"], "version": self.list_version})
        if tool == "read_file" and "path" in arguments:
            self.calls.append((tool, dict(arguments)))
            path = arguments["path"]
            body = self.files[path][1].decode("utf-8")
            return (json.dumps({"path": path, "total_lines": 1})
                    + f"<untrusted-document-0a0a>{body}</untrusted-document-0a0a>")
        return await super().call(tool, arguments)

    async def call_blocks(self, tool, arguments):
        assert tool == "read_file" and "paths" in arguments
        self.calls.append((tool, dict(arguments)))
        blocks = []
        for path in arguments["paths"]:
            if path in self.drop:
                continue
            ct, data = self.files[path]
            if path in self.corrupt:
                data = data + b"x"
            res = {"uri": f"artifact://{arguments['slug']}/{path}", "mimeType": ct}
            if ct.startswith("text/") or ct == "application/json":
                res["text"] = data.decode("utf-8")
            else:
                res["blob"] = base64.b64encode(data).decode()
            blocks.append({"type": "resource", "resource": res})
        return "summary", blocks


def _svc(helper):
    s = sv.ArtifactService(helper)
    s._listing = sv.Listing("ok", tuple(sv.parse_list(_list_answer(_entry("s1", "Site")))[0]))
    s._listed_at = sv._monotonic()
    return s


# -- paths and types -------------------------------------------------------------------

@pytest.mark.parametrize("path", ["index.html", "assets/main-a1.js", "a/b/c.css", "x@2x.png",
                                  "_next/static/app.js", "font+bold.woff2"])
def test_plain_relative_paths_are_served(path):
    assert art_site.ok_path(path)


@pytest.mark.parametrize("path", ["", "/etc/passwd", "../x", "a/../b", "./a", "a/./b", ".env",
                                  "a/.git/config", "a//b", "a/b/", "a\\b", "a%2e%2e", "%2e%2e/x",
                                  "a b", "a?b", "a#b", "a\x00b", "é.css", None, 7,
                                  "/".join(["d"] * 17)])
def test_anything_else_never_is(path):
    assert not art_site.ok_path(path)


@pytest.mark.parametrize("path,given,want", [
    ("a.js", "text/plain", "text/javascript"),      # a script runs only as a script
    ("a.mjs", None, "text/javascript"),
    ("a.css", "application/octet-stream", "text/css"),
    ("p.html", "text/plain", "text/html"),
    ("p.svg", "image/svg+xml", "image/svg+xml"),
    ("d.json", "application/json", "application/json"),
    ("f.woff2", "", "font/woff2"),
    ("x.bin", "text/html", "application/octet-stream"),   # never HTML by its type alone
    ("x.txt", "text/javascript", "text/plain"),          # nor a script
    ("x.dat", "weird type!", "application/octet-stream"),
])
def test_a_files_type(path, given, want):
    assert art_site.content_type(path, given) == want


def test_the_list_keeps_only_files_it_may_serve():
    text = json.dumps({"version": "v9#x", "files": [
        {"path": "index.html", "size": 3, "sha256": "a" * 64, "content_type": "text/html"},
        {"path": "../up.js", "size": 3, "sha256": "b" * 64},
        {"path": "t.css", "size": 3, "sha256": "c" * 64, "of_type": True},
        {"path": "ref.js", "size": 3, "ref": "other"},
        {"path": "bad.js", "size": 3, "sha256": "zz"},
    ]})
    version, own, skipped = art_site.parse_list(text)
    assert version == "v9" and list(own) == ["index.html"] and skipped == 4


@pytest.mark.parametrize("paths,want", [(["a.html", "index.html"], "index.html"),
                                        (["z/x.html", "b.html", "a.css"], "b.html"),
                                        (["z/x.html", "a.css"], "z/x.html"),
                                        (["a.css"], "")])
def test_the_first_page(paths, want):
    assert art_site.entry_of(paths) == want


def test_reads_go_in_batches_by_count_and_size():
    own = {f"f{i:02d}.js": (10, "", "") for i in range(40)}
    assert [len(b) for b in art_site._batches(sorted(own), own)] == [32, 8]
    big = {"a.js": (3 * 1024 * 1024, "", ""), "b.js": (2 * 1024 * 1024, "", ""),
           "c.js": (1, "", "")}
    assert art_site._batches(sorted(big), big) == [["a.js"], ["b.js", "c.js"]]


# -- reading ----------------------------------------------------------------------------

def test_a_site_is_read_whole_and_checked(run_async):
    helper = FakeSite()
    got = run_async(art_site.read(helper, "s1", limit=sv.PAGE_LIMIT))
    assert got.entry == "index.html" and got.version == "v1"
    assert {p: d for p, (_ct, d) in got.files.items()} == {p: d for p, (_ct, d) in FILES.items()}
    assert got.files["assets/dot.png"][0] == "image/png"


def test_a_file_with_other_bytes_is_never_kept(run_async):
    helper = FakeSite()
    helper.corrupt = {"assets/dot.png"}
    with pytest.raises(art_site.SiteError):
        run_async(art_site.read(helper, "s1", limit=sv.PAGE_LIMIT))


def test_a_text_file_the_batch_left_out_is_read_alone(run_async):
    helper = FakeSite()
    helper.drop = {"assets/site-b2.css"}
    got = run_async(art_site.read(helper, "s1", limit=sv.PAGE_LIMIT))
    assert got.files["assets/site-b2.css"][1] == FILES["assets/site-b2.css"][1]
    assert ("read_file", {"slug": "s1", "path": "assets/site-b2.css"}) in helper.calls


def test_a_picture_the_batch_left_out_fails_the_site(run_async):
    helper = FakeSite()
    helper.drop = {"assets/dot.png"}
    with pytest.raises(art_site.SiteError):
        run_async(art_site.read(helper, "s1", limit=sv.PAGE_LIMIT))


def test_too_many_files_or_bytes_is_too_big(run_async):
    with pytest.raises(art_site.TooBig):
        run_async(art_site.read(FakeSite(), "s1", limit=100))
    many = {f"f{i}.js": ("text/javascript", b"x") for i in range(art_site.FILES_MAX)}
    with pytest.raises(art_site.TooBig):
        run_async(art_site.read(FakeSite({**FILES, **many}), "s1", limit=sv.PAGE_LIMIT))


# -- the service ---------------------------------------------------------------------------

def test_a_site_page_keeps_its_files_and_needs_no_note(run_async):
    svc = _svc(FakeSite())
    page = run_async(svc.page("s1"))
    assert isinstance(page, sv.Page)
    assert page.entry == "index.html" and len(page.files) == len(FILES)
    assert page.html == FILES["index.html"][1]
    assert page.partial is False
    assert page.size == sum(len(d) for _ct, d in FILES.values()) + len(page.html)


def test_a_site_that_declares_capabilities_keeps_the_note(run_async):
    page = run_async(_svc(FakeSite(contract="0.2.1")).page("s1"))
    assert page.entry and page.partial is True


def test_a_site_that_cannot_be_read_is_its_first_page_with_the_note(run_async):
    helper = FakeSite()
    helper.drop = {"assets/dot.png"}
    page = run_async(_svc(helper).page("s1"))
    assert page.entry == "" and page.files == {} and page.partial is True


def test_a_site_that_changed_while_read_is_read_again_later(run_async):
    got = run_async(_svc(FakeSite(list_version="v2")).page("s1"))
    assert got == "failed"


def _opened(svc, run_async, *, owner=True, person=OWNER, origin="https://app.example"):
    opened = run_async(svc.open("s1", owner=owner, person=person, origin=origin))
    assert opened.status == "ok"
    return opened.ticket


def test_only_the_first_page_opens_a_view_and_then_its_files_are_served(run_async):
    svc = _svc(FakeSite())
    ticket = _opened(svc, run_async)
    assert svc.site_file(ticket, "assets/main-a1.js") is None      # not before the page
    first = svc.site_file(ticket, "index.html")
    assert first[0] == "text/html" and first[2] == "https://app.example" and first[3] is True
    js = svc.site_file(ticket, "assets/main-a1.js")
    assert js[:2] == ("text/javascript", FILES["assets/main-a1.js"][1]) and js[3] is False
    assert svc.site_file(ticket, "index.html")[3] is False          # a reload, same view
    assert svc.site_file(ticket, "nope.js") is None
    assert svc.site_file(ticket, "../index.html") is None
    assert svc.site_file("another-ticket", "index.html") is None


def test_a_view_ends_when_its_person_loses_the_share(run_async, monkeypatch, tmp_path):
    monkeypatch.setattr(sv, "_shares_path", lambda: tmp_path / "shares.json")
    sv.save_shares({BOB: {"s1"}})
    svc = _svc(FakeSite())
    ticket = _opened(svc, run_async, owner=False, person=BOB)
    assert svc.site_file(ticket, "index.html") is not None
    sv.save_shares({})
    assert svc.site_file(ticket, "assets/site-b2.css") is None
    sv.save_shares({BOB: {"s1"}})
    assert svc.site_file(ticket, "assets/site-b2.css") is None, "a view, once ended, stays ended"


def test_a_view_ends_after_its_time_and_lives_while_used(run_async, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(sv, "_monotonic", lambda: now[0])
    svc = _svc(FakeSite())
    ticket = _opened(svc, run_async)
    assert svc.site_file(ticket, "index.html") is not None
    now[0] += sv.VIEW_TTL - 1
    assert svc.site_file(ticket, "data.json") is not None           # renews it
    now[0] += sv.VIEW_TTL - 1
    assert svc.site_file(ticket, "data.json") is not None
    now[0] += sv.VIEW_TTL + 1
    assert svc.site_file(ticket, "data.json") is None


def test_a_newer_copy_ends_the_view(run_async):
    svc = _svc(FakeSite())
    ticket = _opened(svc, run_async)
    assert svc.site_file(ticket, "index.html") is not None
    svc._pages["s1"].version = "v2"
    assert svc.site_file(ticket, "data.json") is None


def test_a_single_page_ticket_never_serves_files(run_async):
    svc = sv.ArtifactService(FakeHelper())
    svc._listing = sv.Listing("ok", tuple(sv.parse_list(_list_answer(_entry("s1")))[0]))
    svc._listed_at = sv._monotonic()
    ticket = _opened(svc, run_async)
    assert svc.site_file(ticket, "index.html") is None
    assert svc.redeem(ticket) is not None, "its own one-use page is still there"


def test_views_are_capped(run_async):
    svc = _svc(FakeSite())
    tickets = [_opened(svc, run_async) for _ in range(sv.VIEWS_MAX + 2)]
    for t in tickets:
        assert svc.site_file(t, "index.html") is not None
    assert len(svc._views) == sv.VIEWS_MAX
    assert svc.site_file(tickets[0], "data.json") is None


# -- the routes -------------------------------------------------------------------------------

@pytest.fixture
def site_fake(monkeypatch):
    helper = FakeSite()
    helper.lists = [_list_answer(_entry("s1", "Site"))]
    monkeypatch.setattr(sv, "SERVICE", sv.ArtifactService(helper))
    return helper


def _raw(run_async, srv, paths):
    """GETs as (status, bytes, headers), the path sent exactly as written."""
    from aiohttp.test_utils import TestClient, TestServer
    from yarl import URL

    async def _run():
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            out = []
            for path in paths:
                url = URL(str(client.make_url("")).rstrip("/") + path, encoded=True)
                async with client.session.get(url) as resp:
                    out.append((resp.status, await resp.read(), dict(resp.headers)))
            return out
        finally:
            await client.close()
    return run_async(_run())


def _open_and_get(run_async, srv, paths, origin="https://app.example"):
    calls = [("POST", "/api/artifacts/open", {**_hdr(OWNER), "Origin": origin}, {"slug": "s1"})]
    out = _requests(run_async, srv, calls)
    assert out[0][0] == 200, out[0]
    ticket = out[0][1]["ticket"]
    got = [(s, b.decode("utf-8", "replace") if not h.get("Content-Type", "").startswith("image/")
            else b, h) for s, b, h in _raw(run_async, srv, [f"/artifact-view/{ticket}/{p}"
                                                             for p in paths])]
    return out[0], got, ticket


def test_open_says_which_page_the_frame_opens(mk_bot, run_async, site_fake):
    (status, data, _h), _got, _t = _open_and_get(run_async, _server(mk_bot), [])
    assert status == 200 and data["entry"] == "index.html" and data["partial"] is False


def test_a_sites_page_is_served_with_its_scoped_csp_and_the_shims(mk_bot, run_async, site_fake):
    _o, got, ticket = _open_and_get(run_async, _server(mk_bot), ["index.html"])
    status, body, headers = got[0]
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    base = f"https://app.example/artifact-view/{ticket}/"
    assert headers["Content-Security-Policy"] == art_page.site_csp(base)
    assert body.startswith("<!doctype html>" + art_page.SHIM)
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "Access-Control-Allow-Origin" not in headers


def test_the_scoped_csp_reaches_only_the_tickets_path():
    base = "https://app.example/artifact-view/T0k/"
    csp = dict(d.split(" ", 1) for d in art_page.site_csp(base).split("; "))
    assert csp["connect-src"] == base                        # never 'self', never /api
    for name in ("script-src", "style-src", "font-src", "img-src", "media-src"):
        assert csp[name].endswith(" " + base) and "'self'" not in csp[name]
    for name in ("default-src", "form-action", "base-uri", "frame-src", "worker-src"):
        assert csp[name] == "'none'"
    assert csp["sandbox"] == "allow-scripts"
    assert "*" not in art_page.site_csp(base)


def test_a_sites_files_carry_cors_and_their_own_type(mk_bot, run_async, site_fake):
    _o, got, _t = _open_and_get(run_async, _server(mk_bot),
                                ["index.html", "assets/main-a1.js", "assets/dot.png", "data.json"])
    (_s1, _b1, _h1), (s2, b2, h2), (s3, _b3, h3), (s4, b4, h4) = got
    assert s2 == 200 and b2 == FILES["assets/main-a1.js"][1].decode()
    assert h2["Content-Type"] == "text/javascript;charset=utf-8"
    assert h3["Content-Type"] == "image/png" and s3 == 200 and _b3 == FILES["assets/dot.png"][1]
    assert h4["Content-Type"] == "application/json;charset=utf-8" and b4 == '{"ok": true}'
    for h in (h2, h3, h4):
        assert h["Access-Control-Allow-Origin"] == "*"
        assert h["Cross-Origin-Resource-Policy"] == "cross-origin"
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["Content-Security-Policy"] == "default-src 'none'; sandbox"


def test_a_file_before_the_page_or_off_the_site_is_gone(mk_bot, run_async, site_fake):
    srv = _server(mk_bot)
    _o, got, ticket = _open_and_get(run_async, srv, [
        "assets/main-a1.js", "index.html", "missing.js", "%2e%2e/x", "assets/%2E%2E/data.json",
        "assets%2Fmain-a1.js", ".%2Findex.html", "assets/..%2Fdata.json", "%2Fetc%2Fpasswd"])
    assert [g[0] for g in got] == [404, 200, 404, 404, 404, 200, 404, 404, 404]
    assert got[2][1] == "gone"
    # Another ticket's path, and the API from the frame (no sign-in).
    other = _requests(run_async, srv, [("GET", "/artifact-view/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/index.html", {}, None),
                                       ("GET", "/api/artifacts", {"Origin": "null"}, None)])
    assert other[0][0] == 404 and other[1][0] == 401


def test_the_origin_comes_from_the_browser_or_the_request(mk_bot, run_async, site_fake):
    _o, got, ticket = _open_and_get(run_async, _server(mk_bot), ["index.html"],
                                    origin="javascript:alert(1)")
    csp = got[0][2]["Content-Security-Policy"]
    assert "javascript:" not in csp and f"/artifact-view/{ticket}/" in csp
    assert csp.split("connect-src ", 1)[1].split(";")[0].startswith("http://127.0.0.1:")


def test_without_an_origin_a_site_is_never_served(mk_bot, run_async, site_fake):
    # No origin to scope its CSP to: nothing is served (never a CSP with a
    # bare path, which would block everything or worse).
    srv = _server(mk_bot)
    opened = run_async(sv.SERVICE.open("s1", owner=True, person=OWNER, origin=""))
    got = _raw(run_async, srv, [f"/artifact-view/{opened.ticket}/index.html"])
    assert got[0][0] == 404


def test_head_never_spends_a_ticket(mk_bot, run_async, site_fake):
    srv = _server(mk_bot)
    out = _requests(run_async, srv, [("POST", "/api/artifacts/open", _hdr(OWNER), {"slug": "s1"})])
    ticket = out[0][1]["ticket"]
    head = _requests(run_async, srv, [("HEAD", f"/artifact-view/{ticket}/index.html", {}, None),
                                      ("GET", f"/artifact-view/{ticket}/index.html", {}, None)])
    assert head[0][0] == 405 and head[1][0] == 200


# -- the Mini App side (node) ---------------------------------------------------------------

import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

from aipager.miniapp.static._app import APP_JS  # noqa: E402

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


def _fn(name: str) -> str:
    start = APP_JS.index(f"function {name}(")
    depth = 0
    for i in range(APP_JS.index("{", start), len(APP_JS)):
        depth += {"{": 1, "}": -1}.get(APP_JS[i], 0)
        if depth == 0 and APP_JS[i] == "}":
            return APP_JS[start:i + 1]
    raise AssertionError(name)


def _node(script: str) -> dict:
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _frame_run(entry: str, steps: str, pages=("index.html", "page2.html")) -> dict:
    """artShowFrame / onFrameMessage / artOpenOwnPage with stand-in
    frames; *steps* fire loads and messages; reports how many frames were
    closed and each frame's address."""
    script = (
        "var did = {closed: 0, srcs: []}, FRAMES = [], TIMERS = [];"
        "function setTimeout(f) { TIMERS.push(f); }"
        "function flush() { var t = TIMERS; TIMERS = []; t.forEach(function (f) { f(); }); }"
        "function mkFrame() { var f = {listeners: {}, contentWindow: {name: 'w' + FRAMES.length},"
        " setAttribute: function () {}, addEventListener: function (n, g) { this.listeners[n] = g; }};"
        " FRAMES.push(f); return f; }"
        "var document = {createElement: mkFrame,"
        " getElementById: function () { return {textContent: 't', appendChild: function (f) {"
        " did.srcs.push(f.src); }}; }};"
        f"var art = {{seq: 1, frame: null, site: false, ticket: 'TK', pages: {json.dumps(list(pages))}}},"
        " overlayCloser = null;"
        + _consts() +
        "function artClearFrame() { if (art.frame) { did.closed += 1; } art.seq += 1; art.frame = null; }"
        "function artWait() {} function t(k) { return k; } function openConfirm() { did.offered = 1; }"
        "function artLinkOk() { return true; }"
        + _fn("artFrameSrc") + _fn("artShowFrame") + _fn("onFrameMessage") + _fn("artOpenOwnPage")
        + f"\nartShowFrame('TK', art.seq, {json.dumps(entry)});"
        "function cur() { return FRAMES[FRAMES.length - 1]; }"
        "function load() { cur().listeners.load(); }"
        "function msg(src, d) { onFrameMessage({source: src, data: d}); }"
        "function own() { return art.frame ? art.frame.contentWindow : {name: 'gone'}; }"
        + steps + "\ndid.open = !!art.frame; process.stdout.write(JSON.stringify(did));")
    return _node(script)


def _consts() -> str:
    return "\n".join(re.search(rf"var {n} = [^;]*;", APP_JS).group(0)
                     for n in ("ART_LINK_KEY", "ART_LEAVING_KEY", "ART_OWN_PAGE_KEY",
                               "ART_SWAP_MS"))


@needs_node
def test_a_site_opens_at_its_first_page_under_the_ticket():
    assert _frame_run("index.html", "")["srcs"] == ["/artifact-view/TK/index.html"]
    assert _frame_run("sub dir/a.html", "")["srcs"] == ["/artifact-view/TK"]   # not a plain path
    assert _frame_run("pages/x@2.html", "")["srcs"] == ["/artifact-view/TK/pages/x%402.html"]
    assert _frame_run("", "")["srcs"] == ["/artifact-view/TK"]


@needs_node
def test_the_app_opens_a_sites_own_page_in_a_new_frame():
    asked = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'});")
    # The old frame goes at once; the new one only a moment later.
    assert asked["srcs"] == ["/artifact-view/TK/index.html"] and asked["open"] is False
    did = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'}); flush(); load();")
    assert did["srcs"] == ["/artifact-view/TK/index.html", "/artifact-view/TK/page2.html"]
    assert did["closed"] == 1 and did["open"] is True


@needs_node
@pytest.mark.parametrize("path", ["evil.html", "https://evil.example/x.html", "", 5, None,
                                  "../index.html"])
def test_only_a_page_the_site_lists(path):
    did = _frame_run("index.html", f"load(); msg(own(), {{aipagerOwnPage: {json.dumps(path)}}});")
    assert did["srcs"] == ["/artifact-view/TK/index.html"] and did["closed"] == 0


@needs_node
@pytest.mark.parametrize("who", ["null", "{name: 'other'}"])
def test_only_its_own_frame_may_ask(who):
    did = _frame_run("index.html", f"load(); msg({who}, {{aipagerOwnPage: 'page2.html'}});")
    assert len(did["srcs"]) == 1 and did["closed"] == 0


@needs_node
def test_a_single_page_never_may():
    did = _frame_run("", "load(); msg(own(), {aipagerOwnPage: 'page2.html'});")
    assert len(did["srcs"]) == 1


@needs_node
def test_a_page_that_moves_itself_is_closed_even_on_a_site():
    # Review 1: asking first must not let the page move its own frame.
    did = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'}); flush();"
                                   "load(); load();")
    assert did["open"] is False and did["closed"] == 2


@needs_node
def test_the_old_frames_last_word_finds_no_frame():
    # It arrives while there is none (the new frame comes later) and is dropped.
    did = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'});"
                                   "msg(null, {aipagerLeaving: 1}); flush(); load();")
    assert did["open"] is True and did["closed"] == 1


@needs_node
def test_the_new_page_leaving_before_its_first_load_is_closed():
    # Review 2: a site's page that jumps elsewhere from a script in its
    # head sends its last word with no sender before it ever loads.
    did = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'}); flush();"
                                   "msg(null, {aipagerLeaving: 1});")
    assert did["open"] is False and did["closed"] == 2


@needs_node
def test_leaving_the_artifact_meanwhile_opens_nothing():
    did = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'});"
                                   "art.seq += 1; flush();")
    assert did["srcs"] == ["/artifact-view/TK/index.html"] and did["open"] is False


@needs_node
def test_the_new_frame_leaving_still_closes():
    did = _frame_run("index.html", "load(); msg(own(), {aipagerOwnPage: 'page2.html'}); flush();"
                                   "load(); msg(own(), {aipagerLeaving: 1});")
    assert did["open"] is False


# -- the page's own script (node) -------------------------------------------------------------

def _click(pathname: str, href: str, raw: str | None = None, *, target: str = "",
           download: bool = False) -> dict:
    """The real SHIM in node: a tap on a link; reports the messages posted,
    whether the tap was stopped, and that the page never moved itself."""
    code = art_page.SHIM[len("<script>"):-len("</script>")]
    loc = {"pathname": pathname, "origin": "https://app.example",
           "href": "https://app.example" + pathname}
    anchor = {"href": href, "raw": raw if raw is not None else href, "target": target,
              "download": download}
    script = (
        "var did = {posted: [], prevented: false}, clickers = [];"
        f"var loc = {json.dumps(loc)}; var start = JSON.stringify(loc);"
        "var parent = {postMessage: function (m) { did.posted.push(m); }};"
        "global.parent = parent; global.addEventListener = function () {};"
        "global.location = loc; global.localStorage = {length: 0}; global.sessionStorage = {length: 0};"
        "global.window = global;"
        "global.document = {addEventListener: function (n, f) { if (n === 'click') clickers.push(f); }};"
        + code +
        f"\nvar A = {json.dumps(anchor)};"
        "var a = {href: A.href, target: A.target, getAttribute: function () { return A.raw; },"
        " hasAttribute: function (n) { return n === 'download' && A.download; }};"
        "clickers[0]({target: {closest: function () { return a; }},"
        " preventDefault: function () { did.prevented = true; }});"
        "did.moved = JSON.stringify(loc) !== start;"
        "process.stdout.write(JSON.stringify(did));")
    return _node(script)


SITE_PAGE = "/artifact-view/TK/index.html"
BASE = "https://app.example/artifact-view/TK/"


@needs_node
@pytest.mark.parametrize("href,want", [
    (BASE + "page2.html", "page2.html"),
    (BASE + "sub/p.htm", "sub/p.htm"),
    (BASE + "x%402.html", "x@2.html"),
    (BASE + "index.html", "index.html"),          # the same page again: the app reloads it
    (BASE + "page2.html?x=1#top", "page2.html"),
])
def test_a_sites_own_page_is_asked_for_never_moved_to(href, want):
    did = _click(SITE_PAGE, href)
    assert did == {"posted": [{"aipagerOwnPage": want}], "prevented": True, "moved": False}


@needs_node
@pytest.mark.parametrize("href,kw", [
    ("https://evil.example/x.html", {}),                               # another site
    ("https://app.example/artifact-view/OTHER/p.html", {}),            # another ticket
    ("https://app.example/api/x.html", {}),
    (BASE + "data.json", {}),                                          # not a page
    (BASE + "page2.html", {"target": "_blank"}),
    (BASE + "page2.html", {"download": True}),
])
def test_anything_else_goes_to_the_link_question(href, kw):
    did = _click(SITE_PAGE, href, **kw)
    assert did == {"posted": [{"aipagerOpenLink": href}], "prevented": True, "moved": False}


@needs_node
def test_the_same_page_with_a_part_moves_within_it():
    did = _click(SITE_PAGE, BASE + "index.html#crossing", raw="index.html#crossing")
    assert did == {"posted": [], "prevented": False, "moved": False}
    hash_only = _click(SITE_PAGE, BASE + "index.html#x", raw="#x")
    assert hash_only == {"posted": [], "prevented": False, "moved": False}


@needs_node
def test_a_broken_address_asks_for_nothing():
    did = _click(SITE_PAGE, BASE + "%E0%A4%A.html")
    assert did == {"posted": [], "prevented": True, "moved": False}


@needs_node
def test_a_single_page_relays_every_link_as_before():
    did = _click("/artifact-view/TK", "https://app.example/artifact-view/TK/page2.html")
    assert did["posted"] == [{"aipagerOpenLink": "https://app.example/artifact-view/TK/page2.html"}]


def test_a_skipped_file_keeps_the_note(run_async):
    helper = FakeSite()
    helper.extra_entries = [{"path": "../odd.js", "size": 1, "sha256": "a" * 64}]
    page = run_async(_svc(helper).page("s1"))
    assert page.entry and page.partial is True


def test_a_busy_view_still_ends(run_async, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(sv, "_monotonic", lambda: now[0])
    svc = _svc(FakeSite())
    ticket = _opened(svc, run_async)
    assert svc.site_file(ticket, "index.html") is not None
    while now[0] < 1000.0 + sv.VIEW_MAX_AGE - 600:
        now[0] += 600
        assert svc.site_file(ticket, "data.json") is not None
    now[0] += 601
    assert svc.site_file(ticket, "data.json") is None


def test_open_lists_the_sites_pages(mk_bot, run_async, site_fake):
    (status, data, _h), _got, _t = _open_and_get(run_async, _server(mk_bot), [])
    assert data["pages"] == ["index.html", "page2.html"]
