"""A played Claude Code for the risky-removal Allow in Auto (roadmap 8.156):
its session record on a clock that only the code's own waits move, and what
an Enter in its terminal does."""

from __future__ import annotations

import time

import pytest

from aipager import rm_countdown
from aipager.bot import risky_allow
from aipager.dtach import inject
from tests.rm_clock_bb import T0, Env, Wall
from tests.two_prompts_rig import CARD, S, Rig

WALL0 = 1_800_000_000.0


class Claude:
    """*opened*: when the dialog on screen opened (wall clock), None for
    none. *events*: ``(due, fn)`` run once the clock passes *due*."""

    def __init__(self, env):
        self.env = env
        self.mono0 = time.monotonic()
        self.t = 0.0
        self.pinned = set()
        self.opened = None
        self.readable = True
        self.waiting_for = "permission prompt"
        self.events = []
        self.enters = []          # when each Enter was written
        self.on_enter = self.close
        self.write_ok = True

    # the seams
    def mono(self):
        return self.mono0 + self.t

    def pin(self):
        """The stamps aipager just made with the real clock become this
        clock's: how long the machine took between two lines of a test is
        nothing Claude Code or aipager did."""
        for perm in self.env.rig.sess.open_prompts():
            info = perm.get("tool_info") or {}
            for where, key in ((info.get("order") or {}, "arrived"),
                               (info.get("order") or {}, "timed_out_at"), (info, "rm_called")):
                if where.get(key) and (id(perm), key) not in self.pinned:
                    self.pinned.add((id(perm), key))
                    where[key] = self.mono()

    def wall(self):
        return WALL0 + self.t

    async def sleep(self, seconds):
        self.t += seconds
        assert self.t < 60, "it never ends"
        for item in [e for e in self.events if e[0] <= self.t]:
            self.events.remove(item)
            item[1]()

    async def record(self, _sess):
        if not self.readable:
            return None
        if self.opened is None:
            return {"status": "busy", "waitingFor": "", "statusAt": WALL0}
        return {"status": "waiting", "waitingFor": self.waiting_for, "statusAt": self.opened}

    async def dtach(self, _args, stdin=b"", **_k):
        assert stdin == b"\r", stdin
        self.enters.append(self.t)
        if self.write_ok:
            self.on_enter()
        return self.write_ok, ""

    # what Claude Code does
    def open(self):
        self.opened = self.wall()

    def close(self):
        self.opened = None

    def stay(self):
        """The dialog did not take the key."""

    def after(self, seconds, fn):
        self.events.append((self.t + seconds, fn))

    def ignores_the_hook(self, delay=0.04):
        """Claude Code 2.1.358 in Auto: its own dialog once the hook is done."""
        real = self.env.rig.bot._safe_answer

        async def answer(query, text=None, **kw):
            if self.env.rig.decisions and not getattr(self, "_asked", False):
                self._asked = True
                self.after(delay, self.open)
            await real(query, text, **kw)
        self.env.rig.bot._safe_answer = answer


@pytest.fixture
def wall(monkeypatch):
    w = Wall(T0)
    monkeypatch.setattr(rm_countdown, "_now_wall", lambda: w.t)
    return w


def _env(card, mk_bot, monkeypatch, run_async, tmp_path, wall):
    env = Env(Rig(mk_bot, monkeypatch, run_async, card=card), wall, tmp_path, run_async)
    env.claude = c = Claude(env)
    monkeypatch.setattr(risky_allow, "_record", c.record)
    monkeypatch.setattr(risky_allow, "_now_mono", c.mono)
    monkeypatch.setattr(risky_allow, "_now_wall", c.wall)
    monkeypatch.setattr(risky_allow, "_sleep", c.sleep)
    monkeypatch.setattr(inject, "_run", c.dtach)

    async def _list():
        return [S]
    monkeypatch.setattr("aipager.dtach.inject.list_sessions", _list)
    for of, name in ((env, "rm"), (env.rig, "timeout")):
        def then_pin(*a, _real=getattr(of, name), **kw):
            out = _real(*a, **kw)
            c.pin()
            return out
        setattr(of, name, then_pin)
    return env


@pytest.fixture
def env(mk_bot, monkeypatch, run_async, tmp_path, wall):
    """Claude's prompt is inline on the busy card."""
    e = _env(True, mk_bot, monkeypatch, run_async, tmp_path, wall)
    e.surface = lambda: CARD
    return e


@pytest.fixture
def senv(mk_bot, monkeypatch, run_async, tmp_path, wall):
    """No busy card: the prompt is its own message."""
    e = _env(False, mk_bot, monkeypatch, run_async, tmp_path, wall)
    e.surface = lambda: e.separate_ids()[0]
    return e
