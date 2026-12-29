"""Which Claude Code plugins hold a mod, so a launch can switch them off.

A mod is a plugin's hooks module: code Claude Code runs inside itself. Its
``tool.check`` handler answers AFTER the ``PreToolUse`` hooks, so one that
says "allow" runs a call aipager refused. Measured with 2.1.358 (a command
refused to an admin ran), and documented: only Claude Code's own guard
keeps a hook's refusal, and that needs a managed policy or a Team or
Enterprise login. A hook of an ordinary plugin cannot do it.

``enabledPlugins`` with the plugin's id and ``false`` in ``--settings``
keeps it from loading, whatever the user's or the project's files say.
Its ids, all measured with 2.1.358 (they are case-sensitive):

- ``name@marketplace``: an installed plugin, recorded with its folder in
  ``plugins/installed_plugins.json`` of Claude Code's config folder;
- ``name@skills-dir``: a folder with a plugin in ``.claude/skills`` of the
  project or of the config folder. It loads by itself: nobody installs it.
  *name* is the manifest's, or the folder's when it names none;
- ``name@inline``: a ``--plugin-dir`` on the command line, or a folder of
  ``CLAUDE_CODE_PLUGIN_DIRS``;
- ``name@builtin``: Claude Code's own, left alone.

A module is declared by a ``modules`` key in ``hooks/hooks.json`` or in a
file ``plugin.json`` names under ``hooks``. What cannot be read counts as a
mod. Not covered, for want of an id: ``--plugin-url``, a plugin synced from
claude.ai, and one that appears while the session runs. The skills folder of
an additional directory brings in no plugin (measured).
"""

from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

log = logging.getLogger(__name__)

BUILTIN = "@builtin"
SKILLS_DIR = "@skills-dir"
INLINE = "@inline"
PLUGIN_DIR_FLAG = "--plugin-dir"

#: A manifest or hooks file larger than this is not read: it counts as a mod.
MAX_BYTES = 4 * 1024 * 1024
_MANIFEST = Path(".claude-plugin") / "plugin.json"


class _Unreadable(Exception):
    """A file that is there cannot be read as a JSON object."""


def _object(path: Path) -> dict | None:
    """The JSON object in *path*, None when there is no such file. Raises
    :class:`_Unreadable` for anything else."""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as e:
        raise _Unreadable(path) from e
    if len(raw) > MAX_BYTES:
        raise _Unreadable(path)
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError) as e:
        raise _Unreadable(path) from e
    if not isinstance(data, dict):
        raise _Unreadable(path)
    return data


def _object_or_empty(path: Path) -> dict:
    try:
        return _object(path) or {}
    except _Unreadable:
        return {}


def _declares(root: Path, hooks) -> bool:
    """*hooks*, a manifest's ``hooks`` value (an object, a path, or a list
    of either), brings a module. A path that leads nowhere counts as one."""
    if hooks is None:
        return False
    if isinstance(hooks, dict):
        return "modules" in hooks
    if isinstance(hooks, str):
        data = _object(root / hooks)
        return data is None or "modules" in data
    if isinstance(hooks, list):
        return any(_declares(root, h) for h in hooks)
    return True


def has_mod(root: Path, entry: Mapping | None = None) -> bool:
    """The plugin in folder *root* holds a mod, or cannot be looked into.
    *entry*: what its marketplace declared for it, as Claude Code recorded
    it at the install."""
    try:
        if not root.is_dir():
            return True
        manifest = _object(root / _MANIFEST) or {}
        default = _object(root / "hooks" / "hooks.json") or {}
        return ("modules" in manifest or "modules" in default
                or _declares(root, manifest.get("hooks"))
                or _declares(root, (entry or {}).get("hooks")))
    except (_Unreadable, OSError, ValueError, RecursionError):
        return True


def _names(root: Path) -> set[str]:
    """What Claude Code may call the plugin in *root*: the manifest's name
    and the folder's (either one false is harmless when it is the other)."""
    names = {root.name}
    try:
        name = (_object(root / _MANIFEST) or {}).get("name")
        if isinstance(name, str) and name:
            names.add(name)
    except _Unreadable:
        log.warning("cannot read the manifest of the plugin in %s: it is switched off "
                    "by its folder's name", root)
    return names


#: The kinds of marketplace that are files on this machine: added as a
#: folder (``claude plugin marketplace add <folder>``) or as its
#: ``marketplace.json`` file. Claude Code reads a plugin of such a
#: marketplace from that folder, not from the copy it made at the install
#: (its mod reference says so; measured with 2.1.358, release harness
#: test_79 and test_81: a module put there after the install ran a command
#: aipager refused, also for an install record without ``relativeSource``).
_LOCAL_SOURCES = ("directory", "file")


