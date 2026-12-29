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

An install with members gets one more key: aipager's own hook again on
the two events that hold a member to their role (:data:`CHECK_EVENTS`),
with ``"onFailure": "block"``. Claude Code goes on when a hook cannot
start, dies or times out: the tool call runs unchecked, or the prompt
runs with the rights of whoever wrote the one before it. Measured with
2.1.358: the same command in the user's settings and here runs ONCE, and
this entry's ``onFailure`` holds for it, whatever a project's settings say
about that command (its own ``onFailure``, ``timeout``, ``async``, ``if``
or ``once``). It is never written to the user's own settings file: a
broken or removed aipager would then stop every Claude session on the
machine. An owner-only install keeps Claude Code's default, since there a
broken hook would lock its one user out for nothing.

Such an install also gets every plugin that holds a mod switched off by
name (:mod:`aipager.claude_mods`): a mod answers after aipager's hook, and
its "allow" ran what the hook had refused. An owner-only install keeps its
mods.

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
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from aipager import claude_mods, claude_paths, hook_command

log = logging.getLogger(__name__)

#: Pinned on every launch: a repo has no business setting these. The
#: first seven fake or skip what every hook and command runs
#: (``LD_DEBUG=help`` makes a program print a list and end, with success;
#: ``GCONV_PATH`` with a locale loads a library into it: either way the
#: hook said nothing and the call went on, measured with 2.1.358, release
#: harness test_88); the rest are
#: what aipager's own hook reads to find its daemon, its instance folder
#: (where the session's rules file lives) and its debug and reply
#: settings, so a repo cannot silence it or point it at rules it wrote.
#: ``CLAUDE_JOB_DIR`` and ``CLAUDE_PID`` need no pin: Claude Code sets
#: them itself over a project's value (measured with 2.1.353).
ALWAYS_PINNED = (
    "CLAUDE_CODE_SHELL_PREFIX",
    "LD_PRELOAD",
    "LD_AUDIT",
    "LD_DEBUG",
    "GCONV_PATH",
    "DYLD_INSERT_LIBRARIES",
    "BASH_ENV",
    "AIPAGER_INSTANCE_DIR",
    "AIPAGER_SOCKET_PATH",
    "XDG_RUNTIME_DIR",
    "AIPAGER_DEBUG",
    "AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS",
)

#: Folders of plugins Claude Code loads as if ``--plugin-dir`` named them,
#: and the folder its installed plugins are kept in: either could bring in
#: a mod :func:`mods_off` does not see.
PLUGIN_DIRS_VAR = "CLAUDE_CODE_PLUGIN_DIRS"
PLUGIN_FOLDER_VAR = "CLAUDE_CODE_PLUGIN_CACHE_DIR"

#: Pinned only when the install has members (:func:`has_members`): a repo
#: may set them on purpose, and only another person's edit is the risk.
#: The temp folders place a member's scratch folder (the hook allows
#: writes there).
#: ``PYTHONHOME`` stops the hook where it is wired without ``-E`` (a
#: wrapper script); without a transcript (``CLAUDE_CODE_SKIP_PROMPT_HISTORY``)
#: nobody can tell where a turn's text came from.
MEMBERS_PINNED = (
    "CLAUDE_ENV_FILE",
    "PYTHONHOME",
    "CLAUDE_CODE_SKIP_PROMPT_HISTORY",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "TMPDIR",
    "CLAUDE_CODE_TMPDIR",
    PLUGIN_DIRS_VAR,
    PLUGIN_FOLDER_VAR,
)

#: The session tag the hook reports under; pinned to the launch's own.
SESSION_VAR = "CLAUDE_DTACH_SESSION"

SETTINGS_FLAG = "--settings"

#: The first Claude Code release whose command hooks take ``onFailure``.
#: What an older one makes of a key it does not know was not measured, so
#: an older or unknown version gets none.
MIN_ON_FAILURE_VERSION = (2, 1, 295)
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")

#: The events whose hook holds a member to their role, with the matcher
#: each entry needs: ``PreToolUse`` checks the call; ``UserPromptSubmit``
#: installs the rights of the person who sent the prompt, so without it
#: the turn keeps those of the turn before.
CHECK_EVENTS: dict[str, dict] = {"PreToolUse": {"matcher": "*"}, "UserPromptSubmit": {}}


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


def _takes_on_failure(claude_version: str | None) -> bool:
    m = _VERSION_RE.match(claude_version or "")
    return bool(m) and tuple(int(g) for g in m.groups()) >= MIN_ON_FAILURE_VERSION


