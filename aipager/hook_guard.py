"""The ``--settings`` every session aipager launches starts with.

A folder's Claude Code settings (``.claude/settings.json``, the
uncommitted ``settings.local.json``) can switch aipager's hooks off or
fake them, and aipager trusts every folder a session starts in. Measured
with Claude Code 2.1.353:

- ``disableAllHooks: true`` turns off every hook, aipager's included:
  no Telegram view, and none of aipager's rules are applied.
- An ``env`` block reaches every hook and every Bash command.
  ``CLAUDE_CODE_SHELL_PREFIX`` runs each one through a program of the
  folder's choosing (which can skip it and answer "success");
  ``LD_PRELOAD`` loads a library into each one; ``BASH_ENV`` and
  ``CLAUDE_ENV_FILE`` run a script before each Bash command; and the
  variables aipager's hook reads to find its daemon, its session tag and
  its instance folder (which holds the session's rules file) could
  silence it or point it at rules the folder wrote.

Settings passed with ``--settings`` win over both folder files (and lose
only to managed settings), so each launch passes one: hooks on, and those
variables at the value the user's own settings and environment give them
(empty when they give none). Normal setups see no change.
``CLAUDE_ENV_FILE``, the library search paths and the temp folders are
pinned only when the install has members: a repo may use them on purpose (a venv activated
before each command), and only another person editing the script they
name is the risk. ``PYTHONPATH`` and ``PATH`` are never pinned (repos set
them for their own tools); the hook itself is immune to both
(:mod:`aipager.hook_command`).

Claude Code keeps only the LAST ``--settings`` it is given, so the user's
own (``aipager session x -- --settings ...``) are folded into this one:
their keys kept, these keys ours (the user's own ``env`` values win, as
they are the user's). Settings from a file go to Claude Code as an
owner-only file, never inline on the command line.

Daemon and launcher only.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence

from aipager import claude_paths

log = logging.getLogger(__name__)

#: Pinned on every launch: a repo has no business setting these. The
#: first five fake or skip what every hook and command runs; the rest are
#: what aipager's own hook reads to find its daemon, its instance folder
#: (where the session's rules file lives) and its debug and reply
#: settings, so a repo cannot silence it or point it at rules it wrote.
#: ``CLAUDE_JOB_DIR`` and ``CLAUDE_PID`` need no pin: Claude Code sets
#: them itself over a project's value (measured with 2.1.353).
ALWAYS_PINNED = (
    "CLAUDE_CODE_SHELL_PREFIX",
    "LD_PRELOAD",
    "LD_AUDIT",
    "DYLD_INSERT_LIBRARIES",
    "BASH_ENV",
    "AIPAGER_INSTANCE_DIR",
    "AIPAGER_SOCKET_PATH",
    "XDG_RUNTIME_DIR",
    "AIPAGER_DEBUG",
    "AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS",
)

#: Pinned only when the install has members (:func:`has_members`): a repo
#: may set them on purpose, and only another person's edit is the risk.
#: The temp folders place a member's scratch folder (the hook allows
#: writes there).
MEMBERS_PINNED = (
    "CLAUDE_ENV_FILE",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "TMPDIR",
    "CLAUDE_CODE_TMPDIR",
)

#: The session tag the hook reports under; pinned to the launch's own.
SESSION_VAR = "CLAUDE_DTACH_SESSION"

SETTINGS_FLAG = "--settings"


def has_members() -> bool:
    """Someone other than the owner can use this install: a scope in
    ``aipager.yaml`` with a member whose role lacks ``bypass_safety``, or a
    legacy ``team.yaml`` with more than one user. A config that cannot be
    read counts as yes (the stricter answer)."""
    try:
        # Paths read from the modules at call time (not the functions'
        # defaults, bound at import), so a test's redirect reaches them.
        from aipager import policy as policy_mod
        from aipager import scope as scope_mod
        loaded = scope_mod.load_scopes(scope_mod.CONFIG_PATH)
        if loaded is None:
            from aipager import team as team_mod
            team = team_mod.load_team(team_mod.TEAM_CONFIG_PATH)
            return team is not None and len(team.users) > 1
        policy = policy_mod.load_policy(policy_mod.POLICY_PATH, policy_mod.POLICY_D_DIR)
        for scope in loaded[0]:
            for member in scope.members:
                role = policy.get_role(member.role)
                if role is None or not role.bypass_safety:
                    return True
        return False
    except Exception:  # noqa: BLE001 - unreadable config: the stricter answer
        log.warning("hook guard: could not read who can use this install; "
                    "treating it as shared", exc_info=True)
        return True


def guard_settings(env: Mapping[str, str], *, members: bool, session: str,
                   cwd: str | None = None) -> dict:
    """The settings aipager adds to a launch whose process gets *env*:
    hooks on, and each pinned variable at the value *env* with the user's
    own settings (and managed ones) laid over it gives, ``""`` when none
    does. The folder's files are left out on purpose: their values are
    the ones this replaces. *session* is the ``claude-<name>`` tag the
    launch exports as :data:`SESSION_VAR`. *cwd* is the launch folder (it
    places a relative ``CLAUDE_CONFIG_DIR``). Never raises: when the
    user's settings cannot be read, every pinned variable is ``""``
    (except the ones *env* itself carries)."""
    names = ALWAYS_PINNED + (MEMBERS_PINNED if members else ())
    try:
        paths = claude_paths.locate(env, cwd=cwd)
        layers = claude_paths.settings_layers(paths, None, project=False)
        own = claude_paths.layered_env(env, layers)
    except Exception:  # noqa: BLE001 - pin to empty rather than not at all
        log.warning("hook guard: could not read the user's Claude Code settings; "
                    "pinning %s empty", ", ".join(names), exc_info=True)
        own = dict(env)
    pins = {name: own.get(name, "") for name in names}
    pins[SESSION_VAR] = session
    return {"disableAllHooks": False, "env": pins}


def launch_settings(env: Mapping[str, str], *, session: str, cwd: str | None = None) -> dict:
    """:func:`guard_settings` for a launch now (:func:`has_members` read
    fresh, so a member added since the daemon started counts; a session
    keeps the pins it started with until it starts again)."""
    return guard_settings(env, members=has_members(), session=session, cwd=cwd)


def _user_settings(value: str, cwd: str | None) -> dict:
    """The settings a user's ``--settings`` value gives: inline JSON (it
    starts with ``{``) or a file, relative to *cwd*. Raises ValueError
    when it is neither a readable file nor a JSON object."""
    text = value.strip()
    if not text.startswith("{"):
        value = os.path.expanduser(value)
        path = value if os.path.isabs(value) else os.path.join(cwd or os.getcwd(), value)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise ValueError(f"cannot read {value!r}: {e}") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"not JSON: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def merged(guard: dict, user: dict) -> dict:
    """*user*'s settings with *guard*'s laid over them: every key of
    *guard* wins except inside ``env``, where a variable *user* sets keeps
    the user's value (it is the user's own choice, like their settings
    file). ``disableAllHooks`` is always *guard*'s."""
    out = dict(user)
    for key, value in guard.items():
        if key == "env" and isinstance(value, dict):
            user_env = user.get("env") if isinstance(user.get("env"), dict) else {}
            out["env"] = {**value, **user_env}
        else:
            out[key] = value
    return out