def _folder_sources(home: Path) -> dict[str, tuple[Path, Path] | None] | None:
    """The marketplaces of *home* that are files on this machine, by name:
    their folder (``installLocation``) and their ``marketplace.json``;
    None for one whose folder is not an absolute path. None for all of them
    when the list is there and cannot be read."""
    try:
        data = _object(home / "known_marketplaces.json") or {}
    except _Unreadable:
        log.warning("cannot read Claude Code's list of marketplaces in %s: every "
                    "installed plugin counts as a mod", home)
        return None
    out: dict[str, tuple[Path, Path] | None] = {}
    for name, rec in data.items():
        source = rec.get("source") if isinstance(rec, dict) else None
        where = rec.get("installLocation") if isinstance(rec, dict) else None
        if not (isinstance(source, dict) and source.get("source") in _LOCAL_SOURCES):
            continue
        if not (isinstance(where, str) and os.path.isabs(where)):
            # Never written so by Claude Code (measured: always absolute);
            # where it would read from is not known: counts as a mod.
            out[name] = None
            continue
        listing = source.get("path") if source.get("source") == "file" else None
        if not (isinstance(listing, str) and os.path.isabs(listing)):
            listing = os.path.join(where, ".claude-plugin", "marketplace.json")
        out[name] = (Path(where), Path(listing))
    return out


def _listed_source(data: Mapping, plugin: str) -> str | None:
    """Where in its marketplace's folder the marketplace file (its object
    *data*) puts the plugin named *plugin* now, as a relative path, or None.

    Measured with 2.1.358 (release harness test_82): a source ``./x`` is
    relative to the marketplace's folder, also when ``metadata.pluginRoot``
    is set; a bare name ``x`` is relative to ``metadata.pluginRoot`` (and
    without one Claude Code refuses the install). An absolute path and an
    object source of a kind Claude Code does not know are refused at the
    install; an object source (git, a URL) runs the installed copy."""
    plugins = data.get("plugins")
    for item in plugins if isinstance(plugins, list) else ():
        if not (isinstance(item, dict) and item.get("name") == plugin):
            continue
        source = item.get("source")
        if not isinstance(source, str) or not source or os.path.isabs(source):
            return None
        if source.startswith("./"):
            return source
        meta = data.get("metadata")
        root = meta.get("pluginRoot") if isinstance(meta, dict) else None
        if isinstance(root, str) and root and not os.path.isabs(root):
            return os.path.join(root, source)
        return None
    return None


def _roots(home: Path, key: str, rec: dict,
           sources: Mapping[str, tuple[Path, Path] | None] | None,
           listings: dict[Path, Mapping | None]) -> list[Path] | None:
    """The folders Claude Code may read the installed plugin *key* from:
    its installed copy, and for a marketplace that is a folder or a file
    here the plugin's folder there (only when it is a folder: one that is
    gone leaves the copy). That folder is named by the install record's
    ``relativeSource`` (an older install has none) and by the marketplace
    file's entry now; both are looked at, since the entry may have moved
    after the install. *listings*: the marketplace files read so far (None:
    one that cannot be read). None when the folder cannot be known."""
    if sources is None:
        return None
    out = []
    path = rec.get("installPath")
    if isinstance(path, str) and os.path.isabs(path):
        out.append(Path(path))
    plugin, _, market = key.rpartition("@")
    if market not in sources:
        return out
    if sources[market] is None:
        return None
    folder, listing = sources[market]
    entry = rec.get("entryDeclarations")
    recorded = entry.get("relativeSource") if isinstance(entry, dict) else None
    if listing not in listings:
        try:
            listings[listing] = _object(listing) or {}
        except _Unreadable:
            listings[listing] = None
    data = listings[listing]
    if data is None and not isinstance(recorded, str):
        return None
    for rel in (recorded, _listed_source(data or {}, plugin)):
        if isinstance(rel, str):
            where = Path(os.path.normpath(folder / rel))
            if where not in out and where.is_dir():
                out.append(where)
    return out


