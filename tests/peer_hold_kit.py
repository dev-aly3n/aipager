"""Shared set-up for the held-message tests (Claude Code's held message from
another session): the roadmap 8.127 world (tests/resume_dialog_kit.py: a
bot with a mocked Telegram, the daemon's probes wired, a fake Claude
session record, every terminal write captured, the clocks on seams) plus
the transcript's held and released lines, the record of a permission
dialog, a busy session, and the card's closings run on demand."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

from aipager import peer_hold, term_dialog
from aipager.bot import peer_hold_card
from aipager.state import Status
from tests.resume_dialog_kit import CHAT_ID, EN, ESC, USER, World

DASH = chr(0x2014)
DOWN = b"\x1b[B"
ENTER = b"\r"
SENDER = "claude-frontend2"
SENDER_PID = 4200
NOTICE = "A message from another session needs your approval"


def held_content(*, body="peer body one", name="proj-fb", pid=SENDER_PID,
                 address=f"uds:/tmp/cc-socks/{SENDER_PID}.sock") -> str:
    head = f"Held peer message {DASH} from {address}"
    if pid is not None:
        head += f" [verified pid {pid}]"
    if name is not None:
        head += f" (peer claims name: {name})"
    return (head + f"; preview: «{body}» {DASH} not delivered to Claude "
            "(1 held). The sending session's permission mode class doesn't match.")


def stamp(at: float) -> str:
    dt = datetime.fromtimestamp(at, timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class PeerWorld(World):
    """:class:`tests.resume_dialog_kit.World` for the held message."""

    def __init__(self, mk_bot, monkeypatch, tmp_path, run_async):
        super().__init__(mk_bot, monkeypatch, tmp_path, run_async)
        self.closings: list = []

        def spawn(coro):
            self.closings.append(coro)
            return MagicMock()
        monkeypatch.setattr(peer_hold_card, "_spawn", spawn)
        self.tpath = self.cfg / "peer.jsonl"
        self.tpath.write_text(json.dumps(
            {"type": "assistant", "timestamp": stamp(self.clock.wall - 600)}) + "\n")
        self.sess.transcript_path = str(self.tpath)
        self.live = [self.sess.name]

    def scan(self):
        live_names = list(self.live)

        async def live():
            return live_names
        self.mp.setattr("aipager.dtach.inject.list_sessions", live)
        self.run_async(self.monitor._scan())

    def close(self) -> None:
        """Drop the closings no test ran (no coroutine left un-awaited)."""
        for coro in self.closings:
            coro.close()
        self.closings.clear()

    # -- the record -------------------------------------------------------------

    def perm_waiting(self, *, ago: float = 1.0) -> float:
        """Claude Code's record of a permission dialog (the held message's,
        or a tool's before its hook)."""
        return self.waiting(ago=ago, waiting_for=term_dialog.PERMISSION_PROMPT)

    def busy_record(self, *, ago: float = 0.0) -> float:
        at = self.clock.wall - ago
        self.record(status="busy", statusUpdatedAt=int(at * 1000))
        return at

    def status_at(self) -> float:
        return self.sess.term_dialog["status_at"]

    # -- the transcript ---------------------------------------------------------

    def add(self, entry: dict) -> None:
        with self.tpath.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def held(self, at: float | None = None, **kw) -> None:
        """The held line Claude Code writes at the draw (at *at*, wall)."""
        at = self.clock.wall if at is None else at
        self.add({"type": "system", "subtype": "informational", "isMeta": False,
                  "level": "warning", "content": held_content(**kw),
                  "timestamp": stamp(at)})

    def released(self, at: float | None = None) -> None:
        at = self.clock.wall if at is None else at
        self.add({"type": "system", "subtype": "informational",
                  "content": "Released 1 held cross-session message to Claude's queue "
                             "(you approved it).", "timestamp": stamp(at)})

    # -- the session --------------------------------------------------------------

    def busy(self) -> None:
        self.bot.registry.transition(self.sess.name, Status.BUSY)

    def peer_open(self, *, busy: bool = False, **held) -> dict:
        """A held message on record and recognised by its Notification:
        the card is out. Returns the opening."""
        if busy:
            self.busy()
            self.busy_record(ago=5.0)
        at = self.perm_waiting(ago=1.0)
        self.held(at=at + 0.01, **held)
        self.scan()
        assert self.sess.term_dialog is not None, "the opening was not seen"
        self.run_async(self.bot.notify(self.sess, "peer_hold", {}))
        cur = self.sess.term_dialog
        assert cur["kind"] == term_dialog.PEER_MESSAGE
        return cur

    def sender_session(self):
        other = self.bot.registry.get_or_create(SENDER)
        other.label = "frontend2"
        other.claude_pid = SENDER_PID
        other.status = Status.IDLE       # live (its own chat plays no part)
        self.live.append(SENDER)
        return other

    # -- taps and closings ----------------------------------------------------------

    def ptap(self, verb: str, epoch: int | None = None, query=None, *, user_id=USER):
        query = query or self.query()
        if epoch is None:
            epoch = self.sess.term_dialog["epoch"]
        self.run_async(peer_hold_card.handle_tap(
            self.bot, MagicMock(), query, self.sess, verb, epoch, CHAT_ID, user_id, EN, EN))
        return query

    def flush(self) -> None:
        """Run the card closings started meanwhile."""
        while self.closings:
            coro = self.closings.pop(0)
            self.run_async(coro)

    def edits(self) -> list[dict]:
        return [c.kwargs for c in self.bot._app.bot.edit_message_text.await_args_list]

    def closes_on(self, key: bytes, *, deliver: bool = False):
        """Claude Code closes the dialog when *key* is written: its record
        goes idle (and a Deliver releases the message)."""
        def on_write(data):
            if data == key:
                self.idle(ago=0.0)
                if deliver:
                    self.released()
        self.on_write = on_write


__all__ = ["CHAT_ID", "DOWN", "EN", "ENTER", "ESC", "NOTICE", "PeerWorld", "SENDER",
           "SENDER_PID", "USER", "held_content", "peer_hold", "stamp"]
