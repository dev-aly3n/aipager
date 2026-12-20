"""The command line Claude Code runs for aipager's hook.

Claude Code runs a hook command with the session's environment, and a
folder's ``.claude/settings.json`` can add to it through its ``env`` block.
A ``PYTHONPATH`` set there reaches every Python a hook starts: the
``aipager-hook`` console script pip writes starts its interpreter without
``-E``, so a ``json.py`` or ``re.py`` in the repo would run inside the
hook before any aipager code does (measured with Claude Code 2.1.353).

So the hook is wired as ``<python> -E <aipager-hook>``: the same script,
run by the interpreter its own first line names, with every ``PYTHON*``
variable ignored. ``-E`` and not ``-I``: ``-I`` also drops the user site,
where ``pip install --user`` puts aipager itself. A script whose first
line is not a plain Python interpreter (a Nix or Homebrew shell wrapper,
pip's ``/bin/sh`` trampoline for a long path) is wired as its path alone,
as before. A Homebrew interpreter is named by its ``opt`` link, which
outlives ``brew upgrade``; and the daemon checks at every launch that the
command it would write now is the one it wrote (claude_bootstrap), so an
install that moved is wired again before a session starts.

The path is absolute either way, so a ``PATH`` from the folder's settings
cannot swap the hook for another program.

Daemon, wizard and doctor. No aipager imports: the hook's import closure
may load this module.
"""

from __future__ import annotations

import os
import re
import shlex

#: The flag that makes Python ignore every ``PYTHON*`` variable.
ISOLATE_FLAG = "-E"

#: A first line naming a Python interpreter by absolute path, nothing after.
_SHEBANG = re.compile(r"#!(/\S*/python(?:\d+(?:\.\d+)?)?)\s*$")


def interpreter_of(script: str) -> str | None:
    """The interpreter *script*'s first line names (``#!/abs/python3``),
    when it is a plain absolute Python path that exists and can run;
    None otherwise (a shell wrapper, flags after it, an unreadable
    file)."""
    try:
        with open(script, "rb") as f:
            first = f.readline(512)
    except OSError:
        return None
    try:
        line = first.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        return None
    m = _SHEBANG.match(line)
    if m is None:
        return None
    python = m.group(1)
    if not (os.path.isfile(python) and os.access(python, os.X_OK)):
        return None
    return _lasting(python)


#: A Homebrew keg path: ``<prefix>/Cellar/<formula>/<version>/<rest>``.
_KEG = re.compile(r"(?P<prefix>/.*)/Cellar/(?P<formula>[^/]+)/[^/]+/(?P<rest>.+)")


def _lasting(python: str) -> str:
    """*python*, or the same file by a path that outlives an upgrade.
    Homebrew's console scripts name their venv's interpreter inside the
    versioned keg (``.../Cellar/aipager/1.10.1/libexec/bin/python``),
    which ``brew upgrade`` removes; ``<prefix>/opt/<formula>/...`` always
    points at the installed version."""
    m = _KEG.fullmatch(python)
    if m is None:
        return python
    stable = f"{m['prefix']}/opt/{m['formula']}/{m['rest']}"
    try:
        if os.path.samefile(stable, python):
            return stable
    except OSError:
        pass
    return python


def build(script: str) -> str:
    """The hook command for the console script at *script*: ``<python> -E
    <script>`` when :func:`interpreter_of` finds its interpreter and
    *script* is absolute, else *script* unchanged."""
    if not os.path.isabs(script):
        return script
    python = interpreter_of(script)
    if python is None:
        return script
    return f"{shlex.quote(python)} {ISOLATE_FLAG} {shlex.quote(script)}"


def script_of(cmd: str) -> str:
    """The script a hook command runs: the last word of ``<python> -E
    <script>`` (quotes removed), else *cmd* itself. Never raises."""
    if ISOLATE_FLAG not in cmd:
        return cmd
    try:
        words = shlex.split(cmd)
    except ValueError:
        return cmd
    if len(words) == 3 and words[1] == ISOLATE_FLAG:
        return words[2]
    return cmd


def is_ours(cmd: str, bare_name: str) -> bool:
    """*cmd* runs the console script *bare_name* (``aipager-hook``),
    wherever it lives, with or without ``<python> -E`` in front."""
    script = script_of(cmd)
    return script == bare_name or script.endswith(f"/{bare_name}")
