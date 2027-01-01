"""A Claude Code started inside an aipager session is not that session.

``claude -p ...`` run by a session's Bash (by Claude, a script, or a
person) inherits the session's environment, ``CLAUDE_DTACH_SESSION``
included, so its hooks reported as the session: its prompt replaced the
running turn's rights with the strictest ones, which stopped the session's
own agents, and its end showed the session as exited (``aipager doctor``
did this with its sign-in check, 2026-12-26).

Two proofs, measured with Claude Code 2.1.358; without one of them the
hook counts for the session as it always did:

- **Print mode** (``claude -p``, the Agent SDK) names itself:
  ``CLAUDE_CODE_ENTRYPOINT`` is ``sdk-...``, whatever it inherited and
  whatever a project's settings say. aipager only ever starts interactive
  sessions. The process's own arguments must say so too, so that no
  setting of a later version could silence a session. Every system.
- **The start environment** of the Claude this hook belongs to
  (``CLAUDE_PID``). Claude Code gives ``CLAUDE_PID`` to what it starts and
  aipager's launch strips it, so a Claude that began with another live
  Claude's pid, under the same session tag, was started by that Claude.
  The starter must be in a conversation (Claude Code's session registry):
  its helper processes are none. Linux only (``/proc``).

A background worker (``CLAUDE_JOB_DIR``) is judged by
:mod:`aipager.dtach.bg_jobs`; here it counts as nested only below a Claude
started for the very job its hook names. Claude Code gives its workers no
``CLAUDE_PID`` (2.1.358), but a background service started from a
session's Bash would hand one down, and a worker taken from its spares
learns its job only later: neither may silence a parked session.

This is no wall against someone with a shell: whoever starts a Claude can
strip these signs, and it then counts for the session as it always did.

Stdlib plus :mod:`aipager.dtach.bg_jobs` only (both hook programs load it
at every event: the usual case costs one small read).
"""

from __future__ import annotations

import os

#: What a nested Claude's hooks are: a kind of foreign (never the session).
NESTED = "nested"

TAG = "CLAUDE_DTACH_SESSION"
JOB = "CLAUDE_JOB_DIR"
_PID = "CLAUDE_PID"
_SESSION_ID = "CLAUDE_CODE_SESSION_ID"
#: Arguments only a print-mode Claude (or the Agent SDK's) is started with.
_PRINT_FLAGS = ("-p", "--print", "--output-format", "--input-format")
#: How many Claudes deep the search for the session's own one goes.
_MAX_DEPTH = 8
#: Module seam: tests give a process table of their own.
PROC = "/proc"


def _environ(pid: int) -> dict[str, str] | None:
    """The environment process *pid* was started with; None when it cannot
    be read (gone, another user's, off Linux)."""
    try:
        with open(f"{PROC}/{pid}/environ", "rb") as f:
            raw = f.read()
    except OSError:
        return None
    out: dict[str, str] = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep:
            out.setdefault(os.fsdecode(key), os.fsdecode(value))
    return out


def _started(pid: int) -> int | None:
    """Start time in clock ticks (field 22 of ``stat``)."""
    try:
        with open(f"{PROC}/{pid}/stat", "rb") as f:
            raw = f.read(4096)
    except OSError:
        return None
    fields = raw[raw.rfind(b")") + 1:].split()
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


def _pid(value) -> int:
    return int(value) if isinstance(value, str) and value.isascii() and value.isdigit() else 0


def _arguments(pid: int) -> list[str]:
    """The command line of process *pid*, from ``/proc`` or ``ps`` (which
    gives one line, split here at its spaces)."""
    try:
        with open(f"{PROC}/{pid}/cmdline", "rb") as f:
            return [os.fsdecode(a) for a in f.read().split(b"\0")]
    except OSError:
        if os.path.isdir(f"{PROC}/self"):
            return []
    from aipager.peer_auth import ps_command
    return _run([ps_command(), "-ww", "-o", "command=", "-p", str(pid)], capture_output=True,
                text=True, timeout=2, check=False).stdout.split()


