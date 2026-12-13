"""The Mini App's artifacts routes (miniapp/artifact_routes.py): who sees
the list, opening a page for a ticket, the isolated page itself, and the
owner's share page. The service runs on a fake helper."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aipager.artifacts import page as art_page
from aipager.artifacts import service as sv
from aipager.miniapp.server import SCOPE_HEADER, MiniAppServer
from aipager.policy import load_policy
from aipager.scope import Member, Scope
from aipager.state import SessionRegistry
from tests.test_artifacts_service import FakeHelper
from tests.test_miniapp_preferences_api import BOT_TOKEN, _init_data

OWNER, ADMIN, BOB, CAROL = 111, 555, 222, 333
GROUP = -100
#: design.md section 5, word for word: any change to the sandbox, a source
#: list or a 'none' fails here.
PINNED_CSP = ("default-src 'none'; script-src 'unsafe-inline'; "
              "style-src 'unsafe-inline' https://fonts.googleapis.com; "
              "font-src https://fonts.gstatic.com data:; img-src data: blob:; "
              "media-src data: blob:; connect-src 'none'; form-action 'none'; "
              "base-uri 'none'; frame-src 'none'; worker-src 'none'; sandbox allow-scripts")


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


@pytest.fixture
def fake(monkeypatch):
    helper = FakeHelper()
    monkeypatch.setattr(sv, "SERVICE", sv.ArtifactService(helper))
    return helper


def _scopes(with_owner_dm=True):
    group = Scope(chat_id=GROUP, kind="group", label="team", members=(
        Member(id=OWNER, label="alice", role="owner"),
        Member(id=ADMIN, label="ada", role="admin"),
        Member(id=BOB, label="bob", role="user")))
    dm = Scope(chat_id=OWNER, kind="dm", label="alice DM",
               members=(Member(id=OWNER, label="alice", role="owner"),))
    bob_dm = Scope(chat_id=BOB, kind="dm", label="bob DM",
                   members=(Member(id=BOB, label="bob", role="user"),))
    # Without the owner's DM, bob's would be the only operator-like DM:
    # leave both out, so there is no single owner at all.
    return [dm, group, bob_dm] if with_owner_dm else [group]


def _server(mk_bot, *, with_owner_dm=True):
    registry = SessionRegistry()
    bot = mk_bot(registry, scopes=_scopes(with_owner_dm))
    bot.policy = load_policy(Path("/nonexistent/policy.yaml"), Path("/nonexistent/policy.d"))
    return MiniAppServer(bot, registry, port=8765)


def _hdr(user_id, scope=None):
    h = {"X-Telegram-Init-Data": _init_data(user_id)}
    if scope is not None:
        h[SCOPE_HEADER] = str(scope)
    return h


def _requests(run_async, srv, calls):
    """Several (method, path, headers, body) requests against one server:
    (status, json or text, headers) each."""
    async def _run():
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            out = []
            for method, path, headers, body in calls:
                kw = {"headers": headers}
                if body is not None:
                    kw["json"] = body
                resp = await client.request(method, path, **kw)
                text = await resp.text()
                try:
                    data = json.loads(text)
                except ValueError:
                    data = text
                out.append((resp.status, data, dict(resp.headers)))
            return out
        finally:
            await client.close()
    return run_async(_run())


def _one(run_async, srv, method, path, headers, body=None):
    return _requests(run_async, srv, [(method, path, headers, body)])[0]


# ---- the list -------------------------------------------------------------------------

def test_the_owner_sees_every_artifact(mk_bot, run_async, fake):
    status, data, _ = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(OWNER))
    assert status == 200
    assert data["owner"] is True and data["can_share"] is True
    assert [(i["slug"], i["title"], i["shared"]) for i in data["items"]] == [
        ("s1", "Report", 0), ("s2", "Plan", 0)]


def test_someone_with_nothing_shared_sees_nothing_and_starts_nothing(mk_bot, run_async, fake):
    for who in (BOB, ADMIN):
        status, data, _ = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(who))
        assert (status, data["state"], data["items"]) == (200, "hidden", [])
    assert fake.calls == []


def test_someone_sees_only_what_is_shared_with_them(mk_bot, run_async, fake):
    sv.save_shares({BOB: {"s2"}})
    status, data, _ = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(BOB))
    assert status == 200 and data["owner"] is False
    assert [i["slug"] for i in data["items"]] == ["s2"]
    assert "Report" not in json.dumps(data)        # an unshared title never leaves
    assert "shared" not in data["items"][0]
    assert not data["can_share"]


def test_the_owners_list_counts_the_people_per_artifact(mk_bot, run_async, fake):
    sv.save_shares({BOB: {"s1"}, ADMIN: {"s1", "s2"}, 999: {"s1"}})
    _s, data, _h = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(OWNER))
    assert {i["slug"]: i["shared"] for i in data["items"]} == {"s1": 2, "s2": 1}


def test_an_unavailable_helper_shows_the_owner_why_and_hides_from_others(
        mk_bot, run_async, fake):
    from aipager.artifacts import helper
    fake.raise_on["list_artifacts"] = helper.Unavailable("no_login")
    sv.save_shares({BOB: {"s1"}})
    srv = _server(mk_bot)
    owner, bob = _requests(run_async, srv, [("GET", "/api/artifacts", _hdr(OWNER), None),
                                            ("GET", "/api/artifacts", _hdr(BOB), None)])
    assert (owner[1]["state"], owner[1]["reason"]) == ("unavailable", "no_login")
    # Something is shared with Bob: "hidden" would tell him nothing was
    # (review, 2026-12-13); he is told it could not be loaded, without why.
    assert bob[1] == {"state": "failed", "owner": False, "items": []}


def test_a_member_with_shares_waits_while_the_list_is_read(mk_bot, run_async, fake,
                                                           monkeypatch):
    import asyncio

    from aipager.miniapp import artifact_routes
    monkeypatch.setattr(artifact_routes, "LIST_WAIT", 0.0)
    sv.save_shares({BOB: {"s1"}})
    srv = _server(mk_bot)
    real_call = fake.call
    gate = {}

    async def slow_call(tool, arguments):
        if tool == "list_artifacts":
            await gate["release"].wait()
        return await real_call(tool, arguments)
    fake.call = slow_call

    async def _run():
        gate["release"] = asyncio.Event()
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            got = await client.get("/api/artifacts", headers=_hdr(BOB))
            first = await got.json()
            gate["release"].set()
            return first
        finally:
            await client.close()
    first = run_async(_run())
    assert first == {"state": "loading", "owner": False, "items": []}


def test_a_member_with_nothing_shared_still_gets_hidden(mk_bot, run_async, fake):
    _s, data, _h = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(BOB))
    assert data == {"state": "hidden", "owner": False, "items": []}


def test_the_list_needs_a_signed_in_member(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    assert _one(run_async, srv, "GET", "/api/artifacts", {})[0] == 401
    assert _one(run_async, srv, "GET", "/api/artifacts", _hdr(4242))[0] == 403


# ---- opening a page -----------------------------------------------------------------

def test_open_gives_a_ticket_and_the_view_serves_it_once_isolated(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    status, data, _ = _one(run_async, srv, "POST", "/api/artifacts/open", _hdr(OWNER),
                           {"slug": "s1"})
    assert status == 200 and data["title"] == "Report" and data["partial"] is False
    ticket = data["ticket"]
    first, second = _requests(run_async, srv, [
        ("GET", f"/artifact-view/{ticket}", {}, None),
        ("GET", f"/artifact-view/{ticket}", {}, None)])
    assert first[0] == 200
    assert first[2]["Content-Security-Policy"] == PINNED_CSP
    assert first[2]["Cache-Control"] == "no-store"
    assert first[2]["Referrer-Policy"] == "no-referrer"
    assert first[2]["X-Content-Type-Options"] == "nosniff"
    assert "X-Frame-Options" not in first[2]
    assert "frame-ancestors" not in first[2]["Content-Security-Policy"]
    assert first[1].startswith("<html><body>") is False      # the shim went in first
    assert "aipagerOpenLink" in first[1] and "one</body>" in first[1]
    assert second[0] == 404


def test_the_view_has_no_head_route(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    _s, data, _h = _one(run_async, srv, "POST", "/api/artifacts/open", _hdr(OWNER),
                        {"slug": "s1"})
    head, get = _requests(run_async, srv, [
        ("HEAD", f"/artifact-view/{data['ticket']}", {}, None),
        ("GET", f"/artifact-view/{data['ticket']}", {}, None)])
    assert head[0] == 405
    assert get[0] == 200


def test_a_member_cannot_open_an_unshared_artifact(mk_bot, run_async, fake):
    sv.save_shares({BOB: {"s2"}})
    srv = _server(mk_bot)
    refused, shared = _requests(run_async, srv, [
        ("POST", "/api/artifacts/open", _hdr(BOB), {"slug": "s1"}),
        ("POST", "/api/artifacts/open", _hdr(BOB), {"slug": "s2"})])
    assert refused[0] == 404 and refused[1] == {"error": "not_found", "url": ""}
    assert shared[0] == 200 and shared[1]["ticket"]
    assert not [c for c in fake.reads() if c[1]["slug"] == "s1"]


def test_open_refuses_a_bad_body(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    assert _one(run_async, srv, "POST", "/api/artifacts/open", _hdr(OWNER), {})[0] == 400
    assert _one(run_async, srv, "POST", "/api/artifacts/open", _hdr(OWNER),
                {"slug": 5})[0] == 400


def test_a_page_too_big_says_so_with_its_link(mk_bot, run_async, fake, monkeypatch):
    monkeypatch.setattr(sv, "PAGE_LIMIT", 4)
    srv = _server(mk_bot)
    _requests(run_async, srv, [("GET", "/api/artifacts", _hdr(OWNER), None)])
    status, data, _ = _one(run_async, srv, "POST", "/api/artifacts/open", _hdr(OWNER),
                           {"slug": "s1"})
    assert status == 413 and data["url"] == "https://claude.ai/artifact/s1"


def test_an_unknown_ticket_is_gone(mk_bot, run_async, fake):
    assert _one(run_async, _server(mk_bot), "GET", "/artifact-view/abc", {}, None)[0] == 404


# ---- the share page -----------------------------------------------------------------

def test_only_the_owner_reads_the_share_page(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    assert _one(run_async, srv, "GET", "/api/artifacts/shares", _hdr(ADMIN))[0] == 403
    assert _one(run_async, srv, "GET", "/api/artifacts/shares", _hdr(BOB))[0] == 403
    assert _one(run_async, _server(mk_bot, with_owner_dm=False), "GET",
                "/api/artifacts/shares", _hdr(OWNER, GROUP))[0] == 409
    status, data, _ = _one(run_async, srv, "GET", "/api/artifacts/shares", _hdr(OWNER))
    assert status == 200
    assert [(p["id"], p["label"]) for p in data["people"]] == [("555", "ada"), ("222", "bob")]
    assert data["people"][1]["chats"] == ["team", "bob DM"]
    assert [a["slug"] for a in data["artifacts"]] == ["s1", "s2"]
    assert data["shares"] == {}


def test_the_owner_shares_and_unshares(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    added, = _requests(run_async, srv, [
        ("POST", "/api/artifacts/shares", _hdr(OWNER),
         {"add": {"people": ["222", "555"], "slugs": ["s1", "s2"]}})])
    assert added[0] == 200 and added[1]["shares"] == {"222": ["s1", "s2"], "555": ["s1", "s2"]}
    assert sv.load_shares() == {BOB: {"s1", "s2"}, ADMIN: {"s1", "s2"}}
    one, every = _requests(run_async, srv, [
        ("POST", "/api/artifacts/shares", _hdr(OWNER),
         {"remove": {"person": "222", "slugs": ["s1"]}}),
        ("POST", "/api/artifacts/shares", _hdr(OWNER),
         {"remove": {"person": "555", "all": True}})])
    assert one[0] == 200 and every[0] == 200
    assert sv.load_shares() == {BOB: {"s2"}}


@pytest.mark.parametrize("body", [
    {"add": {"people": ["4242"], "slugs": ["s1"]}},          # not someone in the chats
    {"add": {"people": ["111"], "slugs": ["s1"]}},           # the owner themself
    {"add": {"people": ["222"], "slugs": ["s9"]}},           # not in the list
    {"add": {"people": [], "slugs": ["s1"]}},
    {"add": {"people": ["222"], "slugs": []}},
    {"add": {"people": [True], "slugs": ["s1"]}},
    {"remove": {"person": "x", "all": True}},
    {"remove": {"person": "222"}},
    {"add": {"people": ["222"], "slugs": ["s1"]}, "remove": {"person": "222", "all": True}},
    {},
], ids=["stranger", "owner", "unlisted", "no-people", "no-slugs", "bool-id", "bad-person",
        "remove-what", "both", "empty"])
def test_a_bad_share_request_changes_nothing(mk_bot, run_async, fake, body):
    sv.save_shares({BOB: {"s2"}})
    status, _data, _h = _one(run_async, _server(mk_bot), "POST", "/api/artifacts/shares",
                             _hdr(OWNER), body)
    assert status == 400
    assert sv.load_shares() == {BOB: {"s2"}}


def test_only_the_owner_changes_shares(mk_bot, run_async, fake):
    body = {"add": {"people": ["222"], "slugs": ["s1"]}}
    for who in (ADMIN, BOB):
        assert _one(run_async, _server(mk_bot), "POST", "/api/artifacts/shares",
                    _hdr(who), body)[0] == 403
    assert sv.load_shares() == {}


def test_share_writes_are_rate_limited(mk_bot, run_async, fake, monkeypatch):
    srv = _server(mk_bot)
    monkeypatch.setattr(srv, "_allow_write", lambda user_id: False)
    assert _one(run_async, srv, "POST", "/api/artifacts/shares", _hdr(OWNER),
                {"add": {"people": ["222"], "slugs": ["s1"]}})[0] == 429
    assert sv.load_shares() == {}


# ---- review 1 -------------------------------------------------------------------------

def test_the_share_routes_are_for_the_owners_private_chat(mk_bot, run_async, fake):
    srv = _server(mk_bot)
    got = _one(run_async, srv, "GET", "/api/artifacts/shares", _hdr(OWNER, GROUP))
    assert got[0] == 403 and got[1] == {"error": "private_only"}
    body = {"add": {"people": ["222"], "slugs": ["s1"]}}
    assert _one(run_async, srv, "POST", "/api/artifacts/shares", _hdr(OWNER, GROUP),
                body)[0] == 403
    assert sv.load_shares() == {}


def test_removing_access_never_asks_claude_ai(mk_bot, run_async, fake):
    from aipager.artifacts import helper
    sv.save_shares({BOB: {"s1", "s2"}})
    fake.raise_on["list_artifacts"] = helper.Unavailable("timeout")
    status, data, _ = _one(run_async, _server(mk_bot), "POST", "/api/artifacts/shares",
                           _hdr(OWNER), {"remove": {"person": "222", "slugs": ["s1"]}})
    assert status == 200 and sv.load_shares() == {BOB: {"s2"}}
    assert fake.calls == []


def test_only_the_owner_can_force_a_fresh_list(mk_bot, run_async, fake):
    sv.save_shares({BOB: {"s1"}})
    srv = _server(mk_bot)
    _requests(run_async, srv, [("GET", "/api/artifacts", _hdr(BOB), None)])
    _requests(run_async, srv, [("GET", "/api/artifacts?fresh=1", _hdr(BOB), None),
                               ("GET", "/api/artifacts?fresh=1", _hdr(BOB), None)])
    assert len([c for c in fake.calls if c[0] == "list_artifacts"]) == 1
    _requests(run_async, srv, [("GET", "/api/artifacts?fresh=1", _hdr(OWNER), None)])
    assert len([c for c in fake.calls if c[0] == "list_artifacts"]) == 2


def test_an_artifact_shared_with_the_owner_stays_off_the_share_page(mk_bot, run_async, fake):
    from tests.test_artifacts_service import _entry, _list_answer
    fake.lists = [_list_answer(_entry("s1", "Report"), _entry("s2", "Theirs", ownership="shared"))]
    srv = _server(mk_bot)
    listed, shares, refused = _requests(run_async, srv, [
        ("GET", "/api/artifacts", _hdr(OWNER), None),
        ("GET", "/api/artifacts/shares", _hdr(OWNER), None),
        ("POST", "/api/artifacts/shares", _hdr(OWNER),
         {"add": {"people": ["222"], "slugs": ["s2"]}})])
    assert {i["slug"]: i["mine"] for i in listed[1]["items"]} == {"s1": True, "s2": False}
    assert [a["slug"] for a in shares[1]["artifacts"]] == ["s1"]
    assert refused[0] == 400 and sv.load_shares() == {}


def test_the_owner_is_told_why_artifacts_are_unavailable(mk_bot, run_async, fake):
    from aipager.artifacts import helper
    fake.raise_on["list_artifacts"] = helper.Unavailable("unsupported")
    fake.raise_on["get_artifact"] = helper.Unavailable("unsupported")
    srv = _server(mk_bot)
    listed, opened = _requests(run_async, srv, [
        ("GET", "/api/artifacts", _hdr(OWNER), None),
        ("POST", "/api/artifacts/open", _hdr(OWNER), {"slug": "s1"})])
    assert (listed[1]["state"], listed[1]["reason"]) == ("unavailable", "unsupported")
    assert opened[0] == 503 and opened[1]["reason"] == "unsupported"


@pytest.mark.parametrize("html, starts", [
    (b"<!doctype html><html><head><title>t</title></head><body>x</body></html>",
     b"<!doctype html><script>"),
    (b"<html><body>x</body></html>", b"<script>"),
    (b"<!DOCTYPE html><p>x</p>", b"<!DOCTYPE html><script>"),
    (b"<p>x</p>", b"<script>"),
    (b"<body><p>&lt;head&gt; <head> in the text</p></body>", b"<script>"),
    # Review 3: the page cannot move the shim past its own code.
    (b"<!doctype html><!-- <head> --><html><head></head><body></body></html>",
     b"<!doctype html><script>"),
    (b"<!doctype html><script>evil()</script><html><head></head></html>",
     b"<!doctype html><script>(function"),
    (b"\xef\xbb\xbf<!doctype html><html></html>", b"\xef\xbb\xbf<!doctype html><script>"),
    (b"\xef\xbb\xbf<p>x</p>", b"\xef\xbb\xbf<script>"),
], ids=["head", "html-only", "doctype-only", "fragment", "head-after-body",
        "head-in-comment", "script-before-head", "bom", "bom-fragment"])
def test_the_shim_goes_first(html, starts):
    built = art_page.build(html)
    assert built.startswith(starts)
    assert built.count(art_page.SHIM.encode()) == 1
    assert built.replace(art_page.SHIM.encode(), b"") == html


@pytest.mark.parametrize("html", [
    b"<!-- c --><!doctype html><html></html>",
    b'<?xml version="1.0"?>\n<!DOCTYPE html><html></html>',
    # Review 5: however the browser ends a comment, a script between
    # comments before the doctype runs after the shim.
    b"<!-- a --><script>evil()</script><!-- b --><!doctype html><html></html>",
    b"<!--><script>evil()</script>--><!doctype html><html></html>",
    b"<!-- a --!><script>evil()</script><!-- b --><!doctype html><html></html>",
    b"<!---><script>evil()</script><!doctype html><html></html>",
    # Review 4: a script before the doctype.
    b"<script>evil()</script><!doctype html><html></html>",
], ids=["comment", "xml-declaration", "script-between-comments", "empty-comment",
        "bang-end", "dash-comment", "script-before-doctype"])
def test_a_doctype_after_anything_gets_one_first_and_the_shim(html):
    """Standards mode kept, the page's own text untouched after them."""
    built = art_page.build(html)
    assert built == b"<!doctype html>" + art_page.SHIM.encode() + html


