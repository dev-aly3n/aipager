"""A Claude Code started inside an aipager session is not that session.

``aipager doctor`` run from a session's Bash checks the sign-in with
``claude -p "say ok"``. That Claude inherited the session's tag, so its
hooks reported as the session: its prompt put the strictest rules in the
place of the running turn's, which refused the session's own agents and
pressed Escape in it, and its end showed "Session exited" (seen live on
2026-12-26, 03:26 and 21:37 UTC).

The process facts are Claude Code 2.1.358's, measured in a sandbox: what a
Claude starts gets ``CLAUDE_PID`` (its own pid), ``CLAUDE_CODE_SESSION_ID``
and ``CLAUDE_CODE_ENTRYPOINT=cli``; a nested ``claude -p`` gives its hooks
``sdk-cli``; the session's own Claude starts with none of them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from aipager import daemon_secrets, policy, safety
from aipager import policy_snapshot as ps
from aipager.dtach import enforce, nested
from tests.test_hook_bg_worker import (  # noqa: F401 - fixtures
    _OWNER_SNAPSHOT, JOB, _hook, _note, _owner_snapshot, _prompt, _py, _tree, daemon, root,
)
from tests.test_hook_startup import EVENTS, SESSION, _clean, _payload, _received

#: Refused by an admin's command rules, free for the owner.
TOKEN = "cat ~/.config/aipager/aipager.yaml"

# ---- nested.find on a process table of our own --------------------------------


class Table:
    """A fake ``/proc``: start environments and start times."""

    def __init__(self, tmp_path, monkeypatch):
        self.proc = tmp_path / "proc"
        self.home = tmp_path / "home"
        monkeypatch.setattr(nested, "PROC", str(self.proc))

    def claude(self, pid, start, tag=SESSION, starter=None, argv=("claude",), talks=True, **env):
        env = {"HOME": str(self.home), **env}
        if tag:
            env["CLAUDE_DTACH_SESSION"] = tag
        if starter:
            env.update(CLAUDE_PID=str(starter), CLAUDE_CODE_SESSION_ID=f"conv-{starter}")
        d = self.proc / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "environ").write_bytes(b"".join(f"{k}={v}\0".encode() for k, v in env.items()))
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        # The name may hold spaces and brackets, as Linux allows.
        (d / "stat").write_text(f"{pid} (cla) ude) S 1 " + "0 " * 17 + f"{start} 0 0\n")
        if talks:
            self.registry(pid, start, f"conv-{pid}")

    def talk(self, conversation, folder="-home-alice-api"):
        path = self.home / ".claude" / "projects" / folder / f"{conversation}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        return str(path)

    def registry(self, pid, start, conversation):
        path = self.home / ".claude" / "sessions" / f"{pid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": pid, "procStart": str(start),
                                    "sessionId": conversation}))


@pytest.fixture
def table(tmp_path, monkeypatch):
    return Table(tmp_path, monkeypatch)


def _find(pid, session=SESSION, **env):
    return nested.find(session, {"CLAUDE_PID": str(pid), "CLAUDE_CODE_ENTRYPOINT": "cli", **env})


def test_the_sessions_own_claude_is_not_nested(table):
    table.claude(100, 500)
    assert _find(100) is None


def test_a_claude_started_by_the_sessions_claude_is_nested(table):
    table.claude(100, 500)
    table.claude(200, 900, starter=100)
    path = table.talk("conv-100")
    assert _find(200) == {"role": "nested", "job": "", "session": SESSION, "transcript": path}


def test_the_conversation_is_the_one_the_session_is_in_now(table):
    """After /clear the session's Claude is in another conversation than
    when it started the nested one."""
    table.claude(100, 500)
    table.claude(200, 900, starter=100)
    table.talk("conv-100")
    now = table.talk("conv-now", folder="-home-alice-web")
    table.registry(100, 500, "conv-now")
    assert _find(200)["transcript"] == now


def test_the_conversation_it_was_started_from_is_the_second_choice(table):
    """The one the session is in now has no file yet (just cleared)."""
    table.claude(100, 500)
    table.claude(200, 900, starter=100)
    path = table.talk("conv-100")
    table.registry(100, 500, "conv-new")
    assert _find(200)["transcript"] == path


@pytest.mark.parametrize("name", ["../secret", "/etc/x", "a/b", "", 7, None])
def test_an_odd_conversation_name_never_leaves_the_projects_folder(table, name):
    table.claude(100, 500)
    table.claude(200, 900, starter=100)
    table.registry(100, 500, name)
    table.talk("conv-100")
    for path in ("projects/secret.jsonl", "projects/f/a/b.jsonl", "projects/f/.jsonl"):
        p = table.home / ".claude" / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    assert _find(200)["transcript"].endswith("/conv-100.jsonl")


def test_a_relative_config_folder_is_not_followed(table, tmp_path, monkeypatch):
    table.claude(100, 500, CLAUDE_CONFIG_DIR="cfg")
    table.claude(200, 900, starter=100)
    (table.home / ".claude").rename(tmp_path / "cfg")
    monkeypatch.chdir(tmp_path)
    assert _find(200) is None


@pytest.mark.parametrize("entry_start", [None, 499], ids=["no-entry", "an-older-process"])
def test_a_helper_process_of_claude_code_is_no_starter(table, entry_start):
    """Its background service and terminal hosts carry the session's tag, but
    are in no conversation."""
    table.claude(100, 500, talks=False)
    if entry_start:
        table.registry(100, entry_start, "conv-100")
    table.claude(200, 900, starter=100)
    assert _find(200) is None


def test_a_claude_in_a_claude_in_the_session_leads_to_the_session(table):
    table.claude(100, 500)
    table.claude(200, 900, starter=100)
    table.claude(300, 950, starter=200)
    table.talk("conv-200")
    own = table.talk("conv-100")
    assert _find(300)["transcript"] == own


def test_an_unknown_conversation_gives_no_transcript(table):
    table.claude(100, 500)
    table.claude(200, 900, starter=100)
    assert _find(200)["transcript"] == ""


@pytest.mark.parametrize("starter", [
    {"tag": "claude-other"},                                  # another session's Claude
    {"tag": ""},                                              # a plain Claude
    {"start": 901},                                           # a reused pid: younger
], ids=["other-session", "no-tag", "younger"])
def test_without_the_proof_it_counts_as_before(table, starter):
    table.claude(100, **{"start": 500, **starter})
    table.claude(200, 900, starter=100)
    assert _find(200) is None


def test_a_starter_that_is_gone_proves_nothing(table):
    """The daemon itself may have been started inside a session once: the
    Claude it launches then carries the pid of one long gone."""
    table.claude(200, 900, starter=100)
    assert _find(200) is None


def test_a_claude_that_began_under_another_tag_is_not_nested(table):
    """``aipager session`` typed inside a session starts a session of its own."""
    table.claude(100, 500)
    table.claude(200, 900, starter=100, tag="claude-new")
    assert _find(200) is None


def test_its_own_pid_proves_nothing(table):
    table.claude(200, 900, starter=200)
    assert _find(200) is None


def test_a_background_worker_is_not_nested_in_the_session_it_left(table):
    """Claude Code's background service may have been started by the
    session's Claude; its worker is judged by its job."""
    table.claude(100, 500)
    table.claude(200, 900, starter=100, CLAUDE_JOB_DIR="/c/jobs/ab12cd34")
    assert _find(200, CLAUDE_JOB_DIR="/c/jobs/ab12cd34") is None