def _run(argv, **kwargs):
    """Module seam: the one program started here (``ps``, off Linux)."""
    import subprocess

    from aipager.daemon_secrets import tool_env
    return subprocess.run(argv, env=tool_env(), **kwargs)


def _prints(pid: int, session: str) -> bool:
    """The Claude *pid* was started in print mode, and not by aipager's own
    launch, whose ``--settings`` name the session."""
    args = _arguments(pid)
    if any(f'"{TAG}":"{session}"' in a for a in args):
        return False
    return any(a.split("=", 1)[0] in _PRINT_FLAGS for a in args)


def _config(env: dict) -> str:
    """The Claude config folder a Claude with *env* uses; ``""`` when it
    is no absolute path."""
    config = env.get("CLAUDE_CONFIG_DIR") or os.path.join(env.get("HOME", ""), ".claude")
    return config if os.path.isabs(config) else ""


def _registered(pid: int, env: dict) -> dict | None:
    """What Claude Code's session registry says of the running Claude
    *pid*; None for a process that is in no conversation."""
    from aipager.dtach import bg_jobs
    config = _config(env)
    if not config:
        return None
    entry = bg_jobs.read_own_json(os.path.join(config, "sessions", f"{pid}.json"))
    started = _started(pid)
    if entry is None or started is None or str(entry.get("procStart")) != str(started):
        return None
    return entry


def _starter(pid: int, session: str, job: str) -> tuple[int, str] | None:
    """The Claude of *session* (and of *job*, for a background worker's)
    that started the Claude *pid* and still runs: ``(its pid, its
    conversation id then)``, else None."""
    env = _environ(pid)
    if env is None or env.get(TAG) != session:
        return None
    parent = _pid(env.get(_PID))
    above = _environ(parent)
    if above is None or above.get(TAG) != session or above.get(JOB, "").strip() != job:
        return None
    mine, theirs = _started(pid), _started(parent)
    if mine is None or theirs is None or theirs > mine:
        return None  # a reused pid: the starter is older than what it starts
    if _registered(parent, above) is None:
        return None
    return parent, env.get(_SESSION_ID, "")


def _transcript(pid: int, conversation: str) -> str:
    """The transcript of the conversation the Claude *pid* is in now (its
    entry in Claude Code's session registry), else of *conversation*; ``""``
    when neither is found."""
    env = _environ(pid) or {}
    config = _config(env)
    if not config:
        return ""
    now = (_registered(pid, env) or {}).get("sessionId")
    projects = os.path.join(config, "projects")
    for name in (now, conversation):
        if not isinstance(name, str) or not name or os.path.basename(name) != name:
            continue
        try:
            with os.scandir(projects) as folders:
                for folder in folders:
                    path = os.path.join(folder.path, f"{name}.jsonl")
                    if os.path.isfile(path):
                        return path
        except OSError:
            return ""
    return ""


def find(session: str, env=None) -> dict | None:
    """``{"role": "nested", "job": "", "session": session, "transcript"}``
    when the Claude this hook runs for was started inside *session*, else
    None (also when that cannot be told). *transcript* is the session's own
    Claude's, ``""`` when it is not known. Never raises."""
    if not session:
        return None
    env = os.environ if env is None else env
    try:
        pid = _pid(env.get(_PID, "").strip())
        job = env.get(JOB, "").strip()
        top, conversation = pid, ""
        for _ in range(_MAX_DEPTH):
            above = _starter(top, session, job)
            if above is None:
                break
            top, conversation = above
        if top == pid and not (env.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk-")
                               and not job and _prints(pid, session)):
            return None
        found = {"role": NESTED, "job": "", "session": session, "transcript": ""}
    except Exception:
        return None
    if top != pid:
        try:
            found["transcript"] = _transcript(top, conversation)
        except Exception:
            pass
    return found