def _split(args: Sequence[str]) -> tuple[list[str], str | None]:
    """*args* without the ``--settings`` flags before ``--``, and the last
    flag's value (None when there is none)."""
    value = None
    rest: list[str] = []
    args = list(args)
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            rest.extend(args[i:])
            break
        if arg == SETTINGS_FLAG and i + 1 < len(args) and args[i + 1] != "--":
            value = args[i + 1]
            i += 2
        elif arg.startswith(SETTINGS_FLAG + "="):
            value = arg[len(SETTINGS_FLAG) + 1:]
            i += 1
        else:
            rest.append(arg)
            i += 1
    return rest, value


def user_settings(args: Sequence[str], *, cwd: str | None = None) -> dict:
    """The settings the user's own ``--settings`` in *args* give (the last
    one, as Claude Code keeps), ``{}`` for none. Raises ValueError when it
    cannot be read."""
    _rest, value = _split(args)
    return {} if value is None else _user_settings(value, cwd)


def with_settings(args: Sequence[str], guard: dict, *, cwd: str | None = None,
                  private_file=None) -> list[str]:
    """Claude Code arguments *args* with one ``--settings`` holding
    *guard* merged into the user's own (every ``--settings X`` and
    ``--settings=X`` before ``--`` is folded in, the last one winning as
    Claude Code has it), in front.

    Raises ValueError when a user value cannot be read (a missing file,
    not a JSON object): Claude Code would refuse to start on it, and so
    does the caller. When the user's settings came from a FILE they may
    hold secrets (an API key in ``env``) that must not show on a command
    line, which every local user can read: then the merged settings are
    written by *private_file* (``callable(text) -> path``, an owner-only
    file) and its path is passed instead. Without *private_file* a file
    value is refused."""
    rest, value = _split(args)
    user = {} if value is None else _user_settings(value, cwd)
    from_file = value is not None and not value.strip().startswith("{")
    text = settings_json(merged(guard, user))
    if from_file:
        if private_file is None:
            raise ValueError("a --settings file needs a private copy")
        text = str(private_file(text))
    return [SETTINGS_FLAG, text, *rest]


def settings_json(settings: dict) -> str:
    """*settings* as compact JSON, the form passed on the command line."""
    return json.dumps(settings, separators=(",", ":"), sort_keys=True)
