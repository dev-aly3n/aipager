"""A new tunnel whose address is not in DNS yet is kept and checked again.

Since 2026-12-15 Cloudflare publishes a quick tunnel's name minutes after
handing it out (cloudflared issue 1835). Killing the tunnel after one probe
window started that wait over with a new name every time, so the Mini App
never came back. Here: the same cloudflared is kept while its name does not
resolve; a name that resolves and still does not answer is a dead link after
one window, as before, and so is a cloudflared with no connection to
Cloudflare; the wait is bounded, ends at once with cloudflared or
a ``stop()``, and nothing is published before the address answered.
"""
from __future__ import annotations

import asyncio
import logging
import socket

import pytest

import aipager.miniapp.tunnel_manager as tm
from aipager.miniapp import tunnel as tunnel_mod
from aipager.miniapp import tunnel_state

from miniapp_tunnel_state_bb import (  # noqa: I001 (the package conftest)
    EDGE_DIAL_TEXT, FakeProcess, log_line, wait_until, write_cf_files,
)

URL = "https://late-dns-words.trycloudflare.com"
HOST = "late-dns-words.trycloudflare.com"
# Captured at import, before the root conftest's autouse fixture replaces it.
REAL_ADDRESS_IN_DNS = tm._address_in_dns
REAL_CONNECTED = tm._connected


class World:
    """The clock, DNS and the outside of the tunnel. Each probe window
    takes 90 s; ``resolves`` and ``answers`` are asked with the clock."""

    def __init__(self, resolves, answers):
        self.now = 1000.0
        self.resolves, self.answers = resolves, answers
        self.lookups: list[str] = []
        self.windows: list[float] = []      # when each window began
        self.levels: list[int] = []
        self.gate: asyncio.Event | None = None  # holds window 2 and later

    async def lookup(self, host):
        self.lookups.append(host)
        return self.resolves(self.now - 1000.0)

    async def probe(self, url):
        assert url == URL
        self.windows.append(self.now - 1000.0)
        self.levels.append(tunnel_mod.probe_log_level.get())
        if self.gate is not None and len(self.windows) >= 2:
            await self.gate.wait()
        await asyncio.sleep(0)
        self.now += 90.0
        return self.answers(self.now - 1000.0)


@pytest.fixture
def world(monkeypatch):
    def _mk(resolves, answers):
        w = World(resolves, answers)
        monkeypatch.setattr(tm, "_monotonic", lambda: w.now)
        monkeypatch.setattr(tm, "_address_in_dns", w.lookup)
        monkeypatch.setattr(tunnel_mod, "probe_public_url", w.probe)
        return w
    return _mk


def _never(_t):
    return False


def test_a_late_name_is_waited_for_with_the_same_tunnel(world, seam, make_manager, run_async):
    """The incident: the name appears after 7 minutes."""
    w = world(lambda t: t >= 420, lambda t: t >= 420)
    proc = FakeProcess()
    seam.steps = [(proc, URL)]

    async def scenario():
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: mgr.current_url == URL)
            assert seam.calls == 1
            assert proc.terminate_calls == 0 and proc.kill_calls == 0
            # The last run's button came down, and nothing went up before
            # the address answered.
            assert mgr.published == ["", URL]
            assert tunnel_state.current_status().phase == tunnel_state.WORKING
            assert tunnel_state.current_status().reason == ""
        finally:
            await mgr.stop()

    run_async(scenario())
    assert len(w.windows) == 5
    assert set(w.lookups) == {HOST}


def test_a_name_that_appears_inside_a_window_gets_a_window_of_its_own(
        world, seam, make_manager, run_async):
    """It resolves during window 1, too late for that window's checks: the
    lookup after it must not read as "resolved and still dead"."""
    w = world(lambda t: t >= 80, lambda t: t >= 170)
    proc = FakeProcess()
    seam.steps = [(proc, URL)]

    async def scenario():
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: mgr.current_url == URL or seam.calls > 1)
            assert mgr.current_url == URL and seam.calls == 1
        finally:
            await mgr.stop()

    run_async(scenario())
    assert w.windows == [0.0, 90.0]


