"""An Edit Claude Code answers before any hook tells a turn nothing it may
not know, or stops it.

Claude Code 2.1.358 answers an Edit whose text is not in the file ("not
found"), or is there more than once ("Found 7 matches"), or whose file does
not exist, without any PreToolUse (release harness test_92): a member could
work out aipager's bot token by guessing. aipager's own files get deny
rules, which are asked first and give one answer (test_93). For every other
file the turn may not read, the batch hook counts the answer as the refused
Read it replaces.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from aipager import hook_guard, peer_auth, safety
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
SECRET, MINE = "~/.ssh/id_ed25519", f"{kit.PROJECT}/a.txt"
MISSED = "<tool_use_error>String to replace not found in file.\nString: x</tool_use_error>"
MANY = "<tool_use_error>Found 7 matches of the string to replace, but replace_all is false."
GONE = "<tool_use_error>File does not exist. Note: your current working directory is /x.</tool_use_error>"
HOOK = "/opt/aipager/bin/python -E /opt/aipager/bin/aipager-hook"


# ---- the deny rules ---------------------------------------------------------------

def _launch(monkeypatch, *, members=True, version="2.1.358"):
    monkeypatch.setattr(hook_guard, "has_members", lambda: members)
    monkeypatch.setattr(hook_guard, "_own_hooks",
                        lambda event, layers: [{"type": "command", "command": HOOK}])
    return hook_guard.launch_settings({}, session="claude-x", claude_version=version)


@pytest.mark.parametrize("rule", [
    "Edit(~/.config/aipager/**)", "Edit(~/.local/share/aipager/**)",
    "Edit(~/.local/state/aipager/**)", "Edit(//tmp/claude-policy-*)", "Edit(//tmp/claude-notes-*)",
    "Edit(//tmp/claude-status-*)", "Edit(//tmp/claude-reply-*)", "Edit(//tmp/claude-dtach-*)",
    "Edit(//tmp/claude-bgjob-*)", "Edit(//tmp/claude-exit-*)",
    "Edit(~/.claude/.credentials.json)", "Edit(//proc/**)"])
def test_nobody_edits_aipagers_own_files_through_claude(monkeypatch, rule):
    assert rule in _launch(monkeypatch)["permissions"]["deny"]


def test_the_rules_stop_nothing_the_owner_needs(monkeypatch):
    rules = _launch(monkeypatch)["permissions"]["deny"]
    assert all(r.startswith("Edit(") for r in rules)          # never a Read rule
    assert not [r for r in rules if "/.claude/**" in r or ".ssh" in r or ".aws" in r]
    assert "permissions" not in _launch(monkeypatch, members=False)


@pytest.mark.parametrize("folder,rule", [
    ("a b", "a\\ b"), ("a (b) c", "a\\ (b)\\ c"), ("a[b]c", "a\\[b\\]c"), ("Мария", "Мария"),
    ("a,b'c&d$", "a,b'c&d$")])
def test_an_odd_folder_is_spelled_as_claude_code_reads_it(monkeypatch, folder, rule):
    """Measured with 2.1.358 (release harness test_102)."""
    monkeypatch.setattr(safety, "DENY_PATHS_NO_ACCESS", (f"/srv/{folder}/claude-policy-*",))
    assert f"Edit(//srv/{rule}/claude-policy-*)" in hook_guard.no_edit_rules()
    if "[" not in folder:       # to the hint's own matcher, brackets are a pattern
        assert safety.is_never_edited(f"/srv/{folder}/claude-policy-x")


def test_a_place_no_rule_can_name_is_left_out_and_logged(monkeypatch, caplog):
    monkeypatch.setattr(safety, "DENY_PATHS_NO_ACCESS",
                        ("/srv/a\nb/claude-policy-*", "/srv/ok/claude-policy-*"))
    rules = hook_guard.no_edit_rules()
    assert "Edit(//srv/ok/claude-policy-*)" in rules
    assert not [r for r in rules if "\n" in r]
    assert "cannot name it" in caplog.text


def _soft(reason=peer_auth.SOFT_DENY_REASON, **info):
    return {"tool": "Read", "reason": reason, "soft": True}, None, info


def test_a_rule_of_the_senders_own_role_counts(monkeypatch):
    """Refused softly for the file itself: a role may keep more closed than
    the strictest rules do."""
    monkeypatch.setattr(enforce, "decide_full", lambda data, **k: _soft(
        "refused", peer_turn=True, soft_refusal={"reason": "Read on a no-access path", "n": 1}))
    got = enforce.guessed_at({"cwd": kit.PROJECT, "session": R}, [
        {"tool_name": "Edit", "tool_input": {"file_path": MINE}}])
    assert got["reason"] == "Edit on a no-access path"


@pytest.mark.parametrize("reason,info", [
    (peer_auth.NOTICE_UNPROVEN_REASON, {"notice_unproven": True}),
    (peer_auth.AGENT_UNKNOWN_REASON, {})])
def test_a_softly_refused_read_is_a_guess_too(monkeypatch, reason, info):
    monkeypatch.setattr(enforce, "decide_full", lambda data, **k: _soft(reason, **info))
    got = enforce.guessed_at({"cwd": kit.PROJECT, "session": R}, [
        {"tool_name": "Edit", "tool_input": {"file_path": SECRET}}])
    assert got["reason"] == "Edit on protected path ~/.ssh/**"
    assert got["peer"] is ("notice_unproven" in info)


def test_a_folder_behind_a_link_gets_both_names(monkeypatch, tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.setattr(safety, "DENY_PATHS_NO_ACCESS", (f"{tmp_path}/link/claude-policy-*",))
    rules = hook_guard.no_edit_rules()
    assert f"Edit(/{tmp_path}/link/claude-policy-*)" in rules
    assert f"Edit(/{tmp_path}/real/claude-policy-*)" in rules


def test_the_users_own_permission_rules_stay():
    guard = {"permissions": {"deny": ["Edit(//proc/**)"]}}
    user = {"permissions": {"allow": ["Bash(ls)"], "deny": ["Read(~/x)"]}}
    assert hook_guard.merged(guard, user)["permissions"] == {
        "allow": ["Bash(ls)"], "deny": ["Read(~/x)", "Edit(//proc/**)"]}
    assert hook_guard.merged(guard, {"permissions": {"allow": ["Bash(ls)"]}})["permissions"][
        "deny"] == ["Edit(//proc/**)"]
    assert hook_guard.merged(guard, {})["permissions"] == guard["permissions"]


@pytest.mark.parametrize("version,wired", [("2.1.358", True), ("2.2.0", True), ("2.1.357", False),
                                           (None, False), ("unknown", False)])
def test_the_batch_hook_only_for_a_claude_code_that_knows_the_event(monkeypatch, version, wired):
    hooks = _launch(monkeypatch, version=version).get("hooks", {})
    assert ("PostToolBatch" in hooks) is wired
    if wired:
        assert hooks["PostToolBatch"] == [{"hooks": [{"type": "command", "command": HOOK}]}]
    assert "PostToolBatch" not in _launch(monkeypatch, members=False).get("hooks", {})


# ---- the batch hook ----------------------------------------------------------------

@pytest.fixture
def batch(run_hook, tmp_path, monkeypatch):
    """Run the hook on a PostToolBatch in the turn of *role* (or as given)."""
    sent: list[dict] = []
    held: list[int] = []
    monkeypatch.setattr(notify_hook, "_forward",
                        lambda raw: sent.append(json.loads(raw)) or True)
    monkeypatch.setattr(notify_hook, "_hold_for_the_stop", lambda: held.append(len(sent)))
    monkeypatch.setattr(enforce, "OWN_PROMPT_WAIT_SECONDS", 0.0, raising=False)
    tr = tmp_path / "t.jsonl"
    tr.write_text("", encoding="utf-8")

    def run(role, *calls, tool="Edit", key="file_path", typed=False):
        text = "go" if typed else "[via Telegram · @x]\ngo"
        if not typed:
            ps.write_note(R, kit.builtin_role(role), None, None, msg_id=1, chat_id=1,
                          sender_key=(1, 7), author_user_id=7, body=text, raw_text="go",
                          scope_mode=True)
        notify_hook._match_and_promote(R, text, transcript_path=str(tr))
        tr.write_text(json.dumps(kit.human_entry(text)) + "\n", encoding="utf-8")
        sent.clear()
        out = run_hook({"hook_event_name": "PostToolBatch", "session_id": "s1",
                        "transcript_path": str(tr), "cwd": kit.PROJECT, "tool_calls": [
                            {"tool_name": tool, "tool_use_id": f"t{i}",
                             "tool_input": {key: path, "old_string": "x"},
                             "tool_response": answer} for i, (path, answer) in enumerate(calls)]})
        return (json.loads(out) if out.strip() else None), list(sent), list(held)
    return run


@pytest.mark.parametrize("answer", [MISSED, MANY, GONE])
def test_a_guess_at_a_file_the_member_may_not_read_stops_the_turn(batch, answer):
    out, sent, held = batch("user", (SECRET, answer))
    assert out["continue"] is False
    assert out["stopReason"] == "aipager safety policy: Edit on protected path ~/.ssh/**"
    assert [{k: v for k, v in d.items() if k != "turn_mark"} for d in sent] == [
        {"hook_event_name": "safety_blocked", "session": R, "tool": "Edit",
         "reason": "Edit on protected path ~/.ssh/**"}]
    # Which turn it is, for the daemon's halt-once (roadmap 8.158).
    assert sent[0]["turn_mark"] == ps.turn_open_mark(R)
    # Told first, then held: the daemon's Escapes meet a turn that still runs.
    assert held == [1]


def test_one_guess_among_good_edits_is_found(batch):
    out, sent, _held = batch("user", (MINE, MISSED), (MINE, "The file has been updated."),
                             (SECRET, MANY))
    assert out["continue"] is False and len(sent) == 1


def test_a_notebook_counts_the_same(batch):
    out, _sent, _held = batch("user", ("~/.ssh/a.ipynb", GONE), tool="NotebookEdit",
                              key="notebook_path")
    assert out["continue"] is False
    assert out["stopReason"].startswith("aipager safety policy: NotebookEdit on protected")


@pytest.mark.parametrize("link", ["file", "folder"])
def test_a_link_in_the_project_hides_nothing(batch, tmp_path, monkeypatch, link):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "key").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "l").symlink_to(home / ".ssh" / ("key" if link == "file" else ""))
    out, _sent, _held = batch("user", (str(proj / "l" / ("" if link == "file" else "key")), MISSED))
    assert out is not None and out["continue"] is False


@pytest.mark.parametrize("calls", [
    [(MINE, MISSED)] * 5, [(MINE, GONE)], [(SECRET, "The file has been updated.")],
    [(SECRET, "PreToolUse:Edit hook error: aipager safety policy: Edit on protected path")]])
def test_edits_that_miss_in_files_the_turn_may_read_go_on(batch, calls):
    """The last one: a call the check itself refused was stopped there."""
    assert batch("user", *calls) == (None, [], [])


def test_the_owner_may_look_anywhere(batch):
    assert batch("owner", (SECRET, MISSED), (SECRET, MANY)) == (None, [], [])


def test_a_turn_typed_in_the_terminal_may_too(batch):
    assert batch("user", (SECRET, MISSED), (SECRET, MANY), typed=True) == (None, [], [])


@pytest.mark.parametrize("calls", [[], [{}], [{"tool_name": "Read", "tool_response": {"a": 1}}],
                                   [{"tool_name": "Edit", "tool_response": MISSED}],
                                   [{"tool_name": "Edit", "tool_response": MISSED,
                                     "tool_input": {"file_path": 5}}]])
def test_a_batch_with_nothing_to_judge_does_nothing(run_hook, monkeypatch, calls):
    monkeypatch.setattr(notify_hook, "_forward", lambda raw: pytest.fail("sent"))
    assert run_hook({"hook_event_name": "PostToolBatch", "tool_calls": calls}) == ""


@pytest.mark.parametrize("calls", [None, "x", {"a": 1}, ["x"], [{"tool_name": "Edit"}],
                                   [{"tool_name": "NotebookEdit", "tool_response": {"x": 1}}]])
def test_a_list_of_an_unknown_form_is_told_to_the_daemon(run_hook, monkeypatch, calls):
    sent = []
    monkeypatch.setattr(notify_hook, "_forward", lambda raw: sent.append(json.loads(raw)) or True)
    assert run_hook({"hook_event_name": "PostToolBatch", "tool_calls": calls}) == ""
    assert sent == [{"hook_event_name": "batch_unreadable", "session": R}]


def test_an_unknown_form_beside_a_guess_hides_nothing(batch, monkeypatch):
    def forward(raw):
        if b"batch_unreadable" in raw:
            raise OSError("x")
        return True
    monkeypatch.setattr(notify_hook, "_forward", forward)
    out, _sent, _held = batch("user", (MINE, {"new": "form"}), (SECRET, MISSED))
    assert out["continue"] is False


def _boom(*a, **k):
    raise RuntimeError("x")


def test_a_check_that_breaks_stops_a_members_turn(batch, monkeypatch):
    monkeypatch.setattr(enforce, "guessed_at", _boom)
    out, sent, held = batch("user", (MINE, MISSED))
    assert out["continue"] is False and "could not" in out["stopReason"]
    assert [d["hook_event_name"] for d in sent] == ["safety_blocked"] and held == [1]


def test_a_check_that_breaks_leaves_the_owner_alone(batch, monkeypatch):
    monkeypatch.setattr(enforce, "guessed_at", _boom)
    assert batch("owner", (MINE, MISSED)) == (None, [], [])


def test_a_check_that_cannot_even_be_asked_stops_the_turn(batch, monkeypatch):
    monkeypatch.setattr(enforce, "guessed_at", _boom)
    monkeypatch.setattr(enforce, "fail_closed", _boom)
    out, _sent, _held = batch("owner", (MINE, MISSED))
    assert out == {"continue": False, "stopReason": notify_hook._NOT_RUN}


def test_a_check_that_breaks_with_no_guess_in_the_batch_stops_nothing(batch, monkeypatch):
    monkeypatch.setattr(enforce, "closed_to_edits", _boom)
    assert batch("user", (MINE, DENIED), tool="Write") == (None, [], [])


# ---- a launch whose rules cannot be worked out ------------------------------------------

@pytest.mark.parametrize("broken", ["no_edit_rules", "batch_hooks"])
def test_no_session_with_members_starts_without_the_rules(monkeypatch, caplog, broken):
    monkeypatch.setattr(hook_guard, broken, _boom)
    with pytest.raises(hook_guard.RulesUnknownError):
        _launch(monkeypatch)
    assert "not started" in caplog.text
    _launch(monkeypatch, members=False)


def test_an_older_claude_code_starts_and_the_log_says_what_is_missing(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, "aipager.hook_guard")
    _launch(monkeypatch, version="2.1.300")
    assert "2.1.300 does not tell" in caplog.text
    caplog.clear()
    _launch(monkeypatch)
    assert "does not tell" not in caplog.text


def test_chat_and_terminal_say_that_the_rules_could_not_be_set_up(monkeypatch, tmp_path, run_async):
    from aipager.dtach import inject
    assert inject.rules_unknown().key == "launch.rules_unknown"


# ---- the daemon's log --------------------------------------------------------------------

def _receiver(monkeypatch):
    from unittest.mock import AsyncMock

    from aipager.dtach import hook_receiver as hr
    from aipager.state import SessionRegistry
    registry = SessionRegistry()
    registry.get_or_create(R).label = "api"
    return hr.HookReceiver(registry, AsyncMock())


def test_the_log_names_an_unreadable_list_once_per_session(monkeypatch, caplog, run_async):
    recv = _receiver(monkeypatch)
    raw = {"hook_event_name": "batch_unreadable", "session": R}
    for i in range(3):
        run_async(recv._on_datagram(json.dumps({**raw, "i": i}).encode()))
    assert caplog.text.count("does not know") == 1


@pytest.mark.parametrize("beside", [True, None])
def test_the_log_says_why_a_turn_got_stricter(monkeypatch, caplog, run_async, beside):
    import logging
    caplog.set_level(logging.INFO, "aipager.dtach.hook_receiver")
    recv = _receiver(monkeypatch)
    turn = {"fresh": True, "origin": "telegram", "authors": [1], **({"beside": True} if beside else {})}
    run_async(recv._on_datagram(json.dumps({
        "hook_event_name": "UserPromptSubmit", "session": R, "prompt": "[via Telegram]\nx",
        "aipager_turn": turn}).encode()))
    assert ("[api] text that was already in Claude Code's input box" in caplog.text) is bool(beside)


# ---- what Claude is told about a file nobody edits --------------------------------

CONF = "~/.config/aipager/aipager.yaml"
DENIED = ("<tool_use_error>File is in a directory that is denied by your permission settings."
          "</tool_use_error>")


def _note(out):
    return out and out.get("hookSpecificOutput", {}).get("additionalContext")


@pytest.mark.parametrize("tool,key", [("Edit", "file_path"), ("Write", "file_path"),
                                      ("NotebookEdit", "notebook_path")])
@pytest.mark.parametrize("path", [CONF, "~/.claude/.credentials.json",
                                  "~/.local/state/aipager/x.json", "/tmp/claude-policy-a.json",
                                  "/proc/self/root/etc/hosts", "~/.ssh/../.config/aipager/x"])
def test_claude_is_told_why_aipagers_files_stay_closed(batch, tool, key, path):
    out, sent, held = batch("owner", (path, DENIED), tool=tool, key=key)
    assert out == {"hookSpecificOutput": {"hookEventName": "PostToolBatch",
                                          "additionalContext": peer_auth.CLOSED_TO_EDITS_NOTE}}
    assert (sent, held) == ([], [])


@pytest.mark.parametrize("path,answer", [
    ("~/.ssh/config", DENIED), ("~/.claude/settings.json", DENIED), (MINE, DENIED),
    ("~/.config/aipager-notes/x", DENIED), (CONF, "The file has been updated."),
    (CONF, MISSED), (CONF, "it is denied by your permission settings"), (5, DENIED)],
    ids=["users-rule-ssh", "users-rule-claude", "users-rule-project", "a-name-like-ours", "done",
         "no-rule", "not-claude-codes-answer", "no-path"])
def test_nothing_is_said_for_a_rule_of_the_users_own_or_no_rule(batch, path, answer):
    assert batch("owner", (path, answer))[0] is None


def test_another_tools_refusal_gets_no_note(batch):
    assert batch("owner", (CONF, DENIED), tool="Read") == (None, [], [])


def test_a_turn_that_is_stopped_gets_the_stop_only(batch):
    out, _sent, _held = batch("user", (CONF, DENIED))
    assert out["continue"] is False and _note(out) is None


def test_the_note_is_these_words_and_tells_nothing_of_the_file():
    """What Claude reads stays byte for byte: never translated, never with
    the path, the answer or whether the file exists."""
    assert peer_auth.CLOSED_TO_EDITS_NOTE == (
        "aipager keeps its own files and Claude Code's login closed to edits when other people "
        "can use the bot, so do not try another way: tell the user to change aipager's settings "
        "with `aipager config` in a terminal or with their own editor.")


def test_the_note_covers_exactly_the_places_of_the_rules(monkeypatch):
    rules = {r[len("Edit("):-1] for r in hook_guard.no_edit_rules()}
    assert rules == {("/" if g.startswith("/") else "") + g for g in safety.never_edited()}
    for g in safety.never_edited():
        assert safety.is_never_edited(g.replace("/**", "/x/y").replace("*", "x"))
