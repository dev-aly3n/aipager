"""Cross-platform daemon service installer.

Linux:  systemd-user unit at ``~/.config/systemd/user/aipager.service``.
        Managed via ``systemctl --user``.
macOS:  launchd plist at ``~/Library/LaunchAgents/com.aipager.daemon.plist``.
        Managed via ``launchctl``.

The unit/plist always points at the *absolute path* of the ``aipager``
console script (resolved via :func:`shutil.which`), so this works
identically for pipx, brew, and editable-venv installs.
"""

from __future__ import annotations

import argparse
import difflib
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from aipager._test_guard import check_write
from aipager.daemon_secrets import DAEMON_ENV_PATH, tool_env, without_own_settings
from aipager.errors import friendly_error, friendly_warn
from aipager.ui import console, ok, step

LINUX_UNIT_PATH = Path.home() / ".config" / "systemd" / "user" / "aipager.service"
MACOS_PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / "com.aipager.daemon.plist"
MACOS_LABEL = "com.aipager.daemon"
MACOS_LOG_PATH = Path.home() / "Library" / "Logs" / "aipager.log"

# Changes from the old template, each tied to a verified defect (see
# design):
#  - After=network-online.target dropped: verified `not-found` for user
#    units — a silent no-op.
#  - ExecStartPre=-/bin/rm -f /tmp/aipager.sock dropped: the socket moves
#    to %t/ (see config._default_socket_path), and the old line risked
#    deleting another OS user's socket.
#  - EnvironmentFile=-…/config.env → LoadCredential=: the old target is
#    renamed away by migrate.retire_v1() on first boot, and the secret
#    sat in the daemon's own environ (systemctl show, ps, journal).
#  - Restart=on-failure → always; StartLimitIntervalSec=0 moved into
#    [Unit] (systemd v229+; under [Service] it's `Unknown key name` and
#    silently keeps the default).
#  - Environment=PATH= added — see the inline comment below for why.
#  - KillMode=process added (roadmap 8.20): the default control-group mode
#    killed every daemon-launched session on each restart. The daemon's
#    self-update refuses to restart automatically until the live unit has it.
LINUX_UNIT_TEMPLATE = """\
[Unit]
Description=AIPager Telegram Bot Daemon
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart={aipager_bin} start
# PATH matters here for the agent's own Bash tool inside every session,
# not just for finding claude — do not delete this as "redundant".
Environment=PATH={resolved_path_value}
LoadCredential=claude_oauth:%h/.config/aipager/daemon.env
Restart=always
RestartSec=5
TimeoutStopSec=15
# Stop/restart signals the daemon ONLY, never the dtach sessions it launched
# (they share this cgroup). Without it every `/update` restart, `service
# stop` or `systemctl --user restart` killed those sessions (roadmap 8.20).
KillMode=process
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""

MACOS_PLIST_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{aipager_bin}</string>
        <string>start</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HOME</key>
        <string>{home}</string>
    </dict>
    <key>WorkingDirectory</key>
    <string>{home}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{log_path}</string>
    <key>StandardErrorPath</key>
    <string>{log_path}</string>
</dict>
</plist>
"""


def _platform() -> str:
    s = platform.system().lower()
    if s == "linux":
        return "linux"
    if s == "darwin":
        return "macos"
    return s


