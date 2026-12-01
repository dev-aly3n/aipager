"""Plumbing for the black-box rows of the held-peer-message card (Claude
Code's "Held message from another session" dialog). No assertions, no
production logic.

Everything goes through the sanctioned seams (entrypoints.md and
``tests/resume_dialog_kit.py``): a fake Claude session record under
tmp_path, every terminal write captured through ``inject._run`` (exact
bytes), clocks on ``term_dialog``'s seams, ``session_ops._sleep`` replaced
by a recorder that lets the seam clocks move and yields to the loop. Hook
datagrams go through the real ``HookReceiver``; taps go through the bot's
real callback handler, by button label.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager.bot import session_ops
from aipager.dtach import hook_receiver as hr
from aipager.dtach import inject
from aipager.policy import load_policy
from aipager.scope import Member, Scope
from tests.resume_dialog_kit import CHAT_ID, ESC, NAME, USER, World

#: Claude Code's own notice text (spec / research), compared by aipager.
PEER_NOTICE = "A message from another session needs your approval"
DOWN = b"\x1b[B"
ENTER = b"\r"
RO_USER = 23456
SENDER_PID = 3138824


def stamp(t: float) -> str:
    at = datetime.fromtimestamp(t, timezone.utc)
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


def held_content(*, pid=SENDER_PID, name="proj-fb", preview="peer body one") -> str:
    """The "Held peer message" system line as Claude Code 2.1.328 writes it
    (research.md, live findings (a))."""
    parts = [f"Held peer message — from uds:/tmp/cc-socks/{pid or 4242}.sock"]
    if pid is not None:
        parts.append(f" [verified pid {pid}]")
    if name is not None:
        parts.append(f" (peer claims name: {name})")
    parts.append(";")
    if preview is not None:
        parts.append(f" preview: «{preview}»")
    parts.append(" — not delivered to Claude (1 held). The sending session's"
                 " permission mode class doesn't match this session's.")
    return "".join(parts)


def held_entry(at: float, **kw) -> dict:
    return {"type": "system", "subtype": "informational", "level": "warning",
            "isMeta": False, "content": held_content(**kw), "timestamp": stamp(at)}


def released_entry(at: float) -> dict:
    return {"type": "system", "subtype": "informational", "isMeta": False,
            "content": "Released 1 held cross-session message to Claude's queue"
                       " (you approved it).",
            "timestamp": stamp(at)}


class PeerWorld(World):
    """``World`` plus the held-message pieces: the transcript, the hook
    receiver, card sends with their ids, taps by label, and draining
    spawned tasks inside the same loop."""

    def __init__(self, mk_bot, monkeypatch, tmp_path, run_async, *, scoped: bool):
        scopes = [Scope(chat_id=CHAT_ID, kind="group", label="team", members=(
            Member(id=USER, label="alice", role="owner"),
            Member(id=RO_USER, label="ro", role="read_only"),
        ))] if scoped else None
        super().__init__(lambda: mk_bot(scopes=scopes), monkeypatch, tmp_path, run_async)
        self.clock.wall = time.time()
        self.clock.mono = time.monotonic()
        bot = self.bot
        bot.policy = load_policy(Path("/nonexistent/policy.yaml"),
                                 Path("/nonexistent/policy.d"))
        bot._app.bot.id = 999
        self.sess.scope_kind = "group"
        self.tpath = tmp_path / "transcript.jsonl"
        self.tpath.write_text("")
        self.sess.transcript_path = str(self.tpath)

        self.msgs: list[dict] = []
        ids = itertools.count(900)

        async def _send(*args, **kwargs):
            mid = next(ids)
            rec = dict(kwargs)
            if args:
                rec.setdefault("chat_id", args[0])
                if len(args) > 1:
                    rec.setdefault("text", args[1])
            rec["message_id"] = mid
            self.msgs.append(rec)
            return MagicMock(message_id=mid)

        bot._app.bot.send_message = AsyncMock(side_effect=_send)

        async def _post(method, payload, **kw):
            if not method.startswith("send"):
                self.msgs_rich_edits.append(dict(payload))
                return {"ok": True, "result": True}
            mid = next(ids)
            rec = dict(payload)
            rec["message_id"] = mid
            rec["rich"] = method
            self.msgs.append(rec)
            return {"ok": True, "result": {"message_id": mid}}

        self.msgs_rich_edits: list[dict] = []
        monkeypatch.setattr("aipager.bot.rich_message._post", _post)

        async def ops_sleep(seconds):
            self.sleeps.append(seconds)
            if len(self.sleeps) > 5000:
                raise RuntimeError("runaway sleep loop")
            self.clock.advance(seconds)
            if self.on_sleep is not None:
                self.on_sleep(len(self.sleeps))
            await asyncio.sleep(0)

        monkeypatch.setattr(session_ops, "_sleep", ops_sleep)
        self.recv = hr.HookReceiver(bot.registry, bot.notify)
        self.seq = itertools.count(1)
        self.queries: list = []
        self.status_at: float | None = None

    # -- transcript -----------------------------------------------------------------

    def lines(self, *entries: dict) -> None:
        with self.tpath.open("a") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

    # -- the dialog -------------------------------------------------------------------

    def draw(self, *, held: bool = True, ago: float = 1.5, **held_kw) -> float:
        """The dialog draws: the record says waiting / "permission prompt"
        and (when *held*) the transcript has Claude Code's Held line."""
        at = self.waiting(ago=ago, waiting_for="permission prompt")
        self.status_at = at
        if held:
            self.lines(held_entry(at + 0.02, **held_kw))
        return at

    def close_on(self, *keys: bytes, released: bool = False) -> None:
        """Claude Code closes the dialog on the first write in *keys*
        (and writes its Released line when *released*)."""
        def on_write(data):
            if data in keys:
                if released:
                    self.lines(released_entry(self.clock.wall))
                self.idle(ago=0.0)
                self.on_write = None
        self.on_write = on_write

    # -- driving ------------------------------------------------------------------------

    def run(self, coro):
        async def wrapped():
            out = await coro
            await self._drain_tasks()
            return out
        return self.run_async(wrapped())

    async def _drain_tasks(self):
        me = asyncio.current_task()
        for _ in range(6):
            pending = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
            if not pending:
                return
            await asyncio.wait(pending, timeout=1.0)

    def hook(self, event: str, **fields) -> None:
        self.recv._recent_fingerprints.clear()
        payload = dict({"session": NAME, "hook_event_name": event,
                        "transcript_path": str(self.tpath), "_seq": next(self.seq)},
                       **fields)
        self.run(self.recv._on_datagram(json.dumps(payload).encode()))

    def notice(self, message: str = PEER_NOTICE) -> None:
        self.hook("Notification", notification_type="permission_prompt",
                  message=message)

    def scan(self):
        # Every session the test left live has its dtach socket (a real
        # sender session does); the monitor ends any session whose socket
        # is missing, so listing only the receiver would end the sender.
        from aipager.state import Status
        names = [NAME] + [n for n, s in self.bot.registry.all_sessions().items()
                          if n != NAME and s.status is not Status.GONE]

        async def live():
            return names
        self.mp.setattr("aipager.dtach.inject.list_sessions", live)
        self.run(self.monitor._scan())

    def send(self, mk_update, text, *, msg_id, user_id=USER):
        update = mk_update(text, message_id=msg_id, user_id=user_id, chat_id=CHAT_ID)
        ctx = MagicMock()
        ctx.bot = MagicMock(id=87654321)
        self.run(self.bot._handle_message(update, ctx))
        return update

    def settle(self):
        """The dialog has closed in the terminal; the session settles."""
        from aipager import term_dialog
        self.idle()
        self.scan()
        self.clock.advance(term_dialog.ANSWER_SETTLE_SECONDS + 0.5)
        self.idle()
        self.scan()

    # -- what the chat shows --------------------------------------------------------

    @staticmethod
    def labels(msg) -> list[str]:
        markup = msg.get("reply_markup")
        if isinstance(markup, dict):
            rows = markup.get("inline_keyboard") or []
            return [b.get("text") for row in rows for b in row]
        rows = getattr(markup, "inline_keyboard", None) or []
        return [b.text for row in rows for b in row]

    @staticmethod
    def callback(msg, label) -> str | None:
        markup = msg.get("reply_markup")
        if isinstance(markup, dict):
            rows = markup.get("inline_keyboard") or []
            for row in rows:
                for b in row:
                    if b.get("text") == label:
                        return b.get("callback_data")
            return None
        rows = getattr(markup, "inline_keyboard", None) or []
        for row in rows:
            for b in row:
                if b.text == label:
                    return b.callback_data
        return None

    def cards(self) -> list[dict]:
        """Messages carrying a Deliver button (held-message cards)."""
        return [m for m in self.msgs if "Deliver" in self.labels(m)]

    def texts(self) -> list[str]:
        return [str(m.get("text") or "") for m in self.msgs]

    def edits(self) -> list[str]:
        """Every text the bot put on an existing message."""
        out = []
        for c in self.bot._app.bot.edit_message_text.await_args_list:
            out.append(str(c.kwargs.get("text") or (c.args[0] if c.args else "")))
        for q in self.queries:
            for c in q.edit_message_text.await_args_list:
                out.append(str(c.kwargs.get("text") or (c.args[0] if c.args else "")))
        for p in self.msgs_rich_edits:
            out.append(str(p.get("text") or ""))
        return out

    def tap(self, label: str, *, card=None, user_id=USER):
        card = card if card is not None else self.cards()[-1]
        data = self.callback(card, label)
        q = MagicMock()
        q.data = data
        q.from_user = MagicMock(id=user_id)
        q.message = MagicMock()
        q.message.chat = MagicMock(id=CHAT_ID)
        q.message.chat_id = CHAT_ID
        q.message.message_id = card["message_id"]
        q.message.text = str(card.get("text") or "")
        q.answer = AsyncMock()
        q.edit_message_text = AsyncMock()
        q.edit_message_reply_markup = AsyncMock()
        u = MagicMock()
        u.callback_query = q
        u.effective_chat = q.message.chat
        u.effective_user = q.from_user
        u.message = None
        self.queries.append(q)
        self.run(self.bot._handle_callback(u, MagicMock()))
        return q

    @staticmethod
    def toasts(q) -> list[str]:
        return [str(c.args[0] if c.args else c.kwargs.get("text"))
                for c in q.answer.await_args_list]

    def keys(self) -> list[bytes]:
        """Dialog keys written (Down, Enter, Escape), in order."""
        return [w for w in self.writes if w in (DOWN, ENTER, ESC)]


@pytest.fixture(autouse=True)
def _record_probe_reset():
    yield
    inject.set_record_probe(None)


@pytest.fixture
def pw(mk_bot, monkeypatch, tmp_path, run_async):
    return PeerWorld(mk_bot, monkeypatch, tmp_path, run_async, scoped=False)


@pytest.fixture
def spw(mk_bot, monkeypatch, tmp_path, run_async):
    """Scoped: alice owns the chat, ro is read-only."""
    return PeerWorld(mk_bot, monkeypatch, tmp_path, run_async, scoped=True)