def _installed(plugin_folders: Iterable[Path]) -> dict[str, bool]:
    """Every installed plugin's id, and whether it holds a mod."""
    out: dict[str, bool] = {}
    for home in plugin_folders:
        try:
            data = _object(home / "installed_plugins.json")
        except _Unreadable:
            log.warning("cannot read Claude Code's list of installed plugins in %s: "
                        "every enabled plugin counts as a mod", home)
            continue
        plugins = (data or {}).get("plugins")
        sources = _folder_sources(home) if plugins else {}
        listings: dict[Path, Mapping | None] = {}
        for key, records in (plugins.items() if isinstance(plugins, dict) else ()):
            for rec in records if isinstance(records, list) else [records]:
                if not isinstance(rec, dict):
                    out[key] = True
                    continue
                entry = rec.get("entryDeclarations")
                entry = entry if isinstance(entry, dict) else None
                roots = _roots(home, key, rec, sources, listings)
                path = rec.get("installPath")
                mod = (not roots or not isinstance(path, str) or not os.path.isabs(path)
                       or any(has_mod(r, entry) for r in roots))
                out[key] = out.get(key, False) or mod
    return out


def _folders_up(cwd: str) -> list[Path]:
    """*cwd* and every folder above it, by its real path, as Claude Code
    goes."""
    real = Path(os.path.realpath(cwd))
    return [real, *real.parents]


def _skills_plugins(skills: Path) -> set[str]:
    """The names of the plugins with a mod in a ``skills`` folder. Each
    entry is looked at by itself: one nobody can read (a link to itself, a
    folder with no rights) counts as a mod and hides none of the others."""
    try:
        entries = [Path(e.path) for e in os.scandir(skills)]
    except (FileNotFoundError, NotADirectoryError):
        return set()
    except OSError:
        # Claude Code runs as the same user: it cannot list it either.
        log.warning("cannot look for mods in %s", skills, exc_info=True)
        return set()
    out: set[str] = set()
    for root in entries:
        try:
            if not stat.S_ISDIR(os.stat(root).st_mode):
                continue
            plugin = any(name in (".claude-plugin", "hooks") for name in os.listdir(root))
        except FileNotFoundError:
            continue  # a link to nothing
        except OSError:
            plugin = True
        if plugin and has_mod(root):
            out |= _names(root)
    return out


def _plugin_dirs(args: Sequence[str]) -> list[str]:
    """The folders ``--plugin-dir`` names in *args*, before ``--``."""
    out: list[str] = []
    args = list(args)
    for i, arg in enumerate(args):
        if arg == "--":
            break
        if arg == PLUGIN_DIR_FLAG and i + 1 < len(args):
            out.append(args[i + 1])
        elif arg.startswith(PLUGIN_DIR_FLAG + "="):
            out.append(arg[len(PLUGIN_DIR_FLAG) + 1:])
    return out


def switched_off(settings: Iterable[Mapping], config_homes: Sequence[Path], *,
                 cwd: str, args: Sequence[str] = (), plugin_dirs: str = "",
                 plugin_folder: str = "") -> dict[str, bool]:
    """``enabledPlugins`` for a launch in *cwd* that must run no mod: every
    plugin that holds one, or that a file of *settings* (each a Claude Code
    settings object) enables and nobody can look into, as ``false``. Claude
    Code's built-in ones are left alone. *plugin_dirs* and *plugin_folder*:
    what the launch gives ``CLAUDE_CODE_PLUGIN_DIRS`` and
    ``CLAUDE_CODE_PLUGIN_CACHE_DIR`` (where the installed ones are kept)."""
    folders = [h / "plugins" for h in config_homes]
    if plugin_folder:
        folders.append(Path(os.path.join(cwd, plugin_folder)))
    installed = _installed(folders)
    off = {key for key, mod in installed.items() if mod}
    # A repository's root can enable plugins for its subfolders.
    above = [_object_or_empty(p / ".claude" / name) for p in _folders_up(cwd)
             for name in ("settings.json", "settings.local.json")]
    for layer in [*settings, *above]:
        enabled = layer.get("enabledPlugins")
        for key, value in (enabled.items() if isinstance(enabled, Mapping) else ()):
            if value is not False and key not in installed:
                off.add(key)
    for skills in dict.fromkeys((*(h / "skills" for h in config_homes),
                                 *(p / ".claude" / "skills" for p in _folders_up(cwd)))):
        off |= {name + SKILLS_DIR for name in _skills_plugins(skills)}
    for value in [*_plugin_dirs(args), *filter(None, plugin_dirs.split(os.pathsep))]:
        root = Path(os.path.join(cwd, os.path.expanduser(value)))
        if has_mod(root):
            off |= {name + INLINE for name in _names(root)}
    return {key: False for key in sorted(off)
            if key in installed or not key.endswith(BUILTIN)}
