"""The Mini App's Artifacts routes (aipager.artifacts).

- ``GET /api/artifacts``: the artifacts the viewer may see. The owner sees
  all of them; anyone else only what the owner shared with them (nothing
  shared: ``state: "hidden"``, and the helper is not even started). Never
  403 for a member: the page's own fetch helper would read that as an
  expired sign-in and stop.
- ``POST /api/artifacts/open``: prepares a page (the kept copy when its
  version is current, else read now) and gives a one-use ticket.
- ``GET /artifact-view/{ticket}``: the page, isolated (aipager.artifacts.
  page). No initData: a frame cannot send it. The ticket is the gate:
  unguessable, one use, ``service.TICKET_TTL`` seconds, given only to a
  viewer who may see that artifact.
- ``GET /artifact-view/{ticket}/{path}``: a file of an artifact made of
  several files (a built site): its first page turns the ticket into a
  view that serves only that artifact's files (``service.site_file``).
  Its pages get the shims and a CSP that lets them load from that ticket's
  path only; its other files carry the CORS and CORP headers a sandboxed
  frame needs.
- ``GET`` / ``POST /api/artifacts/shares``: the owner's share page: who
  can be picked, the artifacts, who sees which; add and remove.
- ``POST /api/artifacts/delete`` and ``/api/artifacts/delete/answer``:
  the owner deletes one of their own artifacts on claude.ai; Claude Code's
  permission check asks, and the owner answers its question in the app
  (see :meth:`aipager.artifacts.helper.Helper.call_checked`).

Owner = ``report_flow.is_owner`` (one person). Every refusal of the share
and delete routes follows ``_report_gate``'s order: 401, 403 (not a
member), 409 (no single owner), 403 (not the owner), 403 (not the private
chat), 429 (writes). Only the owner's own artifacts ("mine") can be shared onward;
ones others shared with the owner are the owner's to see only.

The view route's ticket is the only gate a frame request can carry (no
initData): issued only to a viewer who may see that artifact, 192 random
bits, one use, 60 seconds, and the viewer's right checked again when it is
used (a share taken back meanwhile serves nothing).
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

#: The Mini App's own origin as a browser sends it with the open request.
_ORIGIN_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?")


def _app_origin(request) -> str:
    """The Mini App's own origin (scheme://host[:port]): the open request's
    Origin header (a browser sets it; a page's script cannot), else the
    request's own scheme and host. A site's pages may load their files
    from this origin's ticket path only."""
    origin = request.headers.get("Origin", "")
    if _ORIGIN_RE.fullmatch(origin):
        return origin
    fallback = f"{request.scheme}://{request.host}"
    return fallback if _ORIGIN_RE.fullmatch(fallback) else ""

#: How many ids or slugs one share request may name.
SHARE_REQUEST_MAX = 500

#: How long the list request waits for a read before it answers
#: ``loading`` (the read goes on; the Mini App asks again): the section
#: shows at once instead of after a slow first start.
LIST_WAIT = 1.5
#: How long starting a delete waits for Claude Code's question (the list
#: is read first) before it gives up.
DELETE_FIRST_WAIT = 45.0
#: How long the owner's yes waits for the delete's end.
DELETE_RESULT_WAIT = 90.0


def _service():
    from aipager.artifacts import service
    return service.SERVICE


def _person_id(value) -> int | None:
    """A Telegram user id from the page (sent as a string), or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isdigit() and len(value) <= 20:
        return int(value)
    return None


class ArtifactRoutesMixin:
    """Mixed into :class:`aipager.miniapp.server.MiniAppServer`."""

    def _shares_lock(self):
        """The one lock every change of the share file is made under."""
        lock = getattr(self, "_artifact_shares_lock", None)
        if lock is None:
            import asyncio
            lock = self._artifact_shares_lock = asyncio.Lock()
        return lock

    def _art_owner(self, user_id) -> bool:
        from aipager.bot import report_flow
        return report_flow.is_owner(self.bot, user_id)

    def _share_people(self, tr=None) -> list[dict]:
        """Everyone the owner can share with: each member of the owner's
        chats except the owner, once, with the chats they are in (scope
        mode); the team's users (legacy team mode); nobody in personal
        mode."""
        from aipager.bot import report_flow
        owner = report_flow.resolve_owner(self.bot)
        people: dict[int, dict] = {}
        if self.bot.scopes is not None:
            for scope in self.bot.scopes:
                for member in scope.members:
                    if member.id == owner or not isinstance(member.id, int):
                        continue
                    entry = people.setdefault(
                        member.id, {"id": str(member.id), "label": member.label or "",
                                    "chats": []})
                    label = self._chat_label(scope.chat_id, tr)
                    if label not in entry["chats"]:
                        entry["chats"].append(label)
        elif getattr(self.bot, "team", None) is not None:
            for user in self.bot.team.users.values():
                if user.id == owner:
                    continue
                people[user.id] = {"id": str(user.id), "label": user.label or "",
                                   "chats": []}
        return list(people.values())

    async def _handle_artifacts_get(self, request):
        from aiohttp import web

        from aipager.artifacts import service as sv

        result = await self._authenticate_user(request, "/api/artifacts")
        if isinstance(result, web.Response):
            return result
        _scope_chat_id, user_id = result
        owner = self._art_owner(user_id)
        if not owner and not sv.load_shares().get(user_id):
            # Nothing shared with this person: no list, no helper started.
            return web.json_response({"state": "hidden", "owner": False, "items": []})
        svc = _service()
        # Only the owner may force a fresh read (and the service allows
        # one every FRESH_EVERY seconds): a member gets the kept list.
        listing = await svc.listing(fresh=owner and request.query.get("fresh") == "1",
                                    wait=LIST_WAIT)
        if listing.status != "ok":
            if not owner:
                # Something is shared with this person, but the owner's list
                # is still being read or cannot be read now: say that (never
                # "hidden", which the page reads as nothing shared), with no
                # reason (the owner's sign-in is the owner's) and no titles.
                state = "loading" if listing.status == "loading" else "failed"
                return web.json_response({"state": state, "owner": False, "items": []})
            return web.json_response({"state": listing.status, "reason": listing.reason,
                                      "owner": True, "items": []})
        shares = sv.load_shares() if owner else {}
        counts: dict[str, int] = {}
        if owner:
            valid = {int(p["id"]) for p in self._share_people()}
            for person, slugs in shares.items():
                if person not in valid:
                    continue
                for slug in slugs:
                    counts[slug] = counts.get(slug, 0) + 1
        items = []
        for item in svc.visible(listing.items, owner=owner, person=user_id):
            row = {"slug": item.slug, "title": item.title, "updated": item.updated,
                   "kind": item.kind}
            if owner:
                row["shared"] = counts.get(item.slug, 0)
                row["mine"] = item.mine
                row["shareable"] = item.shareable
                if item.mine and item.url:
                    # The owner's ⋯ menu: Open on claude.ai.
                    row["link"] = item.url
                if item.outside:
                    # Opens on claude.ai, never in the app.
                    row["outside"] = True
                    row["url"] = item.url
            items.append(row)
        if not owner and not items:
            return web.json_response({"state": "hidden", "owner": False, "items": []})
        return web.json_response({"state": "ok", "owner": owner, "items": items,
                                  "can_share": owner and any(i.get("shareable") for i in items)})

    async def _handle_artifacts_open(self, request):
        from aiohttp import web

        result = await self._authenticate_user(request, "/api/artifacts/open")
        if isinstance(result, web.Response):
            return result
        _scope_chat_id, user_id = result
        if not self._allow_write(user_id):
            log.info("miniapp: artifact open refused (429) - rate limited")
            return web.json_response({"error": "too_many_requests"}, status=429)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - any unreadable body is a bad request
            body = None
        slug = body.get("slug") if isinstance(body, dict) else None
        if not isinstance(slug, str):
            return web.json_response({"error": "bad_request"}, status=400)
        svc = _service()
        opened = await svc.open(slug, owner=self._art_owner(user_id), person=user_id,
                                origin=_app_origin(request))
        if opened.status == "ok" and opened.page is not None:
            page = opened.page
            log.info("miniapp: artifact opened (%d bytes, %d files)", page.size,
                     len(page.files) or 1)
            body = {"ticket": opened.ticket, "title": page.title, "url": page.url,
                    "partial": page.partial}
            if page.entry:
                # Several files: the frame opens this one, and may be sent
                # to these (the site's own pages) only.
                body["entry"] = page.entry
                body["pages"] = page.pages[:500]
            return web.json_response(body)
        known = svc.known(slug)
        url = known.url if known is not None else ""
        status = {"not_found": 404, "too_big": 413, "unavailable": 503,
                  "opens_outside": 409}.get(opened.status, 502)
        log.info("miniapp: artifact open refused (%d) - %s", status, opened.status)
        body = {"error": opened.status,
                "url": opened.url if status == 409 else url if status == 413 else ""}
        if status == 503 and self._art_owner(user_id):
            body["reason"] = svc._blocked() or "error"
        return web.json_response(body, status=status)

    async def _handle_artifact_view(self, request):
        from aiohttp import web

        from aipager.artifacts import page as art_page

        page = _service().redeem(request.match_info.get("ticket", ""))
        if page is None:
            return web.Response(status=404, text="gone",
                                headers={"Cache-Control": "no-store"})
        return web.Response(body=art_page.build(page.html), content_type="text/html",
                            charset="utf-8", headers=dict(art_page.HEADERS))

    async def _handle_artifact_site_file(self, request):
        from aiohttp import web

        from aipager.artifacts import page as art_page

        ticket = request.match_info.get("ticket", "")
        got = _service().site_file(ticket, request.match_info.get("path", ""))
        if got is None or not got[2]:
            return web.Response(status=404, text="gone",
                                headers={"Cache-Control": "no-store"})
        ctype, data, origin, _first = got
        base = f"{origin}/artifact-view/{ticket}/"
        if ctype == "text/html":
            headers = dict(art_page.HEADERS)
            headers["Content-Security-Policy"] = art_page.site_csp(base)
            return web.Response(body=art_page.build(data), content_type="text/html",
                                charset="utf-8", headers=headers)
        headers = dict(art_page.FILE_HEADERS)
        headers["Content-Type"] = (ctype + ";charset=utf-8"
                                   if ctype.startswith("text/") or ctype in (
                                       "application/json", "image/svg+xml") else ctype)
        return web.Response(body=data, headers=headers)

    async def _share_gate(self, request, route_name: str, *, write: bool):
        from aiohttp import web

        from aipager.bot import report_flow

        result = await self._authenticate_user(request, route_name)
        if isinstance(result, web.Response):
            return result
        scope_chat_id, user_id = result
        if report_flow.resolve_owner(self.bot) is None:
            log.info("miniapp: %s refused (409) - no single owner", route_name)
            return web.json_response({"error": "no_owner"}, status=409)
        if not self._art_owner(user_id):
            log.info("miniapp: %s refused (403) - not the owner", route_name)
            return web.json_response({"error": "forbidden"}, status=403)
        # The report routes' rule: from the owner's private chat only.
        if not (type(scope_chat_id) is int and scope_chat_id > 0):
            log.info("miniapp: %s refused (403) - not a private chat", route_name)
            return web.json_response({"error": "private_only"}, status=403)
        if write and not self._allow_write(user_id):
            log.info("miniapp: %s refused (429) - rate limited", route_name)
            return web.json_response({"error": "too_many_requests"}, status=429)
        return user_id

    def _art_flows(self) -> dict:
        """The deletes under way, by their id: {"task", "answer"} (only the
        owner reaches them: the share gate)."""
        flows = getattr(self, "_artifact_delete_flows", None)
        if flows is None:
            flows = self._artifact_delete_flows = {}
        return flows

    async def _run_delete(self, slug: str, ask) -> str:
        """The service's delete, then (when it went) nobody keeps access to
        it: one read-change-write under the share file's lock. Runs to its
        end even when no request waits for it any more."""
        from aipager.artifacts import service as sv

        status = await _service().delete(slug, ask)
        if status != "ok":
            return status
        async with self._shares_lock():
            shares = sv.load_shares()
            changed = False
            for person in list(shares):
                if slug in shares[person]:
                    shares[person].discard(slug)
                    changed = True
                    if not shares[person]:
                        del shares[person]
            if changed:
                try:
                    sv.save_shares(shares)
                except OSError:
                    # The artifact is gone: a share left behind opens nothing
                    # (the list no longer has it).
                    log.warning("miniapp: artifact shares not saved", exc_info=True)
        return status

    @staticmethod
    def _delete_answer(status: str):
        """The page's answer for a delete's end."""
        from aiohttp import web

        if status == "ok":
            return web.json_response({"ok": True})
        if status == "cancelled":
            return web.json_response({"cancelled": True})
        log.info("miniapp: artifact delete not done (%s)", status)
        code = {"not_found": 404, "unsupported": 409, "refused": 403}.get(status, 503)
        return web.json_response({"error": status}, status=code)

    async def _handle_artifact_delete(self, request):
        """``POST /api/artifacts/delete`` ``{slug}``: the owner deletes one
        of their own artifacts on claude.ai. The share gate's checks
        (owner, private chat, rate), then the service's (listed as the
        owner's own, Claude Code's permission check). When Claude Code asks
        (it does for delete_artifact, a tool that needs a person for each
        call) the answer is ``{"ask": {"id", "title"}}``: the page shows
        the question, and ``/api/artifacts/delete/answer`` takes the
        owner's answer. Otherwise the delete's end. One at a time."""
        import asyncio
        import secrets

        from aiohttp import web

        from aipager.artifacts import service as sv

        result = await self._share_gate(request, "/api/artifacts/delete", write=True)
        if isinstance(result, web.Response):
            return result
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - any unreadable body is a bad request
            body = None
        slug = body.get("slug") if isinstance(body, dict) else None
        if not isinstance(slug, str) or not sv.SLUG_RE.fullmatch(slug):
            return web.json_response({"error": "bad_request"}, status=400)
        flows = self._art_flows()
        if any(not f["task"].done() for f in flows.values()):
            return web.json_response({"error": "busy"}, status=409)
        loop = asyncio.get_running_loop()
        asked = loop.create_future()
        answer = loop.create_future()

        async def _ask(title):
            # Claude Code asks: the page shows it; the owner's answer comes
            # through /answer (or never: the helper's ASK_WAIT is a no).
            if not asked.done():
                asked.set_result(title)
            return await answer is True

        flow_id = secrets.token_urlsafe(24)
        task = loop.create_task(self._run_delete(slug, _ask))
        flows[flow_id] = {"task": task, "answer": answer}
        task.add_done_callback(lambda _t, k=flow_id: flows.pop(k, None))
        await asyncio.wait({asked, task}, timeout=DELETE_FIRST_WAIT,
                           return_when=asyncio.FIRST_COMPLETED)
        if asked.done() and not task.done():
            return web.json_response({"ask": {"id": flow_id, "title": asked.result()}})
        if not task.done():
            # Nothing yet (the list is slow): whatever asks later is a no.
            if not answer.done():
                answer.set_result(False)
            asked.cancel()
            log.info("miniapp: artifact delete not done (no question in time)")
            return web.json_response({"error": "failed"}, status=503)
        asked.cancel()
        return self._delete_answer(task.result())

    async def _handle_artifact_delete_answer(self, request):
        """``POST /api/artifacts/delete/answer`` ``{id, allow}``: the owner's
        answer to Claude Code's question about a delete under way. A no
        answers at once; a yes waits for the delete's end."""
        import asyncio

        from aiohttp import web

        result = await self._share_gate(request, "/api/artifacts/delete/answer", write=False)
        if isinstance(result, web.Response):
            return result
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - any unreadable body is a bad request
            body = None
        flow_id = body.get("id") if isinstance(body, dict) else None
        allow = body.get("allow") if isinstance(body, dict) else None
        if not isinstance(flow_id, str) or not isinstance(allow, bool):
            return web.json_response({"error": "bad_request"}, status=400)
        flow = self._art_flows().get(flow_id)
        if flow is None or flow["answer"].done():
            # Gone: answered already, or the question expired (a no).
            return web.json_response({"error": "expired"}, status=410)
        flow["answer"].set_result(allow)
        if not allow:
            return web.json_response({"cancelled": True})
        try:
            status = await asyncio.wait_for(asyncio.shield(flow["task"]), DELETE_RESULT_WAIT)
        except asyncio.TimeoutError:
            return web.json_response({"error": "failed"}, status=503)
        return self._delete_answer(status)

    def _shares_body(self, request, user_id, listing) -> dict:
        from aipager.artifacts import service as sv
        tr = self._viewer_tr(request, user_id)
        people = self._share_people(tr)
        valid = {p["id"] for p in people}
        shares = {str(p): sorted(s) for p, s in sv.load_shares().items() if str(p) in valid}
        # Only the owner's own artifacts can be shared onward, and never one
        # made from a type (it opens only on the owner's claude.ai).
        items = [{"slug": i.slug, "title": i.title} for i in listing.items if i.shareable] \
            if listing.status == "ok" else []
        return {"state": listing.status, "people": people, "artifacts": items,
                "shares": shares}

    async def _handle_artifact_shares_get(self, request):
        from aiohttp import web

        result = await self._share_gate(request, "/api/artifacts/shares", write=False)
        if isinstance(result, web.Response):
            return result
        listing = await _service().listing()
        return web.json_response(self._shares_body(request, result, listing))

    async def _handle_artifact_shares_post(self, request):
        from aiohttp import web

        from aipager.artifacts import service as sv

        result = await self._share_gate(request, "/api/artifacts/shares", write=True)
        if isinstance(result, web.Response):
            return result
        user_id = result
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - any unreadable body is a bad request
            body = None
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request"}, status=400)
        valid = {int(p["id"]) for p in self._share_people()}
        svc = _service()
        add, remove = body.get("add"), body.get("remove")
        if isinstance(add, dict) and remove is None:
            people = add.get("people")
            slugs = add.get("slugs")
            if not (isinstance(people, list) and isinstance(slugs, list)
                    and 0 < len(people) <= SHARE_REQUEST_MAX
                    and 0 < len(slugs) <= SHARE_REQUEST_MAX):
                return web.json_response({"error": "bad_request"}, status=400)
            ids = [_person_id(p) for p in people]
            if any(i is None or i not in valid for i in ids):
                return web.json_response({"error": "bad_request"}, status=400)
            # Only an add reads the list (it may wait on claude.ai).
            listing = await svc.listing()
            if listing.status != "ok":
                return web.json_response({"error": listing.status}, status=503)
            listed = {i.slug for i in listing.items if i.shareable}
            if not all(isinstance(s, str) and s in listed for s in slugs):
                return web.json_response({"error": "bad_request"}, status=400)

            def change(shares):
                for person in ids:
                    shares.setdefault(person, set()).update(slugs)
        elif isinstance(remove, dict) and add is None:
            # Taking access away never waits on claude.ai: it answers from
            # the list already kept.
            listing = svc.cached() or sv.Listing("unavailable")
            person = _person_id(remove.get("person"))
            slugs = remove.get("slugs")
            if person is None:
                return web.json_response({"error": "bad_request"}, status=400)
            if remove.get("all") is True:
                drop = None
            elif (isinstance(slugs, list) and 0 < len(slugs) <= SHARE_REQUEST_MAX
                  and all(isinstance(s, str) for s in slugs)):
                drop = set(slugs)
            else:
                return web.json_response({"error": "bad_request"}, status=400)

            def change(shares):
                left = set() if drop is None else shares.get(person, set()) - drop
                if left:
                    shares[person] = left
                else:
                    shares.pop(person, None)
        else:
            return web.json_response({"error": "bad_request"}, status=400)
        # The file is read only now, after any wait, and every change of it
        # is one read-change-write under one lock (nothing awaited inside):
        # a Share that waited on the list never puts back an access taken
        # away meanwhile.
        async with self._shares_lock():
            shares = sv.load_shares()
            change(shares)
            try:
                sv.save_shares(shares)
            except OSError:
                log.warning("miniapp: artifact shares not saved", exc_info=True)
                return web.json_response({"error": "not_saved"}, status=500)
        log.info("miniapp: artifact shares changed (%d people)", len(shares))
        return web.json_response(self._shares_body(request, user_id, listing))
