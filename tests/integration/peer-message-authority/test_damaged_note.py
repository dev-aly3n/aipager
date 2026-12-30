"""A waiting message whose note cannot be read never gets somebody else's rights.

Every message aipager types leaves a note: its text and what its sender may
do. The hook matches a prompt to its note; a Telegram message that matches
none gets the strictest of all that wait. A note that could not be read (cut
off by a full disk, damaged by a power cut) was passed over there: with an
owner's message waiting beside it, a member's message ran with the owner's
rights, and a member's slash command, which carries no marker, as one typed
at the terminal, with no limits at all.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aipager import own_files
from aipager import policy_snapshot as ps
from aipager.dtach import enforce, inject, notify_hook


def _kit():
    name = "_peer_kit_pma"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().parent / "_peer_kit.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _kit()
R = kit.RECEIVER
WHO = {"owner": ("@alice", 1), "user": ("@bob", 7)}


def body(role: str, text: str) -> str:
    return f"[via Telegram \u00b7 {WHO[role][0]}]\n{text}"


def _read_error(path, monkeypatch):
    real = own_files.read

    def read(p, *a, **k):
        if Path(p) == path:
            raise OSError(5, "Input/output error")
        return real(p, *a, **k)
    monkeypatch.setattr(own_files, "read", read)


#: What can be wrong with a note, by how it is done to the file *p*.
DAMAGE = {
    "cut off": lambda p, m: p.write_bytes(p.read_bytes()[:40]),
    "empty": lambda p, m: p.write_bytes(b""),
    "bad bytes": lambda p, m: p.write_bytes(p.read_bytes().replace(b"@bob", b"@b\xff\xfe")),
    "not a dict": lambda p, m: p.write_text("[1]"),
    "no note's": lambda p, m: p.write_text("{}"),
    "a wrong list": lambda p, m: p.write_text(json.dumps(
        {**json.loads(p.read_text()), "deny_tools": [1]})),
    "a wrong text": lambda p, m: p.write_text(json.dumps(
        {**json.loads(p.read_text()), "body": 5})),
    "too deep": lambda p, m: p.write_text("[" * 200_000),
    "open to others": lambda p, m: os.chmod(p, 0o666),
    "a link": lambda p, m: (p.rename(p.with_suffix(".real")),
                            p.symlink_to(p.with_suffix(".real"))),
    "a second name": lambda p, m: os.link(p, p.with_suffix(".second")),
    "a read error": _read_error,
}


@pytest.fixture
def s(tmp_path, monkeypatch, run_hook):
    """A session: ``note`` (aipager types a message), ``damage`` (its note is
    not readable any more), ``prompt`` (Claude Code reports a prompt to the
    hook) and ``call`` (a tool call of that turn: None when allowed)."""
    monkeypatch.setattr(enforce, "OWN_PROMPT_WAIT_SECONDS", 0.0, raising=False)
    tr = tmp_path / "t.jsonl"
    tr.write_text("", encoding="utf-8")

    class S:
        at = 0
        members = staticmethod(lambda yes: monkeypatch.setattr(
            ps, "install_has_members", lambda: yes))

        def note(self, role, text, *, raw=False):
            S.at += 1
            full = text if raw else body(role, text)
            self.path = ps.write_note(
                R, kit.builtin_role(role), None, None, msg_id=S.at, chat_id=1,
                sender_key=(1, WHO[role][1]), author_user_id=WHO[role][1],
                body=full, raw_text=text, scope_mode=True)
            return full

        def damaged(self, role, text, how="cut off", **kw):
            full = self.note(role, text, **kw)
            DAMAGE[how](self.path, monkeypatch)
            return full

        def prompt(self, text):
            run_hook({"hook_event_name": "UserPromptSubmit", "prompt": text,
                      "session_id": "c1", "transcript_path": str(tr)})
            with tr.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(kit.human_entry(text)) + "\n")

        def call(self, tool="Bash", tool_input=None):
            return enforce.decide(kit.pretool(str(tr), tool,
                                              tool_input or {"command": "touch x"}))
    S.members(True)
    return S()


def _strict():
    snap = ps.read_snapshot(R)
    return snap["bypass_safety"] is False and "Write" in snap["deny_tools"]


@pytest.mark.parametrize("first", ["owner", "user"])
@pytest.mark.parametrize("how", DAMAGE)
def test_a_members_message_never_gets_the_waiting_owners_rights(s, how, first):
    if first == "owner":
        s.note("owner", "deploy")
        text = s.damaged("user", "delete it", how)
    else:
        text = s.damaged("user", "delete it", how)
        s.note("owner", "deploy")
    s.prompt(text)
    assert _strict() and s.call() is not None
    # Nor does a turn the session wakes itself for later.
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is False


@pytest.mark.parametrize("how", DAMAGE)
def test_nor_when_it_joins_a_running_turn(s, how):
    s.prompt(s.note("owner", "deploy"))
    assert s.call() is None
    s.note("owner", "and then tell me")
    s.prompt(s.damaged("user", "delete it", how))
    assert _strict() and s.call() is not None


def test_nor_when_it_joins_a_turn_typed_at_the_terminal(s):
    s.prompt("look around")
    assert s.call() is None
    s.note("owner", "deploy")
    s.prompt(s.damaged("user", "delete it"))
    assert _strict() and s.call() is not None


@pytest.mark.parametrize("joining", [False, True])
@pytest.mark.parametrize("beside", [None, "/review", "/other"])
def test_nor_does_a_members_slash_command(s, joining, beside):
    """It has no marker: nothing in it says whose it is, also when an owner
    sent the same one."""
    if joining:
        s.prompt(s.note("owner", "deploy"))
    if beside:
        s.note("owner", beside, raw=True)
    text = s.damaged("user", "/review", raw=True)
    s.prompt(text)
    assert _strict() and s.call() is not None
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is False


@pytest.mark.parametrize("first", ["owner", "user"])
@pytest.mark.parametrize("joining", [False, True])
def test_the_owners_own_message_keeps_the_owners_rights(s, first, joining):
    if joining:
        s.prompt(s.note("owner", "deploy"))
    if first == "user":
        s.damaged("user", "delete it")
    text = s.note("owner", "go on")
    if first == "owner":
        s.damaged("user", "delete it")
    s.prompt(text)
    assert ps.read_snapshot(R)["bypass_safety"] is True and s.call() is None


def test_a_terminal_prompt_that_starts_a_turn_is_not_held(s):
    s.damaged("user", "delete it")
    s.prompt("look around")
    assert s.call() is None


@pytest.mark.parametrize("text", ["delete it", "/review"])
def test_nothing_changes_for_somebody_alone(s, text):
    """An install only the owner uses: a damaged note is passed over."""
    s.members(False)
    raw = text.startswith("/")
    s.damaged("owner", "from before the power cut")
    s.prompt(s.note("owner", "deploy"))
    s.prompt("typed at the terminal")
    assert ps.read_snapshot(R)["bypass_safety"] is True and s.call() is None
    s.note("owner", text, raw=raw)
    s.prompt(text if raw else body("owner", text))
    assert ps.read_snapshot(R)["bypass_safety"] is True and s.call() is None


def test_a_note_taken_meanwhile_is_not_damaged(s, monkeypatch):
    """Another prompt's hook took it between the listing and the read."""
    s.note("user", "delete it")
    gone, real = s.path, own_files.read

    def read(p, *a, **k):
        if Path(p) == gone:
            gone.unlink()
        return real(p, *a, **k)
    monkeypatch.setattr(own_files, "read", read)
    damaged = []
    assert ps.list_outstanding_notes(R, damaged_out=damaged) == [] and damaged == []