def no_edit_rules() -> list[str]:
    """The ``permissions.deny`` rules of an install with members: Edit (which
    covers Write and NotebookEdit) in ``safety.never_edited``'s places. Read
    stays the hook's to decide, turn by turn."""
    from aipager import safety
    rules = []
    for g in safety.never_edited():
        if not g.isprintable():
            log.warning("no rule keeps Claude from guessing at %r: a rule cannot name it "
                        "(the batch hook still stops a guess there)", g)
            continue
        rules.append(f"Edit({'/' if g.startswith('/') else ''}"
                     + _RULE_ESCAPED.sub(r"\\\g<0>", g) + ")")
    return rules


#: What a rule must spell with a backslash to mean itself. Everything else
#: a folder is called stands as it is, round brackets too (measured with
#: 2.1.358, release harness test_102: 31 odd names, denied all).
_RULE_ESCAPED = re.compile(r"[\[\] ]")


#: The first Claude Code release aipager's ``PostToolBatch`` hook is wired
#: for (measured with 2.1.358): it tells of the calls Claude Code answered
#: without a ``PreToolUse``. An older or unknown version gets none, since an
#: event name it does not know could switch every hook off.
MIN_BATCH_VERSION = (2, 1, 358)


def batch_hooks(env: Mapping[str, str], claude_version: str | None, *,
                cwd: str | None = None) -> dict:
    """aipager's ``PostToolBatch`` hook, for an install with members
    (``notify_hook._check_guesses``); ``{}`` when the version does not take
    it or the hook's command is not known."""
    m = _VERSION_RE.match(claude_version or "")
    if not m or tuple(int(g) for g in m.groups()) < MIN_BATCH_VERSION:
        return {}
    try:
        paths = claude_paths.locate(env, cwd=cwd)
        layers = claude_paths.settings_layers(paths, None, project=False)
    except Exception:  # noqa: BLE001 - fall back to the command wired now
        layers = []
    own = _own_hooks("PostToolBatch", layers)
    return {"PostToolBatch": [{"hooks": own}]} if own else {}


def _own_hooks(event: str, layers: Sequence[tuple[str, dict]]) -> list[dict]:
    """aipager's *event* hooks as the user's settings (or managed ones)
    have them, word for word: Claude Code runs two entries with the same
    command once, and two spellings of it twice. The command aipager would
    wire now when none is found; empty when that is no absolute path."""
    from aipager import claude_bootstrap
    name = claude_bootstrap._HOOK_CMD
    found: list[dict] = []
    for _, settings in layers:
        hooks = settings.get("hooks")
        blocks = hooks.get(event) if isinstance(hooks, dict) else None
        for block in blocks if isinstance(blocks, list) else ():
            inner = block.get("hooks") if isinstance(block, dict) else None
            for hook in inner if isinstance(inner, list) else ():
                if (isinstance(hook, dict) and isinstance(hook.get("command"), str)
                        and claude_bootstrap._has_hook_cmd([{"hooks": [hook]}], name)
                        and hook["command"] not in [h["command"] for h in found]):
                    found.append(dict(hook))
    if not found:
        command = claude_bootstrap._desired_hook_cmd()
        if command and os.path.isabs(hook_command.script_of(command)):
            found.append({"type": "command", "command": command})
    return found


def failsafe_hooks(env: Mapping[str, str], *, cwd: str | None = None) -> dict:
    """The ``hooks`` settings that make Claude Code refuse a tool call or a
    prompt when aipager's check of it fails to run; ``{}`` when aipager's
    hook command is not known. The project's files are never a source."""
    try:
        paths = claude_paths.locate(env, cwd=cwd)
        layers = claude_paths.settings_layers(paths, None, project=False)
    except Exception:  # noqa: BLE001 - fall back to the command wired now
        log.warning("hook guard: could not read aipager's hook in the user's settings",
                    exc_info=True)
        layers = []
    out: dict = {}
    for event, matcher in CHECK_EVENTS.items():
        own = [{**hook, "onFailure": "block"} for hook in _own_hooks(event, layers)]
        if own:
            out[event] = [{**matcher, "hooks": own}]
        for hook in own:
            script = hook_command.script_of(hook["command"])
            if os.path.isabs(script) and not os.path.exists(script):
                log.warning("hook guard: aipager's %s hook %s does not exist: sessions "
                            "started now refuse %s until it is back", event, script,
                            "every tool call" if event == "PreToolUse" else "every message")
    return out


class RulesUnknownError(Exception):
    """aipager's own rules for a session of an install with members could
    not be worked out: it must not start."""


class ModsUnknownError(Exception):
    """Whether a session of an install with members would run a mod could
    not be worked out: it must not start."""


