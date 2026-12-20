"""A session launch waits for the daemon's own credential probe to end
before it marks the session's folder trusted.

The probe is a ``claude -p`` that loads ``~/.claude.json`` when it starts
and writes its copy back while it runs, so a trust entry written in
between was lost and the new session opened on "Do you trust this
folder?", where the first message answered No (measured with Claude Code
2.1.353 in the release harness: a /new in the daemon's first second).
"""

from __future__ import annotations

import subprocess
from unittest.mock import AsyncMock

import pytest

from aipager import claude_resolve
from aipager.dtach import inject as dtach_inject


# ---- the probe is counted while it runs --------------------------------------

def _probe_returning(result=None, exc=None):
    seen = []

    def _probe(claude_path, env, cwd, timeout):
        seen.append(claude_resolve.probes_running())
        if exc is not None:
            raise exc
        return result
    return _probe, seen


def test_counted_while_running(monkeypatch, tmp_path):
    probe, seen = _probe_returning((0, "ok"))
    monkeypatch.setattr(claude_resolve, "_run_probe", probe)
    assert not claude_resolve.probes_running()
    claude_resolve.validate_credential("/bin/claude", {"HOME": str(tmp_path)})
    assert seen == [True]
    assert not claude_resolve.probes_running()


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("claude", 1), OSError("x")],
                         ids=["timeout", "oserror"])
def test_count_drops_when_the_probe_fails(monkeypatch, tmp_path, exc):
    probe, seen = _probe_returning(exc=exc)
    monkeypatch.setattr(claude_resolve, "_run_probe", probe)
    claude_resolve.validate_credential("/bin/claude", {"HOME": str(tmp_path)})
    assert seen == [True]
    assert not claude_resolve.probes_running()


# ---- a launch waits for it ----------------------------------------------------

def _launch(monkeypatch, run_async, tmp_path, running):
    """Launch with probes_running() answering from *running* (a list,
    popped per call; False once empty). Returns the order of events."""
    order = []

    def _probes():
        busy = bool(running) and running.pop(0)
        order.append("probe-busy" if busy else "probe-idle")
        return busy
    monkeypatch.setattr(claude_resolve, "probes_running", _probes)
    from aipager import claude_bootstrap

    def _prepare(folder, env, *, cwd=None):
        order.append("trust")
        return []
    monkeypatch.setattr(claude_bootstrap, "prepare_session_start", _prepare)
    monkeypatch.setattr(dtach_inject, "_PROBE_WAIT_STEP", 0.001)

    async def _fake_exec(*args, **kwargs):
        order.append("spawn")
        proc = AsyncMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"", b""))
        return proc
    monkeypatch.setattr(dtach_inject, "_create_subprocess_exec", _fake_exec)
    calls = {"n": 0}

    def _is_socket(self):
        calls["n"] += 1
        return calls["n"] > 1
    monkeypatch.setattr(dtach_inject.Path, "is_socket", _is_socket)
    ok, err = run_async(dtach_inject.launch_session("waits", mode="ask", cwd=str(tmp_path)))
    assert ok, err
    return order


def test_trust_is_written_after_the_probe_ends(monkeypatch, run_async, tmp_path):
    order = _launch(monkeypatch, run_async, tmp_path, [True, True, True])
    assert order[:4] == ["probe-busy"] * 3 + ["probe-idle"]
    assert order.index("trust") > order.index("probe-idle")
    assert order[-1] == "spawn"


def test_no_probe_no_wait(monkeypatch, run_async, tmp_path):
    order = _launch(monkeypatch, run_async, tmp_path, [])
    assert order[:2] == ["probe-idle", "trust"]


def test_the_wait_is_bounded(monkeypatch, run_async, tmp_path):
    monkeypatch.setattr(dtach_inject, "_PROBE_WAIT_SECONDS", 0.01)
    order = _launch(monkeypatch, run_async, tmp_path, [True] * 10_000)
    assert "trust" in order and order[-1] == "spawn"
    assert order.count("probe-busy") < 100
