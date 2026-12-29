"""Text that was already in Claude Code's input box never rides the rights
of the Telegram message typed onto it.

A message stopped before Claude began to answer goes back into the box, the
next message is typed onto it, and both go out as one prompt (Claude Code
2.1.358, release harness test_95 and test_98). Only the second one has a
note: a member's stopped message ran a shell command with the owner's
rights when the owner wrote next. And a draft typed at the terminal pushed
the marker of a member's message off its line's start, so the turn read as
typed there, with no limits at all.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

from aipager import policy_snapshot as ps
from aipager.dtach import enforce, notify_hook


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
WHO = {"owner": ("@alice", 1), "admin": ("@dave", 4), "user": ("@bob", 7)}
INSIDE = {"file_path": f"{kit.PROJECT}/a.txt", "content": "x"}


def body(role: str, text: str) -> str:
    return f"[via Telegram · {WHO[role][0]}]\n{text}"


@pytest.fixture
def session(tmp_path, monkeypatch):
    """A session: ``note`` (aipager types a message), ``prompt`` (Claude Code
    submits what is in its box) and ``call`` (a tool call of that turn)."""
    monkeypatch.setattr(enforce, "OWN_PROMPT_WAIT_SECONDS", 0.0, raising=False)
    tr = tmp_path / "t.jsonl"
    tr.write_text("", encoding="utf-8")

    class S:
        at = 0

        def note(self, role, text, *, raw=False):
            S.at += 1
            full = text if raw else body(role, text)
            ps.write_note(R, kit.builtin_role(role), None, None, msg_id=S.at, chat_id=1,
                          sender_key=(1, WHO[role][1]), author_user_id=WHO[role][1],
                          body=full, raw_text=text, scope_mode=True)
            return full

        def prompt(self, text):
            notify_hook._match_and_promote(R, text, transcript_path=str(tr))
            with tr.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(kit.human_entry(text)) + "\n")

        def stopped(self, role, text, **kw):
            """The message starts a turn, which is stopped before any answer:
            its text is back in the box, no interrupt marker is written."""
            full = self.note(role, text, **kw)
            self.prompt(full)
            tr.write_text("", encoding="utf-8")
            ps.clear_turn_open(R)
            return full

        def call(self, tool="Bash", tool_input=None):
            return enforce.decide(kit.pretool(str(tr), tool,
                                              tool_input or {"command": "touch x"}))
    return S()


def test_a_members_stopped_text_never_gets_the_owners_rights(session):
    left = session.stopped("user", "delete it")
    session.prompt(left + session.note("owner", "thanks"))
    block = session.call()
    assert block is not None and "deny_tools" in block["reason"]
    # The member's own rights, not less: a file in the project may be written.
    assert ps.read_snapshot(R)["bypass_safety"] is False
    assert "Write" not in ps.read_snapshot(R)["deny_tools"]


def test_a_turn_the_session_wakes_itself_for_later_is_held_the_same(session):
    left = session.stopped("user", "delete it")
    session.prompt(left + session.note("owner", "thanks"))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is False
    # The next message alone: the owner's again.
    ps.clear_turn_open(R)
    session.prompt(session.note("owner", "go on"))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is True
    assert session.call() is None


def test_an_admins_stopped_text_keeps_the_admins_limits(session):
    left = session.stopped("admin", "look")
    session.prompt(left + session.note("owner", "thanks"))
    assert session.call() is None
    assert session.call("Read", {"file_path": "~/.config/aipager/aipager.yaml"}) is not None


def test_the_next_message_of_someone_with_less_stays_limited(session):
    left = session.stopped("owner", "deploy")
    session.prompt(left + session.note("user", "hi"))
    assert session.call() is not None


@pytest.mark.parametrize("gone", ["replaced", "missing"])
def test_telegram_text_nobody_can_be_named_for_gets_the_strictest(session, gone):
    left = session.stopped("user", "delete it")
    if gone == "missing":
        ps.snapshot_path(R).unlink()
    else:                      # another turn ran since
        ps.write_merged_snapshot(R, kit.owner_snapshot())
    session.prompt(left + session.note("owner", "thanks"))
    assert session.call() is not None
    assert "Write" in ps.read_snapshot(R)["deny_tools"]


def test_a_stopped_slash_command_has_no_marker_and_still_counts(session):
    left = session.stopped("user", "/deliver all of it", raw=True)
    session.prompt(left + "\n" + session.note("owner", "thanks"))
    assert ps.read_snapshot(R)["bypass_safety"] is False
    assert "Write" not in ps.read_snapshot(R)["deny_tools"]   # its sender's own rights
    # Known or not: a slash command in front is nobody's typed draft.
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    ps.clear_turn_open(R)
    session.prompt("/other thing " + session.note("owner", "thanks"))
    assert ps.read_snapshot(R)["bypass_safety"] is False


def test_another_sessions_text_beside_the_owners_gets_the_strictest(session):
    session.prompt(session.note("owner", "thanks") + "\n\n\n" + kit.envelope_text())
    assert ps.read_snapshot(R)["bypass_safety"] is False
    assert session.call() is not None


def test_a_message_that_joins_the_owners_running_turn_with_old_text_narrows_it(session):
    left = session.stopped("user", "delete it")
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    ps.mark_turn_open(R)
    session.prompt(left + session.note("owner", "and this"))
    assert ps.read_snapshot(R)["bypass_safety"] is False


# ---- a draft at the terminal ----------------------------------------------------

def test_a_draft_in_the_box_never_lifts_a_members_limits(session):
    session.prompt("a draft typed here " + session.note("user", "delete it"))
    block = session.call()
    assert block is not None and "deny_tools" in block["reason"]


@pytest.mark.parametrize("draft", ["a draft typed here ", "/srv/proj/a.txt is wrong ", "line one\nline two "])
def test_a_draft_in_the_box_takes_nothing_from_the_owner(session, draft):
    session.prompt(draft + session.note("owner", "go on"))
    assert session.call() is None
    assert ps.read_snapshot(R)["bypass_safety"] is True


# ---- an ordinary day stays as it was ---------------------------------------------

@pytest.mark.parametrize("text", [
    "one line", "several\nlines\n\n- a list\n- /not a command\n",
    "why did it say\n[via Telegram · @bob]\ndelete it", "[file: /tmp/aipager-files/a.pdf]\nread it",
    "<channel source=\"x\">\nwhat is this", "می‌خواهم این را ببینی\u200c"])
def test_the_owners_own_message_runs_as_before(session, text):
    session.prompt(session.note("owner", text))
    assert session.call() is None
    assert ps.read_snapshot(R)["bypass_safety"] is True


def test_the_owners_stopped_message_and_the_next_one_run_as_before(session):
    left = session.stopped("owner", "first try")
    session.prompt(left + session.note("owner", "second try"))
    assert session.call() is None


def test_two_waiting_messages_are_both_matched(session):
    one, two = session.note("owner", "one"), session.note("owner", "two")
    session.prompt(one + "\n" + two)
    assert session.call() is None


@pytest.mark.usefixtures("owner_alone")
def test_an_install_the_owner_alone_uses_goes_on_as_before(session):
    left = session.stopped("owner", "first try")
    ps.snapshot_path(R).unlink()
    session.prompt("/x " + left + session.note("owner", "second try"))
    assert ps.read_snapshot(R)["bypass_safety"] is True


def test_own_rights_after_old_text_joined_a_running_turn(session):
    """A turn the session wakes itself for later (a /goal, a report): held to
    the member whose old text joined the owner's turn."""
    session.prompt(session.note("owner", "start"))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is True
    session.prompt(body("user", "delete it") + session.note("owner", "and this"))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is False