@pytest.mark.parametrize("starter", [100, 150, 160])
def test_a_spare_worker_that_learns_its_job_later_is_not_nested(table, starter):
    """A worker taken from Claude Code's spares carries its job only in its
    hooks, not in its start environment (2.1.311 and 2.1.358)."""
    job = {"CLAUDE_JOB_DIR": "/c/jobs/ab12cd34"}
    table.claude(100, 500)                                    # the session's Claude
    table.claude(150, 600, argv=("claude", "daemon", "run"))
    table.claude(160, 700, argv=("claude", "bg-pty-host"))
    table.claude(200, 900, starter=starter, argv=("claude", "bg-spare"))
    assert _find(200, **job) is None


def test_a_workers_own_terminal_host_is_no_starter(table):
    job = {"CLAUDE_JOB_DIR": "/c/jobs/ab12cd34"}
    table.claude(100, 500, talks=False, argv=("claude", "bg-pty-host"), **job)
    table.claude(200, 900, starter=100, **job)
    assert _find(200, **job) is None


def test_a_claude_started_inside_a_background_worker_is_nested(table):
    table.claude(100, 500, CLAUDE_JOB_DIR="/c/jobs/ab12cd34")
    table.claude(200, 900, starter=100, CLAUDE_JOB_DIR="/c/jobs/ab12cd34")
    assert _find(200, CLAUDE_JOB_DIR="/c/jobs/ab12cd34")["role"] == "nested"