def _is_exe(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _resolve_aipager_bin() -> str:
    """The absolute path of the ``aipager`` console script for the unit.

    PATH first. A non-interactive caller — a ``systemd-run`` timer, cron,
    the daemon's own restart helper — usually has no ``~/.local/bin`` on
    PATH (roadmap 8.38), so fall back to the script actually running
    (``argv[0]``), the pipx/uv default ``~/.local/bin/aipager``, and the
    script beside the running interpreter, in that order. ``argv[0]`` is
    kept unresolved so a pipx symlink stays the path the unit names.
    """
    p = shutil.which("aipager")
    if p:
        return p
    argv0 = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    candidates = []
    if argv0 is not None and argv0.name == "aipager":
        candidates.append(argv0 if argv0.is_absolute() else Path.cwd() / argv0)
    candidates.append(Path.home() / ".local" / "bin" / "aipager")
    candidates.append(Path(sys.executable).parent / "aipager")
    for cand in candidates:
        if _is_exe(cand):
            return str(cand)
    raise FileNotFoundError(
        "aipager not on PATH - install via pipx/brew/pip before running "
        "`aipager service install`"
    )


def _resolved_path_value() -> str:
    """The PATH to bake into the unit's ``Environment=PATH=``.

    Baked at ``aipager service install`` time from the installing
    interactive shell's own ``$PATH``, with ``~/.local/bin`` ensured
    first — systemd never sources shell startup files, so this is the
    one chance to carry over what ``~/.profile`` would otherwise have
    added. Directly targets the verified root cause: PATH and the
    OAuth token vanish together under a bare ``systemctl --user`` unit.
    """
    local_bin = str(Path.home() / ".local" / "bin")
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if local_bin in parts:
        parts.remove(local_bin)
    return os.pathsep.join([local_bin, *parts])


def _render_linux_unit() -> str:
    return LINUX_UNIT_TEMPLATE.format(
        aipager_bin=_resolve_aipager_bin(),
        resolved_path_value=_resolved_path_value(),
    )


def _render_macos_plist() -> str:
    return MACOS_PLIST_TEMPLATE.format(
        aipager_bin=_resolve_aipager_bin(),
        label=MACOS_LABEL,
        home=str(Path.home()),
        log_path=str(MACOS_LOG_PATH),
    )


def _run(cmd: list[str], *, capture: bool = True,
         check: bool = False) -> tuple[int, str, str]:
    """Run ``cmd`` returning (returncode, stdout, stderr).

    When the binary is not found, returns ``(127, "", "<bin>: not found")``
    so the caller can decide how to surface the error rather than getting
    a traceback. Use ``capture=False`` for commands whose live output
    must reach the terminal (e.g., journalctl -f).
    """
    try:
        if capture:
            r = subprocess.run(cmd, capture_output=True, text=True, check=check,
                               env=tool_env())
            return r.returncode, r.stdout, r.stderr
        r = subprocess.run(cmd, check=check, env=tool_env())
        return r.returncode, "", ""
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found"


def _systemd_user_available() -> tuple[bool, str]:
    """Return (available, reason) — False on container/WSL1/no-systemd."""
    if shutil.which("systemctl") is None:
        return False, "systemctl not on PATH"
    rc, out, err = _run(["systemctl", "--user", "is-system-running"])
    state = (out or err or "").strip()
    if rc == 127:
        return False, err
    # When systemd-user is fine we get one of: running, degraded, starting.
    # offline/unknown means user instance isn't really there.
    if state in ("offline", "unknown", ""):
        return False, state or "systemctl gave no answer"
    return True, state


def _backup_existing(path: Path) -> None:
    """If *path* exists, copy it aside with a timestamp suffix."""
    if not path.exists():
        return
    backup = path.with_name(f"{path.name}.bak.{int(time.time())}")
    check_write(backup)
    try:
        backup.write_text(path.read_text())
        console.print(
            f"  [muted]• backed up existing {path.name} → {backup.name}[/muted]"
        )
    except OSError as e:
        friendly_warn(f"could not back up {path}: {e}")


_TOKEN_KEYS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")


def _extract_token_line(path: Path) -> str | None:
    """Best-effort scan of an env-file-shaped file for the first
    ``CLAUDE_CODE_OAUTH_TOKEN=`` or ``ANTHROPIC_API_KEY=`` line. Returns
    the raw ``KEY=VALUE`` line verbatim, or ``None``."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in _TOKEN_KEYS:
            return stripped
    return None


def _write_daemon_env(content: str) -> None:
    check_write(DAEMON_ENV_PATH)
    DAEMON_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    DAEMON_ENV_PATH.write_text(content, encoding="utf-8")
    try:
        os.chmod(DAEMON_ENV_PATH, 0o600)
    except OSError:
        pass


def _discover_token_via_login_shell() -> str | None:
    """Run ``$SHELL -l -i -c 'printenv CLAUDE_CODE_OAUTH_TOKEN'`` once,
    with a timeout.

    Correct by construction for any rc-file shape a regex over
    ``~/.bashrc``/``~/.zshrc`` would miss (conditional exports,
    ``source``d fragments) or wrongly match (a commented-out stale
    token). Never raises — ``None`` on any failure.
    """
    shell = os.environ.get("SHELL") or "/bin/bash"
    try:
        r = subprocess.run(
            [shell, "-l", "-i", "-c", "printenv CLAUDE_CODE_OAUTH_TOKEN"],
            capture_output=True, text=True, timeout=10, env=without_own_settings(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    token = r.stdout.strip()
    return token or None


#: Where :func:`discover_daemon_credential` says a login-shell token came from.
LOGIN_SHELL_SOURCE = "your login shell"


def discover_daemon_credential() -> tuple[str, str] | None:
    """A credential line for ``daemon.env`` and where it came from, or
    ``None``: a ``CLAUDE_CODE_OAUTH_TOKEN=`` / ``ANTHROPIC_API_KEY=`` line
    from a legacy ``config.env`` (or its newest ``config.env.retired.*``
    copy), else ``CLAUDE_CODE_OAUTH_TOKEN`` from the login shell. The
    line holds the secret: callers write it and never print it."""
    from aipager.config import _XDG_CONFIG

    candidates: list[Path] = []
    if _XDG_CONFIG.exists():
        candidates.append(_XDG_CONFIG)
    candidates.extend(sorted(
        _XDG_CONFIG.parent.glob("config.env.retired.*"),
        key=lambda p: p.name, reverse=True,
    ))
    for candidate in candidates:
        line = _extract_token_line(candidate)
        if line:
            return line, candidate.name

    token = _discover_token_via_login_shell()
    if token:
        return f"CLAUDE_CODE_OAUTH_TOKEN={token}", LOGIN_SHELL_SOURCE
    return None


def add_daemon_credential(line: str, path: Path | None = None) -> None:
    """Append one credential line to ``daemon.env``, keeping every line
    already there (a later line wins when the file is read). Written
    owner-only from the first byte and renamed over the file
    (:func:`aipager.private_file.write_private`: a leftover or planted
    ``daemon.env.tmp`` is removed first, never written through, and
    nothing is left behind on a failure). A ``daemon.env`` that is a
    symlink becomes a regular file. Raises ``OSError`` or
    ``UnicodeDecodeError`` when the file cannot be read or written."""
    from aipager.private_file import write_private

    path = path or DAEMON_ENV_PATH
    try:
        existing = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    write_private(path, existing + line + "\n")


def ensure_daemon_env() -> Path:
    """Ensure ``daemon.env`` exists (mode 0600), even if empty.

    ``LoadCredential=`` has no soft-fail prefix, so a missing
    ``daemon.env`` would fail the unit to start — violating "never
    refuse to launch". This must therefore run before every unit
    install, unconditionally. Idempotent: a no-op once the file already
    exists, empty or not.

    Precedence: (a) copy a token line forward from a legacy
    ``config.env`` / the newest ``config.env.retired.*``; else (b) a
    one-shot login-shell probe; else (c) a zero-byte file.
    """
    if DAEMON_ENV_PATH.exists():
        return DAEMON_ENV_PATH

    found = discover_daemon_credential()
    if found is not None:
        line, source = found
        _write_daemon_env(line + "\n")
        if source == LOGIN_SHELL_SOURCE:
            ok("discovered CLAUDE_CODE_OAUTH_TOKEN from your login shell → daemon.env")
        else:
            ok(f"copied a token forward from {source} → daemon.env")
        return DAEMON_ENV_PATH

    _write_daemon_env("")
    friendly_warn(
        "No Claude credential found - wrote an empty daemon.env.",
        "  If sessions can't authenticate once the service starts, add a",
        "  CLAUDE_CODE_OAUTH_TOKEN=... or ANTHROPIC_API_KEY=... line to",
        f"  {DAEMON_ENV_PATH}, or run `aipager doctor --fix`.",
    )
    return DAEMON_ENV_PATH


_ENVIRONMENT_FILE_RE = re.compile(r"^EnvironmentFile=-?(?P<path>.+)$", re.MULTILINE)


def _migrate_token_from_old_unit(existing_unit_text: str) -> None:
    """Best-effort: if the unit being replaced points at an old-style
    ``EnvironmentFile=`` holding a token, and ``daemon.env`` doesn't
    exist yet, copy the token forward. Never touches the old file —
    that is exactly how a daemon on the old unit migrates to
    ``LoadCredential=``.
    """
    if DAEMON_ENV_PATH.exists():
        return
    m = _ENVIRONMENT_FILE_RE.search(existing_unit_text)
    if not m:
        return
    raw_path = m.group("path").strip().replace("%h", str(Path.home()))
    line = _extract_token_line(Path(raw_path))
    if line:
        _write_daemon_env(line + "\n")
        ok(f"copied a token forward from the previous unit's "
           f"EnvironmentFile= ({Path(raw_path).name}) → daemon.env")


def _install_linux(*, yes: bool = False) -> int:
    available, reason = _systemd_user_available()
    if not available:
        friendly_error(
            "systemd-user is not available on this machine.",
            f"  Detail: {reason}",
            "",
            "  This is normal in containers, WSL1, and minimal distros.",
            "  Run the daemon directly under tmux/screen/nohup instead:",
            "",
            "      aipager start",
        )
        return 2

    step("Installing aipager.service (systemd-user)")

    existing_text = LINUX_UNIT_PATH.read_text() if LINUX_UNIT_PATH.exists() else None
    if existing_text is not None:
        _migrate_token_from_old_unit(existing_text)
    ensure_daemon_env()

    rendered = _render_linux_unit()
    check_write(LINUX_UNIT_PATH)
    if existing_text is None:
        LINUX_UNIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        LINUX_UNIT_PATH.write_text(rendered)
        ok(f"wrote [path]{LINUX_UNIT_PATH}[/path]")
    elif existing_text == rendered:
        ok(f"{LINUX_UNIT_PATH} already up to date")
    else:
        if not yes:
            # Same reasoning as uninstall: `service install --yes` is the
            # scripted path and never reaches this prompt.
            from aipager.errors import require_interactive
            require_interactive()
            diff = "\n".join(difflib.unified_diff(
                existing_text.splitlines(), rendered.splitlines(),
                fromfile=str(LINUX_UNIT_PATH), tofile="(new)", lineterm="",
            ))
            console.print(diff)
            answer = input(
                f"Overwrite {LINUX_UNIT_PATH} with the changes above? [y/N]: "
            ).strip().lower()
            if answer not in ("y", "yes"):
                console.print(
                    "  [muted]left the existing unit unchanged[/muted]"
                )
                return 0
        _backup_existing(LINUX_UNIT_PATH)
        LINUX_UNIT_PATH.write_text(rendered)
        ok(f"wrote [path]{LINUX_UNIT_PATH}[/path]")

    rc, _out, err = _run(["systemctl", "--user", "daemon-reload"])
    if rc != 0:
        friendly_warn(f"systemctl daemon-reload returned {rc}",
                      f"  {err.strip()}")
    else:
        ok("systemctl daemon-reload")

    # `enable --now` only *starts* an inactive unit; it will not restart
    # one that is already running. On an upgrade that leaves the previous
    # process — old code, and under this feature the old /tmp socket path
    # — still serving while the freshly installed hook scripts resolve
    # $XDG_RUNTIME_DIR. Nothing errors: hook datagrams go to a socket
    # nobody holds, so every session hangs BUSY with no message anywhere,
    # which is precisely the failure this feature exists to remove.
    # Checked before enabling, since enabling is what would otherwise
    # mask it. macOS needs no equivalent: _install_macos boots the job
    # out and back in, genuinely replacing the process.
    _rc, active_out, _err = _run(["systemctl", "--user", "is-active",
                                  "aipager.service"])
    was_active = active_out.strip() == "active"

    rc, _out, err = _run(["systemctl", "--user", "enable", "--now",
                          "aipager.service"])
    if rc != 0:
        friendly_error(
            f"systemctl --user enable --now aipager.service failed "
            f"(exit {rc}).",
            f"  {err.strip()}" if err.strip() else "  (no stderr captured)",
        )
        return rc

    if was_active:
        rc, _out, err = _run(["systemctl", "--user", "restart",
                              "aipager.service"])
        if rc != 0:
            friendly_error(
                f"systemctl --user restart aipager.service failed "
                f"(exit {rc}).",
                f"  {err.strip()}" if err.strip() else "  (no stderr captured)",
                "",
                "  The new unit is on disk but the OLD daemon is still "
                "running.",
                "  Restart it before using aipager:",
                "      systemctl --user restart aipager.service",
            )
            return rc
        ok("restarted to pick up the new unit")
    else:
        ok("enabled and started")
    _check_linger()
    _post_install_probe()
    console.print()
    console.print("  [muted]status:[/muted]  systemctl --user status aipager")
    console.print("  [muted]logs:[/muted]    journalctl --user -u aipager -f")
    console.print("  [muted]stop:[/muted]    aipager service stop")
    return 0


def _check_linger() -> None:
    if shutil.which("loginctl") is None:
        return
    user = os.environ.get("USER", "")
    if not user:
        return
    rc, out, _err = _run(["loginctl", "show-user", user,
                          "--property=Linger"])
    if rc != 0:
        return
    if "Linger=no" in out:
        friendly_warn(
            "Your systemd-user session will end at logout (Linger=no).",
            "  To keep aipager running across logouts, run once:",
            f"      loginctl enable-linger {user}",
        )


def _post_install_probe() -> None:
    """Wait a beat, then ping the socket to confirm the daemon came up."""
    from aipager.doctor import check_daemon, FAIL
    time.sleep(2)
    result = check_daemon()
    if result.status == FAIL:
        friendly_warn(
            "daemon didn't come up within 2s.",
            "  Check the logs with `aipager service logs`.",
        )


def _install_macos(*, yes: bool = False) -> int:
    if shutil.which("launchctl") is None:
        friendly_error(
            "launchctl not on PATH - this doesn't look like macOS.",
            "  Run `aipager start` under tmux/screen instead.",
        )
        return 2

    step("Installing aipager (launchd)")
    # launchd has no LoadCredential= equivalent — the daemon reads
    # daemon.env directly (aipager.daemon_secrets), so there's no hard
    # "must exist" requirement here the way there is on Linux. Still
    # seeded for consistency: a plist install gets the same
    # discover-or-empty behaviour as a unit install. `yes` is accepted
    # for a uniform cmd_service() call signature; macOS has no
    # diff-and-ask prompt to skip.
    ensure_daemon_env()
    check_write(MACOS_PLIST_PATH)
    check_write(MACOS_LOG_PATH)
    MACOS_PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MACOS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _backup_existing(MACOS_PLIST_PATH)
    MACOS_PLIST_PATH.write_text(_render_macos_plist())
    ok(f"wrote [path]{MACOS_PLIST_PATH}[/path]")
    domain = f"gui/{os.getuid()}"
    # bootstrap is idempotent if we bootout first
    _run(["launchctl", "bootout", f"{domain}/{MACOS_LABEL}"])
    rc, _out, err = _run(["launchctl", "bootstrap", domain,
                          str(MACOS_PLIST_PATH)])
    if rc != 0:
        friendly_error(
            f"launchctl bootstrap failed (exit {rc}).",
            f"  {err.strip()}" if err.strip() else "  (no stderr captured)",
            "",
            "  Common causes: existing plist with mismatched label, SIP",
            "  restrictions, or a syntax error in the rendered plist.",
        )
        return rc
    _run(["launchctl", "kickstart", f"{domain}/{MACOS_LABEL}"])
    ok("loaded and started")
    _post_install_probe()
    console.print()
    console.print(
        f"  [muted]status:[/muted]  launchctl print {domain}/{MACOS_LABEL}"
    )
    console.print(f"  [muted]logs:[/muted]    tail -f {MACOS_LOG_PATH}")
    console.print("  [muted]stop:[/muted]    aipager service stop")
    return 0


def _require_installed_linux() -> bool:
    if LINUX_UNIT_PATH.exists():
        return True
    friendly_error(
        "aipager service isn't installed.",
        f"  {LINUX_UNIT_PATH} doesn't exist.",
        "",
        "  Install it once:",
        "      aipager service install",
    )
    return False


def _require_installed_macos() -> bool:
    if MACOS_PLIST_PATH.exists():
        return True
    friendly_error(
        "aipager service isn't installed.",
        f"  {MACOS_PLIST_PATH} doesn't exist.",
        "",
        "  Install it once:",
        "      aipager service install",
    )
    return False


def _start_linux() -> int:
    if not _require_installed_linux():
        return 2
    rc, _out, err = _run(["systemctl", "--user", "start", "aipager.service"])
    if rc != 0 and err.strip():
        print(err.rstrip())
    return rc


def _start_macos() -> int:
    if not _require_installed_macos():
        return 2
    rc, _out, err = _run(["launchctl", "kickstart",
                          f"gui/{os.getuid()}/{MACOS_LABEL}"])
    if rc != 0 and err.strip():
        print(err.rstrip())
    return rc


def _stop_linux() -> int:
    if not _require_installed_linux():
        return 2
    rc, _out, err = _run(["systemctl", "--user", "stop", "aipager.service"])
    if rc != 0 and err.strip():
        print(err.rstrip())
    return rc


def _stop_macos() -> int:
    if not _require_installed_macos():
        return 2
    rc, _out, err = _run(["launchctl", "kill", "TERM",
                          f"gui/{os.getuid()}/{MACOS_LABEL}"])
    if rc != 0 and err.strip():
        print(err.rstrip())
    return rc


def _status_linux() -> int:
    if not _require_installed_linux():
        return 2
    return _run(["systemctl", "--user", "status", "aipager.service"],
                capture=False)[0]


def _status_macos() -> int:
    if not _require_installed_macos():
        return 2
    return _run(["launchctl", "print", f"gui/{os.getuid()}/{MACOS_LABEL}"],
                capture=False)[0]


def _no_log_source() -> int:
    """Friendly error when no daemon log source is reachable.

    Surfaced when the user runs `aipager logs` (or `aipager service
    logs`) but no service unit / plist is installed — meaning the
    daemon is either not running or running in foreground without an
    output redirect.
    """
    friendly_error(
        "No daemon log source found.",
        "  aipager writes logs to journald (Linux) or",
        "  ~/Library/Logs/aipager.log (macOS) only when installed as a service.",
        "",
        "  Either:",
        "      aipager service install            # logs flow to journald / launchd",
        "      aipager start > ~/aipager.log 2>&1 &   # redirect manually",
        "",
        "  Then:  tail -f ~/aipager.log",
    )
    return 2


def _logs_linux(*, follow: bool = True, lines: int = 10) -> int:
    if not LINUX_UNIT_PATH.exists():
        return _no_log_source()
    cmd = ["journalctl", "--user", "-u", "aipager.service", "-n", str(lines)]
    if follow:
        cmd.append("--follow")
    return _run(cmd, capture=False)[0]


def _logs_macos(*, follow: bool = True, lines: int = 10) -> int:
    if not MACOS_PLIST_PATH.exists() and not MACOS_LOG_PATH.exists():
        return _no_log_source()
    cmd = ["tail", "-n", str(lines)]
    if follow:
        cmd.append("-f")
    cmd.append(str(MACOS_LOG_PATH))
    return _run(cmd, capture=False)[0]


def cmd_logs(*, follow: bool = True, lines: int = 10) -> int:
    """Tail daemon logs from journald (Linux) or launchd log (macOS).

    Shared implementation behind both `aipager logs` and
    `aipager service logs`. Defaults mirror what users muscle-memorize
    from journalctl / tail (-n 10, --follow). The top-level
    `aipager logs` subcommand exposes `-n N` and `-f` for explicit
    control.
    """
    plat = _platform()
    if plat == "linux":
        return _logs_linux(follow=follow, lines=lines)
    if plat == "macos":
        return _logs_macos(follow=follow, lines=lines)
    friendly_error(
        f"`aipager logs` is not supported on {plat}.",
        "  Run `aipager start` and redirect output yourself instead.",
    )
    return 1


def _uninstall_linux() -> int:
    _run(["systemctl", "--user", "disable", "--now", "aipager.service"])
    check_write(LINUX_UNIT_PATH)
    LINUX_UNIT_PATH.unlink(missing_ok=True)
    _run(["systemctl", "--user", "daemon-reload"])
    ok(f"removed [path]{LINUX_UNIT_PATH}[/path]")
    return 0


def _uninstall_macos() -> int:
    _run(["launchctl", "bootout", f"gui/{os.getuid()}/{MACOS_LABEL}"])
    check_write(MACOS_PLIST_PATH)
    MACOS_PLIST_PATH.unlink(missing_ok=True)
    ok(f"removed [path]{MACOS_PLIST_PATH}[/path]")
    return 0


_DISPATCH = {
    "linux": {
        "install": _install_linux, "start": _start_linux, "stop": _stop_linux,
        "status": _status_linux, "logs": _logs_linux, "uninstall": _uninstall_linux,
    },
    "macos": {
        "install": _install_macos, "start": _start_macos, "stop": _stop_macos,
        "status": _status_macos, "logs": _logs_macos, "uninstall": _uninstall_macos,
    },
}


def _refused_in_instance() -> bool:
    """``True``, after saying why, when run from an isolated instance
    (``AIPAGER_INSTANCE_DIR``): the service is the main install's, so
    installing, starting or stopping it here would act on the main daemon."""
    from aipager.instance import instance_dir
    if instance_dir() is None:
        return False
    friendly_error(
        "`aipager service` manages the main install's background service, "
        "not this isolated instance (AIPAGER_INSTANCE_DIR is set).",
        "  Run this instance in the foreground with `aipager start`.",
    )
    return True


def install_service(*, yes: bool) -> int:
    """Install and start the service for this platform, with no config
    preflight: the caller has made sure ``aipager.yaml`` loads (``aipager
    setup`` checks the file on disk, because ``preflight.require_config``
    reads the import-time ``aipager.config`` snapshot, stale in a process
    that has just written the config). Returns the installer's exit code,
    1 on an unsupported platform or from an isolated instance."""
    if _refused_in_instance():
        return 1
    plat = _platform()
    if plat not in _DISPATCH:
        friendly_error(
            f"Unsupported platform: {plat}",
            "  Run `aipager start` under screen, tmux, or nohup.",
        )
        return 1
    return _DISPATCH[plat]["install"](yes=yes)


def unit_path() -> Path | None:
    """The service unit (Linux) or plist (macOS) path, read at call
    time; ``None`` on any other platform."""
    plat = _platform()
    if plat == "linux":
        return LINUX_UNIT_PATH
    if plat == "macos":
        return MACOS_PLIST_PATH
    return None


def cmd_service(args: argparse.Namespace) -> int:
    if _refused_in_instance():
        return 1
    plat = _platform()
    if plat not in _DISPATCH:
        friendly_error(
            f"Unsupported platform: {plat}",
            "  Run `aipager start` under screen, tmux, or nohup.",
        )
        return 1
    sub = getattr(args, "service_cmd", None)
    handler = _DISPATCH[plat].get(sub)
    if not handler:
        friendly_error(f"Unknown service subcommand: {sub}")
        return 1
    # install needs config because the unit will fail to boot without it.
    # start/stop/status/logs/uninstall are pure service-manager wrappers
    # and don't care.
    if sub == "install":
        from aipager.preflight import require_config
        require_config()
        return install_service(yes=getattr(args, "yes", False))
    return handler()