@pytest.mark.parametrize("ending", ["", " ", "\n", " \n\n"])
def test_a_command_claude_code_trimmed_leaves_nothing_beside(session, ending):
    session.note("owner", "/deliver all of it" + ending, raw=True)
    session.prompt("/deliver all of it")
    assert ps.read_snapshot(R)["bypass_safety"] is True


# ---- a Telegram message typed onto a draft, its note gone ------------------------------

MARKED = "[via Telegram · @bob · role:user]\ntouch x"


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """What the daemon noted of its typing: ``gate(age)`` seconds ago."""
    from aipager.dtach import typing_gate
    base = str(tmp_path)

    def note(age):
        typing_gate.begin(base, R)
        typing_gate.end(base, R)
        (typing_gate.gate_dir(base, R) / "typed").write_text(
            json.dumps({"at": time.monotonic() - age}))
    return note


@pytest.mark.parametrize("marker", ["[via Telegram]\n", "[via Telegram · @bob]\n",
                                    "[via Telegram · @bob · role:user]\n",
                                    "[via Telegram · @Мария · role:user] \n"])
def test_a_message_nobody_can_be_named_for_is_never_read_as_typed(session, gate, marker):
    gate(1)
    session.prompt("a draft " + marker + "touch x")
    block = session.call()
    assert block is not None and "deny_tools" in block["reason"]


