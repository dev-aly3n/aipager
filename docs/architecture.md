# Architecture

aipager is a single-process asyncio daemon. It bridges three worlds:
your Telegram chat, the Claude Code CLI processes you run under
`dtach`, and the Claude Code hooks system. Everything funnels through
one event loop: no worker pools, no databases, no inter-process queues.

## Component diagram

```mermaid
flowchart LR
  subgraph User
    TG["Telegram client<br>phone or desktop"]
  end

  subgraph Daemon["aipager daemon (one asyncio process)"]
    direction TB
    Bot["TelegramBot<br>polling loop"]
    HookRx["HookReceiver<br>Unix datagram listener"]
    Mon["SessionMonitor<br>2s tick"]
    App["Mini App server<br>127.0.0.1:8765"]
    Reg[("SessionRegistry<br>in-memory state")]
  end

  subgraph Host["Local host"]
    direction TB
    Sock["$XDG_RUNTIME_DIR/aipager.sock<br>(unix datagram)"]
    Dtach["dtach session<br>claude-NAME"]
    Claude["claude code CLI"]
    Hooks["aipager-hook<br>aipager-statusline"]
    State["~/.claude/<br>aipager-sessions.json"]
    Audit["~/.claude/<br>aipager-audit.jsonl"]
  end

  TG <-->|HTTPS poll| Bot
  TG <-->|Mini App, through the tunnel| App
  Bot --> Reg
  Mon --> Reg
  App --> Reg
  Reg -. persist .-> State
  Reg -. append .-> Audit

  HookRx -. binds .-> Sock
  Hooks -- datagram --> Sock
  Bot -- "spawn, type keys (dtach -p)" --> Dtach
  Dtach -- pty --> Claude
  Claude -- runs on every event --> Hooks
```