def test_no_input_makes_the_shim_slow():
    """Review 5: a regex over comments took seconds for a few hundred
    bytes, on the daemon's loop."""
    import threading
    for html in (b"<!-- x -->" * 20000, b"<!--" * 50000, b" " * 1_000_000 + b"<p>",
                 b"<!doctype" + b" " * 1_000_000):
        # In a thread with a deadline: a slow build fails here, never hangs.
        worker = threading.Thread(target=art_page.build, args=(html,), daemon=True)
        worker.start()
        worker.join(2.0)
        assert not worker.is_alive()


def test_white_space_before_the_doctype_keeps_it_first():
    html = b"\n  <!doctype html><html></html>"
    assert art_page.build(html) == b"\n  <!doctype html>" + art_page.SHIM.encode() + b"<html></html>"


# ---- review 2: a Share waiting on the list never undoes a Remove access ----------------

def test_a_waiting_share_never_brings_back_a_removed_person(mk_bot, run_async, fake):
    import asyncio
    sv.save_shares({BOB: {"s1"}})
    srv = _server(mk_bot)
    gate = {}
    real_call = fake.call

    async def slow_call(tool, arguments):
        if tool == "list_artifacts":
            await gate["release"].wait()
        return await real_call(tool, arguments)
    fake.call = slow_call

    async def _run():
        gate["release"] = asyncio.Event()
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            add = asyncio.ensure_future(client.post(
                "/api/artifacts/shares", headers=_hdr(OWNER),
                json={"add": {"people": ["555"], "slugs": ["s1"]}}))
            for _ in range(20):
                await asyncio.sleep(0)
            removed = await client.post("/api/artifacts/shares", headers=_hdr(OWNER),
                                        json={"remove": {"person": "222", "all": True}})
            assert removed.status == 200
            gate["release"].set()
            added = await add
            assert added.status == 200
        finally:
            await client.close()
    run_async(_run())
    assert sv.load_shares() == {ADMIN: {"s1"}}