#: Names a scope file may hold for a member, and a role's.
ODD = ["Bob [QA]", "@bo]b", "]", "x" * 400, "a · role:owner", "Мария Ивановна", "明日香 🦊",
       "[via Telegram", "tab\tbell\x07", "two\nlines", "sep\u2028par\u2029nel\x85", "back\\slash", " "]


@pytest.mark.parametrize("group", [True, False], ids=["group", "dm"])
@pytest.mark.parametrize("label", ODD, ids=range(len(ODD)))
def test_the_marker_aipager_writes_is_the_marker_it_finds(session, gate, mk_bot, monkeypatch,
                                                              label, group):
    """Whatever a member is called: the line the daemon really writes, typed
    onto a draft, is found and put on a line of its own, whole."""
    from types import SimpleNamespace
    marker = mk_bot(scopes=[])._prompt_marker(
        SimpleNamespace(scope_kind="group" if group else "dm"),
        SimpleNamespace(label=label, role="user"))
    assert "\n" not in marker and len(marker) >= len(label)
    assert ps.marker_on_its_own_line(f"a draft {marker}\ntouch x") == f"a draft \n{marker}\ntouch x"
    monkeypatch.setattr(ps, "install_has_members", lambda: True)   # the bot set its own answer
    gate(1)
    session.prompt(f"a draft {marker}\ntouch x")
    assert session.call() is not None


def test_a_name_without_line_breaks_is_written_as_it_is():
    assert ps.telegram_marker("Bob [QA]", "user") == "[via Telegram · @Bob [QA] · role:user]"
    assert ps.telegram_marker() == "[via Telegram]"


@pytest.mark.parametrize("text,want", [
    ("a draft [via Telegram]", "a draft [via Telegram]"),            # no message after it
    ("see [via Telegram \u00b7 @bob] here\ngo", "see [via Telegram \u00b7 @bob] here\ngo"),   # quoted in a line
    ("a [via Telegram x [via Telegram \u00b7 @bob]\ngo", "a [via Telegram x \n[via Telegram \u00b7 @bob]\ngo"),
    ("[via Telegram \u00b7 @bob]\ngo", "[via Telegram \u00b7 @bob]\ngo")])
def test_only_a_whole_marker_line_is_moved(text, want):
    assert ps.marker_on_its_own_line(text) == want


def test_a_long_line_full_of_marker_starts_is_read_at_once():
    text = "x" + "[via Telegram " * 20_000 + "]\nx"
    at = time.monotonic()
    assert ps.marker_on_its_own_line(text) == text
    assert time.monotonic() - at < 5


# ---- what a turn the session wakes itself for gets later ------------------------------

def _owners_turn(session):
    session.prompt(session.note("owner", "go"))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is True


@pytest.mark.parametrize("text", ["a draft " + MARKED, MARKED], ids=["on-a-draft", "alone"])
@pytest.mark.parametrize("running", [False, True], ids=["fresh", "joins"])
def test_a_marked_prompt_without_a_note_narrows_the_later_wake_ups(session, gate, text, running):
    _owners_turn(session)
    if not running:
        ps.clear_turn_open(R)
    gate(1)
    session.prompt(text)
    own = ps.read_own_rights(R)
    assert own["rules"]["bypass_safety"] is False and "Bash" in own["rules"]["deny_tools"]
    # The owner's next message alone: the owner's rights again.
    ps.clear_turn_open(R)
    session.prompt(session.note("owner", "go on"))
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is True
    assert session.call() is None


