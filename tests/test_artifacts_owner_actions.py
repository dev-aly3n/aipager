"""The owner's actions on their own artifacts (operator, 2026-12-13: "owner
also should be able to for example delete the artifact from there ... give
those access to the owner only ... a give access to... option").

- The helper: a delete is an ``mcp_call`` with ``check_permissions``, so
  Claude Code's own permission check decides it; its question comes back
  as ``can_use_tool`` and is answered yes only for the one armed call. The
  shapes are the real Claude Code 2.1.346's, read in a sandbox.
- The service: the list is read again, only the owner's own artifact is
  deleted, with the title the connector gave, and everything kept of it
  goes.
- The route: the share routes' gate, then the service; the shares of a
  deleted artifact go.
- The page: the ⋯ only for the owner's own, its menu, the delete dialog
  and the access page's switches (node with small stand-ins)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess

import pytest

from aipager.artifacts import helper as h
from aipager.artifacts import service as sv
from aipager.miniapp.static._app import APP_JS
from tests.test_artifacts_helper import CAP, FakeClaude, Spawner
from tests.test_artifacts_miniapp import (
    ADMIN,
    BOB,
    GROUP,
    OWNER,
    _hdr,
    _one,
    _requests,
    _server,
)
from tests.test_artifacts_service import FakeHelper, _entry, _list_answer
from tests.test_miniapp_preferences_api import BOT_TOKEN

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


TOOL = "mcp__claude-artifacts__delete_artifact"
ARGS = {"slug": "s1", "artifact_title": "Report"}


# ---- the helper: a checked call and the permission question -----------------------

class CheckingClaude(FakeClaude):
    """A fake Claude Code that, for a checked call, asks the host first
    (``can_use_tool``, as 2.1.346 does) with *ask* (a function of the call
    giving the request bodies to send) and runs the tool only on an allow
    to every one of them."""

    def __init__(self, args, *, ask=None, commands=(), **kw):
        super().__init__(args, **kw)
        self.commands = list(commands)
        self.ask = ask or (lambda req: [self.question(req["tool"], req["arguments"])])
        self.waiting: dict[str, tuple] = {}
        self.answers: list[dict] = []
        self.ran: list[tuple[str, dict]] = []

    @staticmethod
    def question(tool, arguments, **extra):
        body = {"subtype": "can_use_tool", "tool_name": tool,
                "mcp_server": {"name": "claude-artifacts", "source": "claudeai"},
                "display_name": "Delete Artifact", "input": arguments,
                "server_policy_ask_only": False, "checked_call_ask_only": False,
                "requires_user_interaction": True, "default_to_no": True,
                "tool_use_id": "toolu_mcp_call_1", "suppress_always_allow_rule": True}
        body.update(extra)
        return body

    def on_line(self, msg):
        if msg.get("type") == "control_response":
            self.answers.append(msg["response"])
            rid = msg["response"]["request_id"]
            call = self.waiting.pop(rid, None)
            if call is not None:
                self._settle(call)
            return
        req = msg["request"]
        if req["subtype"] == "initialize" and self.commands:
            self.requests.append(msg)
            self.answer(msg["request_id"], {"commands": self.commands,
                                            "capabilities": list(self.caps)})
            return
        if req["subtype"] == "mcp_call" and req.get("check_permissions") is True:
            self.requests.append(msg)
            questions = self.ask(req)
            if not questions:
                self._run(msg["request_id"], req)
                return
            state = {"rid": msg["request_id"], "req": req, "left": len(questions),
                     "denied": None}
            for n, body in enumerate(questions):
                qid = f"q{len(self.answers)}-{n}-{msg['request_id']}"
                self.waiting[qid] = (state,)
                self.stdout.queue.put_nowait((json.dumps(
                    {"type": "control_request", "request_id": qid, "request": body})
                    + "\n").encode())
            return
        super().on_line(msg)

    def _settle(self, call):
        state, = call
        answer = self.answers[-1]
        body = answer.get("response") or {}
        if answer.get("subtype") != "success" or body.get("behavior") != "allow":
            state["denied"] = body.get("message") or answer.get("error") or "denied"
        state["left"] -= 1
        if state["left"] == 0:
            if state["denied"] is not None:
                self.answer(state["rid"], error="The tool did not run: " + state["denied"])
            else:
                self._run(state["rid"], state["req"])

    def _run(self, rid, req):
        self.ran.append((req["tool"], req["arguments"]))
        self.answer(rid, {"content": [{"type": "text", "text": "deleted"}]})


@pytest.fixture
def checking(monkeypatch):
    sp = Spawner()

    async def _spawn(binary, *args, **kwargs):
        kw = sp.per_call.pop(0) if sp.per_call else sp.kw
        proc = CheckingClaude(args, **kw)
        proc.kwargs = kwargs
        sp.procs.append(proc)
        return proc

    async def _thread(fn, *a):
        return fn(*a)

    async def _no_sleep(_s):
        await asyncio.sleep(0)

    monkeypatch.setattr(h, "_create_subprocess_exec", _spawn)
    monkeypatch.setattr(h, "_killpg", lambda pid, sig: None)
    monkeypatch.setattr(h, "_launch_env", lambda: {"HOME": "/home/alice"})
    monkeypatch.setattr(h, "_to_thread", _thread)
    monkeypatch.setattr(h, "_sleep", _no_sleep)
    monkeypatch.setattr("aipager.usage_refresh._binary", lambda: "/fake/bin/claude")
    sp.kw = {"caps": (CAP, h.CHECK_CAPABILITY)}
    return sp


def _mcp_calls(proc):
    return [r["request"] for r in proc.requests if r["request"]["subtype"] == "mcp_call"]


def test_the_helper_asks_its_host_for_permission_answers(checking, run_async):
    helper = h.Helper()
    run_async(helper.call("list_artifacts", {}))
    args = checking.procs[0].args
    i = args.index("--permission-prompt-tool")
    assert args[i + 1] == "stdio"
    helper.stop_all()


async def _yes(_question):
    return True


async def _no(_question):
    return False


def test_a_read_is_never_checked_and_a_delete_always_is(checking, run_async):
    helper = h.Helper()

    async def _both():
        await helper.call("get_artifact", {"slug": "s1"})
        return await helper.call_checked("delete_artifact", ARGS, _yes)
    assert run_async(_both()) == "deleted"
    read, delete = _mcp_calls(checking.procs[0])
    assert "check_permissions" not in read
    assert delete["check_permissions"] is True and delete["result_not_for_model"] is True
    assert delete["tool"] == TOOL and delete["arguments"] == ARGS
    helper.stop_all()


def test_claude_codes_question_is_put_to_the_person_and_their_yes_runs_it(checking, run_async):
    # The live question: delete_artifact needs a person for each call.
    seen = []

    async def _person(question):
        seen.append(question)
        return True
    helper = h.Helper()
    run_async(helper.call_checked("delete_artifact", ARGS, _person))
    proc = checking.procs[0]
    assert [q["tool_name"] for q in seen] == [TOOL]
    assert seen[0]["requires_user_interaction"] is True
    assert proc.ran == [(TOOL, ARGS)]
    allow = [a for a in proc.answers if a["subtype"] == "success"]
    assert [a["response"] for a in allow] == [{"behavior": "allow", "updatedInput": ARGS}]
    helper.stop_all()


async def _raises(_question):
    raise RuntimeError("the page went away")


async def _not_true(_question):
    return "yes"


@pytest.mark.parametrize("person", [_no, _raises, _not_true, None],
                         ids=["no", "error", "not-true", "nobody"])
def test_anything_but_the_persons_yes_is_a_no(checking, run_async, person):
    helper = h.Helper()
    with pytest.raises(h.ToolError) as e:
        run_async(helper.call_checked("delete_artifact", ARGS, person))
    proc = checking.procs[0]
    assert proc.ran == [] and sv.REFUSED_RE.match(e.value.text)
    assert proc.answers[-1]["response"] == {"behavior": "deny", "message": h.DENY_MESSAGE}
    helper.stop_all()


def test_a_person_who_does_not_answer_in_time_is_a_no(checking, run_async, monkeypatch):
    monkeypatch.setattr(h, "ASK_WAIT", 0.05)

    async def _away(_question):
        await asyncio.Event().wait()
    helper = h.Helper()
    with pytest.raises(h.ToolError):
        run_async(helper.call_checked("delete_artifact", ARGS, _away))
    assert checking.procs[0].ran == []
    assert checking.procs[0].answers[-1]["response"]["behavior"] == "deny"
    helper.stop_all()


def test_reads_go_on_while_the_person_thinks(checking, run_async):
    helper = h.Helper()
    gate = {}

    async def _go():
        gate["ev"] = asyncio.Event()

        async def _slow(_question):
            await gate["ev"].wait()
            return True
        delete = asyncio.ensure_future(helper.call_checked("delete_artifact", ARGS, _slow))
        for _ in range(10):
            await asyncio.sleep(0)
        listed = await asyncio.wait_for(helper.call("list_artifacts", {}), 1)
        assert not delete.done() and checking.procs[0].ran == []
        gate["ev"].set()
        return listed, await delete
    assert run_async(_go()) == ("ok", "deleted")
    helper.stop_all()


@pytest.mark.parametrize("question", [
    CheckingClaude.question(TOOL, ARGS | {"slug": "s2"}),
    CheckingClaude.question(TOOL, ARGS | {"artifact_title": "Plan"}),
    CheckingClaude.question(TOOL, ARGS | {"extra": 1}),
    CheckingClaude.question("mcp__claude-artifacts__publish_version", ARGS),
    CheckingClaude.question("Bash", {"command": "rm -rf /"}),
    CheckingClaude.question(TOOL, ARGS) | {"subtype": "something_else"},
], ids=["other-slug", "other-title", "more-input", "other-tool", "not-artifacts",
        "not-can-use-tool"])
def test_a_question_about_anything_else_is_a_no_without_asking(checking, run_async, question):
    checking.kw = {"caps": (CAP, h.CHECK_CAPABILITY), "ask": lambda req: [question]}
    asked = []

    async def _person(q):
        asked.append(q)
        return True
    helper = h.Helper()
    with pytest.raises(h.ToolError) as e:
        run_async(helper.call_checked("delete_artifact", ARGS, _person))
    proc = checking.procs[0]
    assert proc.ran == [] and asked == []
    assert sv.REFUSED_RE.match(e.value.text)
    if question["subtype"] == "can_use_tool":
        assert proc.answers[-1]["response"]["behavior"] == "deny"
        assert proc.answers[-1]["response"]["message"] == h.DENY_MESSAGE
    else:
        assert proc.answers[-1]["subtype"] == "error"
    helper.stop_all()


def test_only_the_first_question_is_put_to_the_person(checking, run_async):
    # Two questions for the one call: the second is a no (one-shot).
    checking.kw = {"caps": (CAP, h.CHECK_CAPABILITY),
                   "ask": lambda req: [CheckingClaude.question(TOOL, ARGS)] * 2}
    asked = []

    async def _person(q):
        asked.append(q)
        return True
    helper = h.Helper()
    with pytest.raises(h.ToolError):
        run_async(helper.call_checked("delete_artifact", ARGS, _person))
    assert len(asked) == 1
    assert sorted(a["response"]["behavior"] for a in checking.procs[0].answers) == [
        "allow", "deny"]
    assert checking.procs[0].ran == []
    helper.stop_all()


def test_a_question_with_no_call_waiting_is_refused(checking, run_async):
    helper = h.Helper()

    async def _go():
        await helper.call_checked("delete_artifact", ARGS, _yes)
        # Out of the blue: Claude Code asks about the very call that was
        # allowed before, with nothing armed now.
        checking.procs[0].stdout.queue.put_nowait((json.dumps({
            "type": "control_request", "request_id": "late",
            "request": CheckingClaude.question(TOOL, ARGS)}) + "\n").encode())
        for _ in range(20):
            await asyncio.sleep(0)
    run_async(_go())
    proc = checking.procs[0]
    late = [a for a in proc.answers if a["request_id"] == "late"]
    assert late and late[0]["response"]["behavior"] == "deny"
    assert helper._armed is None
    helper.stop_all()


def test_the_armed_call_goes_when_the_call_fails(checking, run_async):
    helper = h.Helper()
    with pytest.raises(h.ToolError):
        run_async(helper.call_checked("delete_artifact", ARGS, _no))
    assert helper._armed is None
    helper.stop_all()


def test_a_claude_code_that_cannot_check_deletes_nothing(checking, run_async):
    # An older one ignores check_permissions and would run the tool
    # unchecked: no call is sent at all.
    checking.kw = {"caps": (CAP,)}
    helper = h.Helper()

    async def _go():
        with pytest.raises(h.Unavailable) as e:
            await helper.call_checked("delete_artifact", ARGS, _yes)
        assert e.value.reason == "unsupported"
        assert _mcp_calls(checking.procs[0]) == []
        # Reads still work on it.
        return await helper.call("list_artifacts", {})
    assert run_async(_go()) == "ok"
    assert checking.procs[0].ran == []
    helper.stop_all()


def test_match_finds_only_the_armed_calls_first_question():
    helper = h.Helper()
    good = CheckingClaude.question(TOOL, ARGS)
    assert helper._match(good) is None                       # nothing armed
    helper._armed = (TOOL, dict(ARGS), _yes)
    assert helper._match(None) is None
    assert helper._match(good | {"subtype": "can_use_tool_v2"}) is None
    assert helper._armed is not None
    assert helper._match(good) is _yes
    assert helper._armed is None and helper._match(good) is None


def test_a_checked_call_may_wait_for_the_person(checking, run_async, monkeypatch):
    seen = []
    real = h.Helper._control

    async def _spy(self, request, timeout):
        seen.append((request.get("subtype"), timeout))
        return await real(self, request, timeout)
    monkeypatch.setattr(h.Helper, "_control", _spy)
    helper = h.Helper()

    async def _go():
        await helper.call("list_artifacts", {})
        await helper.call_checked("delete_artifact", ARGS, _yes)
    run_async(_go())
    calls = [t for sub, t in seen if sub == "mcp_call"]
    assert calls == [h.CALL_TIMEOUT, h.CALL_TIMEOUT + h.ASK_WAIT]
    helper.stop_all()


# ---- the service --------------------------------------------------------------------

class DeletingHelper(FakeHelper):
    def __init__(self):
        super().__init__()
        self.checked: list[tuple[str, dict]] = []
        self.check_raises: Exception | None = None
        #: The connector's list once the delete went through, if given.
        self.after_delete: str | None = None
        #: Whether Claude Code asks a person (False: the owner's own rules
        #: allow it outright).
        self.asks = False
        self.delay = 0.0
        self.yes_delay = 0.0
        self.refuse_after_yes = False

    async def call_checked(self, tool, arguments, ask=None):
        self.checked.append((tool, dict(arguments)))
        if self.check_raises is not None:
            raise self.check_raises
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.asks:
            # Claude Code asks (delete_artifact needs a person each time).
            yes = ask is not None and await ask({"tool_name": tool, "input": arguments}) is True
            if not yes:
                raise h.ToolError("The tool did not run: " + h.DENY_MESSAGE)
            if self.yes_delay:
                await asyncio.sleep(self.yes_delay)
            if self.refuse_after_yes:
                raise h.ToolError("The tool did not run: a hook said no")
        if self.after_delete is not None:
            self.lists = [self.after_delete]
            self.calls = [c for c in self.calls if c[0] != "list_artifacts"]
        return "deleted"


@pytest.fixture
def dfake():
    return DeletingHelper()


def _lists(fake):
    return len([c for c in fake.calls if c[0] == "list_artifacts"])


def test_a_delete_reads_the_list_again_and_uses_the_connectors_title(dfake, run_async):
    dfake.lists = [_list_answer(_entry("s1", "<untrusted-document-ab12>Q3  report"
                                       "</untrusted-document-ab12>"), _entry("s2", "Plan"))]
    svc = sv.ArtifactService(dfake)

    async def _go():
        await svc.listing()
        before = _lists(dfake)
        got = await svc.delete("s1")
        return before, got
    before, got = run_async(_go())
    assert got == "ok"
    assert _lists(dfake) == before + 1, "a fresh list, not the kept one"
    # The tags go (they are not part of the title); nothing else changes.
    assert dfake.checked == [("delete_artifact", {"slug": "s1", "artifact_title": "Q3  report"})]


def test_a_delete_forgets_everything_kept_of_it(dfake, run_async):
    svc = sv.ArtifactService(dfake)

    async def _go():
        opened = await svc.open("s1", owner=True, person=None, origin="https://app.test")
        other = await svc.open("s2", owner=True, person=None)
        svc._views["v1"] = ("s1", "v1", 1e12, True, None, "", 1e12)
        svc._views["v2"] = ("s2", "v1", 1e12, True, None, "", 1e12)
        assert await svc.delete("s1") == "ok"
        return opened, other
    opened, other = run_async(_go())
    assert opened.ticket not in svc._tickets and other.ticket in svc._tickets
    assert "s1" not in svc._pages and "s2" in svc._pages
    assert list(svc._views) == ["v2"]
    assert [i.slug for i in svc.cached().items] == ["s2"]
    assert svc._listed_at == 0.0, "the next list is read again"


@pytest.mark.parametrize("slug", ["s9", "", "../s1", 7, None])
def test_only_a_listed_slug_is_deleted(dfake, run_async, slug):
    svc = sv.ArtifactService(dfake)
    assert run_async(svc.delete(slug)) == "not_found"
    assert dfake.checked == []


def test_one_shared_with_the_owner_is_never_deleted(dfake, run_async):
    dfake.lists = [_list_answer(_entry("s1", "Report", ownership="shared"))]
    svc = sv.ArtifactService(dfake)
    assert run_async(svc.delete("s1")) == "not_found"
    assert dfake.checked == []


def test_no_list_deletes_nothing(dfake, run_async):
    dfake.raise_on["list_artifacts"] = h.Unavailable("timeout")
    svc = sv.ArtifactService(dfake)
    assert run_async(svc.delete("s1")) == "unavailable"
    assert dfake.checked == []


@pytest.mark.parametrize("error,status", [
    (h.Unavailable("unsupported"), "unsupported"),
    (h.Unavailable("timeout"), "failed"),
    (h.ToolError("The tool did not run: refused-by-aipager:not-the-confirmed-call"), "refused"),
    (h.ToolError("The tool did not run: Claude requested permissions to use it"), "refused"),
    (h.ToolError("Artifact not found, or you are not the owner"), "failed"),
    (RuntimeError("boom"), "failed"),
], ids=["unsupported", "no-answer", "refused-here", "refused-by-rules", "connector", "other"])
def test_a_delete_that_did_not_happen_keeps_the_artifact(dfake, run_async, error, status):
    dfake.check_raises = error
    svc = sv.ArtifactService(dfake)

    async def _go():
        await svc.listing()
        return await svc.delete("s1")
    assert run_async(_go()) == status
    assert [i.slug for i in svc.cached().items] == ["s1", "s2"]


def test_no_answer_reads_the_list_again(dfake, run_async):
    dfake.check_raises = h.Unavailable("timeout")
    svc = sv.ArtifactService(dfake)

    async def _go():
        await svc.listing()
        await svc.delete("s1")
        return svc._listed_at
    assert run_async(_go()) == 0.0


# ---- the route ----------------------------------------------------------------------

@pytest.fixture
def rfake(monkeypatch):
    helper = DeletingHelper()
    monkeypatch.setattr(sv, "SERVICE", sv.ArtifactService(helper))
    return helper


def test_the_owner_deletes_and_nobody_keeps_access(mk_bot, run_async, rfake):
    sv.save_shares({BOB: {"s1", "s2"}, ADMIN: {"s1"}})
    rfake.after_delete = _list_answer(_entry("s2", "Plan"))
    srv = _server(mk_bot)
    deleted, listed = _requests(run_async, srv, [
        ("POST", "/api/artifacts/delete", _hdr(OWNER), {"slug": "s1"}),
        ("GET", "/api/artifacts", _hdr(OWNER), None)])
    assert deleted[0] == 200 and deleted[1] == {"ok": True}
    assert rfake.checked == [("delete_artifact", {"slug": "s1", "artifact_title": "Report"})]
    assert sv.load_shares() == {BOB: {"s2"}}
    assert [i["slug"] for i in listed[1]["items"]] == ["s2"]


@pytest.mark.parametrize("who,scope,status", [
    (ADMIN, None, 403), (BOB, None, 403), (OWNER, GROUP, 403)],
    ids=["admin", "member", "group-chat"])
def test_only_the_owner_in_their_private_chat_deletes(mk_bot, run_async, rfake, who, scope,
                                                      status):
    sv.save_shares({BOB: {"s1"}})
    got = _one(run_async, _server(mk_bot), "POST", "/api/artifacts/delete",
               _hdr(who, scope), {"slug": "s1"})
    assert got[0] == status
    assert rfake.checked == [] and sv.load_shares() == {BOB: {"s1"}}


def test_no_single_owner_deletes_nothing(mk_bot, run_async, rfake):
    got = _one(run_async, _server(mk_bot, with_owner_dm=False), "POST",
               "/api/artifacts/delete", _hdr(OWNER, GROUP), {"slug": "s1"})
    assert got[0] == 409 and rfake.checked == []


def test_deletes_are_rate_limited(mk_bot, run_async, rfake, monkeypatch):
    srv = _server(mk_bot)
    monkeypatch.setattr(srv, "_allow_write", lambda user_id: False)
    assert _one(run_async, srv, "POST", "/api/artifacts/delete", _hdr(OWNER),
                {"slug": "s1"})[0] == 429
    assert rfake.checked == []


@pytest.mark.parametrize("body", [{}, {"slug": ""}, {"slug": 7}, {"slug": "../x"}, [],
                                  {"slug": ["s1"]}])
def test_a_bad_delete_request_deletes_nothing(mk_bot, run_async, rfake, body):
    got = _one(run_async, _server(mk_bot), "POST", "/api/artifacts/delete", _hdr(OWNER), body)
    assert got[0] == 400 and rfake.checked == []


@pytest.mark.parametrize("error,status,code", [
    (h.Unavailable("unsupported"), 409, "unsupported"),
    (h.ToolError("The tool did not run: no"), 403, "refused"),
    (h.ToolError("not the owner"), 503, "failed"),
], ids=["unsupported", "refused", "failed"])
def test_a_refused_delete_says_why_and_keeps_the_shares(mk_bot, run_async, rfake, error,
                                                        status, code):
    rfake.check_raises = error
    sv.save_shares({BOB: {"s1"}})
    got = _one(run_async, _server(mk_bot), "POST", "/api/artifacts/delete", _hdr(OWNER),
               {"slug": "s1"})
    assert (got[0], got[1]) == (status, {"error": code})
    assert sv.load_shares() == {BOB: {"s1"}}


# ---- the route: Claude Code asks, the owner answers ------------------------------

def _ask_then(run_async, srv, *answers):
    """Start a delete of s1, then send each of *answers* (``allow`` values,
    or a dict for the whole body; ``"ID"`` stands for the question's id)."""
    from aiohttp.test_utils import TestClient, TestServer

    async def _run():
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            out = []
            resp = await client.post("/api/artifacts/delete", headers=_hdr(OWNER),
                                     json={"slug": "s1"})
            first = await resp.json()
            out.append((resp.status, first))
            ask_id = (first.get("ask") or {}).get("id", "")
            for item in answers:
                if isinstance(item, tuple):
                    method, path, who, body = item
                    resp = await client.request(method, path, headers=who, json=body)
                else:
                    body = dict(item) if isinstance(item, dict) else {"id": "ID", "allow": item}
                    if body.get("id") == "ID":
                        body["id"] = ask_id
                    resp = await client.post("/api/artifacts/delete/answer",
                                             headers=_hdr(OWNER), json=body)
                text = await resp.text()
                try:
                    out.append((resp.status, json.loads(text)))
                except ValueError:
                    out.append((resp.status, text))
            return out
        finally:
            await client.close()
    return run_async(_run())


def test_claude_codes_question_reaches_the_page_and_a_yes_deletes(mk_bot, run_async, rfake):
    rfake.asks = True
    rfake.after_delete = _list_answer(_entry("s2", "Plan"))
    sv.save_shares({BOB: {"s1", "s2"}})
    first, yes = _ask_then(run_async, _server(mk_bot), True)
    assert first[0] == 200 and first[1]["ask"]["title"] == "Report"
    assert len(first[1]["ask"]["id"]) >= 32, "an unguessable id"
    assert yes == (200, {"ok": True})
    assert sv.load_shares() == {BOB: {"s2"}}


def test_a_no_cancels_and_keeps_everything(mk_bot, run_async, rfake):
    rfake.asks = True
    sv.save_shares({BOB: {"s1"}})
    first, no = _ask_then(run_async, _server(mk_bot), False)
    assert "ask" in first[1] and no == (200, {"cancelled": True})
    assert sv.load_shares() == {BOB: {"s1"}}
    assert len(rfake.checked) == 1


def test_a_question_is_answered_once(mk_bot, run_async, rfake):
    rfake.asks = True
    _first, no, again = _ask_then(run_async, _server(mk_bot), False, True)
    assert no == (200, {"cancelled": True})
    assert again == (410, {"error": "expired"})


@pytest.mark.parametrize("body,status", [
    ({"id": "nope", "allow": True}, 410), ({"id": "ID"}, 400), ({"id": "ID", "allow": "yes"}, 400),
    ({"allow": True}, 400), ({"id": 7, "allow": True}, 400)],
    ids=["unknown-id", "no-allow", "allow-not-bool", "no-id", "id-not-str"])
def test_a_bad_answer_deletes_nothing(mk_bot, run_async, rfake, body, status):
    rfake.asks = True
    rfake.after_delete = _list_answer(_entry("s2", "Plan"))
    sv.save_shares({BOB: {"s1"}})
    _first, bad, no = _ask_then(run_async, _server(mk_bot), body, False)
    assert bad[0] == status and no == (200, {"cancelled": True})
    assert sv.load_shares() == {BOB: {"s1"}}


# (Signed when the test runs: a Telegram sign-in is good for 5 minutes, and
# a long run would reach this test later than that after collecting it.)
@pytest.mark.parametrize("uid,scope", [(ADMIN, None), (BOB, None), (OWNER, GROUP)],
                         ids=["admin", "member", "group-chat"])
def test_only_the_owner_answers(mk_bot, run_async, rfake, uid, scope):
    who = _hdr(uid, scope)
    rfake.asks = True
    srv = _server(mk_bot)
    sv.save_shares({BOB: {"s1"}})
    first, theirs, no = _ask_then(run_async, srv, (
        "POST", "/api/artifacts/delete/answer", who, {"id": "ID", "allow": True}), False)
    assert theirs[0] == 403
    assert no == (200, {"cancelled": True}) and sv.load_shares() == {BOB: {"s1"}}


def test_one_delete_at_a_time(mk_bot, run_async, rfake):
    rfake.asks = True
    _first, second, no = _ask_then(run_async, _server(mk_bot), (
        "POST", "/api/artifacts/delete", _hdr(OWNER), {"slug": "s2"}), False)
    assert second == (409, {"error": "busy"}) and no == (200, {"cancelled": True})
    assert len(rfake.checked) == 1


def test_no_question_in_time_is_a_failure_and_a_later_question_a_no(mk_bot, run_async, rfake,
                                                                    monkeypatch):
    from aipager.miniapp import artifact_routes
    monkeypatch.setattr(artifact_routes, "DELETE_FIRST_WAIT", 0.01)
    rfake.asks = True
    rfake.delay = 0.1
    rfake.after_delete = _list_answer(_entry("s2", "Plan"))
    srv = _server(mk_bot)

    async def _go():
        from aiohttp.test_utils import TestClient, TestServer
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            resp = await client.post("/api/artifacts/delete", headers=_hdr(OWNER),
                                     json={"slug": "s1"})
            first = (resp.status, await resp.json())
            await asyncio.sleep(0.3)             # the question comes late
            return first
        finally:
            await client.close()
    assert run_async(_go()) == (503, {"error": "failed"})
    assert [i.slug for i in sv.SERVICE.cached().items] == ["s1", "s2"], "not deleted"
    assert srv._art_flows() == {}, "the late question got its no and the delete ended"


def test_an_unlisted_slug_is_not_found(mk_bot, run_async, rfake):
    got = _one(run_async, _server(mk_bot), "POST", "/api/artifacts/delete", _hdr(OWNER),
               {"slug": "s9"})
    assert (got[0], got[1]) == (404, {"error": "not_found"})


def test_the_owners_own_rows_carry_their_claude_ai_link(mk_bot, run_async, rfake):
    rfake.lists = [_list_answer(_entry("s1", "Report"),
                                _entry("s2", "Plan", ownership="shared"))]
    sv.save_shares({BOB: {"s1"}})
    srv = _server(mk_bot)
    owner, member = _requests(run_async, srv, [
        ("GET", "/api/artifacts", _hdr(OWNER), None),
        ("GET", "/api/artifacts", _hdr(BOB), None)])
    rows = {i["slug"]: i for i in owner[1]["items"]}
    assert rows["s1"]["link"] == "https://claude.ai/artifact/s1" and rows["s1"]["mine"] is True
    assert "link" not in rows["s2"]
    assert all("link" not in i and "mine" not in i for i in member[1]["items"])


# ---- the page -------------------------------------------------------------------------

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


_DOM = """
var did = { posts: [], notices: [], views: [], opened: null, sheets: [], closes: 0 };
function El(tag, cls) { this.tag = tag; this.className = cls || ''; this.kids = [];
  this.textContent = ''; this.innerHTML = ''; this.on = {}; this.attrs = {}; this.hidden = false;
  this.disabled = false; this.checked = false; var self = this;
  this.classList = { add: function (c) { self.className += ' ' + c; } }; }
El.prototype.appendChild = function (k) { this.kids.push(k); };
El.prototype.setAttribute = function (k, v) { this.attrs[k] = v; };
El.prototype.addEventListener = function (n, f) { this.on[n] = f; };
// Setting innerHTML to "" empties the element, as in a page.
Object.defineProperty(El.prototype, 'innerHTML', {
  get: function () { return this._html || ''; },
  set: function (v) { this._html = v; if (v === '') { this.kids = []; } } });
var els = {};
var document = {
  getElementById: function (id) { return els[id] || (els[id] = new El('div')); },
  createElement: function (tag) { return new El(tag); },
  querySelectorAll: function () { return (els['access-list'] || new El()).kids.map(function (r) { return r.kids[1]; }); }
};
function make(tag, cls) { return new El(tag, cls); }
function icon(n) { return '[' + n + ']'; }
function plain(s) { return s; }
function t(k, p) { return k + (p ? JSON.stringify(p) : ''); }
function tn(k, n) { return k + ':' + n; }
function setText(n, x) { n.textContent = x; }
function joinList(a) { return a.join(', '); }
function personName(p) { return '@' + p.label; }
function haptic() {}
function formatAge() { return 'age'; }
function showNotice(m, k) { did.notices.push([m, k]); }
function showView(v) { did.views.push(v); currentView = { type: v }; }
function showGrid() { did.views.push('grid-back'); }
function renderArtifacts() { did.rendered = (did.rendered || 0) + 1; }
function artLoad() { did.loaded = (did.loaded || 0) + 1; }
function artClearFrame() {}
function handleFetchError() { did.authFailed = true; }
function openExternal(u) { did.external = u; }
function openAccess(s) { did.access = s; }
function openArtifact(s) { did.opened = s; }
var confirmRun = null, confirmCancel = null;
function openConfirm(o) { did.sheets.push(o); confirmRun = o.onConfirm || null; confirmCancel = o.onCancel || null; }
function closeOverlay() { did.closes += 1; confirmRun = null; confirmCancel = null; }
var currentView = { type: 'artifacts' };
var replies = [], held = [];
function artFetch(path, method, body) {
  did.posts.push([path, method || 'GET', body || null]);
  var r = replies.shift();
  return { then: function (ok, bad) { if (r === 'hold') { held.push(ok); }
    else if (r === 'throw') { bad(new Error('x')); } else if (r) { ok(r); } } };
}
"""


def _node(body: str, *functions: str, prelude: str = "") -> dict:
    script = (_DOM + prelude
              + re.search(r"var ART_KIND_ICONS = \{[^}]*\};", APP_JS).group(0) + "\n"
              + re.search(r"var ART_DELETE_ERRORS = \{[^}]*\};", APP_JS).group(0) + "\n"
              + "\n".join(_function(f) for f in functions)
              + "\nvar acc = { slug: '', data: null, seq: 0, busy: false };\n"
              + body + "\nprocess.stdout.write(JSON.stringify(did));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_ITEMS = [
    {"slug": "s1", "title": "Report", "mine": True, "shareable": True, "shared": 2,
     "link": "https://claude.ai/artifact/s1"},
    {"slug": "s2", "title": "Plan", "mine": True, "shareable": False, "outside": True,
     "link": "https://claude.ai/artifact/s2"},
    {"slug": "s3", "title": "Theirs", "mine": False, "shareable": False},
    {"slug": "s4", "title": "Odd", "mine": True, "shareable": True, "shared": 0,
     "link": "https://evil.example/x"},
]


def _art(owner=True):
    return f"var art = {{ data: {{ owner: {json.dumps(owner)}, items: {json.dumps(_ITEMS)} }}, sig: 'x', slug: '' }};\n"


@needs_node
def test_the_owner_acts_only_on_their_own():
    did = _node("did.acts = [artOwnerActs({mine: true}, true), artOwnerActs({mine: false}, true),"
                " artOwnerActs({mine: true}, false), artOwnerActs({mine: 'true'}, true),"
                " artOwnerActs(null, true), artOwnerActs({mine: true}, 'yes')];",
                "artOwnerActs")
    assert did["acts"] == [True, False, False, False, False, False]


@needs_node
@pytest.mark.parametrize("owner,slug,more", [(True, "s1", True), (True, "s3", False),
                                             (False, "s1", False)],
                         ids=["owner-own", "owner-theirs", "member"])
def test_a_card_has_a_menu_only_for_the_owners_own(owner, slug, more):
    item = next(i for i in _ITEMS if i["slug"] == slug)
    did = _node(f"var cell = artRow({json.dumps(item)}, {json.dumps(owner)});"
                "did.cell = cell.className; did.kids = cell.kids.length;"
                "if (cell.kids.length > 1) { did.label = cell.kids[1].attrs['aria-label'];"
                "  cell.kids[1].on.click(); }"
                "function openArtActions(s, from, onPage) { did.menu = [s, from.className, onPage]; }",
                "artRow", "artOwnerActs")
    if more:
        assert did["kids"] == 2 and did["cell"] == "art-cell has-more"
        assert did["label"] == 'ui.artifacts.actions_for{"title":"Report"}'
        assert did["menu"] == ["s1", "art-more", False]
    else:
        assert did["kids"] == 1 and did["cell"] == "art-cell" and "menu" not in did


def _sheet(slug, on_page=False, owner=True):
    return _node(_art(owner) + f"openArtActions({json.dumps(slug)}, new El('button'), {json.dumps(on_page)});"
                 "var s = did.sheets[0];"
                 "if (s) { did.title = s.title; did.sheet = s.sheet; did.noOk = s.noOk;"
                 "  did.rows = s.node.kids[0].kids.map(function (r) {"
                 "    return [r.className, r.innerHTML, r.kids[0].kids.map(function (k) { return k.textContent; })]; });"
                 "  did.tap = function () {}; }",
                 "openArtActions", "artOwnerActs", "artItem", "artActRow", "askDeleteArtifact")


@needs_node
def test_the_menu_offers_access_open_and_delete():
    did = _sheet("s1")
    assert did["title"] == "Report" and did["sheet"] is True and did["noOk"] is True
    assert did["rows"] == [
        ["sheet-choice art-act", "[people]", ["ui.artifacts.give_access", "ui.artifacts.shared_with:2"]],
        ["sheet-choice art-act", "[open]", ["ui.artifacts.open_site"]],
        ["sheet-choice art-act is-danger", "[delete]", ["ui.artifacts.delete"]]]


@needs_node
def test_the_menu_on_the_page_has_no_second_open_button():
    rows = _sheet("s1", on_page=True)["rows"]
    assert [r[1] for r in rows] == ["[people]", "[delete]"]


@needs_node
def test_one_that_cannot_be_shared_has_no_give_access():
    rows = _sheet("s2")["rows"]
    assert [r[1] for r in rows] == ["[open]", "[delete]"]


@needs_node
def test_only_a_claude_ai_link_is_offered():
    rows = _sheet("s4")["rows"]
    assert [r[1] for r in rows] == ["[people]", "[delete]"]
    assert rows[0][2][1] == "ui.artifacts.only_you"


@needs_node
@pytest.mark.parametrize("slug,owner", [("s3", True), ("s1", False), ("s9", True)],
                         ids=["theirs", "member", "unknown"])
def test_no_menu_for_anything_else(slug, owner):
    assert _sheet(slug, owner=owner)["sheets"] == []


def _tap_row(slug, index, replies="[]", extra=""):
    return _node(_art() + f"var replies = {replies};" + extra
                 + f"openArtActions({json.dumps(slug)}, new El('button'), false);"
                 + f"did.sheets[0].node.kids[0].kids[{index}].on.click();",
                 "openArtActions", "artOwnerActs", "artItem", "artActRow", "askDeleteArtifact",
                 "artDeleted")


@needs_node
def test_give_access_opens_its_page_and_open_opens_claude_ai():
    assert _tap_row("s1", 0)["access"] == "s1"
    assert _tap_row("s1", 1)["external"] == "https://claude.ai/artifact/s1"


_ASK = "{status: 200, data: {ask: {id: 'q1', title: 'Report'}}}"
_DELETE_FNS = ("openArtActions", "artOwnerActs", "artItem", "artActRow", "askDeleteArtifact",
               "artDeleted")


def _delete(replies, then="", on_page=False, current=""):
    """Tap Delete in the card's menu with *replies* queued for the page's
    requests, then run *then*."""
    row = 1 if on_page else 2
    return _node(_art() + current + f"var replies = {replies};"
                 + f"openArtActions('s1', new El('button'), {json.dumps(on_page)});"
                 + f"did.sheets[0].node.kids[0].kids[{row}].on.click();" + then
                 + "did.left = art.data.items.map(function (i) { return i.slug; });"
                 "did.titles = did.sheets.map(function (o) { return o.title; });",
                 *_DELETE_FNS)


@needs_node
def test_delete_first_asks_claude_code_then_shows_its_question_in_red():
    did = _delete(f"[{_ASK}]")
    checking, question = did["sheets"][1], did["sheets"][2]
    assert checking["title"] == "ui.artifacts.delete_checking" and checking["noOk"] is True
    assert did["posts"] == [["/api/artifacts/delete", "POST", {"slug": "s1"}]]
    assert question["title"] == 'ui.artifacts.delete_title{"title":"Report"}'
    assert question["body"] == "ui.artifacts.delete_body"
    assert question["confirmLabel"] == "ui.artifacts.delete"
    assert "okClass" not in question, "the default confirm button is the red one"
    assert question["stays"] is True


@needs_node
def test_a_yes_to_the_question_deletes_and_takes_the_card_away():
    did = _delete(f"[{_ASK}, {{status: 200, data: {{ok: true}}}}]", "confirmRun();"
                  "did.canShare = art.data.can_share;")
    assert did["posts"][1] == ["/api/artifacts/delete/answer", "POST", {"id": "q1", "allow": True}]
    assert did["left"] == ["s2", "s3", "s4"] and did["canShare"] is True
    assert did["notices"] == [['ui.artifacts.deleted{"title":"Report"}', "ok"]]


@needs_node
def test_cancel_at_the_question_says_no_and_nothing_else():
    did = _delete(f"[{_ASK}, {{status: 200, data: {{cancelled: true}}}}]", "confirmCancel();")
    assert did["posts"][1] == ["/api/artifacts/delete/answer", "POST", {"id": "q1", "allow": False}]
    assert did["left"] == ["s1", "s2", "s3", "s4"] and did["notices"] == []


@needs_node
def test_cancel_while_claude_code_is_asked_says_no_when_the_question_comes():
    did = _delete("['hold', {status: 200, data: {cancelled: true}}]",
                  "confirmCancel(); held[0](" + _ASK + ");")
    assert did["posts"][1] == ["/api/artifacts/delete/answer", "POST", {"id": "q1", "allow": False}]
    assert did["titles"] == ["Report", "ui.artifacts.delete_checking"], "no question shown"
    assert did["notices"] == []


@needs_node
def test_a_dialog_gone_while_claude_code_is_asked_says_no_too():
    did = _delete("['hold', {status: 200, data: {cancelled: true}}]",
                  "closeOverlay(); held[0](" + _ASK + ");")
    assert did["posts"][1][2] == {"id": "q1", "allow": False}
    assert len(did["sheets"]) == 2


@needs_node
def test_when_claude_code_does_not_ask_the_delete_just_ends():
    # The owner's own rules allow it outright.
    did = _delete("[{status: 200, data: {ok: true}}]")
    assert len(did["posts"]) == 1 and did["left"] == ["s2", "s3", "s4"]
    assert did["titles"] == ["Report", "ui.artifacts.delete_checking"]


@needs_node
def test_deleting_the_open_artifact_goes_back_to_the_list():
    did = _delete(f"[{_ASK}, {{status: 200, data: {{ok: true}}}}]", "confirmRun();",
                  on_page=True, current="art.slug = 's1'; currentView = { type: 'artifact' };")
    assert did["views"] == ["grid-back"]


_ERRORS = [
    ("{status: 409, data: {error: 'unsupported'}}", "ui.artifacts.delete_too_old"),
    ("{status: 403, data: {error: 'refused'}}", "ui.artifacts.delete_refused"),
    ("{status: 404, data: {error: 'not_found'}}", "ui.artifacts.gone"),
    ("{status: 403, data: {error: 'private_only'}}", "ui.artifacts.private_only"),
    ("{status: 410, data: {error: 'expired'}}", "ui.artifacts.delete_expired"),
    ("{status: 503, data: {error: 'failed'}}", "ui.artifacts.delete_failed"),
    ("{status: 200, data: {}}", "ui.artifacts.delete_failed"),
    ("{status: 503, data: {error: 'toString'}}", "ui.artifacts.delete_failed"),
    ("'throw'", "ui.artifacts.delete_failed"),
]
_ERROR_IDS = ["too-old", "refused", "gone", "group", "expired", "failed", "no-ok", "proto-key",
              "network"]


@needs_node
@pytest.mark.parametrize("reply,notice", _ERRORS, ids=_ERROR_IDS)
def test_a_delete_that_cannot_start_says_why_and_keeps_the_card(reply, notice):
    did = _delete(f"[{reply}]")
    assert did["notices"] == [[notice, "err"]]
    assert did["left"] == ["s1", "s2", "s3", "s4"] and did["loaded"] == 1


@needs_node
@pytest.mark.parametrize("reply,notice", _ERRORS, ids=_ERROR_IDS)
def test_a_yes_that_fails_says_why_and_keeps_the_card(reply, notice):
    did = _delete(f"[{_ASK}, {reply}]", "confirmRun();")
    assert did["notices"] == [[notice, "err"]]
    assert did["left"] == ["s1", "s2", "s3", "s4"] and did["loaded"] == 1


@needs_node
def test_while_the_yes_runs_the_dialog_cannot_be_dismissed_or_sent_twice():
    did = _delete(f"[{_ASK}]",                         # the yes gets no answer yet
                  "var run = confirmRun; run(); run();"
                  "var closes = did.closes; confirmCancel(); did.afterCancel = did.closes - closes;"
                  "did.ok = [els['confirm-ok'].disabled, els['confirm-ok'].textContent];"
                  "did.cancelOff = els['confirm-cancel'].disabled;")
    assert [p[0] for p in did["posts"]] == ["/api/artifacts/delete",
                                            "/api/artifacts/delete/answer"]
    assert did["afterCancel"] == 0
    assert did["ok"] == [True, "ui.artifacts.deleting"] and did["cancelOff"] is True


_ACCESS = ("acc.slug = 's1'; acc.seq = 1;"
           "acc.data = {people: [{id: '222', label: 'bob', chats: ['team']},"
           "                     {id: '555', label: 'ada', chats: []}],"
           "            artifacts: [{slug: 's1', title: 'Report'}], shares: {'222': ['s1']}};")


def _access(body, replies="[]"):
    return _node(_art() + f"var replies = {replies};" + _ACCESS + "renderAccess();" + body,
                 "renderAccess", "accessOn", "accessFlip", "accessStatus", "artSharedCount",
                 "artItem")


def _switches():
    return ("did.sw = els['access-list'].kids.map(function (r) {"
            " var s = r.kids[1]; return [s.attrs['data-person'], s.checked, s.attrs.role,"
            " s.attrs['aria-checked'], s.disabled]; });")


@needs_node
def test_the_access_page_shows_a_switch_per_person():
    did = _access(_switches() + "did.names = els['access-list'].kids.map(function (r) {"
                  " return r.kids[0].kids.map(function (k) { return k.textContent; }); });")
    assert did["sw"] == [["222", True, "switch", "true", False],
                         ["555", False, "switch", "false", False]]
    assert did["names"] == [["@bob", "team"], ["@ada"]]


@needs_node
def test_a_flip_on_shares_only_this_artifact_with_that_person():
    after = "{status: 200, data: {people: [{id: '222'}, {id: '555'}], artifacts: [{slug: 's1'}], shares: {'222': ['s1'], '555': ['s1']}}}"
    did = _access("var sw = els['access-list'].kids[1].kids[1]; sw.checked = true; sw.on.change();"
                  + _switches() + "did.shared = art.data.items[0].shared;", f"[{after}]")
    assert did["posts"] == [["/api/artifacts/shares", "POST",
                             {"add": {"people": ["555"], "slugs": ["s1"]}}]]
    assert did["sw"][1][1] is True and did["shared"] == 2


@needs_node
def test_a_flip_off_removes_only_this_artifact():
    after = "{status: 200, data: {people: [{id: '222'}], artifacts: [{slug: 's1'}], shares: {}}}"
    did = _access("var sw = els['access-list'].kids[0].kids[1]; sw.checked = false; sw.on.change();"
                  + _switches() + "did.shared = art.data.items[0].shared;", f"[{after}]")
    assert did["posts"] == [["/api/artifacts/shares", "POST",
                             {"remove": {"person": "222", "slugs": ["s1"]}}]]
    assert did["shared"] == 0


@needs_node
@pytest.mark.parametrize("reply", ["{status: 500, data: {error: 'not_saved'}}", "'throw'"])
def test_a_failed_flip_goes_back_and_says_so(reply):
    did = _access("var sw = els['access-list'].kids[1].kids[1]; sw.checked = true; sw.on.change();"
                  + _switches() + "did.status = [els['access-status'].textContent,"
                  " els['access-status'].hidden];", f"[{reply}]")
    assert did["sw"][1][1] is False, "back to what the server last said"
    assert did["status"] == ["ui.share.failed", False]


@needs_node
def test_one_change_at_a_time():
    did = _access("var a = els['access-list'].kids[1].kids[1]; a.checked = true; a.on.change();"
                  "var b = els['access-list'].kids[0].kids[1]; b.checked = false; b.on.change();"
                  "did.b = b.checked; did.busy = acc.busy;"
                  "did.disabled = els['access-list'].kids.map(function (r) { return r.kids[1].disabled; });")
    assert len(did["posts"]) == 1 and did["b"] is True and did["busy"] is True
    assert did["disabled"] == [True, True]


@needs_node
@pytest.mark.parametrize("state,key", [("ok", "ui.artifacts.gone"),
                                       ("loading", "ui.artifacts.failed")])
def test_an_artifact_no_longer_shareable_shows_no_switches(state, key):
    did = _node(_art() + _ACCESS + f"acc.data.artifacts = []; acc.data.state = {json.dumps(state)};"
                "renderAccess();"
                "did.hidden = els['access-list'].hidden; did.rows = els['access-list'].kids.length;"
                "did.status = [els['access-status'].textContent, els['access-status'].hidden];"
                "did.nobody = els['access-nobody'].hidden;",
                "renderAccess", "accessOn", "accessFlip", "accessStatus", "artItem")
    assert did["hidden"] is True and did["rows"] == 0
    assert did["status"] == [key, False] and did["nobody"] is True


def test_one_without_a_title_is_never_deleted(dfake, run_async):
    # delete_artifact refuses any title but the artifact's own: with none
    # to give, nothing is sent.
    dfake.lists = [_list_answer({**_entry("s1"), "title": None})]
    svc = sv.ArtifactService(dfake)
    assert run_async(svc.delete("s1")) == "not_found"
    assert dfake.checked == []


@needs_node
@pytest.mark.parametrize("slug,owner", [("s1", True), ("s2", True), ("s3", True),
                                        ("s1", False)],
                         ids=["own", "own-outside", "theirs", "member"])
def test_the_access_page_opens_only_for_one_the_owner_can_share(slug, owner):
    did = _node(_art(owner) + f"openAccess({json.dumps(slug)});",
                "openAccess", "artOwnerActs", "artItem", "accessStatus")
    shown = slug == "s1" and owner
    assert (did["views"] == ["access"]) is shown
    assert any(p[0] == "/api/artifacts/shares" for p in did["posts"]) is shown


@needs_node
@pytest.mark.parametrize("slug,owner,shown", [("s1", True, True), ("s2", True, True),
                                              ("s3", True, False), ("s1", False, False),
                                              ("s9", True, False)],
                         ids=["own", "own-outside", "theirs", "member", "unknown"])
def test_the_page_has_a_menu_only_for_the_owners_own(slug, owner, shown):
    did = _node(_art(owner) + f"els['art-more'] = new El('button'); artSyncPageMore({json.dumps(slug)});"
                "did.hidden = els['art-more'].hidden;",
                "artSyncPageMore", "artOwnerActs", "artItem")
    assert did["hidden"] is (not shown)


# ---- review 1 -------------------------------------------------------------------------

def test_two_deletes_at_once_each_get_their_own_yes(checking, run_async):
    other = {"slug": "s2", "artifact_title": "Plan"}
    helper = h.Helper()

    async def _both():
        return await asyncio.gather(helper.call_checked("delete_artifact", ARGS, _yes),
                                    helper.call_checked("delete_artifact", other, _yes))
    assert run_async(_both()) == ["deleted", "deleted"]
    assert sorted(a["slug"] for _t, a in checking.procs[0].ran) == ["s1", "s2"]
    helper.stop_all()


def test_the_capability_counts_only_in_the_capabilities_list(checking, run_async):
    # An older Claude Code whose command list happens to mention it.
    checking.kw = {"caps": (CAP,), "commands": [
        {"name": "notes", "description": "about mcp_call_check_permissions_v1"}]}
    helper = h.Helper()
    with pytest.raises(h.Unavailable) as e:
        run_async(helper.call_checked("delete_artifact", ARGS))
    assert e.value.reason == "unsupported"
    assert _mcp_calls(checking.procs[0]) == []
    helper.stop_all()


def test_capabilities_reads_only_that_field():
    assert h._capabilities({"capabilities": [CAP, 7, None]}) == [CAP]
    assert h._capabilities({"commands": [{"description": h.CHECK_CAPABILITY}]}) == []
    assert h._capabilities({"capabilities": h.CHECK_CAPABILITY}) == []
    assert h._capabilities(None) == []


def test_a_checked_call_is_never_sent_unchecked_capable(checking, run_async):
    helper = h.Helper()

    async def _go():
        await helper.ensure()
        helper._can_check = False
        with pytest.raises(h.Unavailable):
            await helper._call("delete_artifact", ARGS, checked=True)
    run_async(_go())
    assert _mcp_calls(checking.procs[0]) == []
    helper.stop_all()


def test_a_read_under_way_cannot_bring_a_deleted_artifact_back(dfake, run_async, monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(sv, "_monotonic", lambda: t[0])
    svc = sv.ArtifactService(dfake)

    async def _go():
        await svc.listing()
        page = await svc.page("s1")
        assert await svc.delete("s1") == "ok"
        # The connector still lists it (a read from before the delete).
        svc.mark_stale()
        listed = [i.slug for i in (await svc.listing()).items]
        svc._keep(page)                      # a page read that finishes late
        opened = await svc.open("s1", owner=True, person=None)
        return listed, opened.status
    listed, opened = run_async(_go())
    assert listed == ["s2"] and "s1" not in svc._pages and opened == "not_found"
    t[0] += sv.GONE_TTL + 1
    svc.mark_stale()
    assert "s1" in [i.slug for i in run_async(svc.listing()).items]


@needs_node
@pytest.mark.parametrize("reply,key", [
    ("{status: 403, data: {error: 'private_only'}}", "ui.artifacts.private_only"),
    ("{status: 500, data: {}}", "ui.share.failed"),
    ("'throw'", "ui.share.failed")], ids=["group", "error", "network"])
def test_an_access_page_that_cannot_load_says_only_why(reply, key):
    did = _node(_art() + f"var replies = [{reply}];"
                "document.getElementById('access-nobody').hidden = false; openAccess('s1');"
                "did.out = [els['access-status'].textContent, els['access-status'].hidden,"
                " els['access-nobody'].hidden, els['access-list'].hidden];",
                "openAccess", "artOwnerActs", "artItem", "accessStatus", "accessFailed")
    assert did["out"] == [key, False, True, True]


def test_an_open_under_way_when_the_artifact_goes_gets_no_ticket(dfake, run_async, monkeypatch):
    svc = sv.ArtifactService(dfake)
    real_page = svc.page

    async def _page_then_deleted(slug):
        got = await real_page(slug)
        assert await svc.delete(slug) == "ok"     # lands while the open reads
        return got
    monkeypatch.setattr(svc, "page", _page_then_deleted)

    async def _go():
        await svc.listing()
        return await svc.open("s1", owner=True, person=None)
    opened = run_async(_go())
    assert opened.status == "not_found" and not opened.ticket
    assert svc._tickets == {}


@needs_node
def test_a_gone_artifact_with_nobody_to_share_with_says_only_that_it_is_gone():
    did = _node(_art() + _ACCESS + "acc.data.artifacts = []; acc.data.people = [];"
                "acc.data.state = 'ok'; renderAccess();"
                "did.out = [els['access-status'].textContent, els['access-nobody'].hidden];",
                "renderAccess", "accessOn", "accessFlip", "accessStatus", "artItem")
    assert did["out"] == ["ui.artifacts.gone", True]


@needs_node
def test_a_removal_answered_without_a_list_keeps_the_switches():
    # Removing never waits on claude.ai: with no list kept, the answer
    # says "unavailable" and lists no artifacts (review 3).
    _ACC = "acc.data.state = 'ok';"
    after = ("{status: 200, data: {state: 'unavailable', artifacts: [],"
             " people: [{id: '222', label: 'bob'}, {id: '555', label: 'ada'}], shares: {}}}")
    did = _access(_ACC + "var sw = els['access-list'].kids[0].kids[1]; sw.checked = false;"
                  " sw.on.change();" + _switches()
                  + "did.status = els['access-status'].hidden;", f"[{after}]")
    assert [s[:2] for s in did["sw"]] == [["222", False], ["555", False]]
    assert did["status"] is True



@pytest.mark.parametrize("question,why", [
    (CheckingClaude.question("Bash", ARGS), "why=other_tool"),
    (CheckingClaude.question(TOOL, ARGS | {"artifact_title": "Secret plan"}),
     "why=other_input;same=artifact_title:0,slug:1"),
], ids=["tool", "input"])
def test_a_refusal_says_which_check_failed_and_never_a_value(question, why):
    helper = h.Helper()
    helper._armed = (TOOL, dict(ARGS), _yes)
    note = helper._refusal_note(question)
    assert note.startswith(why)
    assert "Report" not in note and "Secret" not in note and "s1" not in note
    assert "input_keys=['artifact_title','slug']" in note
    helper._armed = None
    assert helper._refusal_note(CheckingClaude.question(TOOL, ARGS)).startswith(
        "why=no_call_waiting")


# ---- the service: the person's answer ----------------------------------------------

async def _say(answer):
    async def _ask(title):
        return answer
    return _ask


@pytest.mark.parametrize("answer,status", [(True, "ok"), (False, "cancelled"),
                                           ("yes", "cancelled")],
                         ids=["yes", "no", "not-true"])
def test_the_owners_answer_decides_the_delete(dfake, run_async, answer, status):
    dfake.asks = True
    svc = sv.ArtifactService(dfake)

    async def _go():
        return await svc.delete("s1", await _say(answer))
    assert run_async(_go()) == status


def test_with_nobody_to_ask_the_delete_is_cancelled(dfake, run_async):
    dfake.asks = True
    assert run_async(sv.ArtifactService(dfake).delete("s1")) == "cancelled"


def test_a_yes_that_claude_code_still_refuses_is_refused_not_cancelled(dfake, run_async):
    dfake.asks = True
    dfake.refuse_after_yes = True
    svc = sv.ArtifactService(dfake)

    async def _go():
        return await svc.delete("s1", await _say(True))
    assert run_async(_go()) == "refused"


def test_a_second_answer_while_the_yes_runs_is_expired(mk_bot, run_async, rfake):
    rfake.asks = True
    rfake.yes_delay = 0.2
    rfake.after_delete = _list_answer(_entry("s2", "Plan"))
    srv = _server(mk_bot)

    async def _go():
        from aiohttp.test_utils import TestClient, TestServer
        client = TestClient(TestServer(srv._build_app()))
        await client.start_server()
        try:
            resp = await client.post("/api/artifacts/delete", headers=_hdr(OWNER),
                                     json={"slug": "s1"})
            ask_id = (await resp.json())["ask"]["id"]

            async def _answer(allow, wait):
                await asyncio.sleep(wait)
                r = await client.post("/api/artifacts/delete/answer", headers=_hdr(OWNER),
                                      json={"id": ask_id, "allow": allow})
                return r.status, await r.json()
            return await asyncio.gather(_answer(True, 0), _answer(False, 0.05))
        finally:
            await client.close()
    yes, late = run_async(_go())
    assert yes == (200, {"ok": True}) and late == (410, {"error": "expired"})


def test_a_call_that_was_never_asked_about_leaves_nothing_to_say_yes_to(checking, run_async):
    # The owner's rules allow it outright (no question): afterwards a stray
    # question about the same call finds nothing waiting.
    checking.kw = {"caps": (CAP, h.CHECK_CAPABILITY), "ask": lambda req: []}
    asked = []

    async def _person(q):
        asked.append(q)
        return True
    helper = h.Helper()

    async def _go():
        await helper.call_checked("delete_artifact", ARGS, _person)
        checking.procs[0].stdout.queue.put_nowait((json.dumps({
            "type": "control_request", "request_id": "stray",
            "request": CheckingClaude.question(TOOL, ARGS)}) + "\n").encode())
        for _ in range(20):
            await asyncio.sleep(0)
    run_async(_go())
    stray = [a for a in checking.procs[0].answers if a["request_id"] == "stray"]
    assert stray and stray[0]["response"]["behavior"] == "deny" and asked == []
    helper.stop_all()


@needs_node
def test_cancel_while_asked_then_a_failed_start_says_nothing_and_rereads():
    did = _delete("['hold']", "confirmCancel(); held[0]({status: 503, data: {error: 'failed'}});")
    assert did["notices"] == [] and did["loaded"] == 1


@needs_node
def test_a_delete_that_went_although_cancelled_still_says_so():
    # Claude Code did not ask (the owner's rules allow it): it went.
    did = _delete("['hold']", "confirmCancel(); held[0]({status: 200, data: {ok: true}});")
    assert did["notices"] == [['ui.artifacts.deleted{"title":"Report"}', "ok"]]
    assert did["left"] == ["s2", "s3", "s4"]


@needs_node
def test_busy_says_another_delete_is_waiting():
    did = _delete("[{status: 409, data: {error: 'busy'}}]")
    assert did["notices"] == [["ui.artifacts.delete_busy", "err"]]