def test_a_name_that_resolves_and_does_not_answer_is_dead_after_one_window(
        world, seam, make_manager, run_async):
    w = world(lambda t: True, _never)
    proc = FakeProcess()
    seam.steps = [(proc, URL)]

    async def scenario():
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: seam.calls >= 2)
            assert proc.terminate_calls == 1
            assert mgr.published == [""]
        finally:
            await mgr.stop()

    run_async(scenario())
    assert w.windows == [0.0]


@pytest.mark.parametrize("limit, windows", [
    pytest.param(1800.0, 20, id="default"),
    pytest.param(200.0, 3, id="short"),
    pytest.param(0.0, 1, id="off"),
    pytest.param(-5.0, 1, id="negative"),
    pytest.param(float("nan"), 1, id="nan"),
    pytest.param(float("inf"), 960, id="inf-is-a-day"),
])
def test_the_wait_is_bounded(world, seam, make_manager, run_async, monkeypatch, limit, windows):
    """A name that never appears: the tunnel ends as a failed attempt."""
    monkeypatch.setattr("aipager.config.TUNNEL_DNS_WAIT_SECONDS", limit)
    w = world(_never, _never)
    proc = FakeProcess()
    seam.steps = [(proc, URL)]

    async def scenario():
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: seam.calls >= 2)
            assert proc.terminate_calls == 1
            assert mgr.published == [""]
            status = tunnel_state.current_status()
            assert (status.phase, status.reason) == ("retrying", "unreachable")
        finally:
            await mgr.stop()

    run_async(scenario())
    assert len(w.windows) == windows


def test_the_default_limit_is_half_an_hour():
    from aipager import config
    assert config.TUNNEL_DNS_WAIT_SECONDS == 1800.0


@pytest.mark.parametrize("how", ["exit", "stop"])
def test_the_wait_ends_at_once_with_cloudflared_or_a_stop(
        world, seam, make_manager, run_async, how):
    w = world(_never, _never)
    proc = FakeProcess()
    seam.steps = [(proc, URL)]

    async def scenario():
        w.gate = asyncio.Event()                # window 2 never ends by itself
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: len(w.windows) == 2)
            if how == "exit":
                proc.die(1)
                await wait_until(lambda: seam.calls >= 2, timeout=2.0)
                assert proc.terminate_calls == 0
            else:
                await asyncio.wait_for(mgr.stop(), 2.0)
                assert proc.terminate_calls == 1
                assert tunnel_state.current_status() is None
        finally:
            await mgr.stop()
        assert URL not in mgr.published

    run_async(scenario())
    assert len(w.windows) == 2


def test_the_state_and_the_log_say_what_it_waits_for(
        world, seam, make_manager, run_async, caplog, status_file_seams):
    caplog.set_level(logging.DEBUG)
    w = world(_never, _never)
    seam.steps = [RuntimeError("first try"), (FakeProcess(), URL)]

    async def scenario():
        w.gate = asyncio.Event()
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: len(w.windows) == 2)
            for status in (tunnel_state.current_status(), tunnel_state.read_status_file()):
                assert (status.phase, status.reason) == ("starting", "address_pending")
                assert status.attempt == 1 and status.next_try_at == 0.0
            lines, warnings, fix = tunnel_state.doctor_lines(status)
            assert lines == ["tunnel: starting - waiting for Cloudflare to publish its "
                             "address (usually 5 to 10 minutes)"]
            # One attempt failed before: doctor does not call that fine.
            assert warnings == ["1 failed attempt before this one"] and fix
            first = tunnel_state.TunnelStatus("starting", "address_pending")
            assert tunnel_state.doctor_lines(first) == (lines, [], None)
            # /app starts no attempt over a tunnel that is being waited for.
            assert tunnel_state.request_attempt() is False
            w.gate.set()
            await wait_until(lambda: len(w.windows) >= 5)
        finally:
            await mgr.stop()

    run_async(scenario())
    said = [r for r in caplog.records if "has not put its address in DNS yet" in r.getMessage()]
    assert len(said) == 1 and said[0].levelno == logging.INFO
    assert w.levels[0] == logging.INFO
    assert set(w.levels[1:]) == {logging.DEBUG}


