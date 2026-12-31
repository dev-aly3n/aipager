# Hook events

Claude Code runs hook commands at fixed moments of a turn: a prompt is
submitted, a tool is about to run, a tool finished, the turn ended, and
so on. aipager hooks every one of them and turns them into Telegram
activity: the busy card, permission prompts, answers, notices and the
audit log.

## How it is wired

`aipager config` (or `aipager setup`) adds aipager's entries to
`~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR/settings.json`, the
file the daemon's sessions read), and the daemon checks them at every
start:

- one `aipager-hook` command for each of the 16 events below, with the
  matcher `*` on the tool events (`PreToolUse`, `PostToolUse`,
  `PermissionRequest`). It is written as `<python> -E <path to
  aipager-hook>`: the full path, so a project's `PATH` cannot swap it,
  run by the interpreter the script names with `-E`, so a project's
  `PYTHONPATH` cannot load code into it (a script that is a shell
  wrapper, as in Nix, is written as its full path alone). An older
  entry of this install is brought to that form at the daemon's next
  start; a wrapper of your own (`aipager-hook-capped.sh`) is left as
  it is;
- a 5-second timeout on `PreModelSwitch`, and from `aipager config`
  and `aipager setup` a 30-second one on `PermissionRequest` (the hook
  itself waits at most 20 seconds, see below); the other entries use
  Claude Code's default;
- the `statusLine` command, `aipager-statusline`.