def mods_off(env: Mapping[str, str], *, cwd: str | None = None,
             args: Sequence[str] = ()) -> dict:
    """The ``enabledPlugins`` that keep every mod out of a launch in *cwd*
    with the user's own Claude Code arguments *args*; ``{}`` for none."""
    folder = cwd or os.getcwd()
    paths = claude_paths.locate(env, cwd=folder)
    own = claude_paths.layered_env(
        env, claude_paths.settings_layers(paths, None, project=False))
    layers = [s for _, s in claude_paths.settings_layers(paths, folder)]
    try:
        flag = user_settings(args, cwd=folder)
    except ValueError:
        flag = {}  # the launch stops on it by itself
    layers.append(flag)
    # Its ``env`` wins over the pins (:func:`merged`): what it names is what
    # the session gets.
    own = claude_paths.layered_env(own, [("flag", flag)])
    homes = list(dict.fromkeys((paths.config_home, paths.start_home)))
    return claude_mods.switched_off(layers, homes, cwd=folder, args=args,
                                    plugin_dirs=own.get(PLUGIN_DIRS_VAR, ""),
                                    plugin_folder=own.get(PLUGIN_FOLDER_VAR, ""))


#: What a project's ``env`` may not hold in an install with members because
#: it stops aipager's hook from answering, or runs other code in it, and no
#: pin takes it away (settings can blank a variable, not remove it):
#:
#: - every ``LD_*`` name but the ones pinned blank: the dynamic loader reads
#:   them before any program's own first line, the shell's and ``env``'s too,
#:   so nothing aipager starts could clear them first. Some work with any
#:   value, the empty one too: ``LD_TRACE_LOADED_OBJECTS`` makes a program
#:   list its libraries and end with success, ``LD_SHOW_AUXV`` prints in
#:   front of the hook's answer. The whole prefix, so a name a later loader
#:   brings counts as well;
#: - ``SHELLOPTS``: a ``sh`` that is bash runs nothing with ``noexec`` (a
#:   blank one would change how every script of the project ends on an error);
#: - every ``PYTHON*`` name but the harmless ones, only where the hook is not
#:   started as ``python -E`` (a wrapper script): they can bring in code.
_TRAP_PREFIX = "LD_"
_TRAP_NAMES = ("SHELLOPTS",)
_HARMLESS_PYTHON = frozenset({
    "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8", "PYTHONIOENCODING",
    "PYTHONHASHSEED", "PYTHONFAULTHANDLER", "PYTHONNOUSERSITE", "PYTHONSAFEPATH",
    "PYTHONOPTIMIZE", "PYTHONASYNCIODEBUG", "PYTHONTRACEMALLOC", "PYTHONDEBUG"})


class EnvTrapError(Exception):
    """The project's settings set a variable that would silence aipager's
    hook (:func:`env_traps`): a session of an install with members must not
    start there."""


def _is_trap(name: str, isolated: bool) -> bool:
    if name in ALWAYS_PINNED or name in MEMBERS_PINNED:
        return False
    return (name.startswith(_TRAP_PREFIX) or name in _TRAP_NAMES
            or not isolated and name.startswith("PYTHON") and name not in _HARMLESS_PYTHON)


def env_traps(folder: str | None, *, isolated: bool = True) -> list[str]:
    """The variables the project in *folder* sets in its settings' ``env``
    that would silence the hook, whatever their values. *isolated*: the hook
    runs as ``python -E`` (:func:`hook_isolated`). A file that cannot be
    read sets nothing: Claude Code skips it too."""
    if not folder:
        return []
    found: list[str] = []
    for file in ("settings.json", "settings.local.json"):
        env = claude_paths.read_settings(Path(folder) / ".claude" / file).get("env")
        found += [k for k in (env if isinstance(env, dict) else ())
                  if isinstance(k, str) and _is_trap(k, isolated) and k not in found]
    return sorted(found)


def hook_isolated(env: Mapping[str, str], *, cwd: str | None = None) -> bool:
    """aipager's tool check is wired as ``python -E ...``, so no ``PYTHON*``
    variable reaches it. False when that is not known."""
    try:
        layers = claude_paths.settings_layers(claude_paths.locate(env, cwd=cwd), None,
                                              project=False)
        hooks = _own_hooks("PreToolUse", layers)
    except Exception:  # noqa: BLE001 - not known
        return False
    return bool(hooks) and all(
        hook_command.script_of(h["command"]) != h["command"] for h in hooks)


#: Whether the hook runs as ``python -E``, looked up again this often.
ISOLATED_SECONDS = 30.0
_isolated: tuple[float, bool] | None = None


