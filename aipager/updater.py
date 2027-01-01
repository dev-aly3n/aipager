"""Implementation of `aipager update` / `aipager uninstall`.

Which installer owns the running aipager (uv tool, pipx, Homebrew, or a
user-owned pip venv) is decided by :mod:`aipager.install_source` from the
running interpreter itself, and every command comes from its one
installer table with an absolute binary path — so this works from a
non-interactive ssh shell or a systemd unit whose PATH lacks
``~/.local/bin``. Every spawn goes through
:func:`aipager.self_update.run_command` (argv lists, a timeout, never a
shell).

Upgrading replaces files under the running venv. This CLI process exits
right after, but a running daemon does NOT have its modules in memory —
it imports lazily on hot paths — so ``aipager update`` prints how to
restart it and never restarts anything itself. ``/update`` in Telegram
does the restart safely.
"""

from __future__ import annotations

import platform
import shlex
from dataclasses import replace
from pathlib import Path

from rich.markup import escape as rich_escape

from aipager import root_rule as _root_rule
from aipager._test_guard import check_write
from aipager.errors import friendly_error, friendly_warn
from aipager.install_source import _EXTRA_PACKAGES  # noqa: F401  (re-export)
from aipager.ui import console, ok as ui_ok


# ---------------------------------------------------------------------------
# Installer detection
# ---------------------------------------------------------------------------

def _has_binary(name: str) -> bool:
    """*name* is a program found through a full PATH entry (roadmap 8.169)."""
    from aipager import programs
    return programs.find(name) is not None


def _detect_installer() -> str | None:
    """``"uv"|"pipx"|"brew"|"pip"`` for the install that owns THIS
    interpreter, or None when it is not upgradable from here."""
    from aipager import install_source
    return install_source.installer_kind()


# ---------------------------------------------------------------------------
# `aipager update`
# ---------------------------------------------------------------------------

def cmd_update(_args=None) -> int:
    """Upgrade aipager via the installer that owns the running interpreter.

    0 on success or when already current; 1 on a refused install, a
    missing installer binary, a busy lock, a failure or a timeout. Never
    restarts anything.
    """
    from aipager import install_source, self_update

    source = install_source.detect_install_source()
    if not source.upgradable:
        friendly_error(
            f"can't update this install: {source.reason}.",
            "",
            f"  Install: {source.describe()}",
        )
        return 1
    argv = install_source.upgrade_argv(source)
    if argv is None:
        friendly_error(
            f"could not find `{source.kind}`, which owns this aipager.",
            "",
            "  Searched: " + install_source.augmented_path(),
        )
        return 1

    lock = self_update.UpdateLock()
    if not lock.try_acquire():
        friendly_error(
            "another update is already running (the daemon's /update or a "
            "second `aipager update`). Try again when it finishes."
        )
        return 1
    try:
        running = self_update.running_version()
        console.print(
            f"[step]→[/step] upgrading aipager via [path]{source.describe()}[/path]"
        )
        res = self_update.run_command(
            argv, timeout=self_update.UPGRADE_TIMEOUT_SECONDS,
            env=install_source.upgrade_env(source), capture=False,
        )
        if res.timed_out:
            friendly_error(
                f"the upgrade timed out after {self_update.UPGRADE_TIMEOUT_SECONDS}s "
                "and was stopped; the install may be partial.",
                "",
                "  Reinstall with: " + install_source.reinstall_hint(source.kind),
            )
            return 1
        if res.error:
            friendly_error(f"upgrade failed: {res.error}")
            return 1
        if res.returncode != 0:
            friendly_error(f"upgrade failed (exit {res.returncode}).")
            return 1
        new, importable, err = self_update.probe_installed_version(source.python)
        if not importable:
            friendly_error(
                "the upgrade finished but the new version fails to import.",
                (f"  {self_update.redacted_tail(err)}"
                 if err else ""),
                "  Reinstall with: " + install_source.reinstall_hint(source.kind),
            )
            return 1
        if new == running:
            ui_ok(f"already at {running}")
            if source.origin == "local":
                console.print(
                    f"  [muted]This install upgrades from the local path "
                    f"{source.origin_detail}, which has the same version.[/muted]"
                )
            return 0
        ui_ok(f"aipager {running} → {new}")
        for line in self_update.cli_restart_instruction():
            console.print(f"  {line}")
        return 0
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# `aipager uninstall`
# ---------------------------------------------------------------------------

