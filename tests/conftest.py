"""Shared pytest fixtures."""

import asyncio
import contextlib
import logging
import os
import resource
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import time

import pytest

# Before anything else of aipager's runs (roadmap 8.173): no test, and no
# broken copy of the code a test runs, may bind, remove, rename or send on
# the operator's real runtime folder, where the live daemon's socket is.
from aipager import _test_guard_runtime as _runtime_guard  # noqa: E402

assert _runtime_guard.install_runtime_guard(), "the runtime folder guard is off"

#: The home every module-level ``Path.home()`` path was built from (a test
#: may point ``HOME`` elsewhere later).
_HOME_AT_IMPORT = Path.home()

#: A control file a test writes by hand has the same modes on every machine
#: (022, as on CI). With a login's 002 it would be open to the group, and
#: aipager refuses to read such a file (``aipager/own_files.py``).
#: ``AIPAGER_TEST_UMASK=002`` plays such a login: what fails then writes its
#: files by hand.
os.umask(int(os.environ.get("AIPAGER_TEST_UMASK", "022"), 8))

# ── color-environment scrub — MUST run before any aipager import ──────
#
# ``aipager/ui.py`` builds its rich ``Console`` objects at module import
# time (this file's own ``from aipager import errors`` below triggers it,
# so construction happens during collection). The variables reach
# ``is_terminal`` by two different routes, verified against rich 15.0.0:
# ``CLICOLOR_FORCE`` is baked permanently at construction, because
# ``ui._resolve_color_kwargs()`` passes ``force_terminal=True`` as a
# constructor kwarg; ``NO_COLOR``/``CLICOLOR=0`` likewise bake into
# ``no_color``. ``FORCE_COLOR`` alone is re-read live by rich's
# ``is_terminal`` property on every access — it is scrubbed here anyway so
# all four behave uniformly rather than three-baked-one-live.
#
# On a machine exporting any forcing variable, ``warn_block()`` renders
# panels instead of its plain off-TTY branch and tests asserting on plain
# output fail — while CI, with a clean environment, stays green. Same
# disease ``steady_clock`` exists for: a test outcome decided by the
# invoker's machine, not the code. A per-test ``monkeypatch.delenv`` is
# too late for the baked three; this runs at conftest import, which pytest
# guarantees precedes every other conftest and test module (verified for
# subset invocations too). Everything imported above this line is stdlib
# or pytest, none of which import aipager. ``COLORTERM``/``TERM`` are
# deliberately left alone: they affect only color depth, never
# ``is_terminal``.
for _var in ("FORCE_COLOR", "CLICOLOR_FORCE", "CLICOLOR", "NO_COLOR"):
    os.environ.pop(_var, None)


@pytest.fixture(autouse=True)
def _reactions_send_at_once(monkeypatch):
    """Reactions wait a settle window before they are sent (so an idle
    prompt's 👀 does not blink into 👍). Tests assert each lifecycle edge
    as it happens, so the window is 0 here; test_reaction_settle.py
    exercises the real window."""
    monkeypatch.setattr("aipager.bot.reactions.REACTION_SETTLE_SECONDS", 0)


@pytest.fixture(autouse=True)
def real_answers_step(monkeypatch):
    """A launch watches Claude Code's start-up answers for about 0.4 s when
    it had to write them (``inject._keep_start_answers``). No pause between
    the looks here, or every launch in a test would take that long; the
    value is the real pause."""
    from aipager.dtach import inject
    real = inject._ANSWERS_STEP
    monkeypatch.setattr(inject, "_ANSWERS_STEP", 0)
    return real


@pytest.fixture(autouse=True)
def _forget_tasks_a_test_left_running():
    """Drop the background tasks a test left pending when its event loop
    stopped. ``notify._BACKGROUND_TASKS`` and ``animation._CARD_TASKS`` are
    module-level sets (strong refs for fire-and-forget tasks); a test that
    returns while a message is still queued leaves its Send now watcher or
    line send there, bound to a loop that will never run again, and a later
    test that drains those sets with ``asyncio.gather`` fails with "The
    future belongs to a different loop". The daemon runs one loop, so this
    is a test-only concern.

    ``session_ops._KEYSTROKE_WATCHES`` (session name -> watch task) is
    emptied too, and what it held collected here: a watch left there keeps
    its whole test's bot alive until a later test starts a watch for the
    same name, and that test's loop then ran the old objects' finalizers
    (CI 2026-11-14, py3.13: a teardown's ``select`` failed with EBADF
    after "Task was destroyed but it is pending!" for two such watches)."""
    yield
    import gc

    from aipager.bot import animation, notify, session_ops
    for tasks in (notify._BACKGROUND_TASKS, animation._CARD_TASKS):
        for task in [t for t in tasks if not t.done()]:
            tasks.discard(task)
    if session_ops._KEYSTROKE_WATCHES:
        session_ops._KEYSTROKE_WATCHES.clear()
        gc.collect()


@pytest.fixture(autouse=True)
def _isolate_status_line_files(tmp_path, monkeypatch):
    """Point every status-line file read (``aipager.statusline_file``) at
    this test's tmp dir, so no test reads a live session's
    ``/tmp/claude-status-<session>.json``. A test that wants a file writes
    it under ``statusline_file.STATUS_DIR``."""
    d = tmp_path / "status-line"
    d.mkdir()
    monkeypatch.setattr("aipager.statusline_file.STATUS_DIR", str(d))
    # Its writer and the hook that reads it have the place for themselves.
    monkeypatch.setattr("aipager.dtach.statusline_notify._STATUS_DIR", str(d))
    monkeypatch.setattr("aipager.dtach.notify_hook._STATUS_DIR", str(d))


@pytest.fixture(autouse=True)
def _isolate_audit_log(tmp_path, monkeypatch):
    """Redirect the audit log to tmp for every test, so exercising the
    bot's audit path never appends to the operator's real
    ``~/.claude/aipager-audit.jsonl``. Tests that pass ``path=``
    explicitly are unaffected."""
    monkeypatch.setattr("aipager.audit.AUDIT_LOG_PATH",
                        tmp_path / "audit.jsonl")


@pytest.fixture(autouse=True)
def _isolate_wizard_config(tmp_path, monkeypatch):
    """Redirect wizard/scope config paths to tmp for every test, so any
    code path that writes ``aipager.yaml`` / ``policy.yaml`` (e.g.
    ``first_run._commit_owner_dm``, ``scope.dump_scopes``,
    ``scope_io.commit_scope``) never touches the operator's real
    ``~/.config/aipager/``.

    Why this is autouse rather than opt-in: prior to this fixture the
    contract was per-test manual ``monkeypatch.setattr(_scope,
    "CONFIG_PATH", ...)``. One forgotten redirect during a /ship
    pipeline run wrote fixture values (``bot_token="TOK"``,
    ``chat_id=42``, ``label="owner DM"``) to a live user config and
    broke ``aipager start`` (Telegram 404). Autouse makes it
    structurally impossible for a future test to skip the redirect.
    """
    monkeypatch.setattr("aipager.scope.CONFIG_PATH",
                        tmp_path / "aipager.yaml")
    # `load_scopes(path=CONFIG_PATH)` binds its default at definition time,
    # so the redirect above does not reach a bare `load_scopes()` (what
    # TelegramBot() and reload_team call): it would read the operator's
    # real aipager.yaml, and a bot built in a test would then stamp new
    # sessions with the real DM on the dev box only (roadmap 8.82).
    import aipager.scope as _scope_mod
    _real_load_scopes = _scope_mod.load_scopes

    def _load_scopes(path=None):
        return _real_load_scopes(path if path is not None
                                 else _scope_mod.CONFIG_PATH)

    monkeypatch.setattr(_scope_mod, "load_scopes", _load_scopes)
    monkeypatch.setattr("aipager.policy.POLICY_PATH",
                        tmp_path / "policy.yaml")
    # The roles `aipager setup group` checks (group_rules.load_roles_strict)
    # read policy.d too: never the operator's real one.
    monkeypatch.setattr("aipager.policy.POLICY_D_DIR",
                        tmp_path / "policy.d")


#: Modules holding an import-time copy of ``aipager.config.CHAT_ID``.
CHAT_ID_COPIES = ("aipager.bot.dashboard", "aipager.bot.keyboards",
                  "aipager.bot.lifecycle", "aipager.status")


@pytest.fixture(autouse=True)
def _pin_single_chat_config(monkeypatch):
    """Every machine sees the same configured single chat.

    ``aipager.config`` resolves ``CHAT_ID`` at import from, in order, the
    environment, ``~/.config/aipager/config.env``, the gitignored
    project-root ``.env`` of a development checkout, and the v2
    ``aipager.yaml`` scopes. On the developer's box the ``.env`` (or the
    yaml) fills it; on a fresh CI runner nothing does, so
    ``resolve_chat_id()`` returned ``""`` and sixteen tests that edit or
    send a card died in ``int("")`` — the `test` workflow had been red on
    every push since before 0.7.6 without anyone noticing (roadmap 8.14).
    Pinning here makes the suite independent of what happens to be on
    disk; a test about an UNconfigured install overrides this with its
    own later ``monkeypatch`` (a later patch wins).
    """
    monkeypatch.setattr("aipager.config.CHAT_ID", "222333444")
    # Modules that copied it at their own import (``from aipager.config
    # import CHAT_ID`` at module level) keep the import-time value, which on
    # this box happens to equal the pin and on CI is ``""``: pin the copies
    # too. tests/test_conftest_chat_id_copies.py fails when a module gains a
    # copy that is missing here.
    for module in CHAT_ID_COPIES:
        monkeypatch.setattr(f"{module}.CHAT_ID", "222333444")
    # The home chat of an unstamped session (roadmap 8.82) reads the
    # import-time scopes when no bot is live: on the developer's box that
    # is the real aipager.yaml, on CI nothing. Pin both to "no scopes" so
    # sessions stamp alike everywhere, and forget the previous test's bot
    # (a test opts into scope mode through its bot's ``scopes``; a bot
    # built here reads the tmp aipager.yaml, see _isolate_wizard_config).
    monkeypatch.setattr("aipager.config.SCOPES", None)
    from aipager import state as _state
    monkeypatch.setattr(_state, "_live_scope_source", None)