Everything in the diagram runs on this machine except Telegram. The
daemon also talks to a few other hosts: the Mini App's Cloudflare
tunnel (and GitHub, once, for its `cloudflared`), `telegram.org` for
the Mini App's script, version checks when you ask for an update, the
speech model's download when you first use voice, and the problem
report endpoint when you send one. They are all listed under
[security → network surface](security.md#network-surface).

## Process model

One `asyncio.run` invocation in `aipager/cli/daemon.py` runs the
whole show. Inside that:

- **`TelegramBot`** (`aipager/bot/`): owns a `python-telegram-bot`
  `Application`. Polls for updates, dispatches to message / callback /
  voice handlers, and keeps the busy cards, the pinned status bar and
  the answers up to date.
- **`HookReceiver`** (`aipager/dtach/hook_receiver.py`): binds a Unix
  datagram socket at `$XDG_RUNTIME_DIR/aipager.sock` and decodes the
  JSON the `aipager-hook` and `aipager-statusline` helpers send,
  dispatching on its `hook_event_name` (or `type`, for aipager's own
  messages; see [hooks](hooks.md)).
- **`SessionMonitor`** (`aipager/session_monitor.py`): wakes every 2 s
  to scan `/tmp/claude-dtach-*.sock`, reconcile the sessions it finds
  with the registry, and run the watchdogs: a busy card that stopped
  moving, a prompt Claude Code never took, a permission prompt with no
  news for 5 minutes that the transcript shows is over
  (`AIPAGER_INTERACTIVE_TIMEOUT`), a turn whose end
  was missed.
- **`SessionRegistry`** (`aipager/state.py`): the `TrackedSession`
  objects keyed by name. Saved to `~/.claude/aipager-sessions.json`
  (atomically) on shutdown and whenever something that must survive a
  restart changes.
- **Mini App server** (`aipager/miniapp/server.py`): an aiohttp app
  bound to `127.0.0.1` on `MINIAPP_PORT` (default 8765), published to
  Telegram through a managed Cloudflare tunnel while enabled (the
  default). Serves the `/app` dashboard.

All of these run as tasks on the same loop. Work that would block it
runs in worker threads: voice transcription, building and sending a
problem report, update checks and restart planning, the downloads of
the Mini App script and `cloudflared`, and the start-up login check.

## Boot sequence

From `aipager/cli/daemon.py`:

1. Move an old configuration (`config.env`, `team.yaml`) to
   `aipager.yaml`, once, and retire the old files.
2. Refuse to start if another daemon answers on the socket, then take
   the daemon lock (`~/.local/share/aipager/daemon.lock`).
3. Check the bot token with Telegram (`getMe`).
4. Fix up Claude Code's own files: add any missing aipager hook and the
   status line to the `settings.json` sessions read (`~/.claude/settings.json`,
   or `$CLAUDE_CONFIG_DIR`'s), and answer the
   first-launch questions a Telegram user could not answer (see
   [security](security.md#who-decides-whether-a-tool-call-runs)).
5. `SessionRegistry.load()`: reads `~/.claude/aipager-sessions.json`.
   A missing or unreadable file starts empty.
6. Resolve the Mini App's address (your own URL, or Tailscale), then
   `bot.start()`: starts polling.
7. `HookReceiver.start()`: removes a stale socket file, binds, listens.
8. `bot.recover_sessions()`: brings back the cards and prompts of
   sessions that were working or waiting when the daemon stopped (see
   [commands → idle responses](commands.md#idle-responses)).
9. `SessionMonitor.start()`: begins the 2 s tick.
10. The Mini App server starts, then the tunnel (when no URL of your own
    is set), and the `📱 App` buttons are published.
11. The daemon waits for signals: SIGINT or SIGTERM stops it, SIGUSR1
    reloads the chats and rules ([groups → live reload](groups.md#live-reload)).

## Shutdown sequence

1. SIGINT or SIGTERM sets the `stop` event.
2. A running `/update` gets a short grace, then its installer is
   stopped (see [commands → update](commands.md#update)).
3. `registry.save()`.
4. The tunnel stops, then the Mini App server. On a restart (an update's,
   **Restart now**, `systemctl --user restart`) the tunnel keeps running
   for the next daemon ([security → Mini App tunnel](security.md#mini-app-tunnel)).
5. `session_monitor.stop()`, `hook_receiver.stop()` (closes the socket
   and removes its file).
6. `bot.stop()`: cancels the animations and stops the `Application`.
7. `registry.save()` again, for a card whose send was still in flight.

The Telegram-driven self-restart relies on this whole path running
to completion before the replacement binds the socket. See
[bot commands → restart](commands.md#restart) for the user-facing
behaviour.

## File and socket layout

| Path | Purpose | Owner |
|---|---|---|
| `$XDG_RUNTIME_DIR/aipager.sock` | Unix datagram socket for hook events (`/tmp/aipager.sock` without `$XDG_RUNTIME_DIR`; `$AIPAGER_SOCKET_PATH` overrides both) | aipager daemon (binds) |
| `aipager-reply-<id>.sock` (beside the control socket) | One short-lived reply socket per permission prompt the hook waits on | `aipager-hook` |
| `aipager-flood-mute.json`, `aipager-flood-backoff.json` (beside the control socket) | The current Telegram rate-limit state, for `aipager status` and the doctor | aipager daemon |
| `aipager-spill-<uid>/ev-<id>.json` (beside the control socket) | A hook event too big for one datagram, read and deleted by the daemon when its pointer datagram arrives; files older than 5 minutes are swept at start ([hooks](hooks.md)) | `aipager-hook` (written), aipager daemon (folder created, files read and deleted) |
| `aipager-modelswitch-<name>.json` (beside the control socket) | Marks a model switch aipager typed, for 30 s ([hooks](hooks.md#premodelswitch)) | aipager daemon (written), `aipager-hook` (claimed) |
| `/tmp/claude-dtach-<name>.sock` | dtach control socket per session | dtach |
| `/tmp/claude-status-<name>.json` | Statusline data per session | `aipager-statusline` |
| `/tmp/claude-notes-<name>/` | One permission note per not-yet-picked-up Telegram message, and a `turn-open` mark the hook keeps while a turn runs (a message that joins the turn can only narrow its rules) | aipager daemon (notes, written), `aipager-hook` (notes consumed; `turn-open` written, and cleared by both) |
| `/tmp/claude-policy-<name>.json` | Canonical permission snapshot for the running turn | `aipager-hook` (written at pick-up), read by the `PreToolUse` check |
| `/tmp/claude-policy-.floor-<uid>.json` | The safety floor, built-in list plus your `safety:` section, for the hook's fallbacks | aipager daemon |
| `/tmp/claude-reply-<name>.txt` | The message you replied to, when you reply to an older message | aipager daemon |
| `/tmp/claude-bgjob-<job>.json` | Links a Claude Code background job to the session whose conversation moved into it (`job`, `session`, the job's conversation id, the session's claude pid, when, and `ended` once the job's own `SessionEnd` came), so the hooks of that job count for the session ([hooks](hooks.md#what-the-daemon-receives)); mode 0600, removed when the session is brought back or ends | aipager daemon (written), `aipager-hook` and `aipager-statusline` (read) |
| `/tmp/claude-bgjob-pids.json` | The pid of each live session's own `claude`, for a background job's hooks that run before its link file exists (mode 0600) | aipager daemon (written), `aipager-hook` and `aipager-statusline` (read) |
| `/tmp/claude-exit-<name>.json` | `claude`'s exit code and when it started and ended (`{"code", "start", "end"}`, mode 0600): the launch shell removes it before `claude` starts and writes it when `claude` exits, and the session's end notice says why from it ([troubleshooting](troubleshooting.md#a-session-dropped-off-the-pinned-status-bar-it-is-gone)) | the session's launch shell (written), aipager daemon (read) |
| `/tmp/aipager-files/<chat>/` | Files and voice notes sent from Telegram, one private folder per chat (`0700`, files `0600`) | aipager daemon |
| `/tmp/aipager.log` | Output of a self-restart when there is no service | aipager daemon |
| `~/.claude/aipager-sessions.json` | Durable registry state | aipager daemon |
| `~/.claude/aipager-audit.jsonl` | Allow / Deny / answer log | aipager daemon (append-only) |
| `~/.claude/aipager-flood-state.json` | Each chat's Telegram rate-limit history, kept across restarts ([troubleshooting](troubleshooting.md#the-bot-went-quiet-flood-control)) | aipager daemon |
| `~/.claude/aipager-tunnel.json`, `aipager-cloudflared.log`, `aipager-cloudflared.err` | The Mini App tunnel aipager holds: its process, local ports and a hash of its address (never the address), so the next daemon can take it over after a restart (mode 600); cloudflared's warnings; cloudflared's last error output (mode 600), which says why a tunnel could not start ([troubleshooting](troubleshooting.md#the-mini-app-link-isnt-working)) | aipager daemon; the record is also removed by the kept tunnel's guard and `aipager uninstall` |
| `~/.claude/aipager-pending-users.json` | People who addressed the bot in a group it does not serve, or who are not members of a group it serves, for `aipager config` to add (mode 0600, replaced whole on each write, the newest 200 seen in the last 30 days) | aipager daemon (written), `aipager config` (read) |
| `~/aipager-users/<label>/` | Members' default [root folders](groups.md#root-folders) (mode 0700), where `user` and `read_only` members start their sessions; kept by `aipager uninstall` | aipager daemon (created on a member's first `/new` or Mini App New session) |
| `~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR/settings.json`) | Claude Code hook config: the `settings.json` the daemon's sessions read, from Claude Code's config folder for the environment they get (`CLAUDE_CONFIG_DIR` from the daemon's environment or `daemon.env`, or a `CLAUDE_CONFIG_DIR` in that file's own `env` block, which moves it; [troubleshooting](troubleshooting.md#using-an-api-key-a-gateway-or-another-provider)) | `aipager config` / `aipager setup`; at every start the daemon adds any missing aipager hook or status line and sets `skipDangerousModePermissionPrompt` ([security](security.md#who-decides-whether-a-tool-call-runs)), and again before a session starts when that file is a new one |
| `settings.json.bak.*` beside it | Backups before each rewrite | `aipager config`, `aipager setup`, `aipager uninstall` |
| `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`, `.claude-custom-oauth.json` with `CLAUDE_CODE_CUSTOM_OAUTH_URL`, or the legacy `.config.json` in the config folder when Claude Code uses it) | Claude Code's global config: right before a session starts, aipager marks its folder as trusted (the home folder included, never `/` or a folder above home), answers the "use this API key?" question for the session's `ANTHROPIC_API_KEY` (`customApiKeyResponses`, the key's last 20 characters) and marks Claude Code's first run done when the session has a credential (`hasCompletedOnboarding`), so none of these questions blocks a session started from Telegram ([providers](troubleshooting.md#using-an-api-key-a-gateway-or-another-provider)). Nothing is marked at daemon start. Never rewritten when it cannot be read whole or a running Claude changed it meanwhile | aipager daemon |
| `~/.claude/.credentials.json` (or the config folder's) → `.credentials.json.stale` | Claude Code's login file, moved aside when a session starts with `CLAUDE_CODE_OAUTH_TOKEN` set and the file holds only an expired or empty login (it would otherwise win over the token); move it back to undo | aipager daemon |
| `~/.config/aipager/aipager.yaml` | Bot token, chats, members + roles, Mini App settings | `aipager config` (mode 600); the daemon moves a group's entry when Telegram upgrades it to a supergroup, and keeps an `aipager.yaml.bak.<time>` copy when it moves old Mini App settings into it |
| `~/.config/aipager/policy.yaml` | Per-role rules + safety overrides | user (checked via `aipager policy validate`); a commented starter is written once when an old install is migrated |
| `~/.config/aipager/preferences.json` | The `/settings` choices of each chat and session | aipager daemon |
| `~/.config/aipager/daemon.env` | Claude credential for launched sessions | user / `aipager service install` / `aipager doctor --fix` (mode 600) |
| `~/.config/aipager/config.env`, `team.yaml` → `*.bak.<time>`, `*.retired.<time>` | An old install's configuration: copied, then renamed aside once `aipager.yaml` holds it | aipager daemon, `aipager config`, `aipager setup` |
| `~/.config/aipager/keyboard.json` | Optional keyboard overrides | user |
| `~/.local/share/aipager/sessions/` | One folder per session with its `SESSION.md` (who may address it, and the rules), rebuilt at every launch | aipager daemon |
| `~/.local/share/aipager/webapp-sdk/`, `cloudflared/` | Telegram's Mini App script and the verified `cloudflared` binary | aipager daemon |
| `~/.local/share/aipager/daemon.lock`, `update.lock`, `update-restart.json` | One daemon at a time; one update at a time; the update to announce after the restart | aipager daemon |
| `~/.local/share/aipager/install.json`, `running.json` | When aipager first started here; whether it is running now (to tell a crash from a clean stop) | aipager daemon |
| `~/.local/state/aipager/reports.json` | Problem reports: recorded error fingerprints, counts and the offer state (mode 600); see [problem reports](problem-reports.md#what-is-kept-on-your-machine) | aipager daemon |
| `~/.local/state/aipager/report-sends.json` | Problem reports sent today (the daily limit) | aipager daemon, `aipager report` |
| `~/.local/state/aipager/languages.json` | The language state (mode 600): who already used aipager before languages were added, the last Telegram language seen from each person, whether the one-time language offer and first-contact line went out, and a hash of each bot description aipager set; see [Languages](commands.md#languages) | aipager daemon |
| `~/.local/state/aipager/tunnel-status.json` | The Mini App tunnel's state (starting, working, or not working with a reason, and when it tries next; never its address; mode 600), for `aipager doctor` ([troubleshooting](troubleshooting.md#the-mini-app-link-isnt-working)) | aipager daemon (written, removed when it stops), `aipager doctor` (read) |
| `~/.config/systemd/user/aipager.service` (Linux), `~/Library/LaunchAgents/com.aipager.daemon.plist` (macOS), and a `.bak.<time>` copy of the one an install replaces (on Linux only when it differs) | The background service | `aipager service install` |
| `~/Library/Logs/aipager.log` (macOS) | The launchd service's log, read by `aipager logs` | launchd, for the service |

Besides these, aipager creates a new session folder when you ask for
one (New folder in `/new` or the Mini App), and the installers and the
voice model write their own files when you update or use voice. All of
it is under your home folder, under `/tmp`, or beside the control
socket. aipager never elevates; see
[security](security.md#privilege-boundary).

### Isolated instance (for testing)

Set `AIPAGER_INSTANCE_DIR` to an absolute folder you own and every
shared runtime file above moves into it: the control socket (and the
reply sockets, flood signal files, model-switch marker and hook spill
folder beside it),
the `claude-dtach-*` sockets, the `claude-policy-*`, `claude-notes-*`,
`claude-status-*`, `claude-reply-*`, `claude-bgjob-*` and `claude-exit-*`
files, the policy floor file,
the `aipager-files` download folder and the self-restart log. Sessions
the instance starts inherit the setting, so their hooks talk only to
that instance, and the safety rules protect the moved files the same
way. The instance does not read a checkout's `.env`.

The files under your home folder do not move, so point `HOME` at a
separate folder too. `aipager start` refuses to run when the instance
folder is set and `HOME` is your real home folder, when the folder is
not an absolute path to a folder you own, or when it is too long for a
socket path.

`/update` and `/restart` are not isolated: they act on the installed
aipager package and the `aipager.service` unit, so never send them to a
test instance. For the same reason `aipager service` refuses to run with
`AIPAGER_INSTANCE_DIR` set: run the instance with `aipager start`.

`AIPAGER_TELEGRAM_API_BASE` (for example `http://127.0.0.1:41234`)
sends every Bot API request and file download to that address instead
of `https://api.telegram.org`. It must be this machine (`localhost` or
a loopback address) unless `AIPAGER_TELEGRAM_API_ALLOW_REMOTE=1`, so a
typo cannot send the bot token anywhere else.

Both settings exist so the end-to-end tests can run a second daemon
against a local stand-in for Telegram beside your real one. With
neither set, every path and address is the one in the table above.

## Why dtach

dtach gives each Claude Code session a real PTY without binding it
to a terminal that has to stay open. The daemon starts a session with
`dtach -n` and types into it with `dtach -p` (prompts, Escape, the keys
that answer a dialog); it never reads the screen, since the hooks and
the transcript say what happens. You can attach interactively from any
shell via `aipager session <name>` for direct access. That attach
follows the session through a restart from Telegram (`/mode` to or
from Full access,
`/restart`, Restart): when the session's socket goes away it waits up
to 15 s for the same socket to come back and reattaches on its own.
A session that really ended returns to the shell after the wait
(Ctrl-C ends it sooner). The attach runs with dtach's detach key
turned off, so `Ctrl-\` goes to Claude; to leave, close the terminal
or tmux pane and the session keeps running.

Inside the dtach session, a session the daemon starts runs
`dtach -> bash -> claude`, and one started with `aipager session` runs
`dtach -> sh -> claude`: the shell waits for `claude` so it can record
its exit code (`claude-exit-<name>.json`), which the session's end
notice reads. The arguments of `aipager session` reach `claude` as
they are, never through the shell's parsing.

A restart from Telegram kills the session's dtach and starts it again on
the same conversation. A session whose conversation moved into Claude
Code's background (← on an empty prompt; see
[troubleshooting](troubleshooting.md#a-session-moved-to-claude-codes-background))
is restarted the same way after one more step first: aipager runs
`claude stop <job>` and waits until no background process holds the
conversation, then kills the session's dtach and starts it on the job's
conversation with aipager's own settings. While a session is in Claude
Code's background, the daemon types nothing into its dtach.

The result: Claude Code runs as if you typed in a terminal, but
that terminal can come and go without disturbing the running session.
The daemon discovers sessions by scanning `/tmp/claude-dtach-*.sock`
on each 2 s monitor tick. A discovered session belongs to the chat its
name was made for, and one started in the terminal belongs to the
owner's DM on an install with a DM and a group.

## See also

- [Hook events](hooks.md) - what flows in over the control socket.
- [Bot commands](commands.md) - what flows in from Telegram.
- [Security model](security.md) - privilege boundary, secrets, audit.
- [Troubleshooting](troubleshooting.md) - `aipager doctor` reference.