# Per-user paths to clean up. (Daemon socket + per-session sockets in /tmp
# are handled separately because they have wildcards.)
_USER_PATHS_TO_REMOVE = [
    Path.home() / ".config" / "aipager",
    Path.home() / ".claude" / "aipager-sessions.json",
    # The Mini App tunnel's record, log and stderr file
    # (aipager.miniapp.tunnel_manager), and its state for doctor
    # (aipager.miniapp.tunnel_state).
    Path.home() / ".claude" / "aipager-tunnel.json",
    Path.home() / ".claude" / "aipager-cloudflared.log",
    Path.home() / ".claude" / "aipager-cloudflared.err",
    Path.home() / ".local" / "state" / "aipager" / "tunnel-status.json",
    # What prompts Claude scheduled may do (policy_snapshot.schedules_root):
    # rights, not data worth keeping.
    Path.home() / ".local" / "state" / "aipager" / "schedules",
]

_MACOS_PATHS_TO_REMOVE = [
    Path.home() / "Library" / "LaunchAgents" / "com.aipager.daemon.plist",
    Path.home() / "Library" / "Logs" / "aipager.log",
]

# What uninstall keeps on purpose (roadmap 8.114): aipager's data, so a
# reinstall picks up where it left off. Named before and after the
# uninstall, with how to remove it by hand. tests/test_uninstall_paths.py
# fails when aipager gains a home path that is neither removed above nor
# named here.
_USER_PATHS_KEPT = [
    (Path.home() / ".local" / "share" / "aipager",
     "session folders, downloaded helpers, lock and marker files"),
    (Path.home() / ".local" / "state" / "aipager", "problem report records"),
    (Path.home() / ".claude" / "aipager-audit.jsonl",
     "the log of permission answers"),
    (Path.home() / ".claude" / "aipager-flood-state.json",
     "Telegram rate-limit history"),
    (Path.home() / ".claude" / "aipager-pending-users.json",
     "people who tried the bot without access"),
    (Path.home() / "aipager-users", _root_rule.USERS_KEPT),
]


def _kept_paths() -> list[tuple[Path, str]]:
    """The kept paths that exist on this machine, with what each holds."""
    return [(p, what) for p, what in _USER_PATHS_KEPT if p.exists()]


def _stop_daemon() -> None:
    """Best-effort: stop a running daemon before uninstalling."""
    # Remove the service unit FIRST, in-process.
    #
    # This used to shell out to `sys.executable -m aipager.cli service
    # uninstall`, which cannot work: `aipager.cli` is a package with no
    # __main__.py, so the interpreter exits with "cannot be directly
    # executed" every single time. With capture_output=True and
    # check=False that failure was invisible, so every Linux uninstall
    # silently left an enabled Restart=always unit behind pointing at a
    # binary that was about to be deleted. systemd then retried it every
    # RestartSec seconds forever — the unit sets StartLimitIntervalSec=0,
    # which disables the start limiter that would otherwise give up.
    # Calling the handler directly also drops the assumption that
    # sys.executable can even import aipager.
    try:
        import argparse

        from aipager.service import cmd_service
        cmd_service(argparse.Namespace(service_cmd="uninstall"))
    except Exception:
        pass
    # Belt and braces: also kill any foreground daemon. Only a pkill found
    # through a full PATH entry (roadmap 8.169): uninstall runs in whatever
    # folder the person stands in.
    from aipager import programs
    pkill = programs.find("pkill") if _has_binary("pkill") else None
    if pkill:
        from aipager import self_update
        from aipager.daemon_secrets import tool_env
        self_update.run_command([pkill, "-f", "aipager start"], timeout=10, env=tool_env())


def _remove_path(path: Path) -> bool:
    """Remove a file or directory tree. Return True if something was removed."""
    if not path.exists() and not path.is_symlink():
        return False
    check_write(path)
    try:
        if path.is_dir() and not path.is_symlink():
            import shutil as _shutil
            _shutil.rmtree(path)
        else:
            path.unlink()
        return True
    except OSError as e:
        friendly_warn(f"could not remove {path}: {e}")
        return False


