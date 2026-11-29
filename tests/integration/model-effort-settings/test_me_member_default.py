"""Claude Code saves a typed ``/effort <level>`` as the model's default for
new sessions (``modelSettings.<model id>.effortLevel`` in its user
settings). A group member held to the owner's defaults gets the old value
put back; the owner keeps it and is told (design.md criterion 6)."""

from __future__ import annotations

import time

OPUS = "claude-opus-5-5"


def _switch(rig, run_async, h, user, level):
    async def fn(c):
        r = await c.post("/api/sessions/x1/effort", headers=h.hdr(user, h.GROUP),
                         json={"level": level})
        return r.status, await r.json()
    return rig.http(run_async, fn)


def _settled(rig, run_async, want, seconds=3.0):
    """Wait (through the loop) until settings.json equals *want* or time is up."""
    import asyncio

    async def wait():
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if rig.read_settings() == want:
                return
            await asyncio.sleep(0.05)
    run_async(wait())
    return rig.read_settings()


def _saving(rig, h):
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(save=True)


def test_member_switch_removes_the_default_claude_code_saved(rig, run_async, h):
    rig.write_settings({"theme": "dark"})
    _saving(rig, h)
    status, body = _switch(rig, run_async, h, h.BOB, "high")
    assert (status, body["status"], _settled(rig, run_async, {"theme": "dark"})) == \
        (200, "switched", {"theme": "dark"})


def test_member_switch_puts_the_previous_entry_back(rig, run_async, h):
    before = {"modelSettings": {OPUS: {"effortLevel": "low"}}, "theme": "dark"}
    rig.write_settings(before)
    _saving(rig, h)
    _switch(rig, run_async, h, h.BOB, "high")
    assert _settled(rig, run_async, before) == before


def test_member_switch_keeps_other_models_entries(rig, run_async, h):
    before = {"modelSettings": {"claude-sonnet-5-5": {"effortLevel": "max"}}}
    rig.write_settings(before)
    _saving(rig, h)
    _switch(rig, run_async, h, h.BOB, "high")
    assert _settled(rig, run_async, before) == before


def test_member_switch_to_auto_puts_the_entry_back(rig, run_async, h):
    before = {"modelSettings": {OPUS: {"effortLevel": "xhigh"}}}
    rig.write_settings(before)
    _saving(rig, h)
    _switch(rig, run_async, h, h.BOB, "auto")
    assert _settled(rig, run_async, before) == before


def test_owner_switch_keeps_the_saved_default(rig, run_async, h):
    rig.write_settings({"theme": "dark"})
    _saving(rig, h)
    _switch(rig, run_async, h, h.ALICE, "high")
    want = {"theme": "dark", "modelSettings": {OPUS: {"effortLevel": "high"}}}
    assert _settled(rig, run_async, want, seconds=1.5) == want


def test_owner_is_told_the_default_was_saved(rig, run_async, h):
    rig.write_settings({})
    _saving(rig, h)
    status, body = _switch(rig, run_async, h, h.ALICE, "high")
    assert (status, body["saved_default"]) == (200, True)


def test_admin_switch_keeps_the_saved_default(rig, run_async, h):
    rig.write_settings({})
    _saving(rig, h)
    _switch(rig, run_async, h, h.DAVE, "xhigh")
    want = {"modelSettings": {OPUS: {"effortLevel": "xhigh"}}}
    assert _settled(rig, run_async, want, seconds=1.5) == want


def test_member_is_not_told_a_default_was_saved(rig, run_async, h):
    rig.write_settings({})
    _saving(rig, h)
    status, body = _switch(rig, run_async, h, h.BOB, "high")
    assert (status, body["saved_default"]) == (200, False)


def test_a_later_change_by_someone_else_is_kept(rig, run_async, h):
    """Claude Code saved ``high``, then the terminal changed it to ``low``
    before aipager looked: the restore must not overwrite ``low``."""
    rig.write_settings({})
    rig.session("x1")
    rig.behaviour["claude-x1"] = h.Behaviour(save=True)
    inner = rig._react

    def react_then_terminal(name, body):
        inner(name, body)
        if body.startswith("/effort "):
            rig.write_settings({"modelSettings": {OPUS: {"effortLevel": "low"}}})
    rig._react = react_then_terminal
    _switch(rig, run_async, h, h.BOB, "high")
    want = {"modelSettings": {OPUS: {"effortLevel": "low"}}}
    assert _settled(rig, run_async, {"never": 1}, seconds=1.5) == want


def test_max_saves_nothing_and_waits_for_nothing(rig, run_async, h):
    rig.write_settings({"theme": "dark"})
    _saving(rig, h)
    t0 = time.monotonic()
    status, body = _switch(rig, run_async, h, h.BOB, "max")
    elapsed = time.monotonic() - t0
    assert (status, body["status"], rig.read_settings(), elapsed < 0.8) == \
        (200, "switched", {"theme": "dark"}, True)


def test_member_switch_without_a_save_writes_nothing(rig, run_async, h):
    """Claude Code saved nothing (no save in this run): the file is not
    rewritten at all."""
    rig.write_settings({"theme": "dark"})
    path = rig.settings_path()
    mtime = path.stat().st_mtime_ns
    rig.session("x1")
    _switch(rig, run_async, h, h.BOB, "high")
    _settled(rig, run_async, {"never": 1}, seconds=1.5)
    assert path.stat().st_mtime_ns == mtime