def test_gone_before_its_age_is_looked_at_it_is_not_damaged_either(tmp_path):
    assert ps._damaged_note(tmp_path / "1.json", 0.0) is None


@pytest.mark.parametrize("hours, there", [(23, True), (25, False)])
def test_it_ages_out_like_any_other_note(s, hours, there):
    s.damaged("user", "delete it")
    then = time.time() - hours * 3600
    os.utime(s.path, (then, then))
    damaged = []
    ps.list_outstanding_notes(R, damaged_out=damaged)
    assert s.path.exists() is there and bool(damaged) is there


def test_it_goes_with_the_turn_that_took_its_message(s, run_async):
    """Claude Code reports a message when it is typed, so by a turn's end
    the message has come: the session is not held for a day."""
    s.prompt(s.note("owner", "deploy"))
    s.damaged("user", "delete it")
    pre = ps.notes_at_turn_end(R)
    later = s.damaged("user", "after the turn's end") and s.path
    assert run_async(ps.expire_notes_after_turn_end(R, pre, grace=0)) == 1
    assert later.exists()                       # a later turn's is not touched
    assert run_async(ps.expire_notes_after_turn_end(R, grace=0)) == 1
    assert not later.exists()


def test_the_daemon_sweeps_it_at_both_ends_of_a_turn():
    from aipager.dtach import hook_receiver
    text = Path(hook_receiver.__file__).read_text(encoding="utf-8")
    assert text.count("pre_notes = notes_at_turn_end(session_name)") == 2
    assert "pre_notes = list_outstanding_notes(" not in text