@pytest.fixture(autouse=True)
def _pin_finish_card_grace(monkeypatch):
    """No test waits out the finished card's head start (roadmap 8.23).

    The finish path gives the finished busy card
    ``FINISH_CARD_GRACE_SECONDS`` (0.8 s by default) to itself before it
    sends the answer. That is a REAL ``asyncio.sleep`` in every test that
    drives a card-layout turn to its end: 49 pre-existing tests started
    serving it, worth ~25-33 s (13-17 %) of the suite's wall clock, and a
    future operator-scale value would turn CI into a hang rather than a
    slow run. Pinning it to 0 here also makes the suite independent of
    what happens to be in the environment or
    ``~/.config/aipager/config.env`` — the same trap
    ``_pin_single_chat_config`` above exists for, which kept the `test`
    workflow red for weeks. Tests ABOUT the grace override this with
    their own later ``monkeypatch`` (a later patch wins) — see
    ``tests/test_finish_card_grace.py``, which pins its own value per
    test.

    Both bindings are pinned, and the ``notify`` one is the one that
    does the work: ``notify.py`` does ``from aipager.config import
    FINISH_CARD_GRACE_SECONDS``, so the float is bound into that
    module's namespace at import and patching ``aipager.config`` alone
    would not stop a single sleep. ``aipager.config`` is pinned too so a
    later direct reader — or a test that asserts against the configured
    value — sees the same 0 rather than the operator's setting.
    """
    monkeypatch.setattr("aipager.config.FINISH_CARD_GRACE_SECONDS", 0.0)
    monkeypatch.setattr("aipager.bot.notify.FINISH_CARD_GRACE_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def _isolate_member_roots(tmp_path_factory, monkeypatch):
    """A members' default root folder (``~/aipager-users/<label>``) is
    created the first time a restricted member opens /new or the Mini
    App. A test that has not pointed ``HOME`` at a throwaway folder gets
    one under pytest's temp dir instead of the operator's real home; a
    test that has keeps ``$HOME/aipager-users``, as the daemon would."""
    from aipager import member_root
    real = member_root.users_dir
    made: list[str] = []

    def _users_dir() -> str:
        if os.path.realpath(os.path.expanduser("~")) != os.path.realpath(
                str(_HOME_AT_IMPORT)):
            return real()
        if not made:
            made.append(str(tmp_path_factory.mktemp("home") / "aipager-users"))
        return made[0]
    monkeypatch.setattr(member_root, "users_dir", _users_dir)


@pytest.fixture(autouse=True)
def _isolate_home_paths(tmp_path, monkeypatch):
    """Redirect every module-level ``Path.home()`` write target to tmp.

    ``_isolate_wizard_config`` closed the ``aipager.yaml`` hole; this
    closes the rest, most importantly the ``~/.claude/`` surface, which
    holds Claude Code's OWN config rather than aipager's. Before this
    fixture a suite run rewrote the operator's real
    ``~/.claude/settings.json``, marked this repo trusted in
    ``~/.claude.json``, and appended fixture users (``user_id: 999``)
    to the live team approval queue.

    Constants that a consumer module re-imports by value (``from x
    import CONST``) need their own entry — patching the defining module
    does not reach the consumer's copy. Function-local imports resolve
    at call time and are covered by the defining module alone.

    ``updater._USER_PATHS_TO_REMOVE`` is the sharpest edge here: it
    feeds an ``rmtree`` of the whole ``~/.config/aipager`` directory,
    so a future test reaching ``cmd_uninstall(force=True)`` without a
    redirect would delete a live install outright.
    """
    home = tmp_path / "home"
    cfg = home / ".config" / "aipager"
    claude = home / ".claude"
    config_env = cfg / "config.env"
    team_yaml = cfg / "team.yaml"
    sessions_json = claude / "aipager-sessions.json"
    flood_state_json = claude / "aipager-flood-state.json"

    targets = {
        # Where Claude Code keeps its config when CLAUDE_CONFIG_DIR is not
        # set (aipager.claude_paths), and its managed settings folder:
        # absent, so a machine with managed settings changes no outcome.
        "aipager.claude_paths.DEFAULT_CONFIG_HOME": claude,
        "aipager.claude_paths.DEFAULT_GLOBAL_DIR": home,
        "aipager.claude_paths.MANAGED_SETTINGS_DIR": tmp_path / "managed-settings",
        "aipager.team.PENDING_USERS_PATH":
            claude / "aipager-pending-users.json",
        "aipager.team.TEAM_CONFIG_PATH": team_yaml,
        "aipager.policy.POLICY_D_DIR": cfg / "policy.d",
        "aipager.config.SESSION_STATE_FILE": sessions_json,
        "aipager.state.SESSION_STATE_FILE": sessions_json,
        "aipager.status.SESSION_STATE_FILE": sessions_json,
        # The 8.28 durable flood state, which lives beside the session
        # file under the REAL ~/.claude/. One entry is enough because
        # `flood_state.py` reads `config.FLOOD_STATE_FILE` LATE, inside
        # each function, rather than importing it by value — and it must
        # stay that way: a by-value re-import anywhere would need its own
        # entry here, and the day it is added without one the suite
        # silently starts writing into the operator's real home.
        # `_guard_real_home` deliberately excludes ~/.claude/ from its
        # snapshot, so nothing else would catch it.
        "aipager.config.FLOOD_STATE_FILE": flood_state_json,
        # The managed tunnel's record, beside the session file, read LATE
        # by aipager.miniapp.tunnel_manager.
        "aipager.config.TUNNEL_STATE_FILE": claude / "aipager-tunnel.json",
        # The managed tunnel's state for doctor, read LATE by
        # aipager.miniapp.tunnel_state (the cloudflared .log and .err
        # follow TUNNEL_STATE_FILE above).
        "aipager.config.TUNNEL_STATUS_FILE":
            home / ".local" / "state" / "aipager" / "tunnel-status.json",
        # Problem reports (8.112): read LATE by aipager.report.store and
        # .markers, so one entry each covers every reader.
        "aipager.config.REPORTS_FILE": home / ".local" / "state" / "aipager" / "reports.json",
        "aipager.config.REPORT_SENDS_FILE":
            home / ".local" / "state" / "aipager" / "report-sends.json",
        "aipager.config.REPORT_INSTALL_FILE":
            home / ".local" / "share" / "aipager" / "install.json",
        "aipager.config.REPORT_RUNNING_FILE":
            home / ".local" / "share" / "aipager" / "running.json",
        # The language state (multilingual phase 5): read LATE by
        # aipager.i18n.persist, so one entry covers every reader.
        "aipager.config.LANGUAGE_STATE_FILE":
            home / ".local" / "state" / "aipager" / "languages.json",
        # Plan usage and the token tally (8.131): read LATE by
        # aipager.usage_store, so one entry covers every reader.
        "aipager.config.USAGE_STATE_FILE":
            home / ".local" / "state" / "aipager" / "usage.json",
        # The outbox of files Claude sends (aipager.bot.outbox): read LATE.
        "aipager.config.OUTBOX_DIR":
            home / ".local" / "state" / "aipager" / "outbox",
        # The plan-limits check's private folder (aipager.usage_refresh):
        # read LATE.
        "aipager.config.USAGE_CHECK_DIR":
            home / ".local" / "state" / "aipager" / "usage-check",
        # Artifacts (aipager.artifacts): the share list and the helper's
        # private folder, both read LATE.
        "aipager.config.ARTIFACT_SHARES_FILE":
            home / ".local" / "state" / "aipager" / "artifact-shares.json",
        "aipager.config.ARTIFACT_HELPER_DIR":
            home / ".local" / "state" / "aipager" / "artifacts-helper",
        # A terminal session's merged --settings file (aipager.hook_guard).
        "aipager.config.LAUNCH_SETTINGS_DIR":
            home / ".local" / "state" / "aipager" / "launch-settings",
        "aipager.config._KEYBOARD_CONFIG_PATH": cfg / "keyboard.json",
        # migrate.upgrade_to_v3() reads this (and its .retired.* siblings)
        # to recover Mini App settings — without a redirect it would read
        # the operator's real config.env.
        "aipager.config._XDG_CONFIG": config_env,
        # daemon_secrets.build_session_env() reads this on every
        # launch_session() call. Without a redirect, any test reaching
        # that path (directly or via launch_session) would read the
        # operator's real Claude credential off disk into a test's env
        # dict — never written or printed here, but still a real-file
        # read this suite must never do.
        "aipager.daemon_secrets.DAEMON_ENV_PATH": cfg / "daemon.env",
        # service.py re-imports the same constant BY VALUE
        # (`from aipager.daemon_secrets import DAEMON_ENV_PATH`), so it
        # needs its own entry — see the by-value-import note above.
        # `ensure_daemon_env()` writes here at `service install` time.
        "aipager.service.DAEMON_ENV_PATH": cfg / "daemon.env",
        "aipager.preferences._PREFERENCES_PATH": cfg / "preferences.json",
        "aipager.session_store.SESSIONS_ROOT":
            home / ".local" / "share" / "aipager" / "sessions",
        "aipager.service.LINUX_UNIT_PATH":
            home / ".config" / "systemd" / "user" / "aipager.service",
        "aipager.service.MACOS_PLIST_PATH":
            home / "Library" / "LaunchAgents" / "com.aipager.daemon.plist",
        "aipager.service.MACOS_LOG_PATH":
            home / "Library" / "Logs" / "aipager.log",
        # Self-update (roadmap 8.36): the cross-process update lock and the
        # post-restart marker. Both are read LATE by aipager.self_update,
        # so one entry each covers every reader. `_guard_real_home` watches
        # ~/.local/share/aipager, so a missed redirect fails the run.
        "aipager.self_update.UPDATE_LOCK_PATH":
            home / ".local" / "share" / "aipager" / "update.lock",
        "aipager.self_update.UPDATE_MARKER_PATH":
            home / ".local" / "share" / "aipager" / "update-restart.json",
        "aipager.self_update.HOOK_NOTICES_PATH":
            home / ".local" / "share" / "aipager" / "update-hook-notices.json",
        # Wizard constants + every by-value re-import of them.
        "aipager.wizard._constants.CONFIG_DIR": cfg,
        "aipager.wizard.daemon_io.CONFIG_DIR": cfg,
        "aipager.wizard.draft.CONFIG_DIR": cfg,
        "aipager.wizard._constants.CONFIG_ENV": config_env,
        "aipager.wizard.daemon_io.CONFIG_ENV": config_env,
        "aipager.wizard.CONFIG_ENV": config_env,
        "aipager.wizard._constants.TEAM_YAML": team_yaml,
        "aipager.wizard.draft.DRAFT_PATH": cfg / ".wizard-draft.json",
        # Deletion targets — see docstring.
        "aipager.updater._USER_PATHS_TO_REMOVE": [cfg, sessions_json],
        # Never deleted, but uninstall checks which exist (roadmap 8.114):
        # the same entries under this test's home.
        "aipager.updater._USER_PATHS_KEPT": [
            (home / path.relative_to(_HOME_AT_IMPORT), what)
            for path, what in import_module("aipager.updater")._USER_PATHS_KEPT],
        "aipager.updater._MACOS_PATHS_TO_REMOVE": [
            home / "Library" / "LaunchAgents" / "com.aipager.daemon.plist",
            home / "Library" / "Logs" / "aipager.log",
        ],
    }
    originals = {}
    for dotted, value in targets.items():
        module_name, _, attr = dotted.rpartition(".")
        originals[dotted] = getattr(import_module(module_name), attr)
        monkeypatch.setattr(dotted, value)
    # Either one moves Claude Code's files away from the tmp home above
    # (aipager.claude_paths): a test that wants one sets it itself.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_CUSTOM_OAUTH_URL", raising=False)
    # Under a systemd service the session env reads
    # $CREDENTIALS_DIRECTORY/claude_oauth before the redirected daemon.env
    # (aipager.daemon_secrets), so a CLAUDE_CONFIG_DIR there would point
    # every test at the operator's real config folder.
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    # The settings files this process wired hooks into: per test.
    monkeypatch.setattr(import_module("aipager.claude_bootstrap"), "_WIRED", {})
    monkeypatch.setattr(import_module("aipager.claude_bootstrap"), "_WIRED_CMD", {})
    # A config file that does not parse is read again after real waits
    # (TORN_READ_WAITS, 0.65 s in all): no test waits for them.
    monkeypatch.setattr(import_module("aipager.claude_paths"), "_sleep", lambda s: None)
    # Settings files that stayed broken in an earlier test are not this one's.
    monkeypatch.setattr(import_module("aipager.claude_paths"), "_BROKEN", {})
    return originals


@pytest.fixture(autouse=True)
def _isolate_problem_report_sends(tmp_path, monkeypatch):
    """Problem reports (8.112): the hook and the command line send an
    error's shape to the daemon's control socket. Every test sends to a
    tmp path instead, never the live daemon (``_test_guard.check_send``
    refuses that outright)."""
    from aipager import errors
    from aipager.dtach import notify_hook
    target = str(tmp_path / "no-daemon-reports.sock")
    monkeypatch.setattr(errors, "_report_socket_path", lambda: target)
    monkeypatch.setattr(notify_hook, "SOCKET_PATH", target)
    # The status line's datagrams likewise: it has no check of its own.
    from aipager.dtach import statusline_notify
    monkeypatch.setattr(statusline_notify, "SOCKET_PATH", target, raising=True)
    return target


@pytest.fixture(autouse=True)
def _reset_usage_store(_isolate_home_paths):
    """The usage store (8.131) is module state too: every test starts with
    it empty and unread (it reads the redirected file)."""
    from aipager import usage_refresh, usage_store
    usage_store.reset_for_tests()
    usage_refresh.reset_for_tests()
    yield
    usage_store.reset_for_tests()
    usage_refresh.reset_for_tests()


@pytest.fixture(autouse=True)
def _reset_problem_report_store(_isolate_home_paths):
    """The problem-report store (8.112) is module state, like the
    preferences cache: every test starts with it empty and unread (it
    reads the redirected file), and with no capture handler left on the
    loggers by a test that ran ``aipager start``'s wiring. The key file's
    cached decision (``endpoint``) is module state too."""
    from aipager.report import capture, endpoint, markers, store
    capture.uninstall()
    store.reset()
    endpoint.reset_cache()
    markers.set_started_at(None)
    yield
    capture.uninstall()
    store.reset()
    markers.set_started_at(None)
    endpoint.reset_cache()


@pytest.fixture(autouse=True)
def _isolate_safety_floor(tmp_path, monkeypatch):
    """The effective safety floor (roadmap 8.96) is per-process state the
    daemon sets (``set_live_policy``) and a file it writes for the hook
    under real ``/tmp``. Every test starts with neither: the floor file
    is redirected under ``tmp_path`` (absent until a test writes it) and
    the module's live and cached lists are cleared, then restored."""
    from aipager import policy_snapshot as _ps
    floor = tmp_path / "claude-policy-.floor-test.json"
    monkeypatch.setattr(_ps, "floor_path", lambda: floor)
    monkeypatch.setattr(_ps, "_live_floor_lists", None)
    monkeypatch.setattr(_ps, "_file_floor_lists", None)
    return floor


@pytest.fixture(autouse=True)
def _reset_preferences_cache(_isolate_home_paths):
    """Reset ``preferences``'s in-memory cache for every test.

    Unlike ``keyboard.json``'s load-once-at-import constants,
    ``preferences.py`` deliberately keeps a mutable module-level cache
    (see its docstring) so a running daemon never has to restart to pick
    up a `/settings` change. That same design means the cache would leak
    across tests — one test's ``set_preference`` call would silently be
    visible to the next — without an explicit reset. Depends on
    ``_isolate_home_paths`` so it always runs after the path redirect is
    in place, not before.
    """
    import aipager.preferences as _prefs
    _prefs._cache = None
    yield
    _prefs._cache = None


@pytest.fixture(autouse=True)
def _reset_i18n_state(monkeypatch):
    """The i18n package's module state starts empty for every test: the
    in-memory copy of the language state file (``persist``: the launch
    marker and the last-seen Telegram languages; the file itself is
    redirected under tmp by ``_isolate_home_paths``), the loaded catalogs,
    and the languages a test switched on (``locales._TEST_ENABLED``,
    restored by monkeypatch)."""
    from aipager.i18n import core, locales, persist
    persist.reset()
    core.reset_caches()
    monkeypatch.setattr(locales, "_TEST_ENABLED", frozenset())
    yield
    persist.reset()
    core.reset_caches()


@pytest.fixture
def real_home_paths(_isolate_home_paths):
    """Pre-redirect values of the constants ``_isolate_home_paths``
    patches, keyed by dotted name.

    For tests asserting the production contract itself (e.g. "the
    service unit path lives under $HOME") — those would otherwise see
    only the tmp redirect and pass vacuously.
    """
    return _isolate_home_paths


# Files under the real home that aipager itself owns and that no test
# may touch. Deliberately excludes paths a live aipager daemon or a
# running Claude Code session rewrites on its own (``~/.claude.json``,
# ``~/.claude/aipager-sessions.json``, ``~/.claude/projects/``,
# ``~/.claude/aipager-audit.jsonl``, and the problem report store in
# ``~/.local/state/aipager/``) — those would false-positive. They are
# still covered by the per-test redirects above. A new file the daemon
# rewrites on its own goes outside these roots, never a root removed
# (tests/test_real_home_change_opt_in.py), or into ``LIVE_DAEMON_PATHS``
# below when every writer of it refuses the real home on its own
# (tests/test_real_home_live_daemon_paths.py).
_GUARDED_HOME_PATHS = (
    Path.home() / ".config" / "aipager",
    Path.home() / ".claude" / "settings.json",
    Path.home() / ".claude" / "aipager-pending-users.json",
    Path.home() / ".local" / "share" / "aipager",
)


#: Inside the guarded roots, what the operator's live daemon writes while a
#: full run goes on (roadmap 8.115): a session launch writes its folder, a
#: Mini App load the SDK cache, a restart the lock and the markers, a chat
#: setting the preferences file. Not snapshotted, or a deploy, a session
#: launch or a settings tap during a run fails it. Safe because every
#: writer of these goes through ``_test_guard.check_write``, which fails a
#: test that writes there for real (tests/test_real_home_live_daemon_paths.py
#: proves each one does). In ``~/.config/aipager`` only that one file is
#: left out: the config, policy, team and credential files stay watched.
_SHARE = Path.home() / ".local" / "share" / "aipager"
LIVE_DAEMON_PATHS = (
    Path.home() / ".config" / "aipager" / "preferences.json",  # preferences._save_raw
    _SHARE / "sessions",             # session_store.write_session_files
    _SHARE / "webapp-sdk",           # miniapp.webapp_sdk (Mini App load)
    _SHARE / "cloudflared",          # miniapp.cloudflared_fetch
    _SHARE / "daemon.lock",          # cli.daemon._acquire_daemon_lock
    _SHARE / "install.json",         # report.markers.first_start
    _SHARE / "running.json",         # report.markers.write_running
    _SHARE / "update.lock",          # self_update.UpdateLock
    _SHARE / "update-restart.json",  # self_update.write_marker
    _SHARE / "update-hook-notices.json",  # self_update.write_hook_notices
)


def _stat_key(p: Path) -> tuple[int, int] | None:
    """A file by its time and size; a folder only by being there. A
    folder's time moves with every file written into it (an atomic rename
    bumps it), and each file in it is snapshotted on its own."""
    try:
        st = p.stat()
    except OSError:
        return None
    if p.is_dir():
        return (0, 0)
    return (st.st_mtime_ns, st.st_size)


def snapshot_guarded(roots=None, skip=None) -> dict[str, tuple[int, int]]:
    """Every path under *roots* (default the guarded real-home roots) with
    its :func:`_stat_key`, leaving out *skip* (default
    :data:`LIVE_DAEMON_PATHS`) and everything under it."""
    roots = _GUARDED_HOME_PATHS if roots is None else roots
    skip = LIVE_DAEMON_PATHS if skip is None else skip
    snap: dict[str, tuple[int, int]] = {}
    for root in roots:
        paths = [root, *root.rglob("*")] if root.is_dir() else [root]
        for p in paths:
            # A left-out file's atomic write passes through "<name>.tmp" or
            # "<name>.<random>.tmp" beside it (own_files.write).
            if any(p == s or s in p.parents
                   or (p.parent == s.parent and p.name.startswith(s.name + ".")
                       and p.name.endswith(".tmp"))
                   for s in skip):
                continue
            key = _stat_key(p)
            if key is not None:
                snap[str(p)] = key
    return snap


def _snapshot_guarded() -> dict[str, tuple[int, int]]:
    return snapshot_guarded()


def real_home_changes(
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
    expected: dict[str, tuple[int, int] | None],
) -> list[str]:
    """The guarded real-home paths that changed between two snapshots, in
    ``_guard_real_home``'s report order (changed or created, then deleted).

    *expected* maps a path a test registered through
    :func:`expect_real_home_change` to the state that test left it in. A
    path is let through only while it still sits in exactly that state:
    changed again later (by anything) it is reported like any other. A
    deletion is always reported, registered or not; the opt-in covers a
    file being rewritten, never one disappearing.
    """
    changed = sorted(k for k, v in after.items()
                     if before.get(k) != v and expected.get(k, ()) != v)
    changed += sorted(set(before) - set(after))
    return changed


def check_expected_real_home_path(path: Path) -> str:
    """*path* as a key :func:`real_home_changes` compares, or ValueError
    when it is not one exact guarded path: outside every root
    ``_guard_real_home`` snapshots, a relative path included (registering
    it would exempt nothing, and saying so beats a silent no-op)."""
    path = Path(path)
    if not any(path == root or root in path.parents for root in _GUARDED_HOME_PATHS):
        raise ValueError(f"not under a guarded real-home path: {path}")
    return str(path)


def real_home_change_registrar(store: dict[str, tuple[int, int] | None]):
    """``(register, finish)`` behind :func:`expect_real_home_change`:
    ``register(path)`` accepts one exact guarded path
    (:func:`check_expected_real_home_path`), a second call raises;
    ``finish()``, at the end of the test, records into *store* the state
    the test left that path in."""
    registered: list[str] = []

    def register(path: Path) -> None:
        if registered:
            raise RuntimeError("expect_real_home_change takes one path per test; "
                               f"already registered {registered[0]}")
        registered.append(check_expected_real_home_path(path))

    def finish() -> None:
        for key in registered:
            store[key] = _stat_key(Path(key))

    return register, finish


#: Paths tests registered through :func:`expect_real_home_change`, with
#: the state each registering test left them in. Read once, by
#: ``_guard_real_home`` at the end of the session.
_EXPECTED_REAL_HOME_CHANGES: dict[str, tuple[int, int] | None] = {}


@pytest.fixture
def expect_real_home_change():
    """Opt-in for a test that changes ONE exact guarded real-home file on
    purpose, e.g. the live e2e restart test: ``systemctl --user restart
    aipager`` makes the new daemon rewrite
    ``~/.local/share/aipager/daemon.lock``. Call the yielded function
    with that path before causing the change. When the test ends, the
    path's state is recorded; ``_guard_real_home`` then ignores the path
    only while it is still in that state (:func:`real_home_changes`).
    Nothing is exempt by default, and one registration per test."""
    register, finish = real_home_change_registrar(_EXPECTED_REAL_HOME_CHANGES)
    yield register
    finish()


@pytest.fixture(scope="session", autouse=True)
def _guard_real_home():
    """Fail the run loudly if the suite mutated the operator's real config.

    The per-test redirects above enumerate known constants, which is
    inherently incomplete — the next ``Path.home()`` constant someone
    adds re-opens the hole silently. This turns that silence into a
    failure. Paths computed inline rather than as module constants are
    only caught here. The exceptions: a path a test registered through
    :func:`expect_real_home_change`, left as that test left it, and
    :data:`LIVE_DAEMON_PATHS`, whose writers refuse the real home on
    their own.
    """
    before = _snapshot_guarded()
    yield
    changed = real_home_changes(before, _snapshot_guarded(),
                                _EXPECTED_REAL_HOME_CHANGES)
    if changed:
        pytest.fail(
            "tests mutated the operator's real config under $HOME:\n  "
            + "\n  ".join(changed)
            + "\n\nAdd the responsible path to _isolate_home_paths in "
              "tests/conftest.py, or, for a live e2e test that changes it "
              "on purpose, register it with expect_real_home_change. (If "
              "you edited Claude Code settings while the suite ran, this "
              "is a false positive.)"
        )


@pytest.fixture(scope="session", autouse=True)
def _allow_pytest_basetemp(tmp_path_factory):
    """Let the writers' real-home guard (``aipager._test_guard``, roadmap
    8.97) accept pytest's own temp root even when it lies under the real
    home (``--basetemp=~/x``, or ``TMPDIR`` there). Every other path
    under the real home stays refused while the suite runs."""
    from aipager import _test_guard
    _test_guard.allow_root(tmp_path_factory.getbasetemp())


def swallowed_refusals_report(refusals) -> str | None:
    """The failure text for real-home refusals a test left behind, or
    ``None`` when there are none."""
    if not refusals:
        return None
    return ("a guard refused a real-home write (roadmap 8.97), a send to the "
            "live daemon or a real network request (8.112) and something "
            "swallowed the error; point it at a tmp path or a fake transport:\n  "
            + "\n  ".join(refusals))


@pytest.fixture
def real_home_refusals_expected():
    """Request this in a test that provokes real-home refusals on purpose
    (tests/test_real_home_guard.py): ``_no_swallowed_real_home_refusal``
    then lets them pass."""


@pytest.fixture(autouse=True)
def _no_swallowed_real_home_refusal(request):
    """Fail a test in which ``aipager._test_guard.check_write`` refused a
    real-home write, even when the refusal never reached the test: the
    daemon wraps many saves in a broad ``except`` that logs and carries
    on, which would hide it. A refusal left from outside any test body
    (a module or session fixture's setup, an earlier fixture, a thread)
    fails the next test's setup; one after the last test fails the run
    (``pytest_sessionfinish`` below)."""
    from aipager import _test_guard
    leftover = swallowed_refusals_report(_test_guard.refusals)
    _test_guard.refusals.clear()
    if leftover:
        pytest.fail("before this test started: " + leftover, pytrace=False)
    yield
    report = swallowed_refusals_report(_test_guard.refusals)
    _test_guard.refusals.clear()
    if report and "real_home_refusals_expected" not in request.fixturenames:
        pytest.fail(report, pytrace=False)


def pytest_sessionfinish(session, exitstatus):
    """A real-home refusal after the last test (a session fixture's
    teardown, a thread) fails the run. A run that already ends worse
    (interrupted, an internal error, ``pytest.exit(returncode=N)``) keeps
    its own status; the report is printed either way. Known gap: on an
    interrupted run the fixtures are torn down after this hook, so a
    refusal swallowed in a fixture's teardown then goes unreported (the
    write is still refused, and the run is not green)."""
    from aipager import _test_guard
    report = swallowed_refusals_report(_test_guard.refusals)
    if report:
        _test_guard.refusals.clear()
        session.config.get_terminal_writer().line(
            "\nafter the last test: " + report, red=True)
        if session.exitstatus in (pytest.ExitCode.OK,
                                  pytest.ExitCode.NO_TESTS_COLLECTED):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _no_real_claude_candidates(request, monkeypatch):
    """Make claude_resolve discovery return zero candidates by default.

    Before claude_resolve existed, every one of the six resolution call
    sites called ``shutil.which("claude")`` once — free, and harmless to
    leave unmocked, which is why most of the suite did. Once resolution
    instead walks real ``$PATH`` entries and verifies each with
    ``--version``, any test exercising a call site (launch_session,
    require_claude, check_claude, _claude_version_diag, the wizard deps
    table, …) without an explicit mock would probe whatever `claude`
    binaries actually exist on THIS machine — including the live
    daemon's real installed binary. That is a hard-constraint violation
    (see spec.md), not just noise.

    Safe-by-default, mirroring ``_block_real_telegram_http``'s shape: a
    test that wants real candidates monkeypatches
    ``aipager.claude_resolve._candidate_paths`` (or a fixture-binary
    seam built on it) itself, inside the test body — that patch runs
    after this fixture's setup and wins.

    The process-level memo is also reset before and after every test —
    otherwise one test's successful resolution would leak into the
    next, defeating both this fixture and any per-test override.

    Exempted: ``tests/e2e/``, the one caller allowed to touch a real
    installed claude (see entrypoints.md's fixture-binary contract) —
    those tests are opt-in only (``-m e2e``) and skip themselves when no
    real, authenticated claude is available.
    """
    import aipager.claude_resolve as _cr
    _cr._memo = None
    _cr._memo_error = None
    if "e2e" not in request.keywords:
        monkeypatch.setattr(_cr, "_candidate_paths", lambda: [])
    yield
    _cr._memo = None
    _cr._memo_error = None


@pytest.fixture(autouse=True)
def _no_real_login_shell_probe(request, monkeypatch):
    """Refuse to spawn a real login shell by default.

    ``service.ensure_daemon_env()`` falls back to
    ``$SHELL -l -i -c 'printenv CLAUDE_CODE_OAUTH_TOKEN'`` when no
    legacy config.env token is found — a real subprocess that sources
    the OPERATOR'S OWN shell rc files and could read their real token.
    Any test reaching ``service.ensure_daemon_env()`` (directly or via
    ``_install_linux``/``_install_macos``) without mocking this raises
    loudly instead of silently spawning a real shell — the same
    "execute a real binary beyond --version on a fixture" constraint
    that motivates the claude-candidates fixture above. Tests exercising
    the discovery path itself patch
    ``aipager.service._discover_token_via_login_shell`` explicitly.
    """
    def _refuse():
        raise AssertionError(
            "test reached service._discover_token_via_login_shell() "
            "without mocking it — this would spawn a real login shell "
            "against the operator's own rc files. Monkeypatch "
            "aipager.service._discover_token_via_login_shell instead."
        )

    if "e2e" not in request.keywords:
        monkeypatch.setattr("aipager.service._discover_token_via_login_shell",
                            _refuse)


# Captured at import time, before any fixture can stub it — the same
# pattern this suite uses for claude_resolve._candidate_paths. Tests that
# exercise the TTY guard itself use this reference so the autouse stub
# below cannot make them vacuous.
from aipager import errors as _errors  # noqa: E402

REAL_REQUIRE_INTERACTIVE = _errors.require_interactive


@pytest.fixture(autouse=True)
def _prompts_may_run_without_a_terminal(monkeypatch):
    """Neutralise ``errors.require_interactive`` for the whole suite.

    pytest replaces ``sys.stdin`` with a non-TTY object, so the guard
    fires in every test that reaches a prompt — but those tests mock the
    prompt itself and are not about the guard at all. Stubbing it here
    keeps them testing what their names say.

    The guard's own behaviour is covered in
    ``tests/test_tty_guard.py``, which calls ``REAL_REQUIRE_INTERACTIVE``
    above rather than the stubbed attribute.
    """
    monkeypatch.setattr(_errors, "require_interactive", lambda command=None: None)


@pytest.fixture(autouse=True)
def _no_real_tunnel_probe(monkeypatch):
    """Refuse to make a real HTTPS request to a tunnel URL.

    ``publish_miniapp_button`` probes the URL before publishing, and
    ``tunnel.probe_public_url`` retries with delays — a test that reaches
    it unmocked makes real network calls and takes over a minute. Found
    the hard way: a test written for this very change sat there for 84
    seconds resolving ``tunnel.example``.

    Defaults to "reachable" because that is what almost every caller
    wants to assume; a test about unreachability overrides it.
    """
    async def _reachable(url, *a, **k):
        return True

    monkeypatch.setattr("aipager.miniapp.tunnel.probe_public_url", _reachable)


@pytest.fixture(autouse=True)
def _no_real_tunnel_lookup(monkeypatch):
    """Never look a tunnel's made-up address up in real DNS. "It resolves"
    is the default: a probe that fails then counts as a dead link, with no
    wait for DNS; a test about that wait overrides it."""
    async def _resolves(host):
        return True

    async def _connected(proc):
        return True

    monkeypatch.setattr("aipager.miniapp.tunnel_manager._address_in_dns", _resolves)
    monkeypatch.setattr("aipager.miniapp.tunnel_manager._connected", _connected)


@pytest.fixture(autouse=True)
def _fresh_tunnel_state(monkeypatch):
    """The managed tunnel's in-memory state and /app's attempt hook are
    module globals (aipager.miniapp.tunnel_state): every test starts with
    none, and one test's manager never leaks into the next."""
    from aipager.miniapp import tunnel_state

    monkeypatch.setattr(tunnel_state, "_status", None)
    monkeypatch.setattr(tunnel_state, "_attempt_hook", None)


# Captured before the fixture above can stub it, so tests OF the probe
# itself can restore the real implementation.
from aipager.miniapp import tunnel as _tunnel  # noqa: E402

REAL_PROBE_PUBLIC_URL = _tunnel.probe_public_url


@pytest.fixture
def real_probe_public_url(monkeypatch):
    """Restore the genuine probe for tests that exercise it directly."""
    monkeypatch.setattr(_tunnel, "probe_public_url", REAL_PROBE_PUBLIC_URL)
    return REAL_PROBE_PUBLIC_URL


@pytest.fixture(autouse=True)
def _no_real_credential_probe(monkeypatch):
    """Refuse to actually run ``claude -p`` from the test suite.

    ``claude_resolve.validate_credential`` spends a real API call on the
    operator's account every time it runs. One unmocked test is a few
    cents; one unmocked test in CI, on every push, is a standing charge —
    and it would also hit the network from a sandbox that is supposed to
    have none. ``_run_probe`` exists as a separate function purely to be
    this seam: a test that wants a particular probe outcome patches
    ``validate_credential`` (or ``_run_probe``) explicitly.
    """
    def _refuse(claude_path, env, cwd, timeout):
        raise AssertionError(
            "test tried to run the real `claude -p` credential probe "
            f"({claude_path!r}) — this costs money and hits the network. "
            "Patch aipager.claude_resolve.validate_credential (or "
            "._run_probe) in your test instead."
        )

    monkeypatch.setattr("aipager.claude_resolve._run_probe", _refuse)


@pytest.fixture(autouse=True)
def _no_real_service_manager(request, monkeypatch):
    """Refuse to drive the real systemd/launchd session by default.

    ``service._install_linux()`` ends with
    ``systemctl --user enable --now aipager.service`` — the SAME unit name
    the operator's live daemon runs under on this machine. A test reaching
    it unmocked would enable, start or restart their actual daemon, and
    ``_post_install_probe()`` would then poke the live control socket.

    The sibling ``_no_real_login_shell_probe`` above already guards the
    other real-subprocess path in this module; this closes the pair. The
    log readers (``_logs_linux`` shelling to ``journalctl``,
    ``_logs_macos`` to ``tail``) are blocked too — they are read-only so
    they cannot corrupt anything, but ``journalctl --follow`` would hang
    a future unmocked test rather than fail it. Both guards exist because
    this suite has a history of reaching past its sandbox —
    ``tests/conftest.py``'s own ``/tmp``-socket guard documents a run that
    unlinked the live daemon's hook socket and left hooks silently dead.

    Commands that are not a service manager (``_run(["x"])`` in the tests
    of ``_run`` itself) pass through untouched.
    """

    from aipager import service as _service

    real_run = _service._run          # delegate, do not replace

    def _guarded(cmd, *a, **kw):
        head = str(cmd[0]) if cmd else ""
        if head.rsplit("/", 1)[-1] in ("systemctl", "launchctl", "journalctl",
                                       "tail", "systemd-run"):
            raise AssertionError(
                f"test invoked the real service manager: {cmd!r}. This can "
                "enable/restart the operator's live aipager.service, and "
                "`journalctl --follow` would hang the run. "
                "Monkeypatch aipager.service._run in your test instead."
            )
        # Everything else runs for real — the tests OF _run pass fake argv
        # like ["x"] and assert on its genuine exit codes, so replacing it
        # wholesale would break the thing this guard is meant to protect.
        return real_run(cmd, *a, **kw)

    if "e2e" not in request.keywords:
        monkeypatch.setattr("aipager.service._run", _guarded)


@pytest.fixture(autouse=True)
def _block_real_telegram_http(monkeypatch):
    """Fail loudly rather than POST to api.telegram.org.

    ``rich_message._post`` is the single transport for every raw Telegram
    call, so blocking it here covers send_rich_message, edit_message_text_rich
    and anything added later. Tests that exercise the transport patch ``_post``
    themselves; a function-scoped patch inside the test body wins over this one.
    """
    async def _refuse(method, payload, *, kind: str = "blocking"):
        # ``kind`` mirrors the real seam (roadmap 8.21). Without it a
        # skip-kind call would raise TypeError here instead of this
        # AssertionError, and the rich path's own `except Exception` would
        # swallow it into a silent ``None`` — the guard would look like it
        # had passed.
        raise AssertionError(
            f"test attempted a real Telegram API call: {method}. "
            "Mock aipager.bot.rich_message._post (or the calling helper)."
        )

    monkeypatch.setattr("aipager.bot.rich_message._post", _refuse)


def flood_files() -> dict[str, str]:
    """Where the daemon's three flood files are now, by their names in
    ``aipager.config``."""
    from aipager import config
    return {name: getattr(config, name) for name in (
        "FLOOD_MUTE_FILE", "FLOOD_BACKOFF_FILE", "FLOOD_STATE_FILE")}


@contextlib.contextmanager
def flood_files_at(where: dict[str, str]):
    from aipager import config
    with pytest.MonkeyPatch.context() as again:
        for name, path in where.items():
            again.setattr(config, name, path)
        yield


@pytest.fixture(autouse=True)
def _isolate_flood_mute(_isolate_home_paths, tmp_path, monkeypatch):
    """No test inherits another's flood mute, leaks a rate limiter into
    ``rich_message``, or touches the live daemon's flood-mute signal file.

    DEPENDS ON ``_isolate_home_paths``, and that parameter is load-bearing
    (review rev-iter1-009). This fixture calls ``flood_state.clear()``,
    which unlinks ``config.FLOOD_STATE_FILE`` — and that path defaults
    into the operator's REAL ``~/.claude/``, which ``_guard_real_home``
    deliberately does not watch. Without the dependency the ordering holds
    only because pytest instantiates same-scope autouse fixtures in
    definition order, so MOVING EITHER FIXTURE would start deleting the
    operator's live flood state on every test. ``_reset_preferences_cache``
    declares the same dependency for the same reason.

    ``bot/flood.py``'s registry is module-level daemon state — a mute
    armed by one test would silently skip every send in the next — and
    its signal file defaults to the real ``$XDG_RUNTIME_DIR``, where the
    operator's daemon writes (and ``aipager status`` reads) its own. The
    path is moved FIRST, then the registry cleared, so the clear can only
    ever unlink the tmp copy.

    ``FLOOD_BACKOFF_FILE`` (roadmap 8.21) is the second file of the same
    kind — written by ``bot/flood_budget.py`` while a chat is backing off
    from a 429 — and defaults beside the live daemon's own socket, so it
    is moved here too. Any test that arms a backoff would otherwise write
    into ``$XDG_RUNTIME_DIR`` next to the running daemon's files.
    """
    monkeypatch.setattr("aipager.config.FLOOD_MUTE_FILE",
                        str(tmp_path / "aipager-flood-mute.json"))
    monkeypatch.setattr("aipager.config.FLOOD_BACKOFF_FILE",
                        str(tmp_path / "aipager-flood-backoff.json"))
    from aipager.bot import chat_migration, flood, flood_state, held, rich_message

    # The daemon's "follow an upgraded group" hook (roadmap 8.87) is set by
    # `start()`: a bot started by one test must never be migrated by a
    # ChatMigrated another test provokes.
    monkeypatch.setattr(chat_migration, "_handler", None)
    monkeypatch.setattr(chat_migration, "_tasks", set())
    flood.MUTE.clear()
    # The 8.29 held-answer buffer is module-level daemon state of exactly
    # the same kind: an answer held by one test would be delivered by the
    # next one's flush. And `flood_state`'s dirty flag + write throttle
    # would otherwise make "did this write?" depend on test ordering.
    held.HELD.clear()
    flood_state.clear()
    # The outbox of files Claude sends holds deliveries waiting for the
    # same mute: the same kind of state (aipager/bot/outbox.py), and its
    # upload lock belongs to one event loop.
    from aipager.bot import outbox
    outbox.OUTBOX.clear()
    monkeypatch.setattr(outbox, "_upload_lock", None)
    monkeypatch.setattr("aipager.session_monitor._outbox_swept_at", None)
    monkeypatch.setattr(rich_message, "_rate_limiter", None)
    moved = flood_files()
    yield
    # A test that reloads ``aipager.config`` or undoes the shared monkeypatch
    # has put the real paths back by now: the clears below then deleted the
    # live daemon's flood files (seen 2026-12-29). Move them again first.
    with flood_files_at(moved):
        flood.MUTE.clear()
        held.HELD.clear()
        outbox.OUTBOX.clear()
        flood_state.clear()


class _NoSignalOs:
    """``os`` for the wizard's daemon_io in tests: everything real except
    ``kill``, which no test may send to a real process. A test that wants
    to see the signal patches ``daemon_io.os.kill`` itself."""

    def __getattr__(self, name):
        return getattr(os, name)

    @staticmethod
    def kill(pid, sig):
        raise AssertionError(
            f"a test tried to send signal {sig} to real pid {pid}")


@pytest.fixture(autouse=True)
def _wizard_never_signals_the_daemon(tmp_path, monkeypatch):
    """``aipager config`` now sends the running daemon a live reload
    (SIGUSR1, roadmap 8.80) after scope edits. In tests its daemon probe
    finds no socket (so no pgrep, no systemctl, no PID), and ``os.kill``
    refuses outright: SIGUSR1's default action terminates a process."""
    from aipager.wizard import daemon_io
    monkeypatch.setattr(daemon_io, "_socket_path",
                        lambda: str(tmp_path / "no-daemon.sock"))
    monkeypatch.setattr(daemon_io, "os", _NoSignalOs())


def _control_socket_path() -> Path:
    """Resolve the daemon's control socket once, for the whole session.

    The caller must resolve this a single time and reuse the result for
    both the before and after snapshot. Re-deriving it per call would
    read whatever ``config.SOCKET_PATH`` happens to be at that moment, so
    a test that reloads ``aipager.config`` under a different
    ``$XDG_RUNTIME_DIR`` and fails to restore it would make the two
    snapshots describe two different files — reporting a socket as
    "unlinked" that nothing ever touched.
    """
    from aipager import config

    return Path(config.SOCKET_PATH)


def _snapshot_live_sockets(control_sock: Path) -> set[str]:
    tmp = Path("/tmp")
    socks = {str(p) for p in tmp.glob("claude-dtach-*.sock")}
    # The control socket moved to $XDG_RUNTIME_DIR, so the hardcoded /tmp
    # path no longer describes where the live daemon binds. Snapshot the
    # resolved location too, or this guard silently stops covering the
    # very socket it was written to protect on any host with
    # $XDG_RUNTIME_DIR set.
    for sock in (tmp / "aipager.sock", control_sock):
        if sock.exists():
            socks.add(str(sock))
    return socks


@pytest.fixture(scope="session", autouse=True)
def _guard_live_sockets():
    """Fail the run if the suite unlinked a live daemon or session socket.

    The sibling ``_guard_real_home`` covers ``$HOME`` only, which is why
    this hole stayed open: ``updater._remove_tmp_sockets`` deletes the
    resolved ``config.SOCKET_PATH``, ``/tmp/aipager.sock`` and every
    ``/tmp/claude-dtach-*.sock``, so a test invoking it without
    redirecting both ``updater.Path`` **and** ``config.SOCKET_PATH``
    runs it against the real paths. That happened — the host daemon's
    hook socket was unlinked mid-suite and hooks then stayed silently
    dead, because
    the daemon goes on serving the now-unreachable bound socket. The
    dtach sockets are worse: their sessions keep running but can never
    be reattached.

    Guarded for existence rather than mtime: a session starting mid-run
    legitimately adds a socket, but nothing the suite does may remove
    one. ``/tmp/claude-status-*.json`` is deliberately excluded — live
    sessions rewrite it every few seconds, so it would false-positive.
    """
    # Resolved once, deliberately — see _control_socket_path.
    control_sock = _control_socket_path()
    before = _snapshot_live_sockets(control_sock)
    yield
    gone = sorted(before - _snapshot_live_sockets(control_sock))
    if gone:
        pytest.fail(
            "tests unlinked live sockets:\n  "
            + "\n  ".join(gone)
            + "\n\nSandbox the responsible test by redirecting that "
              "module's Path to tmp_path. (If you stopped the daemon or "
              "a session while the suite ran, this is a false positive.)"
        )


@pytest.fixture
def tmp_state_file(tmp_path, monkeypatch):
    """Redirect SESSION_STATE_FILE so tests never touch the real one."""
    target = tmp_path / "sessions.json"
    monkeypatch.setattr("aipager.state.SESSION_STATE_FILE", target)
    monkeypatch.setattr("aipager.status.SESSION_STATE_FILE", target)
    return target


@pytest.fixture(autouse=True)
def _isolate_session_tmp_files(tmp_path, monkeypatch):
    """Redirect every per-session file the daemon keeps under ``/tmp`` to
    ``tmp_path`` for every test: the policy snapshot
    (``/tmp/claude-policy-<session>.json``), the reply-context file
    (``/tmp/claude-reply-<session>.txt``) and the upload folder
    (``/tmp/aipager-files``).

    A live session's snapshot is what its safety hook reads. A test that
    ran the ``/kill`` path for a session named like a live one deleted
    that session's real snapshot (incident 2026-09-28: the card-lifecycle
    harness used a live session's name), and the next turn the session
    woke itself for was then held to the restrictive floor: the owner's
    Bash blocked and the session halted. Patched on the module AND on every
    module that bound the name at import time (``enforce`` imports
    ``reply_context_path``, ``handlers`` imports ``FILE_DOWNLOAD_DIR``);
    ``session_ops`` imports inside its functions and so reads the patched
    module attribute. ``notes_dir`` is redirected by
    :func:`_isolate_notes_dir` below. Tests that patch one of these
    themselves still win: their ``monkeypatch.setattr`` runs after this.
    """
    base = tmp_path / "session-tmp"
    snap = lambda name: base / f"claude-policy-{name}.json"  # noqa: E731
    reply = lambda name: base / f"claude-reply-{name}.txt"  # noqa: E731
    monkeypatch.setattr("aipager.policy_snapshot.snapshot_path", snap)
    monkeypatch.setattr("aipager.cli.daemon._adopt_leftovers", lambda *a, **k: None)
    monkeypatch.setattr("aipager.policy_snapshot.reply_context_path", reply)
    monkeypatch.setattr("aipager.dtach.enforce.reply_context_path", reply)
    downloads = base / "aipager-files"
    monkeypatch.setattr("aipager.config.FILE_DOWNLOAD_DIR", downloads)
    monkeypatch.setattr("aipager.bot.handlers.FILE_DOWNLOAD_DIR", downloads)
    # Claude Code background jobs: the daemon's job links and pid map
    # decide which session a worker's hooks count for, and the exit file
    # says why a session ended. A test must never plant or remove a live
    # one.
    monkeypatch.setattr("aipager.dtach.bg_jobs.link_path",
                        lambda job: base / f"claude-bgjob-{job}.json")
    monkeypatch.setattr("aipager.dtach.bg_jobs.pidmap_path",
                        lambda: base / "claude-bgjob-pids.json")
    monkeypatch.setattr("aipager.dtach.bg_jobs.exit_path",
                        lambda name: base / f"claude-exit-{name}.json")
    # The suite may itself run inside a Claude Code session or one of its
    # background workers: the hook must see neither's own variables
    # (a test that wants one sets it).
    monkeypatch.delenv("CLAUDE_JOB_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    # The terminal guard's parked probe and the Claude config folder the
    # daemon reads (aipager/claude_jobs.py) start fresh in every test: a
    # probe one test wired (the daemon wiring does) or a folder another
    # test's home resolved to never carries over.
    from aipager import claude_jobs
    from aipager.dtach import inject as _inject
    monkeypatch.setattr(_inject, "_parked_probe", _inject._never_parked)
    monkeypatch.setattr(_inject, "_PARK_WARNED", {})
    monkeypatch.setattr(claude_jobs, "_config_cache", None)


@pytest.fixture(scope="session", autouse=True)
def _guard_live_session_files():
    """Fail the run if the suite removed a live session's policy snapshot
    or reply-context file from ``/tmp`` (the per-test redirect above
    prevents it; this catches a module that binds a new path at import
    time and slips past it). Existence only, like
    :func:`_guard_live_sockets`: a live session rewrites its snapshot on
    every prompt, so a content check would false-positive, but nothing
    the suite does may remove one. An overwrite or a planted file is NOT
    detected here: the per-test redirect and ``tests/test_tmp_isolation.py``
    are the defence against those."""
    import glob

    def _live() -> set[str]:
        return (set(glob.glob("/tmp/claude-policy-*.json"))
                | set(glob.glob("/tmp/claude-reply-*.txt"))
                | set(glob.glob("/tmp/claude-bgjob-*.json"))
                | set(glob.glob("/tmp/claude-exit-*.json")))

    before = _live()
    yield
    gone = sorted(before - _live())
    if gone:
        pytest.fail(
            "tests removed live session files:\n  " + "\n  ".join(gone)
            + "\n\nRedirect the responsible path in "
              "_isolate_session_tmp_files. (If a session ended while the "
              "suite ran, this is a false positive.)"
        )


@pytest.fixture(autouse=True)
def _isolate_peer_receipts(tmp_path, monkeypatch):
    """Redirect the receipt store of messages between Claude sessions
    (``peer_auth.store_dir``, under ``~/.local/state/aipager``) to tmp for
    every test: a test that lets a SendMessage through must never write a
    receipt into the operator's real state folder."""
    store = tmp_path / "home" / ".local" / "state" / "aipager" / "peer"
    monkeypatch.setattr("aipager.peer_auth.store_dir", lambda: store)


@pytest.fixture(autouse=True)
def _isolate_schedules(tmp_path, monkeypatch):
    """The rights of scheduled prompts live in the home
    (``policy_snapshot.schedules_root``): to tmp for every test."""
    root = tmp_path / "home" / ".local" / "state" / "aipager" / "schedules" / "main"
    monkeypatch.setattr("aipager.policy_snapshot.schedules_root", lambda: root)


@pytest.fixture(autouse=True)
def _isolate_notes_dir(tmp_path, monkeypatch):
    """Redirect ``policy_snapshot.notes_dir`` to ``tmp_path`` for every test.

    Unlike the single-slot policy snapshot (one file per session,
    idempotently overwritten on every write), a queue-handoff note is a
    NEW file per message, never overwritten — so two tests that reuse
    the same session name (most fixtures use ``"claude-x"``/``"claude-
    jim"``) would silently accumulate each other's notes in real
    ``/tmp/claude-notes-<session>/`` across the whole run, well beyond
    the single test that wrote them. That is both a "must never write to
    real /tmp" violation and a source of cross-test pollution: a note
    left behind by one test's ``_inject_prompt`` call became "an
    outstanding note from a different sender" in the very next test that
    happened to reuse the same session name, holding a message that test
    expected to inject immediately.

    A per-test ``tmp_path`` closes both problems at once. Tests that
    want to observe note behaviour directly (e.g.
    ``tests/test_note_merge_invariant.py``,
    ``tests/test_queue_pickup_matching.py``) can still read/write
    through ``aipager.policy_snapshot.notes_dir(name)`` themselves — it
    resolves to the same redirected path.
    """
    base = tmp_path / "notes"
    monkeypatch.setattr(
        "aipager.policy_snapshot.notes_dir",
        lambda session_name: base / f"claude-notes-{session_name}",
    )


@pytest.fixture(autouse=True)
def _isolate_model_switch_marker(tmp_path, monkeypatch):
    """Redirect the PreModelSwitch marker (``aipager-modelswitch-*.json``,
    normally beside the daemon's control socket in $XDG_RUNTIME_DIR or
    /tmp) into ``tmp_path`` for every test. A model switch in any test
    writes one, and a real one could pre-approve a real session's switch."""
    from aipager.dtach import model_switch_marker

    base = tmp_path / "modelswitch"
    base.mkdir(exist_ok=True)
    real = model_switch_marker.marker_path
    monkeypatch.setattr(
        model_switch_marker, "marker_path",
        lambda _base_dir, session: base / f"aipager-modelswitch-{session}.json",
    )
    return real


@pytest.fixture
def real_marker_path(_isolate_model_switch_marker):
    """The unredirected ``model_switch_marker.marker_path`` — for the one
    test that checks the daemon and the hook agree on the directory. Use
    it only with a ``base_dir`` under ``tmp_path``."""
    return _isolate_model_switch_marker


@pytest.fixture
def run_async():
    """Run a coroutine to completion in a fresh event loop.

    Tests use this instead of `asyncio.run(...)` so that a single
    test file can interleave sync setup with `await` calls without
    inheriting an event loop from another fixture.

    When the test ends, every loop it made is shut down the way
    ``asyncio.run`` ends: what is still running is cancelled and the loop
    closed (roadmap 8.116). Left pending on an abandoned loop, a task (a
    keystroke-answer watch, a spawned send) used to be destroyed whenever
    the garbage collector reached it, and asyncio's "Task was destroyed but
    it is pending!" then landed in an unrelated test's log. A test may still
    look at a task between its calls: nothing is cancelled before it ends.
    """
    runner = LoopRunner()
    yield runner
    runner.close()


class LoopRunner:
    """``run_async``'s runner: one fresh loop per call, all shut down by
    :meth:`close` (see the fixture)."""

    #: How long :meth:`close` lets cancelled tasks finish their cleanup.
    CLOSE_WAIT_SECONDS = 5.0

    def __init__(self):
        self.loops: list[asyncio.AbstractEventLoop] = []

    def __call__(self, coro):
        loop = asyncio.new_event_loop()
        self.loops.append(loop)
        return loop.run_until_complete(coro)

    def close(self) -> None:
        for loop in self.loops:
            if loop.is_closed():
                continue
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.wait(pending, timeout=self.CLOSE_WAIT_SECONDS))
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()
        self.loops.clear()



@pytest.fixture
def steady_clock(monkeypatch):
    """A monotonic clock pinned far from zero, for tests that fabricate
    "N seconds ago" stamps.

    ``time.monotonic()`` is seconds since boot. A test that writes
    ``time.monotonic() - 180`` is correct on a workstation with days of
    uptime and silently broken on a freshly booted CI runner, where the
    result is NEGATIVE. Negative is not merely ugly here: it loses
    ``session_monitor._quiet_since``'s ``max(last_hook_at,
    busy_started_at)`` to whichever field still holds its ``0.0``
    default, and that ``or None`` then skips the branch under test
    entirely — the assertion fails for a reason unrelated to the logic
    it names.

    Ten tests failed on all four CI Pythons for exactly this reason
    while passing here, because this machine had six days of uptime.
    Production is unaffected: real ``time.monotonic()`` is never
    negative.

    Only the target modules' own ``time`` reference is rebound, never the
    global module — asyncio's event loop reads ``time.monotonic()`` for
    every timer, and shifting that under a running loop would break
    sleeps and timeouts across the suite.
    """
    import importlib
    import types

    real = time.monotonic
    origin = real()
    base = 1_000_000.0

    def now():
        return base + (real() - origin)

    fake = types.SimpleNamespace(
        monotonic=now, time=time.time, sleep=time.sleep,
    )
    for modname in ("aipager.session_monitor", "aipager.bot.animation"):
        monkeypatch.setattr(importlib.import_module(modname), "time", fake)
    return now


#: Every production module that spawns through its own
#: ``_create_subprocess_exec`` seam. Each seam is bound to the real function
#: at import, so patching the global ``asyncio.create_subprocess_exec`` no
#: longer reaches these call sites; a tripwire that means "nothing may
#: spawn" must go through :func:`forbid_every_spawn`.
#: tests/test_no_global_asyncio_patch.py fails if a module grows a spawn
#: seam that is not listed here.
SPAWN_SEAMS = (
    "aipager.bot.handlers._create_subprocess_exec",
    "aipager.claude_jobs._create_subprocess_exec",
    "aipager.dtach.inject._create_subprocess_exec",
    "aipager.usage_refresh._create_subprocess_exec",
    "aipager.artifacts.helper._create_subprocess_exec",
)


def forbid_every_spawn(monkeypatch, fake) -> None:
    """Route EVERY subprocess spawn in the process to *fake*, a tripwire.

    The global ``asyncio.create_subprocess_exec`` (modules that call it at
    call time, e.g. ``miniapp/diff.py``'s git) plus each module seam in
    :data:`SPAWN_SEAMS`. Only for fakes that raise or record: a global
    replacement is deliberate here, because "nothing anywhere spawns" is
    the claim under test.
    """
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    for target in SPAWN_SEAMS:
        monkeypatch.setattr(target, fake)


@pytest.fixture(autouse=True)
def _never_spawn_real_dtach(monkeypatch):
    """Make it impossible for a test to fork a real dtach + claude.

    `dtach/launcher.launch()` validates its argument and then, if the
    name passed, resolves dtach and spawns. Several tests call it purely
    to assert a REJECTION — and are therefore kept from spawning only by
    the very check they are testing. Weaken that check (as mutation
    testing routinely does) and the suite forks a real
    `dtach -n /tmp/claude-dtach-<name>.sock -Ez env … claude …` against
    the operator's own machine. That happened three times during review
    of this suite, twice leaving live `claude` processes behind.

    `dtach-bin` ships a real dtach binary, so `_resolve_dtach()` succeeds
    on a normal dev box and on CI alike; returning None here makes
    `launch()` fail fast with "dtach not installed" instead. Tests that
    genuinely exercise the spawn path override this with their own
    `monkeypatch.setattr` — a later monkeypatch wins — so nothing that
    needs the real seam loses it.

    Autouse rather than opt-in for the same reason as the config
    isolation fixtures above: one forgotten stub is all it takes, and
    the failure mode is a stray process on someone's machine rather than
    a red test.
    """
    # BOTH resolvers. `dtach/launcher.py` and `dtach/inject.py` each define
    # their own `_resolve_dtach`, and they spawn independently: the launcher
    # is the `aipager session` CLI path, `inject.launch_session` is the
    # daemon's. Patching only the launcher left the inject path wide open,
    # and it really did fire — test sessions `r1`, `jim`, `perms` and
    # `newName__d…` were spawned for real, discovered by the live daemon's
    # socket scan, and adopted into the operator's own session list.
    monkeypatch.setattr("aipager.dtach.launcher._resolve_dtach",
                        lambda: None, raising=False)
    # `_DTACH`, not `_resolve_dtach`: inject resolves the binary ONCE at
    # import time into a module constant (`inject.py:198`), so patching the
    # resolver has no effect at all — verified by watching a probe spawn a
    # real session regardless. The constant is what `launch_session` execs.
    monkeypatch.setattr("aipager.dtach.inject._DTACH",
                        "/nonexistent/dtach-blocked-in-tests", raising=False)


@pytest.fixture(autouse=True)
def _never_run_real_claude_commands(monkeypatch):
    """``aipager.claude_jobs`` runs ``claude stop <job>`` and ``claude
    agents --json`` (a background job of the operator's own could be
    stopped). With no resolved binary it falls back to ``claude`` on PATH,
    which on a dev box is the real one. Both runner seams refuse in every
    test; a test that exercises them sets its own fake (a later
    ``monkeypatch.setattr`` wins). The runners turn the refusal into "no
    claude", so nothing is ever spawned."""
    async def _refuse_exec(*_args, **_kwargs):
        raise AssertionError("a test ran a real claude command (claude_jobs)")

    def _refuse_run(*_args, **_kwargs):
        raise AssertionError("a test ran a real claude command (claude_jobs)")

    monkeypatch.setattr("aipager.claude_jobs._create_subprocess_exec", _refuse_exec)
    monkeypatch.setattr("aipager.claude_jobs._subprocess_run", _refuse_run)


@pytest.fixture(autouse=True)
def _never_run_real_usage_check(monkeypatch):
    """``aipager.usage_refresh`` runs the real ``claude`` (the resolved
    binary, else ``claude`` on PATH) to ask for plan limits, and signals
    its process group. Both seams refuse in every test; a test that runs
    a check sets its own fake (``fake_usage_check``, a later setattr
    wins). The check turns a refusal into a quiet "failed", so every
    refusal is recorded and fails the test at teardown."""
    refused: list[str] = []

    async def _refuse_exec(*_args, **_kwargs):
        refused.append("spawn")
        raise AssertionError("a test ran a real claude (usage_refresh)")

    def _refuse_killpg(*_args, **_kwargs):
        refused.append("killpg")
        raise AssertionError("a test signalled a real process group (usage_refresh)")

    monkeypatch.setattr("aipager.usage_refresh._create_subprocess_exec", _refuse_exec)
    monkeypatch.setattr("aipager.usage_refresh._killpg", _refuse_killpg)
    yield
    assert not refused, (f"usage_refresh tried {refused} with no fake set: use the "
                         "fake_usage_check fixture")


@pytest.fixture(autouse=True)
def _never_run_real_artifacts_helper(monkeypatch):
    """``aipager.artifacts.helper`` runs the real ``claude`` (a headless
    Claude Code serving the artifacts connector) and signals its process
    group. Both seams refuse in every test, the sign-in is never worked
    out from the real environment, and every test starts with a new
    helper and service (no list, page or ticket carried over). A test that
    runs the helper sets its own fakes (a later setattr wins)."""
    from aipager.artifacts import helper, service
    refused: list[str] = []

    async def _refuse_exec(*_args, **_kwargs):
        refused.append("spawn")
        raise AssertionError("a test ran a real claude (artifacts helper)")

    def _refuse_killpg(*_args, **_kwargs):
        refused.append("killpg")
        raise AssertionError("a test signalled a real process group (artifacts helper)")

    def _refuse_env():
        refused.append("env")
        raise AssertionError("a test read the real sign-in (artifacts helper)")

    monkeypatch.setattr(helper, "_create_subprocess_exec", _refuse_exec)
    monkeypatch.setattr(helper, "_killpg", _refuse_killpg)
    monkeypatch.setattr(helper, "_launch_env", _refuse_env)
    fresh = helper.Helper()
    monkeypatch.setattr(helper, "HELPER", fresh)
    monkeypatch.setattr(service, "SERVICE", service.ArtifactService(fresh))
    yield
    assert not refused, (f"the artifacts helper tried {refused} with no fake set")


class FakeUsageStream:
    """The stdout of a fake check process: lines handed out one by one,
    then the answer, then EOF; ``hang`` gives no answer and makes
    ``readline`` wait until the process is killed."""

    def __init__(self, proc):
        self._proc = proc

    async def readline(self) -> bytes:
        proc = self._proc
        while True:
            if proc.lines:
                item = proc.lines.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            if proc.request_id is not None and proc.answer is not None and not proc.hang:
                answer, proc.answer = proc.answer, None
                return proc.render(answer)
            if proc.returncode is not None or not proc.hang:
                return b""
            await proc.killed.wait()

    async def read(self, _n: int = -1) -> bytes:
        return b""


class FakeUsageStdin:
    def __init__(self, proc):
        self._proc = proc
        self.closed = False

    def write(self, data: bytes) -> None:
        import json as _json
        self._proc.written.append(data)
        try:
            self._proc.request_id = _json.loads(data)["request_id"]
        except (ValueError, KeyError, TypeError):
            pass

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeUsageProcess:
    """A ``claude -p`` check process. ``answer`` is the inner response
    body (``{"rate_limits": ...}``), an ``("error", text)`` pair for an
    error reply, or None (no answer: EOF, or a hang)."""

    def __init__(self, pid, answer, *, hang=False, exit_on_close=True, lines=()):
        import asyncio as _asyncio
        self.pid = pid
        self.answer = answer
        self.hang = hang
        self.exit_on_close = exit_on_close
        self.lines = list(lines)
        self.written: list[bytes] = []
        self.request_id = None
        self.returncode = None
        self.killed = _asyncio.Event()
        self.stdin = FakeUsageStdin(self)
        self.stdout = FakeUsageStream(self)
        self.waits = 0

    def render(self, answer) -> bytes:
        import json as _json
        if isinstance(answer, tuple) and answer[0] == "error":
            response = {"subtype": "error", "request_id": self.request_id, "error": answer[1]}
        else:
            response = {"subtype": "success", "request_id": self.request_id,
                        "response": answer}
        return (_json.dumps({"type": "control_response", "response": response})
                + "\n").encode()

    def exit(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
        self.killed.set()

    async def wait(self) -> int:
        self.waits += 1
        if self.returncode is None and self.exit_on_close and self.stdin.closed \
                and not self.hang:
            self.returncode = 0
        while self.returncode is None:
            await self.killed.wait()
        return self.returncode

    async def communicate(self, _input=None):
        self.stdin.close()
        await self.wait()
        return b"", b""


class FakeUsageCheck:
    """``fake_usage_check``: the check's spawn and killpg seams, faked.
    Set ``answer`` (see :class:`FakeUsageProcess`), ``hang``,
    ``exit_on_close``, ``ignore_term``, ``lines`` or ``spawn_error``
    before the check;
    ``spawns`` holds ``(argv, kwargs)`` per spawn, ``signals`` every
    ``(pgid, sig)``, ``procs`` the processes. The default answer is plan
    limits like Claude Code's (42% and 61%)."""

    def __init__(self):
        import time as _time
        from datetime import datetime, timezone
        now = int(_time.time())

        def iso(ts):
            return datetime.fromtimestamp(ts, timezone.utc).isoformat()
        self.five_resets = now + 3 * 3600
        self.week_resets = now + 2 * 86400
        self.answer = {"rate_limits_available": True, "subscription_type": "max",
                       "rate_limits": {
                           "five_hour": {"utilization": 42, "resets_at": iso(self.five_resets)},
                           "seven_day": {"utilization": 61, "resets_at": iso(self.week_resets)},
                           "seven_day_opus": None}}
        self.hang = False
        self.exit_on_close = True
        self.lines: list = []
        self.spawn_error: BaseException | None = None
        #: The process ignores SIGTERM (only SIGKILL ends it).
        self.ignore_term = False
        self.spawns: list = []
        self.signals: list = []
        self.procs: list = []
        self._pids = 4_000_000

    def unsupported(self):
        self.answer = ("error", "Unsupported control request subtype: get_usage")

    def unavailable(self):
        self.answer = {"rate_limits_available": False, "subscription_type": None,
                       "rate_limits": None}

    def no_windows(self):
        self.answer = {"rate_limits_available": True, "rate_limits": None}

    async def spawn(self, *argv, **kwargs):
        self.spawns.append((argv, kwargs))
        if self.spawn_error is not None:
            raise self.spawn_error
        self._pids += 1
        proc = FakeUsageProcess(self._pids, self.answer, hang=self.hang,
                                exit_on_close=self.exit_on_close, lines=list(self.lines))
        proc.ignore_term = self.ignore_term
        self.procs.append(proc)
        return proc

    def killpg(self, pgid, sig):
        import signal as _signal
        self.signals.append((pgid, sig))
        for proc in self.procs:
            if proc.pid == pgid and (sig == _signal.SIGKILL or not getattr(
                    proc, "ignore_term", False)):
                proc.exit(-int(sig))


@pytest.fixture
def fake_usage_check(monkeypatch):
    """Fake the plan-limits check's process (``aipager.usage_refresh``):
    by default Claude Code answers 42% (five_hour) and 61% (seven_day)."""
    fake = FakeUsageCheck()

    async def _binary_in_thread(fn, *args):
        return fn(*args) if fn is not _real_binary else "/fake/bin/claude"

    from aipager import usage_refresh
    _real_binary = usage_refresh._binary
    monkeypatch.setattr(usage_refresh, "_create_subprocess_exec", fake.spawn)
    monkeypatch.setattr(usage_refresh, "_killpg", fake.killpg)
    monkeypatch.setattr(usage_refresh, "_to_thread", _binary_in_thread)
    return fake


@pytest.fixture
def quiet_usage_check(fake_usage_check):
    """A plan-limits check that changes nothing shown: Claude Code answers
    that it does not know the request (no reading, no line). For tests of
    /usage and /api/usage written before checks existed."""
    fake_usage_check.unsupported()
    return fake_usage_check


@pytest.fixture(autouse=True)
def _no_live_dtach_sockets_at_load(monkeypatch):
    """``SessionRegistry.load`` asks which sessions have a live dtach
    socket (``inject.live_session_names``), and the real answer is the
    operator's own sessions under ``/tmp``. Every test sees none unless it
    says otherwise (``monkeypatch.setattr(inject, "live_session_names",
    lambda: {...})``, a later patch wins), so a fixture session sharing a
    name with a running one never loads differently on this machine than
    on CI. ``inject.list_sessions`` (the monitor's scan) reads the
    sockets through its own helper and is not touched."""
    monkeypatch.setattr("aipager.dtach.inject.live_session_names",
                        lambda: set())


_REAL_DTACH_PREFIXES = ("/tmp/claude-dtach-",)


@pytest.fixture(autouse=True)
def _never_kill_a_live_dtach_session(monkeypatch):
    """``inject.kill_session`` SIGTERMs whatever holds the session's socket,
    and the default socket folder is the operator's own (``/tmp``): a test
    session named like a running one (``claude-dev``) would end it. Every
    switch and restart reaches the kill, a busy one's "Stop & switch" too
    since roadmap 8.137, so a test that forgets to replace it must never
    reach a real socket. A socket under the real prefix is refused (False,
    nothing signalled, a warning logged); one a test put in its own
    folder (``_sock_path`` or ``SOCK_PREFIX`` patched) is killed for real.
    Tests that replace ``kill_session`` themselves still win."""
    from aipager.dtach import inject
    real = inject.kill_session
    prefixes = tuple({*_REAL_DTACH_PREFIXES, inject.instance.dtach_sock_prefix()})

    async def _guarded(session, *a, **kw):
        sock = inject._sock_path(session)
        if sock.startswith(prefixes):
            # What kill_session does before it looks at the socket still
            # happens: the session's pending input-box wipe is forgotten.
            inject._PENDING_WIPE.pop(session, None)
            logging.getLogger("tests.conftest").warning(
                "test guard: refused to kill %s (a real dtach socket path: %s)",
                session, sock)
            return False
        return await real(session, *a, **kw)

    monkeypatch.setattr(inject, "kill_session", _guarded)


@pytest.fixture(autouse=True)
def _fresh_terminal_write_stamps(monkeypatch):
    """Start every test with no record of aipager's terminal writes
    (``inject.last_write_at``). Most fixtures reuse a few session names,
    so a key one test typed would otherwise read, in the next, as aipager
    having typed into that test's dialog (roadmap 8.113)."""
    monkeypatch.setattr("aipager.dtach.inject._LAST_WRITE_AT", {})
    # The answers given through a waiting hook (roadmap 8.142), likewise.
    monkeypatch.setattr("aipager.dtach.hook_reply._ANSWERED_AT", {})


@pytest.fixture(autouse=True)
def _isolate_typing_gate(tmp_path, monkeypatch):
    """The typing gate (roadmap 8.143): its folders, normally beside the
    daemon's control socket in $XDG_RUNTIME_DIR or /tmp, go to ``tmp_path``
    (a real marker there would hold a real session's tool calls), and its
    daemon-side state, the dialog and record probes and the receiver's
    dialog-datagram counts start fresh in every test."""
    from aipager.dtach import hook_receiver, inject, typing_gate

    base = tmp_path / "typing-gate"
    base.mkdir(exist_ok=True)
    real = typing_gate.gate_dir
    monkeypatch.setattr(typing_gate, "gate_dir",
                        lambda _base_dir, session: base / f"aipager-gate-{session}")
    monkeypatch.setattr(inject, "_dialog_probe", inject._never_in_dialog)
    monkeypatch.setattr(inject, "_record_probe", inject._never_on_record)
    monkeypatch.setattr(inject, "_GATE_HOLDS", {})
    monkeypatch.setattr(inject, "_PENDING_WIPE", {})
    monkeypatch.setattr(inject, "_WIPE_DRAFT_ONLY", set())
    monkeypatch.setattr(inject, "_WIPE_PUT_BACK", set())
    monkeypatch.setattr(inject, "_TYPED_LENGTHS", {})
    monkeypatch.setattr(inject, "_TYPED_AT", {})
    monkeypatch.setattr(hook_receiver, "_DIALOG_DATAGRAMS", {})
    return real


@pytest.fixture(autouse=True)
def _isolate_hook_spill(tmp_path, monkeypatch):
    """The hook spill folder (roadmap 8.138), normally beside the daemon's
    control socket in $XDG_RUNTIME_DIR or /tmp, goes to ``tmp_path/spill``
    for every test, on the hook's side and the daemon's alike: a real one
    holds a real session's events. Not created here; a test creates it
    with ``hook_spill.ensure_dir`` or ``HookReceiver.start()``."""
    from aipager.dtach import hook_spill

    base = tmp_path / "spill"
    real = hook_spill.spill_dir
    monkeypatch.setattr(hook_spill, "spill_dir", lambda _base_dir: base)
    return real


@pytest.fixture(autouse=True)
def _never_clamp_the_test_process(monkeypatch):
    """Keep a hook's ``RLIMIT_AS`` clamp inside the hook, out of pytest.

    ``dtach/notify_hook.main()`` and ``dtach/statusline_notify.main()``
    both open with ``resource.setrlimit(RLIMIT_AS, (1 GiB, 1 GiB))``.
    That is exactly right for the hook *subprocess*: its job is to die
    with ``MemoryError`` rather than eat gigabytes of the host (see the
    ``_MEMORY_CAP_BYTES`` comment in ``notify_hook``). It is a disaster
    in-process. Eight test files drive those ``main()`` functions
    directly, so the first one to run clamps the **pytest process
    itself**, and a hard limit cannot be raised again by an
    unprivileged process — every test after it runs pinned at the
    ceiling, whatever order pytest picked.

    The resulting failure is not a ``MemoryError`` and names none of the
    guilty files. Address space is not RSS: a full run peaks around
    220 MB resident, but VmSize — mappings, thread stacks, glibc arenas
    — finished one at 1023.9 MiB, i.e. 99.99 % of the cap, roughly
    120 kB short. The next 8 MB thread-stack mmap then fails and pytest
    blames whichever unrelated test called ``run_in_executor`` next,
    with ``RuntimeError: can't start new thread``
    (``test_voice.py::test_transcribe_calls_executor_for_blocking_work``
    is the usual canary). It gets likelier the more tests exist, so
    every branch that adds a file inherits a phantom failure — and CI
    runs the whole suite in one process.

    So: record the call, apply nothing. ``getrlimit`` is deliberately
    left real, so a test can still read the process's true limits. The
    recorded ``(resource, (soft, hard))`` tuples are yielded, so a test
    that wants to assert on the arguments can request this fixture by
    name — ``tests/test_pytest_address_space.py`` does exactly that.
    Tests that install their own ``setrlimit`` stub keep working
    untouched: ``test_dtach_hook_stubs.py``'s ``_capture_setrlimit``
    and the ones that make it raise all patch it again per-test, and a
    later monkeypatch wins (and is undone first).

    What this does NOT do is hand the real ``setrlimit`` back. Nothing
    needs it today — the hooks are the only callers — but a future test
    that genuinely wants to set a limit on a child must stash its own
    reference before this fixture runs, or reach for ``resource`` in a
    subprocess where the patch does not apply.

    Autouse rather than opt-in, for the same reason as the isolation
    fixtures above: the fix must not depend on every future author
    remembering to stub ``setrlimit`` before calling a hook's ``main()``
    in-process. Of the eight existing caller files, exactly one stubs it
    at all — ``test_dtach_hook_stubs.py``, and only in the 8 of its 37
    ``main()`` calls that are *about* the cap (6 asserting the cap
    itself, 2 asserting it is set after the notifier socket is pre-opened).
    Knowing about the hazard was not enough even for the file that
    documented it.
    """
    # Patch the attribute on the stdlib ``resource`` module object itself.
    # ``notify_hook.resource`` and ``statusline_notify.resource`` ARE that
    # single module, so one setattr covers both hooks — and any future
    # importer that reaches setrlimit by the same qualified path.
    calls: list[tuple[int, tuple[int, int]]] = []

    def _record(res, limits):
        calls.append((res, limits))

    monkeypatch.setattr(resource, "setrlimit", _record)
    yield calls


@pytest.fixture
def mk_bot():
    """Build a TelegramBot with mocked `_app` and `team=None` by default.

    `team=None` defeats the team-mode authz gate so handlers can be
    exercised directly without seeding an allow-list. Pass
    ``team=<Team>`` to test the team-mode path.
    """
    from aipager.bot import TelegramBot
    from aipager.state import SessionRegistry

    def _mk(registry=None, *, team=None, scopes=None):
        if registry is None:
            registry = SessionRegistry()
        bot = TelegramBot(registry)
        bot._app = MagicMock()
        bot._app.bot = MagicMock()
        bot._app.bot.send_message = AsyncMock()
        bot.team = team
        # Default to legacy mode in tests — the constructor may have
        # picked up a real ~/.config/aipager/aipager.yaml. Tests opt into
        # multi-scope by passing scopes=[...].
        bot.scopes = scopes
        return bot
    return _mk


@pytest.fixture
def mk_update():
    """Build a mocked Telegram Update with sensible defaults.

    `text` becomes ``update.message.text``. `user_id` / `chat_id`
    populate ``effective_user`` / ``effective_chat`` so handlers that
    re-derive identity (team auth, mark_driver) work without extra
    wiring.
    """
    def _mk(text, *, message_id=999, user_id=12345, chat_id=-1001):
        update = MagicMock()
        update.message = MagicMock()
        update.message.text = text
        update.message.message_id = message_id
        update.message.reply_text = AsyncMock()
        # Default to no reply target; tests that want one can set this
        # explicitly. Without this default, the auto-generated MagicMock
        # has non-string `.text` / `.caption` attributes that break any
        # handler that runs regex against them.
        update.message.reply_to_message = None
        # Default to no highlighted-fragment quote (design.md "reply
        # context" feature). Without this default, the auto-generated
        # MagicMock is truthy and `.text` unsliceable, which would trip
        # _build_reply_context's `quote.text[:1000]` in every test that
        # doesn't care about highlighting.
        update.message.quote = None
        # Telegram's "absent" for the kinds of message the /new Name card
        # tells apart (new_flow): not a quote from another chat, not
        # forwarded, not posted through a bot.
        update.message.external_reply = None
        update.message.forward_origin = None
        update.message.via_bot = None
        # Default to "not part of an album". A bare MagicMock here is
        # truthy, which would route every upload test through the
        # media-group coalescer instead of the immediate single-file path.
        update.message.media_group_id = None
        update.effective_user = MagicMock()
        update.effective_user.id = user_id
        update.effective_chat = MagicMock()
        update.effective_chat.id = chat_id
        return update
    return _mk


@pytest.fixture(autouse=True)
def _isolate_webapp_sdk(tmp_path, monkeypatch):
    """Keep the Mini App SDK module off the real data dir and off telegram.org.

    ``aipager.miniapp.webapp_sdk`` caches the fetched script under
    ``~/.local/share/aipager/webapp-sdk/`` and fetches it from telegram.org.
    Three things are redirected here for every test:

    * the cache dir, to ``tmp_path`` (the env override the module reads
      fresh on each call, same shape as ``AIPAGER_CLOUDFLARED_CACHE_DIR``);
    * the download, to a stub that answers "offline" (``None``) — the
      module's own never-raise path — while recording the call, so a test
      that reaches it without faking it fails at teardown;
    * the background refresh scheduler, to a no-op.

    The third one is what keeps this fixture cheap. ``GET /`` asks the SDK
    whether it has a copy (that is how the page picks its ``<script>``
    src), and asking is also what schedules the once-a-day refresh — so
    without this, every one of the ~180 tests that render the page would
    spawn a refresh task and an executor thread it never asked for, and
    trip the recorder above. Tests of the SDK itself restore the real
    scheduler (``tests/test_miniapp_webapp_sdk.py``); a function-scoped
    patch inside a test body wins over any of these.
    """
    monkeypatch.setenv("AIPAGER_WEBAPP_SDK_CACHE_DIR", str(tmp_path / "webapp-sdk-cache"))

    reached: list = []

    def _offline(url):
        reached.append(url)
        return None

    monkeypatch.setattr("aipager.miniapp.webapp_sdk._download_sync", _offline)
    monkeypatch.setattr(
        "aipager.miniapp.webapp_sdk.WebAppSdk._start_background_refresh",
        lambda self: None,
    )
    yield
    assert not reached, (
        f"test reached the Mini App SDK download path for {reached!r} without "
        "faking it. Mock aipager.miniapp.webapp_sdk._download_sync in the test."
    )


@pytest.fixture(autouse=True)
def _no_real_self_update_io(tmp_path, monkeypatch):
    """Make it impossible for a test to run a real installer, `claude update`,
    `systemctl`/`systemd-run`, or fetch PyPI/npm/downloads.claude.ai.

    ``aipager.self_update._run_command`` is the ONLY process spawner of the
    self-update path (installers, ``claude update``/``--version``,
    ``systemctl show``, ``systemd-run``, the post-upgrade version probe) and
    ``_http_get`` its ONLY non-Telegram fetch — an AST sweep
    (``tests/test_self_update_spawn_seam.py``) keeps it that way. Both are
    replaced here:

    * the spawner by a refuser that RECORDS the argv and raises. Recording
      matters: the update code catches broadly in places ("never raises"),
      so a raise alone could be swallowed into a plausible-looking
      "unknown"; the teardown assertion catches that case too;
    * the fetch by an "offline" recorder (the ``_isolate_webapp_sdk``
      shape) that fails the test at teardown if anything reached it.

    ``_PROC_SELF_CGROUP`` points at a tmp file reading ``0::/`` so no test
    sees the host's real cgroup — on the operator's machine the suite may
    well run inside ``aipager.service``'s own cgroup.

    Tests fake these seams themselves; a later monkeypatch wins.
    """
    from aipager import self_update

    refused: list = []
    reached: list = []

    def _refuse(argv, *, timeout, env=None, capture=True):
        refused.append(list(argv))
        raise AssertionError(
            f"test tried to spawn a real process via self_update._run_command: "
            f"{list(argv)!r}. That could run a real installer, `claude update`, "
            "or restart the live aipager.service. Fake "
            "aipager.self_update._run_command in your test."
        )

    def _offline(url, *, timeout, max_bytes):
        reached.append(url)
        return None

    cgroup = tmp_path / "self-update-proc-self-cgroup"
    cgroup.write_text("0::/\n")
    monkeypatch.setattr(self_update, "_run_command", _refuse)
    monkeypatch.setattr(self_update, "_http_get", _offline)
    monkeypatch.setattr(self_update, "_PROC_SELF_CGROUP", str(cgroup))
    # A test that runs UpdateManager.shutdown() puts the seam into "the
    # daemon is stopping" (it refuses every spawn from then on); the next
    # test starts with a daemon that is not stopping.
    self_update._reset_shutdown_state()
    # Yielded so the meta-tests of this guard (which trip it on purpose)
    # can request the fixture by name and clear what they recorded.
    import types
    yield types.SimpleNamespace(refused=refused, reached=reached)
    self_update._reset_shutdown_state()
    assert not refused, (
        f"test reached the real self-update spawner for {refused!r} without "
        "faking it. Mock aipager.self_update._run_command in the test."
    )
    assert not reached, (
        f"test reached a release-version fetch for {reached!r} without faking "
        "it. Mock aipager.self_update._http_get in the test."
    )


@pytest.fixture(autouse=True)
def _never_exec_or_respawn(tmp_path, monkeypatch):
    """Make it impossible for a test to replace, respawn or kill the test
    process through the restart-in-place path.

    ``aipager.self_restart`` replaces the daemon with ``_execve`` (an
    ``os.execve`` would replace pytest itself), starts the detached
    respawn with ``_popen`` and stops the daemon with ``_kill`` (SIGTERM to
    ``os.getpid()``, which is pytest here). Each is swapped for a refuser
    that RECORDS the call and raises, and the teardown fails a test whose
    refusal a broad ``except`` swallowed (the exec failure falls back on
    purpose). ``_chdir`` is a recorder, so nothing moves pytest's cwd.
    The module's state (the attached stop, a pending request, the launch
    snapshot) starts and ends empty, and the container markers point at
    paths that do not exist, so no test sees the host's ``/.dockerenv``.

    Tests fake these seams themselves; a later monkeypatch wins.
    """
    from aipager import self_restart, self_update

    refused: list = []

    def _refuse(what):
        def refuser(*args, **kwargs):
            refused.append((what, args))
            raise AssertionError(
                f"test would {what} the test process via aipager.self_restart "
                f"({args!r}). Fake aipager.self_restart._{what_seam[what]} in the test.")
        return refuser

    what_seam = {"exec": "execve", "respawn": "popen", "kill": "kill"}
    monkeypatch.setattr(self_restart, "_execve", _refuse("exec"))
    monkeypatch.setattr(self_restart, "_popen", _refuse("respawn"))
    monkeypatch.setattr(self_restart, "_kill", _refuse("kill"))
    monkeypatch.setattr(self_restart, "_chdir", lambda path: None)
    monkeypatch.setattr(self_update, "_DOCKERENV_PATH",
                        str(tmp_path / "no-such-dockerenv"))
    monkeypatch.setattr(self_update, "_CONTAINERENV_PATH",
                        str(tmp_path / "no-such-containerenv"))
    self_restart._reset()
    import types
    yield types.SimpleNamespace(refused=refused)
    self_restart._reset()
    assert not refused, (
        f"test reached a real exec/respawn/kill of the test process: {refused!r}. "
        "Fake aipager.self_restart._execve/_popen/_kill in the test.")