# ---- artifacts made from a type open on claude.ai ---------------------------------------

def _typed_list(fake):
    from tests.test_artifacts_service import _list_answer
    fake.lists = [_list_answer(
        {"slug": "s1", "title": "Report", "version": "v1", "rel": "mine",
         "url": "https://claude.ai/artifact/s1"},
        {"slug": "s2", "title": "Deck", "version": "v1", "rel": "mine",
         "made_from_type": True, "type_slug": "slides",
         "url": "https://claude.ai/artifact/s2"})]


def test_a_typed_row_carries_its_link_and_is_not_shareable(mk_bot, run_async, fake):
    _typed_list(fake)
    _s, data, _h = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(OWNER))
    rows = {i["slug"]: i for i in data["items"]}
    assert rows["s2"]["outside"] is True and rows["s2"]["url"] == "https://claude.ai/artifact/s2"
    assert rows["s2"]["shareable"] is False and rows["s1"]["shareable"] is True
    assert "outside" not in rows["s1"] and "url" not in rows["s1"]
    assert data["can_share"] is True


def test_each_row_says_its_kind_for_its_card(mk_bot, run_async, fake):
    from tests.test_artifacts_service import _list_answer
    fake.lists = [_list_answer(
        {"slug": "s1", "title": "Report", "version": "v1", "rel": "mine"},
        {"slug": "s2", "title": "Plan", "version": "v1", "rel": "mine",
         "made_from_type": True, "type_title": "Docs"},
        {"slug": "s3", "title": "Odd", "version": "v1", "rel": "mine",
         "made_from_type": True, "type_title": "Whiteboards"})]
    _s, data, _h = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(OWNER))
    kinds = {i["slug"]: i["kind"] for i in data["items"]}
    assert kinds == {"s1": "page", "s2": "doc", "s3": "typed"}