def _unlink_quietly(path: Path) -> None:
    """Unlink ``path`` if present, swallowing every OSError.

    ``missing_ok=True`` covers only ``FileNotFoundError``; a path owned
    by another user (or on a read-only mount) raises other ``OSError``
    subtypes that must not abort a best-effort uninstall.
    """
    check_write(path)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _remove_tmp_sockets() -> None:
    """Remove the daemon control socket and this user's session files in
    /tmp (``own_files.FAMILY``) — best-effort.

    The control socket moved off /tmp to $XDG_RUNTIME_DIR, so this reads
    ``config.SOCKET_PATH`` rather than hardcoding a path that uninstall
    would clean while the real socket survived. The literal
    ``/tmp/aipager.sock`` is still removed afterwards: an install that
    predates the move leaves one there, and uninstall is exactly when it
    should go.

    ``missing_ok=True`` only suppresses ``FileNotFoundError``, so both
    unlinks still go through ``_unlink_quietly``: /tmp is world-writable
    and the literal path is not namespaced per user, so a ``sudo``-era
    leftover owned by root — or another OS user's socket — raises
    ``PermissionError`` rather than being absent. Uninstall promises
    best-effort cleanup and must not abort partway through on one
    stubborn path.

    Imported locally — ``config`` reads the environment at import time,
    and updater is reachable from cold CLI paths that must not pay that
    cost just to print a help string.
    """
    from aipager import instance, own_files
    from aipager.config import SOCKET_PATH

    _unlink_quietly(Path(SOCKET_PATH))
    runtime_dir = instance.runtime_tmp_dir()
    # The legacy /tmp socket belongs to the normal install only; an
    # isolated instance must never touch another daemon's files.
    if instance.instance_dir() is None and str(SOCKET_PATH) != "/tmp/aipager.sock":
        # Runs on every uninstall where the socket has moved (i.e. any
        # host with $XDG_RUNTIME_DIR set), not only when a genuine
        # pre-move leftover exists — it is a no-op when there is none.
        _unlink_quietly(Path("/tmp/aipager.sock"))
    # Only this user's: another account's aipager keeps its own there, and
    # uninstall can run as root.
    own_files.remove_family(Path(runtime_dir))


def _uninstall_binary(installer: str | None) -> int:
    from aipager import install_source, self_update

    cmd = install_source.uninstall_argv(installer)
    if cmd is None:
        return 0  # nothing to do
    console.print(f"[step]→[/step] uninstalling aipager via [path]{installer}[/path]")
    res = self_update.run_command(cmd, timeout=300,
                                  env=install_source.spawn_env(), capture=False)
    if res.error or res.returncode is None:
        friendly_warn(f"binary uninstall failed: {res.error or 'timed out'}")
        return 1
    return res.returncode


def _settings_by_hand(plan) -> tuple[str, str]:
    """The warning for a Claude Code settings file uninstall leaves as it
    is (roadmap 8.119): what happened, and what to remove by hand."""
    return (rich_escape(f"{plan.path} is left as it is: {plan.problem}."),
            "  Remove the hooks that run aipager-hook and the statusLine that "
            "runs aipager-statusline from it by hand.")


def _settings_left(plan) -> tuple[str, ...]:
    """The warning for commands in Claude Code's settings that still
    mention aipager's programs after uninstall (a user's own wrapper):
    they are never removed, only named."""
    return (rich_escape(f"{plan.path} still runs these after the uninstall:"),
            *(f"  {rich_escape(c)}" for c in plan.left),
            "  If they run aipager-hook or aipager-statusline through a script of "
            "yours, remove them by hand.")