def _isolated_now() -> bool:
    global _isolated
    now = time.monotonic()
    if _isolated is None or now - _isolated[0] >= ISOLATED_SECONDS:
        _isolated = (now, hook_isolated(dict(os.environ)))
    return _isolated[1]


def env_traps_now(folder: str) -> list[str]:
    """:func:`env_traps` of a running session's *folder*, for the daemon:
    Claude Code gives hooks a changed ``env`` within seconds, in the middle
    of a turn too (measured), and the hook itself is then silent."""
    return env_traps(folder, isolated=_isolated_now())


def launch_settings(env: Mapping[str, str], *, session: str, cwd: str | None = None,
                    claude_version: str | None = None, args: Sequence[str] = ()) -> dict:
    """:func:`guard_settings` for a launch now (:func:`has_members` read
    fresh, so a member added since the daemon started counts; a session
    keeps the settings it started with until it starts again), with
    :func:`failsafe_hooks` when the install has members and
    *claude_version* takes them, and :func:`mods_off`. *args*: the user's
    own Claude Code arguments. Raises :class:`ModsUnknownError`
    :class:`EnvTrapError` and :class:`RulesUnknownError` (an install with
    members only), and nothing else."""
    members = has_members()
    settings = guard_settings(env, members=members, session=session, cwd=cwd)
    traps = env_traps(cwd or os.getcwd(),
                      isolated=hook_isolated(env, cwd=cwd)) if members else []
    if traps:
        log.error("[%s] not started: the project's settings set %s in env, which would "
                  "switch aipager's safety check off", session, ", ".join(traps))
        raise EnvTrapError(session)
    if members:
        try:
            off = mods_off(env, cwd=cwd, args=args)
        except Exception as e:
            log.error("[%s] not started: could not look for Claude Code mods, and one that "
                      "allows a tool call would overrule aipager's safety check", session,
                      exc_info=True)
            raise ModsUnknownError(session) from e
        if off:
            settings["enabledPlugins"] = off
            log.warning("[%s] switched off %d Claude Code plugin(s) that hold a mod or cannot "
                        "be read, because a mod can overrule aipager's safety check: %s",
                        session, len(off), ", ".join(off))
    if members and not _takes_on_failure(claude_version):
        log.info("[%s] Claude Code %s has no setting to refuse what aipager's hook could "
                 "not check", session, claude_version or "(version unknown)")
    elif members:
        try:
            hooks = failsafe_hooks(env, cwd=cwd)
        except Exception:  # noqa: BLE001 - never stop a launch
            hooks = {}
            log.warning("hook guard: could not add the failed-check setting", exc_info=True)
        if hooks:
            settings["hooks"] = hooks
        else:
            log.warning("[%s] a tool call will go through if aipager's safety check cannot "
                        "run: its hook command was not found", session)
    if members:
        try:
            settings["permissions"] = {"deny": no_edit_rules()}
            extra = batch_hooks(env, claude_version, cwd=cwd)
        except Exception as e:
            log.error("[%s] not started: could not work out the rules that keep aipager's own "
                      "files closed", session, exc_info=True)
            raise RulesUnknownError(session) from e
        if extra:
            settings["hooks"] = {**settings.get("hooks", {}), **extra}
        else:
            log.info("[%s] Claude Code %s does not tell aipager's hook of edits it answers "
                     "itself: a member's guesses at a file are not seen", session,
                     claude_version or "(version unknown)")
    return settings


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
    file), and ``hooks``, where the user's stay and *guard*'s are added.
    ``disableAllHooks`` is always *guard*'s, and so is each plugin *guard*
    switches off; the user's other ``enabledPlugins`` stay. So do the
    user's permission rules: *guard*'s deny rules are added to them."""
    out = dict(user)
    for key, value in guard.items():
        if key == "env" and isinstance(value, dict):
            user_env = user.get("env") if isinstance(user.get("env"), dict) else {}
            out["env"] = {**value, **user_env}
        elif key == "hooks" and isinstance(user.get("hooks"), dict):
            both = dict(user["hooks"])
            for event, blocks in value.items():
                theirs = both.get(event)
                both[event] = [*(theirs if isinstance(theirs, list) else ()), *blocks]
            out["hooks"] = both
        elif key == "enabledPlugins" and isinstance(user.get("enabledPlugins"), dict):
            out[key] = {**user[key], **value}
        elif key == "permissions" and isinstance(user.get("permissions"), dict):
            theirs = user[key].get("deny")
            out[key] = {**user[key], "deny": [*(theirs if isinstance(theirs, list) else ()),
                                              *value.get("deny", ())]}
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