# ---- cloudflared itself is not connected -----------------------------------------

def test_a_tunnel_with_no_connection_is_not_waited_for(
        world, seam, make_manager, run_async, monkeypatch):
    """Blocked UDP 7844: cloudflared keeps running and its name does not
    resolve either. The cause is said after one window, as before."""
    w = world(_never, _never)
    asked = []

    async def not_connected(proc):
        asked.append(proc)
        return False

    monkeypatch.setattr(tm, "_connected", not_connected)
    proc = FakeProcess()

    def launch():
        write_cf_files([log_line("Unable to establish connection", error=EDGE_DIAL_TEXT)])
        return proc, URL

    seam.steps = [launch]

    async def scenario():
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: seam.calls >= 2)
            assert proc.terminate_calls == 1
            status = tunnel_state.current_status()
            assert (status.phase, status.reason) == ("retrying", "edge_unreachable")
        finally:
            await mgr.stop()

    run_async(scenario())
    assert w.windows == [0.0] and asked == [proc]


@pytest.mark.parametrize("answers, expected, asked", [
    pytest.param(['{"status":200,"readyConnections":1}'], True, 1, id="connected"),
    pytest.param([None, '{"readyConnections":1}'], True, 2, id="reconnecting"),
    pytest.param([None, None, None], False, 3, id="never"),
    pytest.param(['{"readyConnections":0}'] * 3, False, 3, id="zero"),
    pytest.param(["not json", "[]", '{"readyConnections":null}'], False, 3, id="garbage"),
])
def test_cloudflared_says_whether_it_is_connected(run_async, monkeypatch, answers, expected,
                                                  asked):
    monkeypatch.setattr(tm, "_READY_RETRY_SECONDS", 0)
    calls = []

    async def query(port, path):
        calls.append((port, path))
        return answers[len(calls) - 1]

    monkeypatch.setattr(tm, "_query_metrics", query)
    tunnel = tm.Tunnel(4000, 40001, "/fake/cloudflared", 8765, host=HOST)
    assert run_async(REAL_CONNECTED(tunnel)) is expected
    assert calls == [(40001, "/ready")] * asked


# ---- a planned restart during the wait -------------------------------------------

@pytest.fixture
def table(monkeypatch, fake_binary):
    from tests import tunnel_fakes

    t = tunnel_fakes.install(monkeypatch)
    monkeypatch.setattr("aipager.config.MINIAPP_KEEP_TUNNEL", True)
    monkeypatch.setattr("aipager.config.TUNNEL_CHECK_SECONDS", 0.01)
    t.hosts[40001] = '{"hostname":"%s"}' % HOST
    return t


def test_a_restart_during_the_wait_goes_on_waiting_for_the_same_tunnel(
        table, world, make_manager, run_async):
    w = world(lambda t: t >= 420, lambda t: t >= 420)

    async def scenario():
        w.gate = asyncio.Event()
        first = make_manager()
        await first.start()
        await wait_until(lambda: len(w.windows) == 2)
        await first.stop(keep=True)
        assert tm._read_record()["answered"] is False
        assert URL not in first.published
        w.gate.set()
        second = make_manager()
        await second.start()
        try:
            await wait_until(lambda: second.current_url == URL)
            assert second.published == ["", URL]
            assert tm._read_record()["answered"] is True
            assert len([a for a, _k in table.spawns if a[0] != "sh"]) == 1
            assert table.signals == []
        finally:
            await second.stop()

    run_async(scenario())