PRINTING = ("claude", "-p", "say ok")
#: What aipager's own launch looks like (hook_guard's settings).
LAUNCHED = ("claude", "--settings", '{"env":{"CLAUDE_DTACH_SESSION":"%s"}}' % SESSION,
            "--append-system-prompt", "Use -p or --print sparingly.")


@pytest.mark.parametrize("entry, job, argv, is_nested", [
    ("sdk-cli", "", PRINTING, True),
    ("sdk-py", "", ("claude", "--output-format=stream-json"), True),
    ("cli", "", PRINTING, False),
    ("", "", PRINTING, False),
    ("sdk-cli", "/c/jobs/ab12cd34", PRINTING, False),
    ("sdk-cli", "", LAUNCHED, False),
    ("sdk-cli", "", (*LAUNCHED, "-p"), False),
    ("sdk-cli", "", ("claude", "do -p now"), False),
], ids=["print", "sdk", "interactive", "unknown", "worker", "aipagers-own", "own-with-p",
        "flag-in-text"])
def test_print_mode_is_never_the_session(table, entry, job, argv, is_nested):
    """The only proof off Linux. The process's own arguments must agree, so
    no variable alone can silence a session; a worker is judged by its job."""
    table.claude(200, 900, argv=argv)
    env = {"CLAUDE_CODE_ENTRYPOINT": entry, "CLAUDE_JOB_DIR": job, "CLAUDE_PID": "200"}
    assert (nested.find(SESSION, env) is not None) is is_nested


@pytest.mark.parametrize("line, is_nested", [
    ("claude -p say ok\n", True), ("claude --resume x\n", False), ("", False),
    (" ".join(LAUNCHED) + " -p\n", False),
])
def test_off_linux_ps_gives_the_arguments(monkeypatch, tmp_path, line, is_nested):
    monkeypatch.setattr(nested, "PROC", str(tmp_path / "none"))
    asked = []
    monkeypatch.setattr(nested, "_run", lambda argv, **kw: asked.append(argv) or
                        subprocess.CompletedProcess(argv, 0, stdout=line))
    assert (_find(200, CLAUDE_CODE_ENTRYPOINT="sdk-cli") is not None) is is_nested
    assert asked[0][-1] == "200"
    del asked[:]
    assert _find(200) is None and asked == []      # an interactive one costs no ps


def test_arguments_that_cannot_be_read_prove_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(nested, "PROC", str(tmp_path / "none"))

    def gone(argv, **kw):
        raise OSError("no ps")
    monkeypatch.setattr(nested, "_run", gone)
    assert _find(200, CLAUDE_CODE_ENTRYPOINT="sdk-cli") is None


def test_a_claude_without_a_session_is_left_as_it_is():
    assert nested.find("", {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}) is None


@pytest.mark.parametrize("pid", ["", "abc", "-1", "0", "1", "²"])
def test_an_odd_pid_never_raises(pid):
    assert _find(pid) is None


# ---- the real hook, print mode --------------------------------------------------