def cmd_uninstall(args=None) -> int:
    """Stop the daemon, remove user state, uninstall the binary."""
    from aipager.wizard import settings_patch

    force = bool(getattr(args, "force", False))

    is_macos = platform.system() == "Darwin"
    installer = _detect_installer()

    console.print("[title]This will remove:[/title]")
    console.print(f"  • aipager binary ({installer or 'no installer detected'})")
    for p in _USER_PATHS_TO_REMOVE:
        console.print(f"  • [path]{p}[/path]")
    console.print("  • the daemon control socket and the session files in the temp folder")
    if is_macos:
        for p in _MACOS_PATHS_TO_REMOVE:
            console.print(f"  • [path]{p}[/path]")
    # The settings file the daemon's sessions read, and ~/.claude's if that
    # is another one (an earlier install, or CLAUDE_CONFIG_DIR set later).
    from aipager import claude_paths, daemon_secrets
    settings_files = claude_paths.hook_settings_candidates(daemon_secrets.build_session_env())
    unpatches = [settings_patch.plan_unpatch(path) for path in settings_files]
    for unpatch in unpatches:
        if unpatch.new_text is not None:
            console.print(f"  • {settings_patch.unpatch_summary(unpatch)} in "
                          f"[path]{rich_escape(str(unpatch.path))}[/path] "
                          "(your other settings there stay)", soft_wrap=True)
    console.print()
    kept = _kept_paths()
    if kept:
        console.print("[title]Kept, so a reinstall picks up where you left off:[/title]")
        for p, what in kept:
            # soft_wrap: a long path is never split into two lines.
            console.print(f"  • [path]{rich_escape(str(p))}[/path] [muted]({what})[/muted]",
                          soft_wrap=True)
        console.print()
    console.print("[muted]Not touched: your Telegram bot, the rest of Claude "
                  "Code's settings.json, and any[/muted]")
    console.print("[muted]                settings.json.bak.* "
                  "backups.[/muted]")
    console.print()
    for unpatch in unpatches:
        if unpatch.problem:
            friendly_warn(*_settings_by_hand(unpatch))
        if unpatch.left:
            friendly_warn(*_settings_left(unpatch))

    if not force:
        # Only when actually prompting — `uninstall -y` must keep working
        # from a script, which is the whole point of that flag.
        from aipager.errors import require_interactive
        require_interactive()
        answer = input("Continue? [y/N]: ").strip().lower()
        if answer not in ("y", "yes"):
            return 0

    # 1. Stop daemon
    _stop_daemon()
    # 1b. A Mini App tunnel a restart kept, or a crash left, for the next
    # daemon: there is none now (its record and log are in the list above).
    from aipager.miniapp.tunnel_manager import kill_recorded_tunnel
    kill_recorded_tunnel()

    # 2. Remove user state
    from aipager.state import damaged_copies
    for path in _USER_PATHS_TO_REMOVE:
        # With the damaged session lists aipager kept beside the good one.
        for p in (path, *damaged_copies(path)):
            if _remove_path(p):
                ui_ok(f"removed [path]{p}[/path]")

    # 2b. aipager's hooks and statusLine in Claude Code's settings (roadmap
    # 8.119): left there, every session would run a program removed below.
    # After the stop: the daemon adds them again when it starts. Read again
    # here, in case the file changed while the question was open.
    for path in settings_files:
        unpatch = settings_patch.plan_unpatch(path)
        if unpatch.new_text is not None:
            try:
                backup = settings_patch.apply_unpatch(unpatch)
            except settings_patch.SettingsChanged as e:
                friendly_warn(*_settings_by_hand(replace(unpatch, problem=str(e))))
            except Exception as e:      # never stops the uninstall half way
                friendly_warn(*_settings_by_hand(replace(
                    unpatch, problem=f"writing it failed ({str(e) or type(e).__name__})")))
            else:
                ui_ok(f"removed {settings_patch.unpatch_summary(unpatch)} from "
                      f"[path]{rich_escape(str(unpatch.path))}[/path] (backup: {backup})")
                if unpatch.hooks:
                    # They load their hooks when they start.
                    console.print("  [muted]Claude Code sessions already open keep running "
                                  "them until you restart them.[/muted]")
        elif unpatch.problem:
            friendly_warn(*_settings_by_hand(unpatch))
        if unpatch.left:
            friendly_warn(*_settings_left(unpatch))

    # 3. Remove tmp sockets / statusline files
    _remove_tmp_sockets()
    ui_ok("cleaned up the sockets and session files")

    # 4. macOS service artifacts
    if is_macos:
        for p in _MACOS_PATHS_TO_REMOVE:
            if _remove_path(p):
                ui_ok(f"removed [path]{p}[/path]")

    # 5. Uninstall the binary itself (last — removes us from PATH)
    _uninstall_binary(installer)

    console.print()
    ui_ok("aipager uninstalled.")
    # Again: the daemon may have written a kept file as it stopped.
    kept = _kept_paths()
    if kept:
        console.print("  [muted]Your data is kept. To remove it too:[/muted]")
        command = "rm -rf " + " ".join(shlex.quote(str(p)) for p, _what in kept)
        # One line however long, so it copies as one command.
        console.print(f"  {rich_escape(command)}", soft_wrap=True)
    console.print(
        "  [muted]Want to reinstall? "
        "https://aipager.run/install (or `uv tool install aipager`)[/muted]"
    )
    return 0


# ---------------------------------------------------------------------------
# Install / reinstall with an optional extra (driven from Telegram for 5.3)
# ---------------------------------------------------------------------------

def install_extra_cmd(installer: str | None, extra: str) -> list[str] | None:
    """Build the command to (re)install aipager with an optional extra.

    For uv / pipx we go through the installer so the extra is recorded
    and survives a later ``aipager update``. For brew / pip / editable /
    unknown installs we fall back to installing the extra's packages
    directly into the daemon's Python interpreter — works uniformly
    across brew formulas, project venvs, ``pip --user`` and editable
    installs, at the cost that a future ``brew upgrade aipager`` may
    rebuild the formula's venv and require a re-install.

    Installer binaries are absolute when resolvable (bare otherwise).
    Built from :func:`aipager.install_source.extra_install_argv`, the one
    installer table. Returns ``None`` only for genuinely unsupported
    extras.
    """
    from aipager import install_source
    return install_source.extra_install_argv(installer, extra)


__all__ = ["cmd_update", "cmd_uninstall", "install_extra_cmd"]