def test_a_kept_tunnel_that_worked_is_not_waited_for(table, world, make_manager, run_async):
    """Its name was in DNS once: gone from there, it is dead after one
    window, and a new tunnel starts."""
    table.add_tunnel(3999, metrics=39999, host=HOST)
    tunnel = tm.Tunnel(3999, 39999, "/fake/cloudflared", 8765, host=HOST)
    tunnel.answered = True
    tm._write_record(tunnel.record(owner=0, handover_token="t"))
    w = world(_never, _never)

    async def scenario():
        w.gate = asyncio.Event()                # the new tunnel's own window
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: len(w.windows) == 2)
            assert 3999 not in table.alive
            assert w.lookups == [HOST]          # the new one's only
        finally:
            await mgr.stop()

    run_async(scenario())


def test_a_kept_tunnel_that_worked_is_probed_once(table, world, make_manager, run_async):
    """Its adoption's own window is enough: no second one before its button."""
    table.add_tunnel(3999, metrics=39999, host=HOST)
    tunnel = tm.Tunnel(3999, 39999, "/fake/cloudflared", 8765, host=HOST)
    tunnel.answered = True
    tm._write_record(tunnel.record(owner=0, handover_token="t"))
    w = world(lambda t: True, lambda t: True)

    async def scenario():
        mgr = make_manager()
        await mgr.start()
        try:
            await wait_until(lambda: mgr.published == [URL])
            assert tm._read_record()["answered"] is True
        finally:
            await mgr.stop()

    run_async(scenario())
    assert w.windows == [0.0]


def test_an_older_record_reads_as_answered():
    tunnel = tm.Tunnel(4000, 40001, "/fake/cloudflared", 8765, host=HOST)
    rec = tunnel.record(owner=0)
    assert rec.pop("answered") is False
    tm._write_record(rec)
    assert tm._read_record()["answered"] is True


# ---- /app --------------------------------------------------------------------

PENDING = ("📱 The Mini App's link is made, but Cloudflare has not switched its address on "
           "yet. That usually takes 5 to 10 minutes. Try /app again then.")
SETTING_UP = "📱 The Mini App link is still being set up - try /app again in a few seconds."


@pytest.mark.parametrize("reason, text", [
    pytest.param("address_pending", PENDING, id="waiting-for-dns"),
    pytest.param("", SETTING_UP, id="setting-up"),
])
def test_app_says_the_address_is_not_on_yet(mk_bot, mk_update, run_async, monkeypatch,
                                            reason, text):
    monkeypatch.setattr("aipager.config.MINIAPP_ENABLED", True)
    monkeypatch.setattr("aipager.config.CHAT_ID", "555")
    monkeypatch.setattr("aipager.miniapp.server.miniapp_extra_available", lambda: True)
    tunnel_state.publish_status(tunnel_state.TunnelStatus("starting", reason))
    bot = mk_bot()
    update = mk_update("/app", chat_id=555, user_id=555)
    run_async(bot._handle_app_cmd(update, None))
    assert update.message.reply_text.await_args.args[0] == text


# ---- the lookup itself ---------------------------------------------------------

async def _gives(value):
    return value


async def _raises(exc):
    raise exc


@pytest.mark.parametrize("result, expected", [
    pytest.param(lambda: _gives([("addr",)]), True, id="found"),
    pytest.param(lambda: _raises(socket.gaierror(socket.EAI_NONAME, "unknown")), False,
                 id="no-such-name"),
    pytest.param(lambda: _raises(socket.gaierror(socket.EAI_AGAIN, "try again")), False,
                 id="no-answer"),
    pytest.param(lambda: asyncio.sleep(3600), False, id="hangs"),
    pytest.param(lambda: _raises(ValueError("odd")), True, id="another-error-never-waits"),
])
def test_the_lookup(run_async, monkeypatch, result, expected):
    monkeypatch.setattr(tm, "_NAME_LOOKUP_SECONDS", 0.05)
    asked = []

    async def scenario():
        loop = asyncio.get_running_loop()

        def getaddrinfo(host, port, **kwargs):
            asked.append((host, port))
            return result()

        monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)
        return await REAL_ADDRESS_IN_DNS(HOST)

    assert run_async(scenario()) is expected
    assert asked == [(HOST, 443)]