@pytest.fixture
def printing():
    """The environment of a hook whose Claude was started in print mode: a
    real process with such a command line stands for it."""
    proc = subprocess.Popen([sys.executable, "-c", "import sys; print('up', flush=True); "
                             "sys.stdin.read()", "-p"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline() == "up\n"
    yield {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "CLAUDE_PID": str(proc.pid)}
    proc.kill()
    proc.communicate()


@pytest.mark.parametrize("event", EVENTS)
def test_a_nested_claude_sends_and_writes_nothing(root, daemon, printing, event):  # noqa: F811
    _note(root)
    before = _tree(root)
    proc = _hook(root, _payload(event), "own", extra=printing)
    assert proc.returncode == 0 and _clean(proc.stderr), proc.stderr
    assert _received(daemon) == []
    assert _tree(root) == before
    assert (proc.stdout == "") is (event != "PreToolUse")


@pytest.mark.parametrize("inside", [True, False], ids=["nested", "own"])
def test_a_nested_prompt_leaves_the_turns_rights_and_notes(root, daemon, printing, inside):  # noqa: F811
    """The live case: the owner's running turn keeps its rights."""
    _note(root)
    snap = _owner_snapshot(root)
    before = snap.read_bytes()
    proc = _hook(root, _prompt(), "own", extra=printing if inside else {})
    assert proc.returncode == 0, proc.stderr
    notes = list((root / f"claude-notes-{SESSION}").glob("*.json"))
    if inside:
        assert snap.read_bytes() == before and notes
    else:       # the control: the session's own prompt does both
        assert snap.read_bytes() != before and not notes


@pytest.mark.parametrize("inside", [True, False], ids=["nested", "own"])
def test_a_nested_status_line_is_not_the_sessions(root, daemon, printing, inside):  # noqa: F811
    payload = {"model": {"display_name": "Haiku", "id": "h"}, "session_id": "s",
               "context_window": {"used_percentage": 3}, "cost": {"total_cost_usd": 0.1}}
    proc = _hook(root, payload, "own", module="statusline_notify",
                 extra=printing if inside else {})
    assert "Haiku" in proc.stdout
    assert bool(_received(daemon)) is not inside
    assert (root / f"claude-status-{SESSION}.json").exists() is not inside


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="Linux process facts")
def test_the_real_process_table_proves_an_interactive_one(root, daemon):  # noqa: F811
    """Two real processes stand for the session's Claude and one started by
    it (interactive, so only the start environment tells)."""
    base = {"PATH": os.environ["PATH"], "HOME": str(root / "home"),
            "CLAUDE_DTACH_SESSION": SESSION}
    cmd = [sys.executable, "-c", "import sys; print('up', flush=True); sys.stdin.read()"]
    kw = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "text": True}
    own = subprocess.Popen(cmd, env=base, **kw)
    inner = subprocess.Popen(cmd, env={**base, "CLAUDE_PID": str(own.pid)}, **kw)
    try:
        assert own.stdout.readline() == inner.stdout.readline() == "up\n"
        cli = {"CLAUDE_CODE_ENTRYPOINT": "cli"}
        entry = root / "home" / ".claude" / "sessions" / f"{own.pid}.json"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(json.dumps({"pid": own.pid, "procStart": str(nested._started(own.pid))}))
        _hook(root, _payload("SessionEnd"), "own", extra={**cli, "CLAUDE_PID": str(inner.pid)})
        assert _received(daemon) == []
        _hook(root, _payload("SessionEnd"), "own", extra={**cli, "CLAUDE_PID": str(own.pid)})
        assert [g["hook_event_name"] for g in _received(daemon)] == ["SessionEnd"]
    finally:
        for p in (inner, own):
            p.kill()
            p.communicate()


# ---- a nested Claude's tool calls follow the session's turn -----------------------

@pytest.fixture
def turn(tmp_path, monkeypatch):
    """``turn(role, prompt)``: the session's running turn, and a decision for
    a nested Claude whose own transcript is a plain typed prompt."""
    monkeypatch.setattr(ps, "snapshot_path", lambda n: tmp_path / f"{n}.policy.json")
    inner = tmp_path / "inner.jsonl"
    inner.write_text(json.dumps({"type": "user", "message": {"content": TOKEN}}) + "\n")
    session = tmp_path / "session.jsonl"

    def start(role, prompt, **snap):
        got = policy.load_policy(tmp_path / "p.yaml", tmp_path / "none.d").get_role(role)
        ps.write_merged_snapshot(SESSION, {**ps.resolve_snapshot(got, None, None), **snap})
        session.write_text(json.dumps({"type": "user", "message": {"content": prompt}}) + "\n")

    def decide(command, *, known=True, **more):
        return enforce.decide_nested({
            "hook_event_name": "PreToolUse", "session": SESSION, "session_id": "inner",
            "cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": command},
            "transcript_path": str(inner), **more}, str(session) if known else "")
    return start, decide


@pytest.mark.parametrize("known", [True, False], ids=["transcript", "no-transcript"])
def test_nesting_is_no_way_around_an_admins_rules(turn, known):
    start, decide = turn
    start("admin", "[via Telegram · @dave · role:admin]\ngo", turn_origin="telegram")
    assert decide(TOKEN, known=known) == {"tool": "Bash", "reason": safety.BASH_REASON}
    assert decide("ls", known=known) is None


def test_the_nested_transcript_alone_would_have_been_free(turn):
    """The control for the test above: what the plain check says."""
    start, _ = turn
    start("admin", "[via Telegram · @dave · role:admin]\ngo", turn_origin="telegram")
    inner = ps.snapshot_path(SESSION).parent / "inner.jsonl"
    assert enforce.decide({
        "hook_event_name": "PreToolUse", "session": SESSION, "cwd": str(inner.parent),
        "tool_name": "Bash", "tool_input": {"command": TOKEN},
        "transcript_path": str(inner)}, read_only=True) is None