def test_only_typed_artifacts_leave_nothing_to_share(mk_bot, run_async, fake):
    from tests.test_artifacts_service import _list_answer
    fake.lists = [_list_answer({"slug": "s2", "title": "Deck", "rel": "mine",
                                "made_from_type": True})]
    _s, data, _h = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(OWNER))
    assert data["can_share"] is False


def test_opening_a_typed_artifact_answers_its_link(mk_bot, run_async, fake):
    _typed_list(fake)
    srv = _server(mk_bot)
    _requests(run_async, srv, [("GET", "/api/artifacts", _hdr(OWNER), None)])
    status, data, _ = _one(run_async, srv, "POST", "/api/artifacts/open", _hdr(OWNER),
                           {"slug": "s2"})
    assert (status, data) == (409, {"error": "opens_outside",
                                    "url": "https://claude.ai/artifact/s2"})
    assert not fake.reads()


def test_a_typed_artifact_stays_off_the_share_page(mk_bot, run_async, fake):
    _typed_list(fake)
    srv = _server(mk_bot)
    shares, refused = _requests(run_async, srv, [
        ("GET", "/api/artifacts/shares", _hdr(OWNER), None),
        ("POST", "/api/artifacts/shares", _hdr(OWNER),
         {"add": {"people": ["222"], "slugs": ["s2"]}})])
    assert [a["slug"] for a in shares[1]["artifacts"]] == ["s1"]
    assert refused[0] == 400 and sv.load_shares() == {}


def test_the_owners_slides_deck_is_a_plain_row_that_opens_in_the_app(mk_bot, run_async, fake):
    from aipager.artifacts import deck as dk
    from tests.test_artifacts_service import _list_answer
    fake.lists = [_list_answer({"slug": "s2", "title": "Deck", "version": "v1", "rel": "mine",
                                "made_from_type": True, "type_slug": dk.SLIDES_TYPE,
                                "url": "https://claude.ai/artifact/s2"})]
    _s, data, _h = _one(run_async, _server(mk_bot), "GET", "/api/artifacts", _hdr(OWNER))
    row = data["items"][0]
    assert "outside" not in row and "url" not in row
    assert row["shareable"] is True and data["can_share"] is True