def test_a_halted_turn_takes_it_along(chat, s, run_async, monkeypatch):
    """The halt interrupts Claude, so no Stop comes: without this an owner's
    slash commands would be refused one after the other."""
    monkeypatch.setattr(chat.bot, "_send_stop_keys", AsyncMock())
    monkeypatch.setattr(ps, "MID_TURN_NOTE_GRACE_SECONDS", 0.0)
    s.note("owner", "deploy")
    readable = s.path
    s.damaged("user", "delete it")

    async def halt():
        await chat.bot._halt_for_safety(chat.sess, "no")
        others = asyncio.all_tasks() - {asyncio.current_task()}
        await asyncio.gather(*others)
    run_async(halt())
    assert not s.path.exists() and readable.exists()


def test_the_daemon_is_told_of_the_real_messages_only(s):
    """What was taken and by whom: never the stand-in for a damaged note."""
    s.damaged("user", "x")
    text, report = s.note("owner", "/review", raw=True), {}
    taken, _expired = notify_hook._match_and_promote(R, text, report=report)
    assert [n["raw_text"] for n in taken] == ["/review"] and report["authors"] == [1]
    assert len(list(ps.notes_dir(R).glob("*.json"))) == 1      # it still waits


# ---- a note that was never written --------------------------------------------------------

@pytest.fixture
def chat(mk_bot, monkeypatch, s):
    bot = mk_bot()
    bot._app.bot.send_message = AsyncMock()
    typed = AsyncMock(return_value=True)
    monkeypatch.setattr(inject, "send_text_and_enter", typed)
    monkeypatch.setattr(bot, "_terminal_dialog_before_typing", AsyncMock(return_value=False))
    # Whether a sender may send commands at all is asked before.
    monkeypatch.setattr(bot, "_command_needs_admin", lambda *a, **k: False)
    bot.scopes = []
    sess = bot.registry.get_or_create(R)
    sess.label, sess.scope_chat_id = "frontend", -100
    return SimpleNamespace(bot=bot, sess=sess, typed=typed, members=s.members)


def _disk_full(monkeypatch):
    def write(path, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(own_files, "write", write)


@pytest.mark.parametrize("text", ["delete it", "/review"])
def test_without_its_note_a_message_is_not_sent_and_the_chat_says_why(
        chat, run_async, monkeypatch, text):
    _disk_full(monkeypatch)
    assert not run_async(chat.bot._inject_prompt(chat.sess, text, driver_user_id=7))
    chat.typed.assert_not_awaited()
    said = chat.bot._app.bot.send_message.await_args.kwargs["text"]
    assert "Not sent to" in said and "disk may be full" in said


@pytest.mark.parametrize("alone", ["no roles", "nobody else"])
def test_alone_it_is_sent_as_before(chat, run_async, monkeypatch, alone):
    _disk_full(monkeypatch)
    if alone == "no roles":
        chat.bot.scopes = None
    else:
        chat.members(False)
    assert run_async(chat.bot._inject_prompt(chat.sess, "deploy", driver_user_id=1))
    chat.typed.assert_awaited_once()
    chat.bot._app.bot.send_message.assert_not_awaited()