@pytest.mark.parametrize("known", [True, False], ids=["transcript", "no-transcript"])
def test_a_member_without_a_shell_gets_none_by_nesting(turn, known):
    start, decide = turn
    start("user", "[via Telegram · @bob · role:user]\ngo", turn_origin="telegram")
    assert decide("ls", known=known)["reason"] == "Bash is in this role's deny_tools"


@pytest.mark.parametrize("known", [True, False], ids=["transcript", "no-transcript"])
def test_the_owners_nested_claude_is_free(turn, known):
    start, decide = turn
    start("owner", "[via Telegram · @alice · role:owner]\ngo", turn_origin="telegram")
    assert decide(TOKEN, known=known) is None


@pytest.mark.parametrize("known", [True, False], ids=["transcript", "no-transcript"])
def test_a_typed_turns_nested_claude_is_free(turn, known):
    start, decide = turn
    start("user", "typed in the terminal", turn_origin="terminal")
    assert decide("ls", known=known) is None


def test_with_no_rights_on_record_it_is_held(turn):
    _, decide = turn
    assert decide("ls", known=False) is not None


def test_a_nested_claude_cannot_send_files_and_is_told_so(turn):
    """Its hooks tell the daemon nothing: the file would never arrive while
    that Claude says it was sent."""
    start, decide = turn
    start("owner", "[via Telegram · @alice · role:owner]\ngo", turn_origin="telegram")
    got = decide("", tool_name="SendUserFile", tool_input={"files": ["a.txt"]})
    assert got == {"tool": "SendUserFile", "reason": safety.NESTED_SEND_REASON, "soft": True}


def test_an_agent_of_the_nested_claude_is_judged_the_same(turn):
    """Its agents' ids mean nothing in this session."""
    start, decide = turn
    start("admin", "[via Telegram · @dave · role:admin]\ngo", turn_origin="telegram")
    assert decide(TOKEN, agent_id="a77")["reason"] == safety.BASH_REASON


@pytest.mark.parametrize("inside", [True, False], ids=["nested", "own"])
def test_the_hook_holds_a_nested_claude_to_the_sessions_turn(root, daemon, printing,  # noqa: F811
                                                             inside):
    """An admin's turn runs in the session; the transcript the hook is given
    is the nested Claude's own, which reads as typed text (the control)."""
    _py(root, f"SESSION = {SESSION!r}\n" + _OWNER_SNAPSHOT.replace("'owner'", "'admin'"))
    typed = root / "typed.jsonl"
    typed.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
    payload = {**_payload("PreToolUse"), "transcript_path": str(typed),
               "tool_input": {"command": TOKEN}}
    proc = _hook(root, payload, "own", extra=printing if inside else {})
    assert proc.returncode == 0, proc.stderr
    assert (safety.BASH_REASON in proc.stdout) is inside


# ---- what aipager itself starts ----------------------------------------------------

def test_a_claude_aipager_starts_never_carries_the_session_it_runs_in():
    inside = {name: "x" for name in daemon_secrets.SESSION_MARKERS}
    env = daemon_secrets.build_session_env({**inside, "PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/c",
                                            "CLAUDE_CODE_TMPDIR": "/t"})
    assert not set(env) & set(inside)
    assert env["PATH"] == "/usr/bin" and env["CLAUDE_CONFIG_DIR"] == "/c"
    assert env["CLAUDE_CODE_TMPDIR"] == "/t"


@pytest.mark.parametrize("name", ["CLAUDECODE", "CLAUDE_DTACH_SESSION", "CLAUDE_PID",
                                  "CLAUDE_JOB_DIR", "CLAUDE_CODE_ENTRYPOINT",
                                  "CLAUDE_CODE_SESSION_ID"])
def test_session_markers_spelled_out(name):
    assert name in daemon_secrets.SESSION_MARKERS


def test_the_sign_in_check_runs_no_hooks():
    from aipager import claude_resolve
    args = claude_resolve._PROBE_ARGS
    assert json.loads(args[args.index("--settings") + 1]) == {"disableAllHooks": True}


def test_a_background_worker_is_still_resolved_by_its_job(root, daemon, printing):  # noqa: F811
    proc = _hook(root, _payload("Notification"), "linked", extra=printing)
    assert proc.returncode == 0, proc.stderr
    assert [g["bg_job"] for g in _received(daemon)] == [JOB]
