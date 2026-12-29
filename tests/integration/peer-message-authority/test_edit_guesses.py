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

from aipager import hook_guard, safety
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


def test_a_place_that_could_break_the_settings_is_left_out(monkeypatch):
    monkeypatch.setattr(safety, "DENY_PATHS_NO_ACCESS",
                        ("/srv/a (b)/claude-policy-*", "/srv/ok/claude-policy-*"))
    rules = hook_guard.no_edit_rules()
    assert "Edit(//srv/ok/claude-policy-*)" in rules
    assert not [r for r in rules if "a (b)" in r]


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
    assert sent == [{"hook_event_name": "safety_blocked", "session": R, "tool": "Edit",
                     "reason": "Edit on protected path ~/.ssh/**"}]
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


@pytest.mark.parametrize("calls", [None, "x", [], ["x"], [{}], [{"tool_name": "Edit"}],
                                   [{"tool_name": "Edit", "tool_response": MISSED}],
                                   [{"tool_name": "Edit", "tool_response": MISSED,
                                     "tool_input": {"file_path": 5}}]])
def test_a_batch_that_cannot_be_read_does_nothing(run_hook, monkeypatch, calls):
    monkeypatch.setattr(notify_hook, "_forward", lambda raw: pytest.fail("sent"))
    assert run_hook({"hook_event_name": "PostToolBatch", "tool_calls": calls}) == ""


def test_a_check_that_fails_prints_nothing(batch, monkeypatch):
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(enforce, "guessed_at", boom)
    assert batch("user", (SECRET, MISSED)) == (None, [], [])