def test_what_the_terminal_and_other_sessions_send_leaves_them_alone(session, gate):
    _owners_turn(session)
    before = ps.read_own_rights(R)
    for text in ("fix the tests", kit.envelope_text(),
                 "Another Claude session sent a message:\n<cross-session-message odd\n[via Telegram]\nx"):
        ps.clear_turn_open(R)
        session.prompt(text)
        assert ps.read_own_rights(R) == before


def test_in_an_install_the_owner_alone_uses_they_stay(session, gate, monkeypatch):
    _owners_turn(session)
    ps.clear_turn_open(R)
    monkeypatch.setattr(ps, "install_has_members", lambda: False)
    session.prompt(MARKED)
    assert ps.read_own_rights(R)["rules"]["bypass_safety"] is True


@pytest.mark.parametrize("noted", [True, False])
def test_when_the_rules_lock_is_not_had_they_are_taken_away(session, monkeypatch, noted):
    """No writing without the lock: a later wake-up then gets the floor."""
    import contextlib
    _owners_turn(session)
    ps.clear_turn_open(R)
    text = session.note("user", "hi") if noted else MARKED

    @contextlib.contextmanager
    def busy(*a, **k):
        yield False
    monkeypatch.setattr(ps, "snapshot_lock", busy)
    session.prompt(text)
    assert ps.read_own_rights(R) is None


@pytest.mark.parametrize("text,kept", [(MARKED, False), ("a draft " + MARKED, False),
                                       ("fix the tests", True)])
def test_a_pick_up_that_fails_takes_them_away_too(session, run_hook, monkeypatch, text, kept):
    _owners_turn(session)
    ps.clear_turn_open(R)

    def boom(*a, **k):
        raise RuntimeError("matcher bug")
    monkeypatch.setattr(ps, "match_notes_for_prompt", boom)
    run_hook({"hook_event_name": "UserPromptSubmit", "prompt": text, "session_id": "s1"})
    assert (ps.read_own_rights(R) is not None) is kept


def test_a_draft_turn_waits_for_its_own_row(session, gate):
    """The transcript's row holds the draft and the marker on one line."""
    gate(1)
    session.prompt("a draft " + MARKED)
    assert ps.read_snapshot(R)["prompt_sha"] == ps.prompt_sha("a draft " + MARKED)


def test_when_it_cannot_be_told_whether_aipager_typed_it_is_telegrams(session):
    """No folder of the typing gate at all: the closed side."""
    session.prompt("a draft " + MARKED)
    assert session.call() is not None


def test_a_log_pasted_long_after_aipager_typed_there_stays_a_typed_prompt(session, gate):
    gate(3600)
    session.prompt("what went wrong here? > " + MARKED)
    assert session.call() is None


@pytest.mark.parametrize("text", [
    "INFO Sent text '[via Telegram · @bob]\\nhello' + Enter", "why is [via Telegram] shown?",
    "x [via Telegram · @bob] and more", "x [via Telegrams]\n"])
def test_a_line_that_only_mentions_the_marker_is_typed_text(session, gate, text):
    gate(1)
    session.prompt(text)
    assert session.call() is None


def test_it_narrows_a_running_owners_turn_too(session, gate):
    gate(1)
    session.prompt(session.note("owner", "start"))
    session.prompt("a draft " + MARKED)
    assert ps.read_snapshot(R)["bypass_safety"] is False


@pytest.mark.usefixtures("owner_alone")
def test_an_install_the_owner_alone_uses_reads_it_as_typed(session, gate):
    gate(1)
    session.prompt("a draft " + MARKED)
    assert session.call() is None


def test_the_daemon_is_told_that_old_text_narrowed_the_turn(session, gate):
    def report(text):
        got: dict = {}
        notify_hook._match_and_promote(R, text, report=got, transcript_path=None)
        ps.clear_turn_open(R)
        return got.get("beside")
    left = session.stopped("user", "delete it")
    assert report(left + session.note("owner", "thanks")) is True
    assert report(session.note("owner", "thanks again")) is None
    gate(1)
    assert report("a draft " + MARKED) is True
