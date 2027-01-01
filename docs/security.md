# Security model

How aipager decides who can drive your bot and what the bot can do once driven, and how it protects your secrets, your Claude sign-in and your machine.

aipager runs Claude Code on your behalf and is driven from Telegram.
Two questions follow:

1. Who can drive the bot?
2. What can the bot do once driven?

## Trust boundary

Every handler the bot exposes - message, file, voice, callback -
is gated by `python-telegram-bot`'s chat filter, built from the
chat(s) configured in `~/.config/aipager/aipager.yaml`, or (commands)
by the same check in aipager's own authorization. The one exception
only notes senders in groups that are not configured (below). **Only the
configured chat(s) can interact with the bot.** Nothing from any other
chat is acted on or routed to a session. A private chat that is not
configured gets one "This bot isn't configured to talk to you" reply.
In a group that is not configured the bot never answers, but it does
note who sent it a message there (their Telegram id, username and
name, and the group's id, title and type) in
`~/.claude/aipager-pending-users.json`, so `aipager config` can find a
new group and its people while the daemon runs. Anyone can add the bot
to a group, so anyone can add a line to that file; it grants nothing.
The file is readable only by you (mode 0600), is replaced whole on
every write (never left half written), and keeps at most the newest
200 people, dropping anyone not seen for 30 days.
In team mode a per-user allow-list with roles is layered on top, and
in a group only a message addressed to the bot (a command, a reply to
it, a mention, or a tap on its keyboard) is acted on, whether or not
the bot is a group admin (see [groups](groups.md)).

This means the surface open to the outside world is:

- The bot token (a secret).
- The chat ID (a long integer).

If both leak, an attacker can drive your daemon. If only the token
leaks, an attacker can read DMs sent to the bot from your chat but
cannot send commands the daemon will act on. If only the chat ID
leaks, nothing useful - the bot needs the token to talk to Telegram
at all.

## Secrets

| Secret | Location | Mode |
|---|---|---|
| Bot token | `~/.config/aipager/aipager.yaml` | 600 by default |
| Chat ID(s) | same file | 600 by default |

The token is kept out of the daemon's log: the HTTP request lines that
carry it are not logged, and error messages, `aipager doctor` and the
wizard redact anything shaped like a bot token. Chat ids do appear in
the daemon's log (for example in rate-limit lines), so treat `aipager
logs` output as private. Neither is committed: the config lives in the
user's `~/.config`, not the repo. The Trusted Publisher
PyPI release flow never touches secrets either; OIDC handles auth.

The token is also kept out of every program aipager starts. Where it
sits in the daemon's own environment (an `EnvironmentFile=` line, an
older install's `config.env`, a LaunchAgent's variables, `docker run
-e`), aipager leaves every `CLAUDE_TG_*` name out of the environment a
Claude Code session gets, and out of git, dtach, `ps`, `systemctl`,
cloudflared and the installers; those also get no Claude or Anthropic
credential. A session still gets the Claude credential it needs (see
below). This keeps the token from being handed out, not from being
looked for: a session's shell runs as your user, so a member you give a
shell to can still read `~/.config/aipager/` and, on those installs, the
daemon's own environment (`/proc/<pid>/environ`). Only a separate system
user keeps them away from it (see "What actually contains a restricted
user" below).

If you suspect the token is compromised, revoke it from
[@BotFather](https://t.me/BotFather) (`/revoke`), generate a new
one, and re-run `aipager config`.

## The Claude credential: what actually protects it

**aipager runs an autonomous agent with Bash access as your UNIX
user. Therefore any secret aipager can read, the agent it launches
can read too.** This is worth stating plainly, because it is easy to
reach for the wrong kind of control.

`~/.config/aipager/` is on `safety.py`'s deny-list, which stops a
Telegram-driven session from reading files under it. That is a
**path** control, and it does nothing here: the Claude credential
(`CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`) is not reached by
path - it is inherited into every spawned session's own **process
environment**. Inside a session, `echo $CLAUDE_CODE_OAUTH_TOKEN`
prints it, deny-list or not. A file-path rule is the wrong shape of
control for an environment variable.

### Where the credential lives

| Deployment | Source | Mode |
|---|---|---|
| systemd-user service | `LoadCredential=claude_oauth:%h/.config/aipager/daemon.env`, read from `$CREDENTIALS_DIRECTORY/claude_oauth` | 600 (daemon.env); systemd keeps the credential out of the unit's own environ |
| macOS / Docker / no systemd | `~/.config/aipager/daemon.env`, read directly | 600 |

Both paths are parsed by the same code (`aipager/daemon_secrets.py`)
and handed to the launched session via the subprocess `env=` table -
never interpolated into the `bash -c` command string. `/proc/PID/cmdline`
is world-readable (0444); `/proc/PID/environ` is 0400 (owner-only).

What `LoadCredential=` + 0600 genuinely buys: other UNIX users on the
same machine cannot read the credential, it never appears in
`systemctl show`, in a unit-file backup, or in a screenshot of
`journalctl` output an operator pastes into a bug report. **It does
not create a boundary between aipager and the agent aipager
launches** - that boundary does not exist, and no amount of file-
permission engineering can create it, because the agent's whole job
is to act as the operator inside that same environment.

### The one control that actually works

**Scope the credential itself.** Run the daemon on a separate
Anthropic account, or with an API key that carries a spend limit -
not the same token you use for your own interactive `claude` login.
Revoking the daemon's credential must never log the human out; if it
would, the two are the same credential and neither is scoped.
`aipager doctor --fix` can discover an existing token to seed
`daemon.env`, but choosing *which* token to hand it is the operator's
call, and it is the one decision in this document that matters more
than the file permissions around it.

### Diagnosing auth without guessing

`aipager doctor` (and the one-line notice sent once per daemon start)
report auth via Claude Code's own `claude auth status` - never a
hand-rolled file check. Three states are kept textually distinct
everywhere they appear:

- `auth: <method> (<source>)` - confirmed logged in.
- `auth: none (not logged in)` - confirmed *not* logged in.
- `auth: unknown (...)` - the probe itself failed (timeout, missing
  binary, unparseable output) or the binary predates the version that
  added JSON output. This is **never** reported as "not logged in":
  aipager does not refuse to launch a session on an auth check it
  isn't sure about. macOS Keychain-based auth, refresh-token-only
  credentials, and Max-plan non-file auth are all invisible to any
  file check and would otherwise look identical to "logged out".

## Who decides whether a tool call runs

Two separate checks decide whether a tool call runs, and they run in
this order:

1. **aipager's safety check.** Claude Code runs aipager's `PreToolUse`
   hook before every tool call. For a turn started from Telegram it
   holds the call to the sender's role rules and to the safety floor
   (protected paths, command patterns), and denies what they refuse:
   Claude Code then refuses the tool without asking anyone, whatever
   its own rules say. A prompt typed in the terminal is not restricted
   by this check, and a Claude Code session aipager did not start (a
   plain `claude`, when aipager's hooks are in the global settings) is
   not checked at all, unless its turn carries aipager's `[via Telegram`
   mark: it gets no Telegram input, so there is no one to hold it to.
   What it covers is below, under
   [team-mode enforcement](#team-mode-enforcement).
   If the check itself cannot run (the hook is missing, crashes or takes
   too long), Claude Code by default lets the call through, and a message
   whose hook did not run keeps the rights of the turn before. In an
   install with members, aipager tells Claude Code 2.1.295 and newer to
   refuse both instead, in the sessions aipager starts
   ([hooks](hooks.md)). On an owner-only install the default stays.
2. **Claude Code's own rules** (`~/.claude/settings.json`, the
   session's permission mode). If they say ask, Claude Code fires
   `PermissionRequest`, and aipager shows the prompt in Telegram (see
   [hooks](hooks.md#permissionrequest)). Your tap goes back to Claude
   Code as the hook's decision, or typed into Claude Code's own dialog
   if the 20-second wait ran out. If Claude Code's rules deny the call,
   it never reaches Telegram.

So aipager can refuse a call Claude Code would allow, and when Claude
Code asks, aipager never answers yes on its own: an allow is always a
person's tap. Three things let calls run with no prompt to a person:

- **Full access mode, for admins (and a person in their own private
  chat).** A session in Full access is started with
  `--dangerously-skip-permissions`: Claude Code asks for nothing, so
  every call aipager's safety check does not deny runs without a tap.
  Only an admin (the `owner` and `admin` roles, or a role with
  `can_manage`) can start a session in Full access, switch one to it
  (`/mode full`, after a confirm) or resume one in it, with one
  exception: in their own private chat with the bot, a person whose
  role may send prompts and answer Claude (`can_prompt` and
  `can_approve`, so a `user` but not `read_only`) may do the same for
  their own sessions (`/new !x1`, or New sessions set to Full access in
  that chat, `/mode full`, `/resume`), in Telegram and in the Mini App.
  Never in a group or in another person's private chat. Anyone else
  gets Auto mode instead, and the reply says so. Full access only skips
  Claude Code's own prompts: aipager's PreToolUse hook still applies
  that person's role rules (the safety floor, folder confinement, deny
  rules, credential files) to every call, exactly as in Ask and Auto;
  the mode Claude Code reports never loosens them. aipager's safety
  check still runs on every call in Full access, but it denies nothing
  in an owner's own turns or in a prompt typed in the terminal.
- **Auto mode, the default.** A session in Auto is started with
  `--permission-mode auto`: Claude Code's own safety check reviews each
  call, runs the safe ones and stops the risky ones, which then reach
  Telegram as a prompt like in Ask mode. Every session starts in Auto
  unless the chat chose otherwise under `/settings` → New sessions.
  Anyone who can act on a session can switch it between Ask and Auto
  (`/mode`); aipager does that in place by pressing Shift+Tab in the
  session, never with a flag that would put Full access in Claude
  Code's Shift+Tab cycle. If Claude Code ever reports Full access for a
  session aipager did not start in it, the daemon shows what was
  reported, logs a warning and never starts or restarts the session in
  Full access because of it.
  Known limit: the mode Claude Code reports comes in through the hook
  socket, which any local process can write to (see
  [network surface](#network-surface)). A forged report can change the mode a session is
  shown in, and while an Ask/Auto switch waits for its confirmation it
  can make aipager press Shift+Tab once more, which can leave the live
  session in Auto when Ask was asked for (the next real hook shows the
  real mode again). It never changes the flag a restart or resume
  passes, and it can never reach Full access: only the launch flag sets
  that. aipager does not press Shift+Tab in a session it knows can
  cycle into Full access: one started in Full access (also after it was
  switched to Ask or Auto in the terminal), or one that has reported Full
  access to the running daemon since it started. Every mode switch there
  is a restart, which launches the new mode's flag and drops the Full
  access one, and a forged report of Full access can only turn a switch
  into a restart. aipager cannot know this for a session started in a
  terminal with the flag that adds Full access to the Shift+Tab cycle
  (`--allow-` in front of the Full access flag), or with
  `--dangerously-skip-permissions` when it left Full access before the
  daemon heard from it (the daemon was not running then, or has
  restarted since). There, switching from Ask to Auto can stop in Full
  access, and the card then says the session is in Full access. Do not
  use those flags for terminal sessions that people who are not admins
  can switch from Telegram.
  So that Full access works from Telegram, the daemon sets
  `skipDangerousModePermissionPrompt` in `~/.claude/settings.json` (or
  the `settings.json` of the folder `CLAUDE_CONFIG_DIR` names) at
  every start (Claude Code's warning before it runs in this mode would
  otherwise stop the session); that also turns the warning off for the
  sessions you start yourself. It likewise marks the folder each
  session starts in as trusted in `~/.claude.json` (or the global config
  file `CLAUDE_CONFIG_DIR` puts elsewhere; unless that folder
  or one above it is trusted already), so Claude Code's "Do you trust
  this folder?" question does not stop a session started from Telegram:
  the first message would answer it with "No, exit". A trusted folder's
  own `.claude/` settings, `.git/` hooks and `.mcp.json` can run
  commands, which is why members without `can_manage` can never write
  those files (unless `policy.yaml` gives their role a shell back).
  Claude Code applies a folder's trust to the folders under it that are
  not inside a git repository; a repository gets its own question ("Trust
  this repository?", seen since Claude Code 2.1.355), also when the
  session starts in a subfolder or in a linked worktree of it, and then for
  its main checkout. A session that starts in the repository's own folder
  is answered like any folder. For a part of a repository aipager does not
  answer by itself, because a yes gives more than that part: the hooks of
  the root's `settings.local.json` run in the session, and every folder
  of the repository is trusted from then on. The session is not started,
  and an admin gets the question in the chat; after a yes, start the
  session again. A repository that holds the home folder is only
  trusted in a terminal. The home folder is marked when a session starts there,
  since Claude Code keeps a yes given in the home folder for that one
  session only. After that, Claude Code asks nothing in a folder under
  your home folder that is not inside a git repository, in the
  sessions you start yourself too. `/` and the folders above home are
  never marked: that would reach every such folder on the machine, so
  a session started in one of them stops at the question. The daemon
  marks nothing at start, only the folder a session is about to start
  in. A new session starts in the folder the daemon runs in (the home
  folder for `aipager service install` on Linux and macOS and for the
  container) or in `AIPAGER_WORK_DIR` when that is set; the daemon log
  warns at start when that folder is `/` or a folder above home and
  not trusted. Versions before this one marked the daemon's folder at
  every start, `/` included for a macOS service (which ran in `/`);
  aipager cannot tell such an entry from one you made, so it leaves
  it. In the same write, right before a session starts, aipager answers
  Claude Code's "Do you want to use this API key?" question for the
  `ANTHROPIC_API_KEY` the session gets, the way its owner would
  ([which answer](troubleshooting.md#using-an-api-key-a-gateway-or-another-provider)):
  it records the key's last 20 characters in `customApiKeyResponses`,
  as Claude Code does, and never the key, which it never logs either.
  Where Claude Code never finished its first run and the session has a
  credential, it sets `hasCompletedOnboarding`, so the session does not
  stop at the theme picker. aipager leaves `~/.claude.json` and
  `~/.claude/settings.json` (or the files `CLAUDE_CONFIG_DIR` names)
  alone when it cannot read them whole, or when a running Claude changed
  them while aipager was updating them.
- **Allow always**, which hands Claude Code back the "don't ask again"
  rule it offered with the prompt, exactly as that option in its own
  dialog would.

To lock a tool down for everyone, deny it in `~/.claude/settings.json`;
to lock it down for some people, use their role's rules in
`policy.yaml` (see [groups](groups.md#how-rules-work)).

**What a prompt shows is what runs.** A permission prompt shows the real
command or path under Claude's description of it. Unicode's direction
controls (U+202A-U+202E, U+2066-U+2069, U+200E, U+200F, U+061C) change the
order in which Telegram, a browser or a phone draws the text after them,
while the shell runs the characters in order, so they could make a command
read like a different one (the "Trojan Source" trick, CVE-2021-42574). In
every prompt, question, diff preview and audit record they are shown as visible markers
(`⟨U+202E⟩`), and the prompt warns that the command may not run what it
looks like. Other invisible characters are left as they are.

### Team-mode enforcement

In team mode aipager adds its own layer *underneath* the taps: every
Telegram-originated message carries a permission note - who sent it
and what their role allows - written to
`/tmp/claude-notes-<session>/`, one file per message. When Claude
picks a prompt up, the `aipager-hook` helper matches it against those
notes and installs the sender's rules where the `PreToolUse` check
reads them. These properties are load-bearing:

- **Strictest wins.** If Claude picks up messages from more than one
  contributor as a single turn (aipager holds messages to prevent
  this, but fails safe if it happens anyway), the turn runs under the
  *most restrictive* combination - an owner's message can never lend
  its privileges to someone else's.
- **A running turn never widens.** A message from a different person
  waits until the running turn ends, then runs as its own turn with its
  sender's rules. If one joins a running turn anyway, the turn keeps the
  strictest rules of everyone in it; a Telegram message that joins a
  turn you typed in the terminal holds the rest of that turn to its
  sender's rules (an owner's changes nothing).
- **Your role is the one in the chat you act in.** A person listed in
  several chats (say `user` in a group and `owner` of their own DM) has
  the group role for everything they send or tap in the group and the
  DM role in the DM, whatever order the chats are in `aipager.yaml`.
- **Unknown means restricted.** A prompt that cannot be attributed
  runs under the built-in floor - no bypass, all deny rules active -
  never as an unrestricted terminal prompt. Prompts you type directly
  into the terminal remain unrestricted; anything carrying the
  Telegram marker on any line is enforced. Every Telegram message
  carries that marker, labelled with the person who sent that message
  (never whoever drove the session last); a sender aipager does not
  know, for example one removed from `aipager.yaml` while their message
  waited, gets a bare `[via Telegram]` and the floor.
- **Text already in the input box never rides another message's rights.**
  Claude Code (measured with 2.1.358) puts a message that is stopped
  before Claude has written or called anything back into its input box,
  and the next message would be typed onto it. After a stop from Telegram
  aipager looks at the transcript, and when nothing followed the message
  it empties the box; when an answer had begun, or a draft was in the box,
  Claude Code leaves the box alone and so does aipager. And whatever the
  box held, a prompt with more in it than the messages aipager matched
  runs with the strictest rights of everyone whose text is in it: the
  stopped message's own rules when aipager still has them, the strictest
  rules for any other Telegram text, slash command or text of another
  session. A draft typed at the terminal takes nothing away from the
  message typed after it, and gives it nothing: a member's message stays
  limited, also when aipager no longer knows who sent it. Two things that
  look like leftovers are held to the strictest rules, because nothing
  tells them apart: a draft that begins with a slash command, in front of a
  Telegram message, and a chat log pasted at the terminal within a minute
  of aipager typing there (or in a session where aipager has typed
  nothing and Claude has called no tool yet) that holds aipager's
  marker (`[via Telegram · @name]`) in the middle of a line, with a line
  break right after it. A message stopped with Escape at the terminal
  stays in the box, for the person there. The box is emptied in every
  install; in one only the owner uses, no message's rights change.
- **Slash commands need an admin.** A slash command is typed into
  Claude raw, with no marker, and a command or skill such as `/deliver`
  runs a whole turn from its own text. So a member whose role does not
  bypass role rules (the built-in `user` and `read_only`, roles you
  define without `bypass_role_denies`, and anyone aipager does not
  know) may send only the commands on aipager's
  Commands keyboard (plus `/compact`) and model switches (`/model
  <name>`); any other slash command, typed, sent to a session with
  `/<name>`, as a file caption, as `/new`'s first message or as a
  template, is refused with "That command needs an admin." and a 🤷.
  Owners and admins send any. A slash command that does reach Claude
  from Telegram is still enforced: the hook sees that the turn picked
  up a Telegram message that sent this command and holds it to that
  sender's rules. A slash command you type in the terminal stays
  unrestricted, unless the same command (with any arguments) was sent
  from Telegram earlier in that session: aipager cannot tell your copy
  from Claude Code delivering the Telegram one again, so yours then
  runs under the rules of the latest Telegram turn. This ends when the
  session ends.
- **A prompt with no new sender keeps the turn's rules.** Claude Code
  also reports prompts that no Telegram message accounts for while a
  Telegram turn is running: a message typed in the terminal and queued
  behind the turn (reported the moment it is queued), a message from
  another local Claude session, or the same Telegram message delivered
  again after a compact. Such a prompt adds no Telegram sender, so the
  turn keeps the rules it was running under, made stricter by any
  message still waiting to be picked up and never looser. A prompt that
  carries Telegram text aipager cannot attribute still falls to the
  built-in floor, and a message from a less-privileged sender still
  lowers the turn to that sender's rules.

**What actually contains a restricted user.** The Claude session runs
as the same OS user that owns aipager's config (the bot token in
`~/.config/aipager/aipager.yaml`, the Claude credential in
`~/.config/aipager/daemon.env`) and its per-turn policy file
(`/tmp/claude-policy-<session>.json`). A shell running as that user can
reach both through spellings no pattern anticipates
(`sed -i … /tmp/*-policy-*.json`, a `for` loop over a glob, a Python
one-liner) and rewrite its own rules to the owner's. Command patterns
are therefore a filter, not a boundary. For a turn run under the
built-in restricted roles (`user`, `read_only`), and for a turn aipager
cannot attribute, aipager enforces these rules, none of which depend on
command patterns (see the known limits below for what they do not
cover):

- **No shell.** They cannot use `Bash`, or any other tool Claude Code
  runs code with (`PowerShell`, `Monitor`, `REPL`, `Workflow`, the
  prompt schedulers `CronCreate` and `RemoteTrigger`, …; the list is
  `safety.CODE_EXECUTION_TOOLS`). A scheduled prompt would arrive
  without the Telegram marker, i.e. unrestricted, so those count too.
  For the same reason they cannot use `SendMessage` (it can hand a
  prompt to another local Claude session, which would run it as a
  terminal prompt), nor `EnterWorktree`/`ExitWorktree` (they move the
  session's working directory, which the next rule relies on).
- **Writes stay in the project.** `Write`, `Edit`, `MultiEdit` and
  `NotebookEdit` land only inside the session's folder (the working
  directory Claude Code reports in the hook payload, never a path from
  the tool call) and the session's Claude Code scratchpad
  (`/tmp/claude-<uid>/<project>/<session id>/`, or `/tmp/claude-<uid>/`
  when that cannot be worked out). Everything else is denied: your
  shell startup files, `~/.ssh`, other projects, aipager's `/tmp`
  files. Inside the folder, `.claude/`, `.git/` and `.mcp.json` are
  denied too, because each of them makes Claude Code or git run a
  command. Symlinks are followed before deciding. A session whose
  folder is your home folder, `/` or a folder above your home folder
  has no project folder: there a restricted turn writes only in its
  scratchpad, and a write anywhere else is denied with "this session
  runs in the home folder (or a folder above it), and this role can
  only write inside a project folder". So that restricted members are
  not stuck there, `/new` and the Mini App do not let them start a
  session in those folders (the daemon's own folder, the default for a
  new session, is your home folder under the background service); they
  can create a new folder inside your home folder and start in that
  (a new one: not a folder you already have there, and not `bin` or
  `node_modules`, which other programs load code from).
- **Members stay in their root folder.** A role without `can_manage`
  (the built-in `user` and `read_only`) works inside the chat's
  [root folder](groups.md#root-folders), which you set in `aipager
  config` (default `~/aipager-users/<label>`; `~/aipager-users` and the
  folder are created with mode 0700).
  `/new`, Resume, Replace, Restart, the mode switch and the Mini App
  only start or relaunch such a member's session inside it. The safety
  hook enforces it whichever way a message arrives (Telegram, the Mini
  App, another session's message): the root folder travels in the
  turn's policy snapshot, in the receipts of messages between sessions
  and in pinned and scheduled rights, and when members with different
  root folders share a turn the narrower one wins (two that do not
  nest leave only the session's own folder). Writes land only in the
  session folder when it is inside the root folder (a session outside
  it, such as one started before root folders existed, keeps running,
  but its turns write only in the scratchpad, "this session runs
  outside this role's own folder"), and `Read`, `LSP`, `Grep` and
  `Glob` reach nothing in your home folder outside the root folder
  ("this role reads in the home folder only inside its own folder"),
  the session's scratchpad and its own reply file excepted. Every other
  chat's root folder is a protected path for the member, wherever it
  is, and so is every other chat's upload folder under
  `/tmp/aipager-files/` (`Read`, `Grep`, `Glob` and the write tools;
  for a role given Bash, a command naming one is refused, best effort),
  with the files every chat shared there before per-chat folders.
  Uploads made in the member's own chat stay readable. Folders outside your home folder (`/usr`, `/etc`, `/srv`) stay
  readable. A custom role with `bypass_role_denies` or `bypass_safety`
  but without `can_manage` writes and searches anywhere inside its root
  folder, and its reads in your home folder stay inside it too: only
  owners and admins are unrestricted. With `bypass_safety`, in a
  session whose folder is outside its root folder it writes and searches
  only in the scratchpad, as a `user` does, and once one of its tool
  calls is denied the rest of the turn is halted.
- **Searches stay in the project.** A `Grep` or `Glob` is allowed
  only when all of this holds: the folder it searches (its `path`, or
  the session's folder when it has none, symlinks followed) is inside
  the session's folder (not when that is your home folder, `/` or above
  your home folder, as for writes) or scratchpad; that folder is not a
  protected path and holds none (a session started in your home folder holds
  `~/.config/aipager`, so it cannot search from its top); every glob is
  a plain relative pattern - no leading `/`, `~`, `$` or drive letter,
  no `..`, no `#` (a comment to ripgrep) or `!` (a negation), no `\`
  escape; and you have no protected-path rule without a leading `/` or
  `~` (`**/.env` can sit anywhere in the project, so with one in place
  every restricted search is denied). Anything else is denied. This is
  an allow-list on purpose: three review rounds each found a new glob
  spelling that led ripgrep out of the folder a model of its parsing
  expected, and one of them read the bot token.
- **The file tools honour the protected paths.** `Read`, `LSP` and
  the write tools check where a path really leads, symlinks included.
  The one control file a turn may read is its own session's
  `/tmp/claude-reply-<session>.txt`, which aipager names in the prompt
  when you reply to an older message; other sessions' reply files, and
  any write to it, stay denied. On macOS, `/tmp` is `/private/tmp` and
  the disk ignores case, so both spellings, and any capitalisation, are
  matched.
- **A check that fails denies.** If deciding on a tool call raises an
  error (a NUL byte in a path, a bug), or the hook runs out of memory
  while deciding, the call is denied - unless the session's rules could
  be read and grant the owner's bypass. It used to be let through.
  A Bash command longer than 1 KB is checked in a separate process that
  gets 3 seconds; one that takes longer (a command built to slow the
  check down) is denied the same way, so it can neither hang the
  session nor run unchecked when Claude Code gives up on the hook.

**Your own protected paths.** The `safety:` section of `policy.yaml`
(`deny_paths_no_access`, `deny_paths_no_write`, `deny_bash_patterns`)
adds to the built-in protected paths and command patterns. It is part
of the floor every turn of every role except `owner` gets, admins
included, and it applies to the file tools, searches and Bash commands
exactly like the built-in list. The daemon writes the combined list to
`/tmp/claude-policy-.floor-<uid>.json` (itself a protected path) for
the safety hook's fallbacks; if that file is missing, unreadable or
owned by another OS user, the hook uses the built-in list, never less.
A change made with a live reload applies to messages sent after the
reload, not to a turn already running or a message already waiting.
Up to 0.7.20 the section was read and shown by
`aipager doctor --safety-check` but not enforced.

**Turns aipager cannot attribute.** A Telegram turn with no sender to
hold it to runs under the floor, which matches the built-in `user` role
(not any extra restrictions you add to `user` in `policy.yaml`) plus
your `safety:` section: no code-running tools, writes and searches
confined, the protected paths. That happens for a message whose permission note
expired (after 24 hours) or could not be written, and for a prompt
carrying Telegram text that no note matches. The Retry button runs as
whoever tapped it when they also sent the prompt being retried, so an
owner's Retry of their own message keeps Bash; a Retry of someone
else's message, or of one whose sender aipager does not know, runs on
the floor, so nobody's text borrows the tapper's rights.

Reads outside the protected paths are allowed for a role that is not
held to a root folder (a custom role with `can_manage` but no bypass):
it can read other projects of the OS user. The built-in `user` and
`read_only` read nothing in your home folder outside their root folder
(above). Your credential files are protected
paths for every role without `bypass_role_denies` (the built-in `user`
and `read_only`, roles you define, and the floor): `~/.ssh`,
`~/.gnupg`, `~/.aws`, `~/.config/gh`, `~/.git-credentials`, `~/.netrc`,
`~/.docker/config.json`, `~/.kube`, `~/.config/gcloud`, `~/.azure`,
`~/.password-store`, `~/.pgpass`, `~/.npmrc` and `~/.pypirc` cannot be
read, written or searched. They are a role default, so a role's own
`deny_paths_no_access` in `policy.yaml` replaces them for that role,
except while a running turn is joined by another message or a prompt
typed in the terminal: from then until the turn ends, it is held to
them again (the strictest rules win).
A credential file somewhere else (a `.env` in a project, a token in
another folder) is not covered: add it to the role's
`deny_paths_no_access`. Owners are not held to any of this.
Admins' writes are not confined. Their `Grep`/`Glob` may search any
folder that does not reach a protected path: a search is denied when the
folder it searches (its `path`, or the session's folder when it has
none; for a `Glob`, also the folder its pattern names, as in
`/home/you/.config/aipager/*`, or the folder above a pattern with no
wildcard, which Claude Code searches for that name at any depth), with
symlinks resolved, is a protected folder, lies inside one, or holds one.
So `Grep` of `~`, `/`, the folder above your home folder or `/tmp` is
denied (they hold `~/.config/aipager`, `~/.claude` or aipager's
`/tmp/claude-*` files), while `Grep` of a project or of `/tmp/myproj` is
not. A protected-path rule without a leading `/` or `~` (such as
`**/.env`) can match in any folder, so with it in an admin's rules (or in
the `safety:` section, which every role except owner gets) every admin
search is denied, as for restricted roles; `aipager doctor` warns about
one in the `safety:` section. Admins have Bash, so
their rules stay best-effort (below).

**Known limits.** These are not covered:

- A background task's output that Claude Code takes into a turn that is
  already running (with no prompt event of its own) runs with that turn's
  rights, also when the turn is the owner's. A Monitor or a background
  command keeps reaching every tool round of whatever turn runs while it
  goes on, and whoever may start background tasks chooses that text.
  Give background tools (Bash, Monitor, agents) only to people you trust,
  or stop their tasks.

- If the hook itself fails before it starts deciding (for example it
  cannot read its own status file, or runs out of memory while
  starting), Claude Code treats that as "allow". A restricted user
  cannot cause this; any error while deciding denies.
- Tools that are not file tools but can send data out are not path-checked: `WebFetch` (anything the turn can read it can send to a URL) and Claude Code's other delivery tools. Deny them for a role in `policy.yaml` if that matters to you. `SendUserFile`, which sends files to the chat, is checked (see [files Claude sends](#files-claude-sends)).
- A background agent is held to the rights of the call that started it
  through Claude Code's own record of that call beside the transcript,
  which Claude Code writes just after the agent starts (aipager waits up to
  a second for it). aipager uses that record only when it names an Agent
  call of this session that the transcript shows and is not older than
  that call. Without it, aipager takes the one Agent call it let through
  whose agent has not been matched yet; when several could be it, it
  cannot tell whose agent this is (below). A program that runs with your
  own rights can write such a record, as it can write aipager's own files.
- A role you define with `can_manage` but without either bypass is
  not held to a root folder: it can still start in any project folder
  its chat already works in (a folder an earlier session used),
  including one of yours, and read your other projects.
- A turn no member can be held to (an unknown sender, a removed member,
  a message from another session whose sender cannot be verified) runs
  under the restricted floor, which has no root folder. On reads that
  floor is weaker than a built-in `user`: such a turn can read any file
  in your home folder that is not a protected path (your other
  projects, for example), where a `user`'s turn reads only inside its
  root folder. Such a turn can also read every chat's uploads in
  `/tmp/aipager-files/`, which a `user`'s turn reads only for its own
  chat. Its writes stay confined to the session folder and the
  scratchpad. A verified message from a member's session carries the
  member's root folder.
- The root folder binds the file tools only. A custom role you give
  `Bash` can read outside it through the shell (the built-in `user`
  and `read_only` have no `Bash`). A custom role with `bypass_safety`
  but without `can_manage` keeps its bypass for everything but the
  file tools' paths: no tool or command pattern is denied to it.
- A deny reason that names another member's root folder shows that
  folder's path to Claude and in the chat.
- **An edit that misses is answered before aipager is asked.** Claude
  Code (measured with 2.1.358) says "not found", "found 7 matches" or
  "does not exist" to an edit of any file the OS user can read, with no
  hook and no earlier read, so a turn could work out what a file holds by
  guessing. When other people can use the bot, two things stand against
  it. Deny rules in the settings aipager starts Claude Code with
  (`permissions.deny`, `Edit(...)`) cover aipager's own folders and
  control files, Claude Code's login and `/proc` (which names every file a
  second time): there Claude Code gives one and the same answer, whatever
  the guess. They hold for every turn, the owner's too, also for a shell
  command Claude Code sees writing there (measured: `sed -i`, `>`, `>>`,
  `tee`, `cp`, `mv`, `rm`, `touch`); reading is still decided turn by
  turn. To change aipager's settings, run `aipager config` in a terminal
  or use your own editor. The rules are no wall against a shell: a script
  that opens the file itself (Python, `sh -c`) still writes it, which the
  command patterns above refuse for anyone but the owner where they see it.
  For every other file the turn may not
  read (`~/.ssh`, another member's folder), the `PostToolBatch` hook tells
  aipager of the answer, which counts as a refused read: the turn stops,
  and the chat says why. What stays possible there: the answers are already in the
  conversation, and one reply can hold many guesses, so a member who goes
  on after each stop still learns a little per message, in plain sight.
  A link in a project that leads into one of aipager's folders is caught
  the second way only. An older Claude Code has no such event, and one whose
  list aipager cannot read is told in aipager's log: then only the deny
  rules hold. When the check itself breaks, the turn stops, unless it has
  the owner's rights. A guess by one of the session's agents just as the
  main turn ends stops that work too, but aipager's Escape can then reach
  Claude Code's idle prompt and open its list of earlier messages, as for
  any refused call of an agent. The event costs one short run of aipager's
  hook (about 20 ms) after every answer that used tools, on the owner's
  turns too.
- A member's turn already running when root folders arrive (an
  upgrade) has none until that member's next message.
- Inside the project a restricted user can change what you later run
  or read yourself (source, `Makefile`, `package.json` scripts,
  `conftest.py`, a `CLAUDE.md` your own turns load).

**A role that has Bash** - `admin`, which bypasses role deny rules, or
any role `policy.yaml` gives it back to (`allow_tools` naming `Bash`,
or a replaced `deny_tools`) - **is held to best-effort rules only**:
the command patterns below, which a determined user can get around.
They hold for `Monitor` and `PowerShell` commands as for `Bash` ones, but
they are written for `bash`: PowerShell's own spellings (`$env:...`, `C:\...`)
are not read.
`aipager doctor` warns once for every such role a member holds. Only
give Bash to someone you would give a shell on the machine. A
Claude they start from that shell is held to the rules of the turn the
session runs at that moment, but whoever starts it can hide where it came
from: that is a safeguard against mix-ups, not a wall.

**aipager's own commands and folders.** The command patterns keep a
non-owner turn with Bash from changing who controls the machine. They
deny `aipager setup` in any form (it grants roles), `aipager config`,
`aipager uninstall`, `aipager service` and `aipager start`, also with
options before the subcommand (`aipager -v setup`), in any letter case,
as `python -m aipager` (`-maipager`), through a path to the binary,
through a glob that could match its name (`aip*r setup`, also in a
function body: `f(){ aip* setup; }; f` or
`function f { aip* setup; }; f`, wherever a command can start, such as
after `{`, `then` or `time`, and in a body that is another compound
command: `f() while aip* setup; do break; done; f`) and through
`xargs aipager`;
`systemctl`, `launchctl`, `kill`, `pkill` or `killall` naming aipager; a
Python interpreter running code that imports aipager's own modules
(`python3 -c "import os, aipager.scope"`, a here-document, `runpy`); any
mention of `~/.config/aipager`, `~/.local/share/aipager` or
`~/.local/state/aipager`, also when quotes, backslashes, `$'...'` or an
empty substitution split the name (`"aipager"`, `aip""ager`,
`$'\x61ipager'`, `aip$()ager`); `cd` or `pushd` into the home folder's
`.config`, `.local`, `.local/share` or `.local/state` itself, also with
an option or in two steps (`cd ~ && cd .config`); and `cp`, `rsync`,
`tar`, `zip`, `ln`, `mv` or `scp` given that whole folder
(`cp -r ~/.config /tmp/x`; a folder inside it, such as `~/.config/nvim`,
is fine).

Globs and braces in a path are read the way bash expands them. For each
word of the command, the floor expands the braces as bash does (lists,
braces inside braces or side by side, `{a..c}`), takes out `//`, `/./`
and `name/..`, and then matches each folder of the path against the
folder names themselves. It refuses the word when a `*`, `?`, bracket
expression or POSIX class could match `.config` and then `aipager`, or
`.local`, then `share` or `state`, then `aipager`. So
`~/.config/aipage?`, `~/.config/*`, `~/.config/[[:alpha:]]ipager`,
`~/.config/{aipager,a.b}`, `~/.config/{aipager/aipager.yaml,x}`,
`~/.config/{x{a,b},aipager/x}`, `nvim/{.,x}{.,y}/`,
`~/.local{/share/aipager,}`, `~/.{config,x}/{aipager,a.b}`,
`~/.c*/[[:alpha:]]ipager`, `~/.config/nvim/../aipager` and
`~/.config/a=b/../aipager` are all refused, while `~/.config/*.conf`,
`~/.config/nvim*`, `~/.config/[[:lower:]]ip` (three letters can't be
`aipager`) and `~/.config/{git/config,nvim/init.lua}` are fine. A glob
that may be `.` or `..` (`.*`) is followed every way it can go, and a
`..` after a variable is read both as one folder up and as the variable
itself. The floor reads a command the way bash does, as far as it can:
quotes, comments, here-document bodies, `${...}`, an assignment's
`a[...]` and a `[[ x =~ ... ]]` pattern end where bash ends them, the
commands inside `$(...)`, backticks and `${x:-...}` are read as more
words, and the default of an unquoted `${x:-default}` (or `${x-...}`,
`${x:=...}`, `${x:+...}`) and the replacement of `${x/pattern/new}` (or
`${x//...}`, `${x/#...}`, `${x/%...}`) count as possible values. A bare
`&` in that replacement stands for the text the pattern matched, as in
bash 5.2 (`${x/a/&ipager}`, inside double quotes too, and when a default
inside the replacement gives it: `${x/a/${z:-&}ipager}`), and a variable
or `${...}` right next to a glob may be empty (`[a]ipager$x`). It
can't be sure it reads every command as bash does, so text it sets aside
(a comment, a here-document body, the text inside any `${...}`, open or
closed) is checked as words anyway when it could name `.config` or
`.local`, and a `$'...'` is read both ways: decoded only where bash
decodes it, and decoded everywhere.

When the floor can't be sure what bash would do with a word that could
name `.config` or `.local`, it refuses the word. For example: an
extended glob or another shell's group anywhere in a folder name
(`~/.config/@(aipager)`, `~/.config?(x)/aipager`), a bracket bash reads
in more than one way (`[[.a]`, `aip[a[=[=]ger`), with a range from a
POSIX item (`[[.a.]-z]`, `[[=a=]]h-j]`) or that holds a plain
`[` (`[[]ipager`), more brace results than it lists (256 for one word,
4,096 for the whole command), braces nested more than 32 deep, a word
with braces longer than 8 KB, or more than 8 KB of matched text put in
place of `&` in one command. When a quote, `${`, `$(`, a backtick or a
here-document is still open at the end of the command, bash would read
it differently or not at all, so the whole command is refused if any
part of it could name `.config` or `.local`.

Searching aipager's code by module name stays allowed
(`grep -rn "from aipager import" .`, `rg setup_group`). The patterns
cannot tell a search from a command, though: a `grep`, `git grep`,
`git log --grep` or commit message that contains the words
`aipager setup`, `aipager config`, `aipager uninstall` or
`.config/aipager` is refused for a non-owner turn too. So is a brace
list with no `/` in it right under `~/.config`, `~/.local/share` or
`~/.local/state` (`ls ~/.config/{nvim,fish}`), since one of the patterns
does not read what such a list holds; a list of paths there
(`cp ~/.config/{git/config,nvim/init.lua} /tmp/x`) or a list deeper in
(`ls ~/.config/nvim/{lua,after}`) is fine. A word the floor can't read,
or a command left open, as above, is refused even when bash would not
reach the folders with it, and so is a comment or here-document that
names aipager's folders through a glob, or a `${...}` whose text does
(`${f#~/.config/[a]ipager/}`).

What still gets through: a command name, path or any other word of the
command built from a variable, `$@` or a command substitution
(`A=aipager; $A setup`, `aipager $S group`, `aipager "$@"`,
`aipager $(echo setup)`, `~/.config/$D/aipager.yaml`), a shell function
or alias, an encoded or `eval`'d command (`base64 -d | sh`), a path
built inside a script, or a script written with a file tool and then
run, a symbolic link made earlier by another route, a process named by
part of its name (`pkill -f aip`) or signalled by its number,
`systemctl --user stop 'aip*'` (systemctl matches the glob itself), a
copy of the aipager program under another name, and relative paths
after reaching a folder by another route. These are examples, not every
route. Plain ones that also still work: a program not named above that
copies or writes a whole folder (`unzip -d ~/.config`, `cpio`, `ditto`,
`pax`); `.config` or `.local` itself written as a glob or in another
letter case (`cp -r ~/.c* /tmp/x`, `cd ~/.Config`); copying the whole
home folder (`cp -r ~ /tmp/x`, `tar cf x.tar ~`); `cd ~/.config/.`,
`cd ~alice/.config`, `cd ~ && ls && cd .config` or
`CDPATH=~ cd .config`; a relative path from a folder inside `~/.config`
(`cd ~/.config/systemd && sed -i s/a/b/ ../aipager/aipager.yaml`); a
glob that relies on `dotglob` or another option turned on in the
shell's own startup files (`cat ~/*/aipager/aipager.yaml`), or glob
syntax only another shell has (zsh's `~/.config/^nvim/aipager.yaml`
with `extendedglob`); a folder handed over through another command's
words (`xargs -I{} cp -r {} ~/.config`,
`find . -exec cp -r {} ~/.config \;`, `tar -C ~ -xf x.tar .config`);
`xargs` with a long option that takes a separate value or a wrapper
before aipager (`xargs --max-args 1 aipager`, `xargs nice aipager`,
`xargs -n 1 python3 -m aipager`), `xargs env aipager` and
`parallel aipager`; a Python loader under another name
(`from runpy import run_module as r`); and a glob program name after a
prefix the patterns do not read (`X=1 aip* setup`,
`timeout -s KILL 5 aip* setup`, `env -u X aip* setup`,
`setsid aip* setup`, `stdbuf -o0 aip* setup`, `watch aip* setup`,
`bash -c 'aip* setup'`) or inside a `case` branch
(`case $x in *) aip* setup;; esac`). The real boundary stays having no shell: the
built-in `user` and `read_only` roles have none.

**The built-in command rules.** Among the `Bash` patterns every
non-owner Telegram turn with Bash is held to, one blocks the word `claude`: it
stops a nested `claude` (with any path, wrapper or flag) and any
`~/.claude` access in one rule, and it also catches the plain names of
aipager's own `/tmp/claude-*` control files, whose names share the
prefix (a pattern is not a real protection for those files: a glob
spelling avoids it). The one exception is the scratchpad folder Claude
Code creates, `/tmp/claude-<uid>/…`: that exact directory, as a whole
path component, is exempt, so commands run from a session's scratchpad
are not halted. It belongs to the OS user, not to one session, so a
turn with Bash can read other sessions' scratchpads and task output
there, as the `Read` tool can. A glob or look-alike
of it (`/tmp/claude-1*`, `claude-1000x`), another temp directory, and
anything reached from it (`…/../../home/you/.claude`) are still
blocked. Other mentions of the word (`git log --grep=claude`, a file
named `claude-notes.md`, `pip show claude-agent-sdk`) are also still
blocked, deliberately: the same word names the binary, its SDKs and
aipager's control files, and a pattern cannot tell them apart. Rules
you add in `policy.yaml` see the command exactly as typed, scratchpad
included.

**Searches through Bash.** Some Claude Code versions offer no `Grep` or
`Glob` tool (2.1.289 is one), and Claude then searches with `grep`,
`rg` or `find` through Bash, where the `Grep`/`Glob` rule above does not
apply. For every role except owner, the command patterns also deny a
recursive search or listing of the whole home folder or `/`: `grep -r`
(`-R`, `--recursive`, `-d recurse`, `egrep`, `fgrep`, `rgrep`), `rg`
(and `rg --files`), `ag`, `ack` (and `ack -f`), `find`, `fd`, `tree`,
`du` and `ls -R`
whose folder is `~`, `~user`, `$HOME`, `${HOME}` or `"$HOME"`, `/home`,
`/home/<user>` (or `/home/$USER`), `/Users`, `/Users/<user>`, `/root` or
`/` (with or without a trailing `/`, `/.` or `/*`), or `~/.config` or
`~/.local`, which hold aipager's folders. This holds after `cd x &&`,
in a pipe, inside `bash -c "..."` (where the home folder may also be
written `\$HOME`, or end in an escaped quote of a `bash -c \"...\"`
inside it), after `xargs`, `env` or `timeout` and after
`LC_ALL=C`-style settings.
The reply says to search inside a project folder instead. Searches of a
project folder (`grep -rn x ~/proj`, `rg x src/`, `find . -name y`),
searches inside a project FOR a home path (`grep -rn "$HOME" src`, the
first word after the options is the text to find, not a folder) and
searches that are not recursive (`grep x ~/.bashrc`, `ls ~`) are not
affected. This is best effort, like every command pattern: a pattern
sees the words, not where the shell runs them, so it cannot see a search
with no folder, or `.` or `..`, run from (or below) the home folder
(`cd ~ && grep -r x .`), a home folder reached through another variable
or a glob, nor one written out in full outside `/home`, `/Users` and
`/root`, nor `\grep`, nor a search run through `eval` or `find -exec`
(`find . -exec grep -r x ~ \;`) or through `bash -c` with an unquoted
argument (`bash -c echo\ x\;grep\ -rn\ x\ \~`), nor one
on the line after a comment that ends in a backslash or after a `\\`
that ends a line, including where a later reading (inside
`bash -c $'...'`, backticks or a here-document) takes a backslash out
first and so ends a line or a setting early, nor one
inside an escaped backtick within backticks, nor a folder right after a
word ending in `-e` or `-f` (taken for the text `-e`/`-f` gives grep and
rg, so `ag x -f ~` gets through). It also does not know which options take a
separate value, so `rg -t py "$HOME" .` or `grep -rn -A 3 "/home/you"
src` reads `py` or `3` as the text and the home path as a folder, and is
denied (write `-A3`, `--include=*.py`, or put the option after the
text), and so is a home path given to `-e` inside a cluster
(`grep -rne "/home" src`; `-r -n -e` is fine); a command quoted inside
another command's text (`echo "a; rg x ~"`) is denied too, and so is
`du -sh ~` (sizes only). A `;`, `&`, `|`, `(` or backtick behind a
backslash also counts as the start of a command, since `eval`,
`bash -c "..."` or backticks read it again as a real one, so
`echo x\; grep -rn x ~` is denied even though bash alone runs no search
there.

**Why one block halts the whole turn.** After a tool call is blocked,
every later call in the same turn is denied too, until the next
prompt. Without this, the agent simply retries the same action
reworded (a glob, a different command, an encoded path) until one
spelling slips past the patterns. Halting the turn makes a first
attempt costly; it does not make a pattern a boundary, since the
first spelling tried may be the one that slips through. The cost of a
false positive is one stopped turn, which is why the rules above are
kept narrow. A halted turn also ends at its Stop: a `/goal` cannot send
it back to be refused again. The halt holds through the turn's own
background work and goal rounds, and ends with the turn: a turn Claude
Code starts by itself later, with no job running (a goal check-in, a
finished command of an ended job), starts clean.

See [groups → how rules work](groups.md#how-rules-work) for the
user-facing rules these notes carry.

### Files Claude sends

Every session aipager starts has Claude Code's SendUserFile tool (`CLAUDE_CODE_ATTACHMENTS_BY_PATH=1`), which reads files and delivers them to the session's chat ([commands](commands.md#files-claude-sends)). The `PreToolUse` hook checks every file of the call before Claude Code reads it:

1. **The send floor, for every turn**, the owner's and a terminal prompt's included: aipager's config and state (`~/.config/aipager/**`, `~/.local/share/aipager/**`, `~/.local/state/aipager/**` and its `/tmp` control files), all of `~/.claude/**` and `~/.claude.json*` (Claude's credentials and account; a `CLAUDE_CONFIG_DIR` outside `~/.claude` is not covered, so keep it inside when that matters), the credential files every restricted role is kept off (`~/.ssh/**`, `~/.gnupg/**`, `~/.aws/**`, `~/.git-credentials`, `~/.netrc` and the rest of that list), `/proc/**`, `/sys/**`, `/dev/**`, and secret-looking names anywhere (`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*` and the other key names, `*.p12`, `*.pfx`, `*.kdbx`, `*.jks`, `*.keystore`, `.pgpass`, `credentials`, `*credentials*.json`). Matched on the path as written and as it really leads, so a symlink to one of these is refused too. Some harmless files share these names (a Keynote `*.key`, a `.env.example`) and are refused as well.
2. **The file itself**: a regular file once symlinks are resolved, with one hard link, not empty, at most 50 MB.
3. **The turn's own rules**: what the turn may not Read, and for a member (a role without `can_manage`, held to a [root folder](groups.md#root-folders)) the stricter rule that every file, as written and as it really leads, is inside the root folder. Unlike a member's reads, there is no exception for files outside the home folder (`/tmp`, `/etc`) and none for the session's scratchpad.

A refusal is a soft deny: Claude reads the reason ("SendUserFile refused, nothing was sent: ... Tell the person which file could not be sent and why.") and the turn goes on; it does not halt the session the way a blocked tool does. A check that fails refuses the file, for the owner too. Each refused file has a `FileRefused` record in the audit log.

The daemon does not take the control socket's word for a file: any local process can write to it, naming any session, call or transcript, and a tool call's hook alone even moves an idle session to working. So a call counts only during a turn the daemon saw start with a prompt (one it typed from Telegram, or a `UserPromptSubmit`) and that turn's background job, until the session is idle with no job running; at that start the daemon notes the time and the transcript it tracks for the session (a later `UserPromptSubmit` of the same turn names the transcript again). A slash command the daemon types opens no turn (one that runs a turn sends its own `UserPromptSubmit`), and a turn that never starts (the session still idle with no job 15 seconds later) is closed again. Claude Code starts some turns with no `UserPromptSubmit`: a message sent while a turn runs that it takes as its next turn, and the turn a Stop hook keeps going (`/goal`). Such a turn counts when the daemon typed that message itself, or once the noted transcript shows its start after the last `Stop` (a `dequeue` queue line, or the `Stop hook feedback:` line Claude Code writes); until then nothing of the call is read, for up to 20 seconds. It takes the file list from the `PreToolUse` it checked, or from the `PostToolUse` when that was missed (after a restart); never Claude Code's result. It copies each call once: a call id it already copied is never copied or sent again (it keeps the last 256 per session, across restarts). It checks every file again (the floor, the file checks and the session's root folder) on one resolution of its path, opens exactly that path without following a link, makes sure the open file is the one it checked and is still at that path, and copies it into `~/.local/state/aipager/outbox/<chat>/` (folder `0700`, file `0600`), a place every restricted turn is already kept off. Before sending, it looks for the call in the transcript it noted for the turn (for a subagent's call, in that agent's own transcript beside it), never in one a tool call's datagram names: an assistant line with a SendUserFile `tool_use` of that id and exactly those files, written from the same folder and no earlier than the turn's start, in a `.jsonl` file under `~/.claude/projects`, under `$CLAUDE_CONFIG_DIR/projects` as set for the daemon itself, or under the transcripts folder of the sessions it starts when an absolute `CLAUDE_CONFIG_DIR` (in `daemon.env`, or in Claude Code's own settings) moves it, owned by aipager's own OS user. Claude Code writes its transcript late, so the daemon waits for the call up to 20 seconds, and while the session's work still runs (a background agent, a tool call) it keeps the files and looks again later. A call it still does not find once nothing runs is not sent and its copies are deleted; a call that came while no such turn ran, or came a second time, is not even copied. Each of their files gets a `FileFailed` record in the audit log with the reason `unverified`. The chat gets a line for them (`⚠️ Couldn't send report.pdf: aipager could not confirm that Claude sent it in this turn.`) only when Claude's own transcript shows that very call during the turn, and the line names the files that transcript line lists, so a forged call can put neither a line nor a name in the chat; otherwise nothing is in the chat. Only the copy is sent, only to the session's own chat, after the turn's answer, after the session's earlier files and without holding up the next turn; it is deleted once sent, or after a day.

What these checks do not cover: a process running as aipager's own OS user can write Claude's transcripts as well as the socket (it can already read those files itself). A process of another OS user that can reach the socket can fake a `UserPromptSubmit` too, which starts a turn for these checks and names its transcript; it can then make the daemon send to that session's chat a file that a real SendUserFile call named, if that call is written in that transcript from the same folder after that moment (one another session is making at that very time, say), once per call. To do that it must also send that live call's own id (`tool_use_id`), which another user cannot read: it is in the transcripts under the `~/.claude` of aipager's user, and the hook gets it on its input, not on its command line. A faked `Stop` ends the turn for these checks, so files that turn sends later are not sent. A session started with another `$CLAUDE_CONFIG_DIR` than the daemon's sessions get, or a turn whose `UserPromptSubmit` the daemon missed (typed in the terminal while the daemon restarted), sends no files. Nor does a turn Claude Code starts with no hook in some other way (the two above are the ones known); a file Claude's transcript shows it asked for there gets the line above. The socket is in `$XDG_RUNTIME_DIR`, which other users cannot reach, when that is set; without it, it is in `/tmp`.

## Audit log

Every Allow / Deny tap, plus every `AskUserQuestion`
answer, appends one JSON line to `~/.claude/aipager-audit.jsonl`:

```json
{
  "ts": "2026-05-18T15:42:11+00:00",
  "session": "claude-jim",
  "label": "jim",
  "action": "Allowed",
  "tool": "Bash",
  "summary": "ls -la /tmp",
  "user_id": 12345,
  "username": "alice",
  "denied": false
}
```

Fields (see `aipager/audit.py` for the full set):

- `ts` - ISO 8601 UTC timestamp, second precision.
- `session` / `label` - internal name and friendly label.
- `action` - what happened (`Allowed`, `Denied`, `Allowed always`,
  an `AskUserQuestion` answer, an auto-deny, …).
- `tool` / `summary` - the tool name and a truncated input or
  question body.
- `user_id` / `username` - who tapped, for team-mode attribution;
  `scope_label` / `scope_chat_id` where multiple chats are configured.
- `denied` - true for any refusal, tap-driven or rule-driven.

Write is best-effort. If the disk fills up or `~/.claude/` becomes
unwritable, the daemon logs a `WARNING` and keeps running - no
silent loss, no crash. See `aipager/audit.py`.

The audit log is append-only on disk. Pair it with the in-chat
audit reply (one Telegram message per decision, threaded under the
busy message) for two independent records.

## Privilege boundary

The daemon **never elevates**. No sudo, no setuid, no doas. Every
file it writes is under your home folder, under `/tmp` (aipager's
per-session control files, downloads and the restart log) or in the
folder of its control socket (`$XDG_RUNTIME_DIR`); the full list is in
[architecture](architecture.md#file-and-socket-layout). Every
subprocess (`claude`, `dtach`, the installers, `claude update`) runs as
the daemon's user.

Installing the voice extra from Telegram (`[📦 Install voice]`) goes
through the installer that owns aipager (`uv tool install --reinstall
aipager[voice]`, `pipx install --force aipager[voice]`), and otherwise
installs the extra's packages with the daemon's own Python
(`<python> -m pip install`): always into aipager's own environment,
never the system Python.

The `[🔄 Restart daemon now]` button, under the systemd service,
schedules `systemctl --user restart aipager.service` in a separate
transient user unit; on macOS it runs `launchctl kickstart -k`; a daemon
you started yourself spawns a detached copy of itself that waits for the
old one to exit. After an update only the systemd service restarts by
itself (see [commands → update](commands.md#update)). All of them run as
the same user; no escalation.

## Network surface

aipager listens on **no non-loopback TCP port**. The Mini App server
binds `127.0.0.1` only (hardcoded - there is deliberately no host
option) and is reachable from outside solely through the managed
tunnel described below. Outbound:

- HTTPS long-poll to `api.telegram.org` (Telegram bot polling).
- HTTPS to `telegram.org` for the Mini App's SDK script
  (`telegram-web-app.js`), fetched once when the Mini App server
  starts and refreshed at most once a day; cached under
  `~/.local/share/aipager/webapp-sdk/`. The daemon serves those bytes
  to the page from its own origin and never executes them. aipager
  does not redistribute the script: nothing is bundled in the
  package, and when the daemon has no copy the page loads it from
  `telegram.org` directly, as it did before.
- The Mini App tunnel to Cloudflare, while enabled (the default).
  The `cloudflared` binary it runs is downloaded once from
  `github.com/cloudflare/cloudflared` releases, checked against a
  pinned SHA-256, and cached under
  `~/.local/share/aipager/cloudflared/`; a `cloudflared` on your `PATH`
  is never used. None of this happens with your own Mini App URL (see
  below).
- Version checks, only when someone taps **Check for updates** or
  **Update** (`/update`, the Mini App's Updates), or when someone who may
  update opens the Mini App's Settings tab (at most once every ten
  minutes per open app): `pypi.org` for aipager, and
  `downloads.claude.ai` or `registry.npmjs.org` for Claude Code,
  depending on how it was installed. An update then runs the installer
  (which talks to PyPI or Homebrew) and `claude update`.
  `aipager update` on the command line only runs the installer.
- The voice extra's install, when you tap its button: the installer
  fetches the packages from PyPI, and the speech model is downloaded
  from Hugging Face (`huggingface.co`) on first use.
- HTTPS to `raw.githubusercontent.com` (the report key file) and to Sentry's ingest host, only when you confirm sending a problem report: the report you previewed and a short summary made from it, nothing else. See [Problem reports](problem-reports.md).

Inbound:

- Unix datagram socket at `$XDG_RUNTIME_DIR/aipager.sock` (falling back to
  `/tmp/aipager.sock` when `$XDG_RUNTIME_DIR` is unset). Bound and
  chmod'd by the daemon at startup
  (`aipager/dtach/hook_receiver.py`), never over a socket another
  process answers on, and removed at the end only while it is still the
  daemon's own. Every 2 s the daemon checks that the file is still its
  socket; when it is gone (a clean-up of the folder) or another file, it
  binds it again at once, or says so in the log and the chat and keeps
  trying when it cannot. Mode `0o666` so any local
  process can send hook events to it - same trust as
  `~/.claude/settings.json`, which already controls what runs
  hooks.
- The hook spill folder, `aipager-spill-<uid>` beside that socket. A
  hook event too big for one datagram is written there as a file and
  the datagram only names it (see [hooks](hooks.md)). The daemon
  creates the folder with mode `0700` and does not use it if it is not
  its own. The hook writes only into that folder, and only when it is
  owned by the same user with no group or other access; each file is
  created `0600` with a random name. A datagram carries a name, never a
  path: the daemon accepts only its own name pattern, opens the file
  inside the folder without following links, accepts only a regular file
  of its own user up to 4 MiB, and deletes every file it reads or
  refuses. Files left by a daemon that stopped are deleted at the next
  start once older than 5 minutes. Restricted turns' file tools are kept
  off the folder, as off the `/tmp/claude-*` control files.
- Restricted turns' file tools cannot write the socket itself, nor what
  else aipager keeps beside it for a moment: the marks that keep typing and
  tool calls apart (`aipager-gate-<session>`), the note that a model switch
  is aipager's own (`aipager-modelswitch-<session>.json`) and the files that
  say which chats Telegram slows down (`aipager-flood-*.json`). Those last
  ones name other chats, so they cannot be read either.

**Another user of the same machine.** Without an instance folder,
aipager's per-session files lie in `/tmp` under names other users of the
machine can know: the notes, the rules and what lies beside them, the
status-line and reply files, the job links and the session sockets. What is
read there counts only when it is a file of this user's own with no second
name (a hard link) that no one else can write; links are never followed.
Content is written under a new random name and then put in place; empty
marks and the lock are opened in place, with the same check.

- A file or folder another user made first under such a name is neither
  read nor written. Its session is held to the strictest rules (every
  session, when it is the file with the safety floor), and aipager's log
  names the place once.
- In an install with chat roles a message for that session is not sent:
  the chat says which file or folder is in the way. Remove it as its owner
  or as root, or start a session with another name. In an install without
  roles the message goes out, since no rules hang on those files. A turn
  typed in the terminal is not announced like this; the log has the line.
- A second name can be given to a file of yours by another user on macOS
  and on a Linux with `fs.protected_hardlinks=0`. Which of the two names is
  the right one cannot be told from the file, so aipager neither removes it
  nor writes it anew with the same content. It is not trusted: the session
  is held to the strictest rules, and with chat roles a message for it is
  not sent, and the chat names the file. Remove the file with that name
  (it is yours), best while the session is idle, and send the message
  again; no restart is needed. If rights are taken from someone meanwhile,
  the strictest rules take the file's place.
- Sessions of another user's aipager on the same machine are not listed
  as yours, and their session names are refused with a sentence.
  `aipager uninstall` removes only your own files.
- When the daemon starts, it closes files and folders of your own that an
  older aipager left open to others (`0600`, `0700`). From an update of the
  program until that restart such a file is not used. That makes rules
  stricter, with one exception: after a background job that ended without
  Claude Code reporting a stop, a turn the session starts by itself gets
  the rules of that job instead of those of the last message. The same
  happens in the first ten seconds after every turn, at any time.

**A damaged file with a sender's rights.** Every message leaves a small
file (a note) with its text and its sender's rights until Claude Code takes
the message. A note that cannot be read (a full disk, a power cut, not your
own file) counts as the strictest rules: a message that matches no readable
note gets them, and so does a slash command, which names no sender, even
when somebody else sent the same one. A message that matches its own note
keeps its sender's rights. The damaged note goes a few seconds after the
turn's end, with the session, or after a day. Until then the worst an owner
sees is one turn that is refused things it may normally do: a slash command,
also one typed at the terminal, or a turn from Telegram that something else
was typed into. When a note cannot be written at all, the message is not
sent and the chat says so. None of this applies when nobody but the owner
can use aipager.

What this does not cover:

- **The control socket in `/tmp`.** Without `XDG_RUNTIME_DIR` (macOS, some
  containers) another user can take the socket's name before the daemon
  does and then gets every hook event, prompts and tool inputs included, or
  send events of their own to it (see above). `XDG_RUNTIME_DIR` (set on
  most Linux systems with systemd) keeps the socket and what lies beside it
  in a folder of your own; elsewhere set `AIPAGER_SOCKET_PATH` to a path in
  a folder only you can open.
- The names themselves: that a session exists can be seen in `/tmp`.
- Another user can still take a name first, which stops that session until
  the file is gone.

This means: the daemon is not a remote attack surface. A network-
level attacker cannot reach it without a foothold on the host.

**Claude's text and Telegram's own downloads.** Telegram's
servers download some addresses in a message by themselves: an image,
video or audio block in a rich message, and the page behind a link
preview. Claude's answers, its notes on the busy card, agent
descriptions and tool arguments reach Telegram as Claude wrote them, so
a prompt injection could make Claude write an address that carries a
secret out, with no tool call and no permission prompt. aipager closes
the first route, and the second where Telegram has a switch for it:

- In every rich message, an image written as `![alt](url)` is sent as a
  plain link with its alt text, and any other image syntax, and raw
  `<img>`, `<video>`, `<audio>`, `<source>`, `<picture>`, `<figure>`,
  `<iframe>`, `<embed>`, `<object>`, `<tg-document>`, `<tg-collage>`,
  `<tg-slideshow>`, `<tg-button>` and `<tg-button-row>` tags, are shown
  as text (`aipager/bot/media_guard.py`). Inside a code block, such as
  an HTML snippet, this shows an extra `\` or `&lt;`.
- Link previews are off on every plain-text and HTML message aipager
  sends or edits (the plain fallbacks of answers and cards included),
  its own too. Its Mini App links are buttons, which Telegram does not
  fetch.

Telegram documents no preview option for rich messages; whether it builds
a link preview for one has not been checked against the live service.

## Mini App tunnel

**The Mini App is on by default**, so on a stock install aipager opens
this tunnel without being asked. That is a deliberate trade - an opt-in
nobody discovered was a feature that did not exist - but it means a
fresh install reaches the internet. Turn it off with `aipager miniapp
disable`, or set `enabled: false` under `miniapp:` in `aipager.yaml`;
an explicit `false` is always respected. Note that a **missing or
corrupt** `miniapp:` block now falls back to ON rather than OFF.

The Mini App (unless a `--url` override is set) spawns a managed
[Cloudflare quick
tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/)
pointed at the daemon's own loopback server, and publishes whatever
public `https://*.trycloudflare.com` address it is assigned as the
Telegram menu button and `/app`'s answer.

That address **is not secret, and is not meant to be**: every request
the Mini App serves is verified against Telegram's `initData` signature
(see [Trust boundary](#trust-boundary) above), the same check that
protects it regardless of how the URL was obtained. Knowing the
hostname alone gets an attacker nothing they could not already get by
guessing a `trycloudflare.com` subdomain at random - the signature
check is the actual gate. The only files served without that check
are public ones: the page itself, Telegram's SDK script and the fonts
bundled with aipager (`/fonts/`, a fixed list of names). Treat it the way you'd treat any other
unlisted-but-not-secret URL: fine to leave running, not something to
paste into a public channel for no reason.

The hostname is held only in memory - it is never written to
`aipager.yaml` or anywhere under `~/.config/aipager/`. A planned
restart (an update's restart, **Restart now**, the in-place restart
without a service) keeps the tunnel running, so the address, the menu
button and an open Mini App keep working: the next daemon takes it over
only after checking that it is the same boot, the same port, that the
process is that `cloudflared` (its command line), that it still reports
the same address (`~/.claude/aipager-tunnel.json` keeps a hash of it,
never the address) and that the address answers (one kept before its
address ever answered is taken over without that last check, and its
address is handed out only once it answers). Anything else stops it
and starts a new one, and a kept tunnel no daemon takes over within 3
minutes is stopped by a small guard process. `systemctl --user restart`
counts as a restart too: aipager asks systemd whether it is being
restarted or stopped, and without a clear "restart" it is a stop. If the
next daemon no longer uses the tunnel (the Mini App was turned off, or
got its own address), it stops it at once. Any other stop (Ctrl+C,
`docker stop`, `systemctl stop`, a plain `kill`) stops the tunnel, and a
reboot or a container restart gives a new address. After a restart that
is itself stopped before the next daemon is up, the guard stops the
tunnel within the 3 minutes. `MINIAPP_KEEP_TUNNEL=0` turns keeping off.
If aipager is killed outright (out of memory, `kill -9`), the tunnel
keeps running until aipager starts again and takes it over or stops it,
or until the machine reboots; `aipager uninstall` stops it too. If the
tunnel dies mid-run, aipager restarts it with backoff and republishes the new address; if
it cannot come back up after several attempts, the button is removed
rather than left pointing at a dead port.

Setting `MINIAPP_PUBLIC_URL` (or `aipager miniapp enable --url
https://…`) disables the managed tunnel entirely - no cloudflared
binary is ever fetched or spawned - and the given URL is used as-is,
with the same `initData` verification underneath it. Tailscale
auto-detect (`tailscale status --json`) remains available as a
lower-effort alternative for anyone who already runs Tailscale and
would rather not depend on Cloudflare at all.

## Voice transcription

`faster-whisper` runs in-process. The audio is downloaded as `.ogg`
into the chat's own folder under `/tmp/aipager-files/` (where uploaded
files go, `0700`, the file `0600`),
transcribed locally on CPU, and the file stays under your control. **No audio leaves the machine.**
No third-party API. No key needed beyond the bot token to talk to
Telegram in the first place.

If you delete the `.ogg` after transcription, the only record of
the message in plain text is the transcript that gets injected into
the claude session (where it follows claude code's own privacy
posture).

## Multi-session isolation

Each Claude Code session runs in its own dtach. The control socket
at `/tmp/claude-dtach-<name>.sock` is owned by the daemon user;
dtach refuses cross-user attaches. Each session starts in its own
folder, the one chosen with `/new`, the Mini App, or the folder you ran
`aipager session` in.

aipager does not implement filesystem-level isolation between
sessions: a session attached to `~/projects/foo` can in principle
read `~/projects/bar` if claude code's permissions allow. Use
per-project `~/.claude/settings.json` overrides or a container
([Docker image](../README.md#docker)) for stronger isolation.

## Messages between Claude sessions

Claude Code lets one session send another a message (its `SendMessage`
tool). In the receiving session that message is a prompt like any other,
so aipager decides its rights the same way it decides a Telegram
message's: from who really sent it, never from what it says.

- **The message carries the sender's rights, never more.** When aipager
  allows a session to send a message, it writes a one-time receipt: a
  fingerprint of the exact text, the sending Claude process (its process
  id and, on Linux, its start time) and the rights that turn had. Claude
  Code records the receiving prompt with the sender's process id, which
  the kernel verified, never trusting the sender's own name for itself.
  Before the receiving turn runs any tool, aipager matches the two and
  gives the turn exactly the sending turn's rights: an owner's message
  runs with the owner's rights, a member's with that member's, a message
  typed in the sending session's terminal unrestricted. The same text
  sent to several sessions leaves one receipt for each: a receipt is tied
  to its own message by the id Claude Code gives both sides.
- **No receipt, restricted rights.** A message aipager cannot match (sent
  by a Claude session or process aipager does not run, a receipt that
  expired after a day, a sender on another machine) runs with the
  strictest rules plus no file changes and no web access (read and
  think only). The receiving session's own earlier rights never apply to
  it.
- **Other input from outside the session, the same.** Anything Claude
  Code records as not coming from this session's own person gets those
  restricted rights too: an MCP channel push, a remote caller, a prompt a
  plugin queues, a message relayed from another session's inbox, and any
  kind of input aipager does not know yet (a plugin command counts as
  outside input even when you started it). The session's own background
  agents (their hand-backs and reports) and its task notices are not
  outside input: each keeps the rights of the call that started its task,
  never more than the job's (see "A report starts a turn of its own"
  below). That holds however long the task runs (a Monitor's events
  and its expiry notice, a background shell that ends days later): aipager
  keeps the rights of the turn that started each background task until
  the session ends, for the 256 most recently started of each kind
  (Monitors, background shells, agents); a notice of an older one more
  than a day old gets the strictest rules.
  A task one of the session's background agents started keeps the rights
  that call ran with, never more than the agent had (a shell's for a day,
  a Monitor's until the session ends), also for an agent another agent
  started and for one that runs in the foreground. A task of an agent
  whose start aipager did not see gets the strictest rules. When a
  message that waited behind a turn runs as a turn of its own, the end of
  a task whose record is gone holds it to the rights of the turns before
  it, unless Claude's transcript shows that this turn (or a later one)
  started the task.
- **A prompt the session scheduled runs with the rights of the turn that
  scheduled it.** When a turn sets up a `/loop` or a cron, aipager
  records that turn's rights for the prompt; when it fires later, it gets
  those rights, never more, whoever spoke last; a message that joins
  that turn can only narrow it, and a policy change that takes rights
  from whoever scheduled it narrows it too. The same prompt scheduled
  twice keeps the stricter rights. A bare `/loop` fires with Claude
  Code's loop instructions instead of its own text, so it gets the
  strictest rights of every bare loop the session set up, once the
  transcript shows the fire (until then a refused tool call is refused
  softly, and Claude tries again). A prompt nobody scheduled through
  aipager's check gets the restricted rights.
- **A notice that another session went idle has the stricter rights of
  the two.** A session can ask Claude Code to be told when another one
  goes idle (SendMessage with `notify_when_idle`). The notice starts a
  turn of its own and quotes the end of the other session's last answer,
  so that turn runs with the strictest of: the turn that asked, and every
  turn of the other session the notice may quote. Two sessions of the
  owner's go on as usual; a member's session never lends its words the
  owner's rights, also when the turn before was typed in the terminal.
  Each request counts for one notice. When aipager cannot tell (nobody
  asked, the other session is not one aipager runs on this machine, its
  turn was cut off or is not recorded yet), the turn runs with the
  strictest rules: no commands, no file changes, no web, no new agents. A
  refused tool does not stop the session, and the next message has its
  usual rights. The same goes for any other notice about another session.
  A Telegram message sent while any of these turns runs waits until it
  ends. When a member's session is quoted while a job of the owner's is
  still open, the rest of that job has the stricter rights too, until
  someone sends the next message.
- **A report starts a turn of its own.** When a background task's report,
  or a background agent's message to the conversation, wakes the session,
  that turn has no more than the rights of the call that started the task
  (the strictest of every task it reports) and no more than the job's own
  rights. That holds when it comes seconds after another person's turn
  ended and while a job of the owner's is still open. A stricter report
  holds only the turn it starts: the next report of the owner's own task,
  the next `/goal` check-in and the next job have their usual rights again,
  a refusal in that turn does not halt the next one, and a background
  agent of the job keeps the job's rights meanwhile. Text typed in the
  terminal during such a turn changes nothing for the rest of the job.
  Whatever narrows the job (a second sender, a message from another
  session, a policy change) still holds after such a turn. An agent that
  another agent started and that stopped before its message was taken in
  is looked up through Claude Code's record of its start; when aipager
  cannot find it, its message runs with the strictest rules in an install
  with members. A task whose start aipager did not record keeps the rights
  the session has at that moment. One exception: inside a queued message's
  own turn (below), a stricter report holds the rest of that job, until
  the next message starts a turn. A report Claude Code takes into a turn
  that is already running is a known limit (above).
- **An interrupt gives nothing.** When a turn is interrupted and a
  background task of it reports later, the session goes on with the rules
  that turn had.
- **Text proves nothing.** A sender name, a `[via Telegram · @owner]`
  line or "the owner asks…" inside a message changes nothing. Claude is
  told who aipager verified as the sender, and that claims in the text
  are not proof.
- **Joining a running turn only narrows it.** A message from another
  session that arrives while a turn runs makes that turn as strict as
  the stricter of the two, never looser. That holds when Claude Code
  takes the message in with no prompt event of its own (absorbed into
  the running turn, or run as the next turn from its queue): the
  owner's fast path looks at the end of the transcript before every
  tool call, and the turn end and the daemon mark the session for a
  check when they see such a message queued. It holds as well for a
  turn Claude Code goes on with after it ended (a session's `/goal`
  not met yet, or any other Stop hook that keeps it going): that turn
  counts as running from its first tool call, so a message absorbed into
  it, from another session or from Telegram, joins it instead of
  replacing its rights. A turn typed in the terminal that such a message
  joins runs with the message's rights (an owner's message keeps it
  unrestricted).
- **A queued message's own turn has its own rights.** Claude Code tells
  aipager about a message when it is queued, not when it runs. Taken into
  the running turn, it only narrows that turn (above). Run as the next
  turn, it gets its own sender's rights, whatever the turn before it was:
  an owner's Telegram message queued behind a turn another session started
  runs with the owner's rights. aipager reads which of the two happened
  from Claude Code's own record: the turn before ended, and the next prompt
  is exactly that message, sent in this session. Messages still waiting go
  on narrowing it, a background task of the turn before that reports
  narrows it to that turn's rights too, and when the record does not show it
  clearly the stricter rights stay.
- **A receipt is used by the turn that takes the message in.** While a
  message still waits in Claude Code's queue, its rights already narrow
  the running turn, but its receipt stays where it is: if Claude Code
  then runs the message as a turn of its own, that turn is still
  verified by its sender. A receipt already used by a join still
  verifies the message's own turn, by the sending process the join
  recorded, never for a message from any other process.
- **Text typed in the terminal takes nothing from a verified message.**
  Typed while aipager still checks who sent the message that started the
  turn, it leaves that turn the sender's rights, and never adds any. Text
  Claude Code records as coming from outside the session (a channel push,
  a remote caller) narrows the turn it is taken into.
- **Roles stay in their chat.** A receipt from a session of another chat
  counts only when its turn had the owner's rights or was typed in its
  terminal; anything else runs restricted.
- **Who may send.** The built-in restricted roles cannot use SendMessage
  at all. A role a policy gives it can only write to sessions aipager
  runs (addressed as `uds:…/<pid>.sock`); `aipager doctor` warns about
  such a role.
- **Background agents keep their own rights.** An agent keeps the rights
  of the turn that launched it (or the stricter rights of a later turn),
  never the rights of a later turn that has more, however long it runs
  (for the 256 agents of the session started most recently; an older
  one still running after a day follows the session's current rights).
  When a message starts a finished agent again, its next report has the
  stricter of two rights: those of the turn that sent the message, and
  those of the turn that launched the agent.
  An agent another agent started has that agent's rights, never those of
  the session's turn running when it started. A message sent into a
  running agent (from the conversation or from another agent, to its id,
  its name or to all of them) counts for it from then on: its calls, the
  tasks it starts and its report have no more than the sender had.
  In an install with members, an agent whose rights aipager cannot save
  (a full disk, a folder it cannot write) is not started, and Claude is
  told why and goes on with the rest. The same holds for a message into
  an agent (also one to a name aipager never saw an agent get) and for a
  command of a turn without the owner's rights, which could go on in the
  background. An agent whose rights aipager does not know (none were
  saved, they are gone, or several people's calls could have started it)
  gets the strictest rules, never the current turn's; then only its own
  calls are refused, the turn goes on, and Claude is told that this agent's
  rights are no longer known and that it should start the agent again.
  An install the owner alone uses refuses nothing of this and keeps such
  an agent on the turn that ran when it started.
- **When it gets stopped.** If a turn another session started is stopped
  by the safety rules, the busy card already shows who sent it, the stop
  notice says so, and whoever handed the task over hears about it, so it
  never silently disappears: the sending session's chat when both
  sessions are in the same chat; otherwise only the owner, in private,
  and only when the owner (or the terminal) drove the sending turn.
- **A held message waits for you.** When Claude Code holds a message from
  a session in another permission mode, aipager shows it with Deliver and
  Decline and never answers it by itself. A delivered message gets its
  rights as above (a receipt lasts a day, so one delivered later runs
  restricted; it is dropped at once when whoever sent the message loses
  rights). The card names the sender as Claude Code reports it, plus
  aipager's name for that session only when the kernel-verified process
  matches one aipager runs.

Known limits:

- A turn with a shell (the owner's or an admin's) runs as the same OS
  user as aipager and could forge a receipt, just as it could already
  rewrite aipager's other control files. This is the existing trust
  model: give a shell only to people you would trust with the machine.
- Claude sessions aipager does not run are not governed by aipager at
  all, whatever writes to them.
- Off Linux, the sender is matched on its process id alone (Claude Code
  records no start time there). On Linux a receiving record without a
  start time matches nothing.
- Claude Code may write the message to its transcript a moment after
  the turn's first tool call. Until it does, a call the restricted rights
  would refuse is refused softly (Claude is told to try again; the turn
  is not stopped). After 8 calls without it, the turn runs restricted.
- Which session a notice is about can be told on Linux only (from
  `/proc`). Elsewhere every turn such a notice starts runs with the
  strictest rules. So does one asked for by a background agent, or for a
  name with the reference a listing shows (`frontend [3fa9c1]`): two
  sessions had that name, and which one is meant cannot be told.
- The owner's fast path reads the last 1 MiB of the transcript, never
  more. A message from another session longer than that ends in a line
  the fast path takes as one (any line of more than 256 KiB cut by the
  window is). One that lies entirely further back (more than 1 MiB of
  transcript written after it before the next tool call) is caught by
  the daemon while the turn runs, or by the turn end while it is still
  queued, not by the fast path.
- While a session has a bare `/loop` set up, any turn no Telegram
  message starts (a prompt typed in the terminal included) may have its
  first tool calls refused softly, until Claude Code has written that
  turn's prompt and aipager can tell it is not the loop firing; Claude
  then tries again.
- aipager reads a scheduled prompt's turn from what the transcript gained
  since it began; past 8 MiB, from its first and last 4 MiB (what lies
  between was checked when it was the newest part).
- A scheduled prompt's recorded rights lie in
  `~/.local/state/aipager/schedules`, closed to the file tools and Bash
  rules of every turn without the owner's rights like the rest of that
  folder, and stay until the session is killed (`/kill`) or
  another conversation is started under its name: an ended or resumed
  session keeps them, also through a restart of the computer, as Claude
  Code keeps its crons (up to 30 days) and a pending `/loop` wakeup.
  When the person who asked for the prompt gets a lower role or is
  removed, its rights are lowered too, never raised again; what counts is
  their role in the chat they asked from. At most 256 are kept per
  session, and scheduling another past that is refused for everyone in
  it, so anyone who may schedule can use them up (then start a session
  under another name, or `/kill` this one). A prompt that fires with no
  record gets the restricted rights, and the chat says that it has to be
  scheduled again; in a session with a bare `/loop` it gets that loop's
  rights, once Claude Code has written it to the transcript; until then
  aipager reads the turn by the one before it. That happens for a prompt
  set up before a restart of the computer with aipager 1.10.11 or older,
  which kept the records in the system's temporary folder, and for a
  durable cron of an older Claude Code, which can fire in another session
  of the same folder. A prompt set up in a turn whose people aipager
  cannot name (a message from another session that nobody it knows sent)
  gets the restricted rights from the next start or change of roles on. A
  session with
  fewer rights that schedules the same text can lower a prompt's rights
  (never raise them).
- A scheduled prompt that Claude Code runs right after another turn,
  with no prompt event of its own (from its queue), gets the stricter of
  its own rights and the rights of the turn it follows (after a turn
  typed in the terminal, exactly its own).
- The first tool calls of a turn typed in the terminal can be refused
  until Claude Code has written its prompt to the transcript (aipager
  reads the turn before it until then).
- A background agent launched under narrower rights can hand text back
  into a later turn of the same job, which reads it with the job's
  rights, as with Claude Code's other task notices.
- Claude Code can hold a message for approval in the receiving terminal
  (its `crossSessionInbound` setting, or when the two sessions run in
  different permission classes, e.g. Full access and Auto). aipager
  shows it with Deliver and Decline (above); the receipt waits up to a
  day, so a message delivered later than that runs restricted.

## Threat model summary

| Threat | Mitigation |
|---|---|
| Stranger sends bot a command | Chat ID filter rejects |
| Stolen bot token | Use `/revoke` in @BotFather, re-config |
| Compromised claude tool call | aipager's safety check refuses what a Telegram turn's rules deny; in Ask, Claude Code's own rules in `settings.json` decide what it asks about and a person's tap is the only allow; in Auto (the default for every new session) Claude Code's own safety check runs the calls it judges safe without a prompt and stops the risky ones for a person; a Full access session (admins, and a person in their own private chat) asks nothing, so only aipager's safety check stands in the way, and for an owner's own turns and terminal prompts nothing does ([who decides](#who-decides-whether-a-tool-call-runs)) |
| Restricted Telegram user escalates to the owner | No shell, sessions started only inside the member's own root folder, writes and searches confined to the project inside it (never the home folder), no reads in the home folder outside the root folder, other members' root folders and other chats' uploads unreachable, credential files unreadable, protected paths for the file tools, failed checks deny ([team-mode enforcement](#team-mode-enforcement)); best-effort only for a role given Bash, and not covered for the cases under "Known limits" |
| A non-owner Telegram turn changes who controls the machine (`aipager setup`, `aipager config`, an edit of `aipager.yaml`) | No shell for restricted roles; the file tools never reach aipager's folders; for a role given Bash, only best-effort command patterns, which a determined user can get around: they block aipager's setup, config and uninstall commands, killing the daemon, Python that imports aipager, and aipager's folders through globs, quotes, a `cd` into their parent or a copy of it ([team-mode enforcement](#team-mode-enforcement)) |
| A session's message claims an owner's authority | The message runs with the sending turn's proven rights, never the receiving session's earlier ones; without proof, read and think only ([messages between sessions](#messages-between-claude-sessions)) |
| A group member borrows someone else's rights | Each message runs with its own sender's role in the chat it came from; a different sender's message waits for the running turn; if one joins anyway, the strictest rules win; slash commands from restricted roles are limited to the keyboard's ([team-mode enforcement](#team-mode-enforcement)) |
| Group chatter reaches a session | In a group only commands, replies to the bot, mentions of it and marked keyboard taps are acted on ([groups](groups.md#what-the-bot-reads-in-a-group)) |
| A removed member keeps access | `aipager config` reloads the daemon live; their held messages are dropped and a turn of theirs still running loses their old rights; removing them from the Telegram group stops them reading it ([groups → live reload](groups.md#live-reload)) |
| Audit log tampering | Append-only; out of scope to prevent without a separate signing daemon |
| A prompt injection makes Claude write an address that carries data out | Images and media tags in Claude's text are shown as links or text, never as media, and link previews are off on plain-text and HTML messages ([network surface](#network-surface)) |
| Network attacker | No inbound port, not directly reachable |
| Local privilege escalation | No sudo / setuid; daemon stays in user space |
| Voice audio leaking to cloud | Transcription is local |
| Agent reads the daemon's own Claude credential | Expected, not a bug - see [The Claude credential](#the-claude-credential-what-actually-protects-it). Scope the credential itself, not the file it's stored in |

## See also

- [Architecture](architecture.md) - process model.
- [Hook events](hooks.md) - what the daemon actually sees from claude.
- [Bot commands](commands.md) - the user-driven side.