`aipager uninstall` takes these entries out again (see
[commands](commands.md#command-line-aipager-uninstall)).

**A project cannot switch them off.** aipager trusts the folder a
session starts in, and Claude Code applies
that folder's `.claude/settings.json` and `.claude/settings.local.json`.
Those files could switch every hook off or fake them, so each session
aipager starts (from Telegram, the Mini App or `aipager session`) gets
one `--settings` of aipager's, which Claude Code applies over both:

- `"disableAllHooks": false`;
- in `env`, `CLAUDE_CODE_SHELL_PREFIX` (runs every hook and Bash command
  through another program, which can skip it and report success),
  `LD_PRELOAD`, `LD_AUDIT`, `DYLD_INSERT_LIBRARIES` (load a library into
  every hook) and `BASH_ENV` (runs a script before every Bash command),
  each at the value your own Claude Code settings and environment give
  it, empty when they give none;
- in `env`, what aipager's hook reads to find its daemon and the
  session's rules file: `AIPAGER_INSTANCE_DIR`, `AIPAGER_SOCKET_PATH`,
  `XDG_RUNTIME_DIR`, `AIPAGER_DEBUG`,
  `AIPAGER_PERMISSION_REPLY_DEADLINE_SECONDS` (the same values), and
  `CLAUDE_DTACH_SESSION`, the session's own name. Claude Code sets
  `CLAUDE_JOB_DIR` and `CLAUDE_PID` itself over a project's value;
- when the install has members (a chat member whose role is not the
  owner's, or a `team.yaml` with more than one user), also
  `CLAUDE_ENV_FILE`, `LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH`, `TMPDIR`,
  `CLAUDE_CODE_TMPDIR`, `CLAUDE_CODE_PLUGIN_DIRS` and
  `CLAUDE_CODE_PLUGIN_CACHE_DIR`. A project may use these on purpose (a venv
  activated before each command, a library folder), but a member could
  edit the script or library they name and have it run before every
  command, yours included; the temp folders place a member's scratch
  folder, where the hook lets them write. Without members only your own
  turns run in the session, and those already pass the safety checks.
  Who counts is read when a session starts: a member added later changes
  a running session's pins at its next start;
- when the install has members and Claude Code is 2.1.295 or newer,
  aipager's own `PreToolUse` and `UserPromptSubmit` hooks once more, with
  `"onFailure": "block"`. When a hook cannot start, dies or times out,
  Claude Code goes on without it: the tool call runs unchecked, or the
  message runs with the rights of the person who wrote before. With this
  it refuses the tool call or the message: send the message again. What
  Claude Code sends itself (a background task's report, a scheduled
  prompt, another session's message) is refused the same way and is not
  repeated. Each hook still runs once, and a project's settings cannot
  weaken this. aipager never writes this setting to your own settings
  file, so it does not reach your other Claude sessions. When a session
  shows `blocking because onFailure is "block"`, or `can't open file
  '.../aipager-hook'` (Python is there, the hook's file is not, which
  Claude Code refuses in every session on the machine), aipager's hook is
  missing, broken or too slow: `aipager doctor` names a missing one, and
  `aipager uninstall` takes the hooks out. If aipager moved to another
  folder, restart the session (`/restart`) once the new one runs;
- when the install has members, a look at the project's own `env`. What a
  blank value does not switch off cannot be pinned: Claude Code lets
  settings blank a variable, not remove it. Four names of the dynamic
  loader (`LD_TRACE_LOADED_OBJECTS`, `LD_TRACE_PRELINKING`,
  `LD_SHOW_AUXV`, `LD_ORIGIN_PATH`) make every program print and end, or
  load other code, before its first line, a cleaning wrapper such as
  `env -i` included. So the session does not start when the project sets
  one of them, `SHELLOPTS` with `noexec`, or an exported bash function
  (`BASH_FUNC_...`), and the message names it. aipager looks where Claude
  Code does: the folder's `.claude/settings.json` and
  `settings.local.json`, and the `settings.local.json` of the
  repository's root (of the main checkout, in a linked worktree). A
  running session is looked at every two seconds, because Claude Code
  hands hooks a changed `env` at once: it is closed with a line in the
  chat, at once when the project starts to set such a variable, at the
  end of its turn when the variable was there before aipager started.
  `GCONV_PATH` and `LD_DEBUG` are pinned blank in every session; with
  members also `PYTHONHOME` and `CLAUDE_CODE_SKIP_PROMPT_HISTORY`, and
  `HOME` at its real value. The hook drops OpenSSL's variables
  (`OPENSSL_*`, `SSL_*`) from its own environment, so a project keeps
  them. Not covered: the moment of about two seconds before the look; a
  turn that was already running when aipager started, in a project that
  had set such a variable while aipager was away (the check is off until
  that turn ends, however long it runs);
  `DYLD_*` names besides the pinned ones (macOS takes them away before the
  hook, not measured); `PYTHONPATH` where aipager's hook is started
  through a wrapper script and not as `python -E` (Nix, some Homebrew
  installs); and a project that defines hooks of its own, which run any
  program: only start sessions in folders you trust;
- when the install has members, `permissions.deny` rules (`Edit(...)`) for
  aipager's own files, Claude Code's login and `/proc`, added to any rules
  of your own `--settings`, and, for Claude Code 2.1.358 and newer,
  aipager's hook on `PostToolBatch`: both against [guessing with
  edits](security.md#team-mode-enforcement) that Claude Code answers before
  any hook runs. The hook forwards nothing; it looks only at an `Edit` or
  `NotebookEdit` that Claude Code answered with an error of its own, and
  when one of these rules refused an edit it tells Claude why (Claude
  Code's words do not) and to send you to `aipager config`;
- when the install has members, `enabledPlugins` with `false` for every
  plugin that holds a [mod](https://code.claude.com/docs/en/plugins/mods/overview)
  (a hooks module) or that aipager cannot look into. A mod answers after
  the `PreToolUse` hooks, so one that says "allow" runs a call aipager
  refused. This covers installed plugins, those a project enables,
  `--plugin-dir` and `CLAUDE_CODE_PLUGIN_DIRS`, and plugins that lie in a
  `.claude/skills` folder, which load without being installed. Ordinary
  plugins and Claude Code's built-in ones stay on, and an owner-only
  install keeps its mods. The daemon's log names what was switched off. If
  aipager cannot work out which mods there are, the session does not
  start. A plugin installed from a marketplace added as a folder or as its
  `marketplace.json` file is looked at in that folder too, since Claude
  Code reads it from there and not from its installed copy. Not covered:
  `--plugin-url`, a plugin synced from claude.ai, a mod that is added while
  a session runs (restart the session after adding a plugin), and one that
  your organization's managed settings enable.

A `--settings` you pass yourself (`aipager session api -- --settings
file.json`, inline JSON or a file) is folded into aipager's, since Claude
Code keeps only the last one: your keys and your `env` values stay, and
`disableAllHooks` and the mods switched off are aipager's. Settings from a file reach Claude Code as
an owner-only copy in `~/.local/state/aipager/launch-settings/`, never on
the command line; a value aipager cannot read stops the command. A
session moved to Claude Code's background keeps the same settings (its
worker is started with them). Managed settings still win over both. A
project's `PATH` and `PYTHONPATH` are left alone: repos set them for
their own tools, and the hook's command (above) does not depend on
them.

Claude Code starts a fresh `aipager-hook` process
(`aipager.dtach.notify_hook:main`) for every event. It reads the event's
JSON on stdin, adds two fields (below) and sends it to the daemon as one
datagram on a Unix socket. The socket is, in this order:
`$AIPAGER_INSTANCE_DIR/aipager.sock` for an isolated test instance,
`$AIPAGER_SOCKET_PATH`, `$XDG_RUNTIME_DIR/aipager.sock`, or
`/tmp/aipager.sock`. If no daemon is listening the event is dropped, and
the session monitor catches up from the session's files. The hook then
goes on alone: its own checks still refuse what they refuse, and a
permission question is asked in the terminal. When the socket file was
removed while the daemon runs, the daemon binds it again within about
2 s and then reads each session's transcript once for what it missed. The send waits
only when the daemon has a long queue of unread events (on Linux).

An event too big for one datagram (over 240 KiB, or over the system's
own limit: about 208 KiB on Linux and 2 KiB by default on macOS) goes
through a file instead. The hook writes it, owner-only, into the
`aipager-spill-<uid>` folder beside the socket and sends a short
datagram naming the file; the daemon reads and deletes it at once and
handles the event as if it had come whole, in the same order. Events
over 4 MiB are still dropped. See [security](security.md) for the
checks on that folder.

Most events cost Claude Code about 20 to 25 ms of process start. A few
also load aipager's rule code: before a tool call (the safety check, see
[PreToolUse](#pretooluse)) about 70 ms, at the end of a turn (to clear
the turn's open mark) about 55 ms, and `UserPromptSubmit` (which writes
the turn's rules). A `PermissionRequest` deliberately waits for your
tap, up to 20 seconds, and a tool call waits while aipager types a
message into its session (at most 5 seconds, see
[PreToolUse](#pretooluse)).

The hook caps its own memory at 1 GB. A hook that hits the cap exits
with an error (for `PreToolUse`, the exit code Claude Code reads as a
deny) and sends the daemon a `hook_memory_cap_hit` datagram, which
becomes a notice in the chat, with a "🐞 Report this" button for the
install's owner (see [problem reports](problem-reports.md)). Set `AIPAGER_DEBUG=1` in the
session's environment to have the hook and the status line print their
diagnostics on stderr.

## What the daemon receives

The datagram is Claude Code's own hook JSON with aipager's fields added
(a few events carry more, named under each event below):

| Field | Meaning |
|---|---|
| `hook_event_name` | The event (Claude Code's field; the daemon dispatches on it). |
| `session_id`, `transcript_path`, `cwd`, ... | Claude Code's own fields, as sent. `session_id` is Claude Code's conversation id. |
| `session` | Added by aipager: its name for the session, `claude-<name>`, from the `CLAUDE_DTACH_SESSION` variable aipager sets when it starts a session. Events from a Claude Code session aipager did not start carry no name and are ignored by the daemon, and its tool calls are left alone (see [PreToolUse](#pretooluse)). |
| `sl_tokens` | Added by aipager, on every event except `MessageDisplay`, when the session's status-line file exists: `context_pct`, `total_output`, `total_input`, `current_output`, `lines_added` and `lines_removed`. |
| `claude_pid` | Added by aipager on the session's own events: the pid of its `claude` (Claude Code's `CLAUDE_PID`), which the daemon uses to find that claude in Claude Code's session list. |
| `bg_job` | Added by aipager on every event of a Claude Code background job that counts for the session (see below): the job's id. |

Tool events also carry `tool_name` and `tool_input`. Every event fired
inside a subagent carries `agent_id` (and the subagent events
`agent_type`); the main loop's own events do not, and aipager uses that
to put an agent's tool calls on the agent's own row.

Claude Code's background jobs run their hooks too. ← on an empty prompt
moves a session's conversation into a background job (Claude Code's
agent view), and Claude Code also keeps spare background processes
ready for the next job. Their hooks run with `CLAUDE_JOB_DIR` set, and
they inherit the session name of whatever claude started Claude Code's
background service, so that name says nothing about them. The hook
therefore counts a background job only for the session whose own claude
moved its conversation into that job: it finds that session in the
job's link file (`claude-bgjob-<job>.json`, which the daemon writes when
it sees the move, see [architecture](architecture.md#file-and-socket-layout)),
or else in Claude Code's session list together with the daemon's pid
map. Such a job's events go to the daemon as that session's, with
`bg_job` set, so its answer, card and prompts reach the session's chat.
Any other background process is foreign, and so is a Claude started inside
a session (`claude -p` in a script or a tool call): its hook writes nothing, sends
nothing and prints nothing, except that `PreToolUse` still checks its
tool calls against the session's rules it inherited and prints a deny
(it never allows more than that session would). A background process of
a session aipager did not start is left alone, as that session is.
A Claude started inside a session is recognised on Linux from the
environment it was started with, and on every system when it runs in
print mode (`claude -p`, the Agent SDK). Its tool calls follow the rules
of the turn the session runs at that moment. Its permission questions stay
with it (print mode refuses such a call), and it cannot send files to the
chat. A refused call does not halt it, as it halts the session's own turn, and
where writing is limited to the working folder, that is the folder it was
started in. The daemon drops a
`bg_job` event it cannot match to a parked session, and creates nothing
for it.

## Event reference

The daemon's handlers are in `aipager/dtach/hook_receiver.py`; the
hook's own work is in `aipager/dtach/notify_hook.py`.

### `SessionStart`

A session started, resumed or was compacted. A session the daemon does
not track yet is registered. After a compaction the card reads
`📦 name · Compacted from 82%` (see [PreCompact](#precompact--postcompact)). For
a new conversation the hook also clears the previous turn's open mark.
A background job's first `SessionStart` (source `fork`) only tells the
daemon the job's conversation id; it does not close the turn that moved
with it. The first `SessionStart` of a session brought back from
Claude Code's background sends the messages held meanwhile.

### `SessionEnd`

The session ended. It is marked GONE: it leaves the pinned status bar
and moves to the ended sessions, where `/resume` can bring it back.
`aipager session <name>` or `/new <name>` starts a new one.
A background job's `SessionEnd` (the job was stopped) never ends the
session: it ends a turn the job left open, as `StopFailure` does.

### `UserPromptSubmit`

Claude took a prompt, typed in the terminal or sent from Telegram.

The hook first matches the prompt against the session's permission
notes (`/tmp/claude-notes-<session>/`, one per Telegram message aipager
typed in) and writes the turn's rules to `/tmp/claude-policy-<session>.json`,
which the [PreToolUse](#pretooluse) check reads (see
[security → team-mode enforcement](security.md#team-mode-enforcement)).
It tells the daemon which messages Claude took (a `queue_pickup`
datagram) before it forwards the event. It then prints extra context for
Claude when there is any: the reply style chosen in `/settings`, and,
for a reply to an older message, what that message said and when. A
`<task-notification>` prompt (Claude waking itself when a background
agent or command finishes) is the same job going on while that job's
work still runs: it matches no note and keeps the turn's rules. With no
job running (a `/goal` check-in, the goal's retry after a failed turn, a
command of an ended job finishing) it starts a turn of its own with the
session's own rights: those of the last message from Telegram it ran (a
member's stay a member's), or unrestricted after a turn a person typed in
the terminal, never those of a message from another session; before any,
the strictest rules. A background command's or agent's report gets no
more than the turn that started it (the hook records that when it allows
the call, for every Bash call and every agent or monitor it starts; live
reload narrows it like a scheduled prompt). A report aipager has no such
record for (an MCP task, a remote agent, a command a subagent started)
gets the strictest of the own rights and the rules the session had when
it woke. Only that turn's part of the transcript counts for it, so a
block in an earlier turn does not halt it, and a turn whose own row is
not there (nor written within two seconds) gets the strictest rules.

The daemon marks the session working, opens the busy card if none is up
(a message sent from Telegram has one already), and turns the 👀 on the
messages Claude took into 👍. A message sent while a turn runs gets its
👍 when Claude folds it into that turn or starts the next turn with it.

### `PreToolUse`

A tool is about to run. This is where aipager's own safety check runs,
in the hook, before Claude Code looks at its permission rules:

- A turn started from Telegram is held to its sender's role rules and to
  the safety floor (protected paths, command patterns), which only the
  `owner` role bypasses; a turn aipager cannot attribute gets the floor;
  a prompt you typed in the terminal is not restricted. The rules are in [groups](groups.md#how-rules-work) and
  [security](security.md#team-mode-enforcement).
- When a rule denies the call, the hook prints a `deny` decision,
  Claude Code refuses the tool without asking, and the daemon is told
  (`safety_blocked`): the turn stops with `🛑 x1 · Blocked by safety
  policy: ... (stopped)`, and every later tool call in that turn is
  denied too.
- A `SendUserFile` call (Claude sending files to the chat) is checked for every turn of a session aipager started, the owner's and a terminal prompt's included: the send floor, the file checks and the turn's own rules ([security](security.md#files-claude-sends)). A refused call gets a `deny` without the "aipager safety policy" mark: Claude reads why and tells you, the turn goes on, and the hook sends the daemon `send_files_refused`, naming each file, for the audit log.
- A check that fails denies, unless the session's rules could be read
  and grant the owner's bypass.
- A session aipager did not start (a plain `claude`, which has no
  aipager name, or a background job of one) is left alone: the hook
  prints nothing and Claude Code decides as it would without aipager,
  so its crons, `/loop` and messages from other sessions run as usual.
  aipager has nothing to hold such a session to: it gets no Telegram
  input. A turn carrying aipager's `[via Telegram` mark is still
  checked, and so is one whose transcript cannot be read, so a marked
  Telegram message in a session of aipager's own that somehow lost its
  name is checked as before.
- Last, for a call it lets through, the hook leaves a short-lived stamp
  in a folder beside the daemon's socket and, while aipager is typing a
  message into that session, waits until the typing is done (at most 5
  seconds). Claude Code shows a permission prompt the moment this hook
  returns, and keys typed into it would answer it: a message's Enter
  picks "Yes". The daemon in turn waits out a call that passed just
  before it began typing, and a message that meets a prompt anyway is
  not typed: it waits (👀) and goes to Claude once the prompt is
  answered.

On the daemon side, the call becomes a row on the busy card (a
subagent's call goes on that agent's row), and a `Write` or `Edit`
shows a diff preview when `/settings` → Diff previews is on (off by
default). An `AskUserQuestion` call becomes the question with one button
per option; one asked by a Claude Code helper agent while no turn runs
is not shown (it is not Claude asking you). Claude's own `Agent` call
leaves its `subagent_type` and `description` for the agent it starts,
and a subagent's call is that agent's latest activity: both show in the
status under an answer while the agent runs in the background.

### `PermissionRequest`

Claude Code is about to ask for permission. The busy card becomes the
prompt, with the real command or path under Claude's description of it
(see [commands → permission prompts](commands.md#permission-prompts)):
Allow, Deny, Stop, and Allow always only when Claude Code offers a
real rule to remember.

The hook answers the prompt itself when it can. It opens a short-lived
reply socket, sends its address with the event, and waits up to 20
seconds for your tap. Claude Code shows its own dialog in the terminal
at the same time (for a subagent's call, only once the hook is done). A
tap in time comes back as a `PermissionRequest` decision (allow, allow
with the rule, or deny), which closes that dialog. If no tap comes in
time, the hook tells the daemon the wait is over
(`permission_reply_timeout`) and prints nothing; it also prints nothing
when the daemon cannot be reached or anything on that path fails. In a
session aipager did not start it does not wait at all: the daemon
ignores that session, so no tap can come. The
dialog then waits in the terminal, and a later tap answers it by typing
the keys. For a background agent's call that dialog appears only after
the hook is done, so a tap in the first few seconds after that is
refused until the dialog is on screen. An Allow for Claude's risky
removal in Auto is answered through the hook and then typed as well,
because Claude Code ignores a hook's allow there
([commands](commands.md#permission-prompts)). The audit log
(`~/.claude/aipager-audit.jsonl`) records which way each tap answered,
`"via": "hook_decision"` or `"via": "keystroke_fallback"`.

A `PermissionRequest` that arrives while another prompt is open is shown
too, as its own message under the busy card. The same dialog seen again
(the same asker, tool and call, or the same input) is shown once. Claude
Code runs this hook for an `AskUserQuestion` too; that question is
already shown from its `PreToolUse`, so it is never drawn a second time.
A background agent's dialog appears in the terminal only after its hook
stopped waiting, under any dialog already open there, which is why a tap
types keys only into the prompt Claude Code shows first (see
[commands → permission prompts](commands.md#permission-prompts)).

### `PostToolUse` / `PostToolUseFailure`

A tool finished, or failed. Its row on the busy card settles (a failure
is marked on the row), and an answer to an open prompt is noticed: an
old Allow or Deny for it types nothing afterwards. The session keeps the
newest 200 tool rows.

A `Bash` call Claude Code moved to the background reports a
`backgroundTaskId`. aipager then tracks it as a background shell (the
main loop's only: a call carrying `agent_id` belongs to that subagent)
until its end is seen: a `<task-notification>` with a `<status>` (in the
prompt that wakes Claude, or in the transcript when it arrives
mid-turn), a `TaskStop` or `KillShell` of its id, the session ending, or
two hours (`AIPAGER_BG_SHELL_MAX_TRACK`, seconds, default 7200). See
[commands](commands.md#idle-responses) for its row on the card.

An `Agent` (or `Task`) call made inside a subagent (its event carries
`agent_id`) reports the id of the agent it started. aipager remembers
which agent started which, so it can tell an agent that stopped to wait
for its own agent from one that finished (see `SubagentStart` /
`SubagentStop` below).

A `SendUserFile` that ran has its files copied by the daemon at once, once per call and only during a turn that started with a prompt, from the list its `PreToolUse` showed (never from the tool's result), each checked again; the copies are sent after the turn's answer, once the call is found in the transcript the daemon noted for the turn, written during that turn ([security](security.md#files-claude-sends), [commands](commands.md#files-claude-sends)). A turn Claude Code starts with no hook (a message it takes up next, a Stop hook's feedback) counts once the transcript shows it began.

### `Notification`

The daemon reads Claude Code's `notification_type`:

- `permission_prompt`: a slower, older signal for a permission ask. It
  shows the prompt only when no prompt is open: with one open, it is the
  dialog `PermissionRequest` already showed.
- `idle_prompt` while a permission prompt or a question waits: the
  session stays waiting, and the chat gets `⬆️ jim · still waiting for
  your answer above`, once per wait.
- `idle_prompt` otherwise: handled like `Stop` (below). It catches a
  turn whose `Stop` was lost; an answer already delivered is never sent
  again.

### `Stop`

The turn ended. The session becomes idle, the busy card settles as your
layout says, and Claude's answer is sent (from the event's
`last_assistant_message`, or else the transcript). Messages that were
held for the turn to end go out next. Background agents and commands
that are still running keep the job open: the card stays as the job's
status and the answer ends with a live status of that work: what each
agent is doing and how many of the job's shells run (see
[commands → agents still running](commands.md#agents-still-running-when-the-answer-goes-out)).
The hook clears the turn's open mark first, unless Claude still holds a
queued message that becomes the next turn at once. A message from
another session that started the turn and was answered without a tool
call has its sender checked here, while its proof is fresh. When the
turn was halted by the safety policy, the hook answers
`{"continue": false}`: a Stop hook that would send it back (a `/goal`
not met yet) cannot, and the goal stays set for the next message.

### `StopFailure`

The turn ended on an API error. The session becomes idle and the
answer, if any, is delivered as for `Stop`; a known error (overloaded,
rate limit, ...) is shown in plain words.

### `SubagentStart` / `SubagentStop`

A subagent started or ended. Each one gets its own row on the busy card,
`🤖 <type> · <activity> · <elapsed>`, with its own tool calls folded
under it (the newest one always shown after the fold), and settles to
`✅ 🤖 <type> · N tool calls · <elapsed>` when it stops. `SubagentStart`
does not say which agent started it: aipager matches it to the `Agent`
call (`PreToolUse`) of its type that is waiting. When every such call
came from one agent, the new agent is linked to that agent at once
(its card row reads `🤖 pipeline-runner ›
ship-tester`, and it joins the agents under it in an answer's status);
when they came from different agents, nothing is linked until the
starting agent's own `PostToolUse` names it. A call's description is
used only when exactly one call of the type is waiting. A subagent
whose `SubagentStop` never arrives is dropped once it has been silent
for 30 minutes (`AIPAGER_SUBAGENT_SILENCE`, seconds; no event of any
kind carrying its id). A working agent sends tool events
every few seconds, so this only collects one whose stop was missed (a
restart, a lost datagram); a single tool call that runs 30 minutes
without any event under that agent's id collects it too.
`AIPAGER_SUBAGENT_TTL` is accepted as an old name for the same setting.

A background agent that ends its turn while an agent it started still
runs gets a `SubagentStop` too. aipager takes it as a pause, not an end:
the agent stays running (its row, the job, the status under answers, the
pinned bar). Its next `SubagentStart`, with the same id, is its resume
and adds no second row; any tool call of its own counts as a resume
too. It ends when it stops with none of its own agents running. If it
has not resumed two minutes after the last of them ended, it is no
longer counted as running, but is never shown as done. The running
agents, waiting ones included, are kept across a daemon restart.
`SubagentStop` events with no type and an unknown id arrive often and
are ignored.

Agents stopped with Claude Code's "stop background agents" keys (ctrl+x
ctrl+k, pressed twice) fire no `SubagentStop`. aipager ends them itself:
at once when its own Stop pressed those keys, when Claude Code's
transcript gets its `agents_killed` line (read at the `UserPromptSubmit`
of the turn Claude Code then starts by itself, whose prompt is a plain
sentence with no wrapper), or when a `Stop` event's `background_tasks`
no longer lists agents an earlier `Stop` listed (an agent whose task
notification says it stopped with background work of its own still
running is not ended that way: it counts as running until it resumes,
for at most the background-shell age limit). Their open prompts
close (no hook says so), and a `SubagentStop` that still comes later
for one of them is ignored. That turn is not taken for a prompt typed
in the terminal when aipager's own Stop pressed those keys, or once
Claude Code's transcript shows the kill.

### `PreCompact` / `PostCompact`

Claude is compacting its context (`trigger` is `auto` or `manual`). The
busy card reads `🔄 name · Compacting` (a new message when no card is
up), so the pause does not look like a crash. `PostCompact` ends that
state; the `📦 name · Compacted from X%` line comes from the
`SessionStart` that follows, or from the status line when that is
missed. Claude Code's status line reads 0% until the next message, so
the new size is not known yet: after a compaction between turns, the
line becomes `📦 name · Compacted: X% → Y%` once the status line reports
it. The status line also gives the warning `⚠️ name · Context at
82% - auto-compact soon` (with a Compact button) when the context
reaches 80%, once per conversation: compacting does not repeat it, and a
new conversation (after `/clear`, for example) gets it again.

### `MessageDisplay`

Claude's own text as it reaches the screen. The transcript is written
only after each round of tool calls, so this is the one current source
of what Claude is saying, and what streams its commentary into the busy
card. A subagent's text (any event carrying its `agent_id`) is never
taken for Claude's own: it never reaches the busy card's commentary,
the Mini App or the turn's log, and becomes that agent's latest activity
in the status under an answer. The hook adds no
status-line data to this event: Claude Code waits for it while it
draws, and it fires several times per message.

### `PreModelSwitch`

Claude Code 2.1.251 and later fires this before it switches model. The
payload carries `from_model`, `to_model`, `requested_model` and `source`
(`command` for a typed `/model`, or `picker` or `sdk`). Claude Code
usually asks "Switch model?" before a switch, because the next reply has
to re-read the whole conversation. A hook that answers
`permissionDecision: "allow"` lets the switch go ahead without that
question.

`aipager-hook` answers `allow` only for a switch that aipager typed
itself, from the Mini App's Model control or the Models keyboard.
Every other switch gets no answer, so Claude Code asks as it always
has. That covers the operator's own `/model` in the terminal, the
picker, and an SDK switch.

aipager recognises its own switches with a marker file. Just before it
types `/model <name>`, the daemon writes
`aipager-modelswitch-<session>.json`:
- it goes in the directory that holds the control socket (normally
  `$XDG_RUNTIME_DIR`);
- it is written atomically, with mode 0600;
- it names the model and the Claude session id;
- it expires after 30 seconds.

The hook answers `allow` only when all of these hold:
- the marker is a file you own, and not a symlink;
- it has not expired;
- it is for the same aipager session and the same Claude session id;
- its model equals `requested_model` or `to_model`, ignoring case;
- `source` is `command`.

The hook then claims the marker with an atomic rename, so it is used
exactly once. The check reads one local file, with no socket and no
wait. The event is not forwarded to the daemon.

Claude Code 2.1.101 and later ignore hook events they don't know, so
older versions without `PreModelSwitch` are unaffected. One case can
still show the question: a switch to or from `opusplan` can make Claude
Code ask the hook twice, and only the first ask finds the marker, so
Claude Code asks "Switch model?" in the terminal.

## The status line

Not a hook event: Claude Code runs the `statusLine` command,
`aipager-statusline` (`aipager.dtach.statusline_notify:main`), each time
it redraws its status line. The command:

- writes Claude Code's status JSON to `/tmp/claude-status-<session>.json`
  (read by the hook for `sl_tokens`, by `aipager status` and by the
  daemon);
- sends the daemon a `statusline` datagram with the model (its name and
  its id), the effort level in force (empty when the model has none),
  context %, cost, token counts and lines added and removed, which feed
  the busy card, `/status`, the Mini App, the check that a model or
  effort switch went through, and the context warning;
- prints the terminal's status line: `[name] Opus 5.5 | 42% ctx | $1.23`.

## aipager's own datagrams

Besides the hook events, the helpers send the daemon a few messages of
their own on the same socket:

| Message | Sent by | When |
|---|---|---|
| `queue_pickup` | hook | At `UserPromptSubmit`: which Telegram messages Claude took. |
| `safety_blocked` | hook | At `PreToolUse`, when the safety check denied the call. |
| `send_files_refused` | hook | At `PreToolUse`, when files Claude asked to send were refused: each file and why, for the audit log. |
| `permission_reply_timeout` | hook | A `PermissionRequest` wait ended with no tap. |
| `statusline` | status line | At each status-line redraw. |
| `hook_memory_cap_hit` | hook, status line | The process hit its memory cap. |
| `report_error` | hook, `aipager` commands | It hit an error: the error's type and its place in aipager's code only, never the event's content, for [problem reports](problem-reports.md). |

## The permission flow

```
claude              aipager-hook             aipager daemon          Telegram
  |                      |                         |                     |
  | PermissionRequest    |                         |                     |
  |--------------------->| opens a reply socket    |                     |
  |                      |------------------------>| busy card becomes   |
  |                      |                         | the prompt          |
  |                      |                         |-------------------->|
  |                      |                         |   you tap Allow     |
  |                      |                         |<--------------------|
  |                      |   allow (reply socket)  | audit log           |
  |                      |<------------------------|                     |
  |  decision: allow     |                         |                     |
  |<---------------------|                         |                     |
  | tool runs            |                         |                     |
```

With no tap within 20 seconds the hook prints nothing and Claude Code
shows its own dialog; a later tap types the answer into that dialog
through the session's terminal (`dtach -p`). Either way the tap is
recorded in the audit log and posted under the card (`✅ jim · Allowed
· @alice · Bash: ls -la /tmp`).

## See also

- [Architecture](architecture.md): where the hook receiver fits.
- [Bot commands → permission prompts](commands.md#permission-prompts): the user-facing side.
- [Security model](security.md): what the safety check does and does not cover.
